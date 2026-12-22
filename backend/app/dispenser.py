"""The pay flow as one small state machine. It is the single source of truth.

    idle --tap known card--> ready --pour paid--> pouring --> done --> idle
                               ^                                |
                               +------- "add another" ----------+
    idle --tap unknown card--> unknown_card --> idle

In button mode (nfc.mode = "button") there is no reader: start_without_card()
takes the place of the tap, and everything after "ready" is the same.

Everything here runs on the asyncio event-loop thread and no state change
awaits anything, so there are no races between a tap, a timeout and a pour
request. After each change the full state is published to every WebSocket
client; the front end only ever renders what it is told.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Callable

from .config import Config
from .db import BUTTON_USER_UID, CardExists, Database, InsufficientBalance

log = logging.getLogger(__name__)

IDLE = "idle"
UNKNOWN_CARD = "unknown_card"
READY = "ready"
POURING = "pouring"
DONE = "done"

POUR_TICK_S = 0.1


class FlowError(Exception):
    """A request the flow refuses. Turned into a JSON error response."""

    def __init__(self, code: str, message: str, status: int = 409, **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra


class Hub:
    """Fans messages out to WebSocket clients, one ordered queue per client."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._queues.discard(queue)

    def publish(self, message: dict) -> None:
        for queue in self._queues:
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:  # a stuck client; it resyncs on reconnect
                pass


class Dispenser:
    def __init__(self, cfg: Config, db: Database, hub: Hub):
        self.cfg = cfg
        self.db = db
        self.hub = hub

        self.state = IDLE
        self.session_id: str | None = None
        self.user_id: int | None = None
        self.card_uid: str | None = None      # card this session belongs to
        self.present_uid: str | None = None   # card on the reader right now
        self.last_seen_uid: str | None = None  # for registering cards in /admin
        self.pour: dict | None = None

        self._timer: asyncio.TimerHandle | None = None
        self._deadline = 0.0
        self._timer_total = 0.0
        self._pour_task: asyncio.Task | None = None

    # -- reader callbacks ---------------------------------------------------

    def on_card_tapped(self, uid: str) -> None:
        self.present_uid = uid
        self.last_seen_uid = uid
        if self.state == POURING:
            # Already paid for; a new card must not interrupt it.
            self._publish("card_ignored")
            return

        user = self.db.get_user_by_card(uid)
        auto_registered = False
        if user is None and self.cfg.auto_register_cards:
            user = self._auto_register(uid)
            auto_registered = True
        self._clear_session()
        self.card_uid = uid
        if user is None:
            log.info("unknown card %s", uid)
            self.state = UNKNOWN_CARD
            self._arm(self.cfg.unknown_card_display_s, self._end_session_if, UNKNOWN_CARD, "session_ended")
            self._publish("unknown_card")
            return

        log.info("card %s -> user %s (%s)", uid, user["id"], user["name"])
        self.state = READY
        self.session_id = uuid.uuid4().hex
        self.user_id = user["id"]
        self._arm_session_timeout()
        self._publish("card_tapped", auto_registered=auto_registered)

    def on_card_removed(self) -> None:
        self.present_uid = None
        if self.state == UNKNOWN_CARD or (self.state == READY and self.cfg.end_on_card_removal):
            self._to_idle("card_removed")
        else:
            self._publish(None)

    # -- requests from the front end ----------------------------------------

    def start_without_card(self) -> dict:
        """Button mode: the Continuar button takes the place of a card tap.

        The session belongs to one shared test user, whose balance is topped
        back up to button.balance_cents every time.
        """
        if self.state == POURING:
            raise FlowError("busy", "A pour is in progress.", 409)
        if self.db.get_user_by_card(BUTTON_USER_UID) is None:
            self.db.register_card(BUTTON_USER_UID, self.cfg.button_user_name, 0)
        user = self.db.ensure_balance(BUTTON_USER_UID, self.cfg.button_balance_cents)

        self._clear_session()
        self.state = READY
        self.session_id = uuid.uuid4().hex
        self.user_id = user["id"]
        self._arm_session_timeout()
        self._publish("session_started")
        return self.snapshot()

    def request_pour(self, session_id: str, beer_id: str, size_id: str) -> dict:
        """Check the balance, deduct, record the transaction and start the pour."""
        self._require_session(session_id)
        beer = self.cfg.beer_by_id(beer_id)
        if beer is None:
            raise FlowError("unknown_beer", f"No beer {beer_id!r}.", 404)
        size = self.cfg.size_by_id(size_id)
        if size is None:
            raise FlowError("unknown_size", f"No glass size {size_id!r}.", 404)
        price = beer.prices_cents[size.id]  # from the config, never from the request

        try:
            txn = self.db.charge(self.user_id, self.card_uid, price, beer.id, size.id, size.volume_ml)
        except InsufficientBalance as e:
            self._arm_session_timeout()  # the user may pick something cheaper
            detail = {
                "beer_id": beer.id,
                "size_id": size.id,
                "price_cents": price,
                "balance_cents": e.balance_cents,
            }
            self._publish("insufficient_balance", **detail)
            raise FlowError("insufficient_balance", "Not enough balance.", 402, **detail) from None

        log.info(
            "pour %s/%s paid: txn %s, balance now %s",
            beer.id, size.id, txn["id"], txn["balance_after_cents"],
        )
        self._disarm()
        self.state = POURING
        self.pour = {
            "transaction_id": txn["id"],
            "beer_id": beer.id,
            "beer_name": beer.name,
            "size_id": size.id,
            "size_label": size.label,
            "volume_ml": size.volume_ml,
            "price_cents": price,
            "poured_ml": 0,
        }
        self._pour_task = asyncio.get_running_loop().create_task(self._simulate_pour(self.pour))
        self._publish("pour_started")
        return self.snapshot()

    def cancel(self, session_id: str) -> dict:
        self._require_session(session_id)
        self._to_idle("session_cancelled")
        return self.snapshot()

    def continue_session(self, session_id: str) -> dict:
        """'Add another' on the end screen: back to the beer list, same session."""
        if self.state != DONE or session_id != self.session_id:
            raise FlowError("no_active_session", "No active session. Tap your card.", 409)
        if not self._can_continue():
            raise FlowError("card_removed", "The card is no longer on the reader.", 409)
        self.state = READY
        self.pour = None
        self._arm_session_timeout()
        self._publish("session_continued")
        return self.snapshot()

    def activity(self) -> None:
        """The user touched the screen: restart the inactivity timeout."""
        if self.state == READY:
            self._arm_session_timeout()
            self._publish(None)

    def refresh(self) -> None:
        """Re-publish the state, e.g. after a balance changed in /admin."""
        self._publish(None)

    def shutdown(self) -> None:
        self._disarm()
        if self._pour_task:
            self._pour_task.cancel()

    # -- state for the front end --------------------------------------------

    def snapshot(self) -> dict:
        user = self.db.get_user(self.user_id) if self.user_id is not None else None
        balance = user["balance_cents"] if user else None
        timeout = None
        if self._timer is not None:
            timeout = {
                "remaining_s": round(max(0.0, self._deadline - time.monotonic()), 1),
                "total_s": self._timer_total,
            }
        return {
            "state": self.state,
            "mode": self.cfg.nfc_mode,
            "session_id": self.session_id,
            "card_present": self.present_uid is not None,
            "card_uid": self.card_uid,
            "user": {"name": user["name"], "balance_cents": balance} if user else None,
            "beers": [
                {
                    "id": b.id,
                    "name": b.name,
                    "style": b.style,
                    "description": b.description,
                    "color": b.color,
                    "foam_color": b.foam_color,
                    "image": b.image,
                    "sizes": [
                        {
                            "id": s.id,
                            "label": s.label,
                            "volume_ml": s.volume_ml,
                            "price_cents": b.prices_cents[s.id],
                            # Decided here, not in the browser. request_pour re-checks anyway.
                            "affordable": balance is not None and balance >= b.prices_cents[s.id],
                        }
                        for s in self.cfg.sizes
                    ],
                }
                for b in self.cfg.beers
            ],
            "pour": dict(self.pour) if self.pour else None,
            "can_continue": self.state == DONE and self._can_continue(),
            # Button mode only: the balance a press of Continuar starts with.
            "start_balance_cents": self.cfg.button_balance_cents if self.cfg.button else None,
            "timeout": timeout,
            "currency": {"symbol": self.cfg.currency_symbol, "code": self.cfg.currency_code},
        }

    def message(self, event: str | None = None, **detail: Any) -> dict:
        return {
            "type": "state",
            "event": {"name": event, **detail} if event else None,
            "state": self.snapshot(),
        }

    # -- internals ----------------------------------------------------------

    def _publish(self, event: str | None, **detail: Any) -> None:
        self.hub.publish(self.message(event, **detail))

    def _auto_register(self, uid: str) -> dict:
        """Testing aid (cards.auto_register): a new card gets a user and a starting balance."""
        name = f"Test user {uid[-4:]}"
        try:
            user = self.db.register_card(uid, name, self.cfg.auto_register_balance_cents)
        except CardExists:  # registered a moment ago by someone else; leave it alone
            return self.db.get_user_by_card(uid)
        log.warning(
            "auto-registered unknown card %s as %r with balance %s",
            uid, name, self.cfg.auto_register_balance_cents,
        )
        return user

    def _can_continue(self) -> bool:
        if self.cfg.button:  # no card that could have been taken away
            return True
        return self.present_uid == self.card_uid or not self.cfg.end_on_card_removal

    def _require_session(self, session_id: str) -> None:
        if self.state != READY or session_id != self.session_id:
            raise FlowError("no_active_session", "No active session. Tap your card.", 409)

    def _clear_session(self) -> None:
        self._disarm()
        self.session_id = None
        self.user_id = None
        self.card_uid = None
        self.pour = None

    def _to_idle(self, event: str) -> None:
        self._clear_session()
        self.state = IDLE
        self._publish(event)

    def _end_session_if(self, state: str, event: str) -> None:
        if self.state == state:
            self._to_idle(event)

    def _arm_session_timeout(self) -> None:
        self._arm(self.cfg.session_timeout_s, self._end_session_if, READY, "session_timeout")

    def _arm(self, seconds: float, callback: Callable[..., None], *args: Any) -> None:
        self._disarm()
        self._deadline = time.monotonic() + seconds
        self._timer_total = seconds
        self._timer = asyncio.get_running_loop().call_later(seconds, callback, *args)

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    async def _simulate_pour(self, pour: dict) -> None:
        """Stand-in for the real valve: fill the glass over pour.duration_s."""
        started = time.monotonic()
        while pour["poured_ml"] < pour["volume_ml"]:
            await asyncio.sleep(POUR_TICK_S)
            fraction = (time.monotonic() - started) / self.cfg.pour_duration_s
            pour["poured_ml"] = min(pour["volume_ml"], round(fraction * pour["volume_ml"]))
            if pour["poured_ml"] < pour["volume_ml"]:
                self._publish(None)
        self.state = DONE
        self._pour_task = None
        self._arm(self.cfg.done_display_s, self._end_session_if, DONE, "session_ended")
        self._publish("pour_complete")
