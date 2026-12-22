"""The pay flow as one small state machine. It is the single source of truth.

    idle --tap known card--> ready --pour paid--> pouring --> done --> idle
    idle --tap unknown card--> unknown_card --> idle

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
from .db import Database, InsufficientBalance

log = logging.getLogger(__name__)

IDLE = "idle"
UNKNOWN_CARD = "unknown_card"
READY = "ready"
POURING = "pouring"
DONE = "done"

POUR_TICK_S = 0.2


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
        self._publish("card_tapped")

    def on_card_removed(self) -> None:
        self.present_uid = None
        if self.state == UNKNOWN_CARD or (self.state == READY and self.cfg.end_on_card_removal):
            self._to_idle("card_removed")
        else:
            self._publish(None)

    # -- requests from the front end ----------------------------------------

    def request_pour(self, session_id: str, size_id: str) -> dict:
        """Check the balance, deduct, record the transaction and start the pour."""
        self._require_session(session_id)
        size = self.cfg.size_by_id(size_id)
        if size is None:
            raise FlowError("unknown_size", f"No pour size {size_id!r}.", 404)

        try:
            txn = self.db.charge(self.user_id, self.card_uid, size.price_cents, size.id, size.volume_ml)
        except InsufficientBalance as e:
            self._arm_session_timeout()  # the user may pick a cheaper size
            detail = {
                "size_id": size.id,
                "price_cents": size.price_cents,
                "balance_cents": e.balance_cents,
            }
            self._publish("insufficient_balance", **detail)
            raise FlowError("insufficient_balance", "Not enough balance.", 402, **detail) from None

        log.info("pour %s paid: txn %s, balance now %s", size.id, txn["id"], txn["balance_after_cents"])
        self._disarm()
        self.state = POURING
        self.pour = {
            "transaction_id": txn["id"],
            "size_id": size.id,
            "label": size.label,
            "volume_ml": size.volume_ml,
            "price_cents": size.price_cents,
            "poured_ml": 0,
        }
        self._pour_task = asyncio.get_running_loop().create_task(self._simulate_pour(self.pour))
        self._publish("pour_started")
        return self.snapshot()

    def cancel(self, session_id: str) -> dict:
        self._require_session(session_id)
        self._to_idle("session_cancelled")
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
            "pour_sizes": [
                {
                    "id": s.id,
                    "label": s.label,
                    "volume_ml": s.volume_ml,
                    "price_cents": s.price_cents,
                    # Decided here, not in the browser. request_pour re-checks anyway.
                    "affordable": balance is not None and balance >= s.price_cents,
                }
                for s in self.cfg.pour_sizes
            ],
            "pour": dict(self.pour) if self.pour else None,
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
        """Stand-in for the real valve: fill up at pour.ml_per_second."""
        started = time.monotonic()
        while pour["poured_ml"] < pour["volume_ml"]:
            await asyncio.sleep(POUR_TICK_S)
            elapsed = time.monotonic() - started
            pour["poured_ml"] = min(pour["volume_ml"], round(elapsed * self.cfg.pour_ml_per_second))
            if pour["poured_ml"] < pour["volume_ml"]:
                self._publish(None)
        self.state = DONE
        self._pour_task = None
        self._arm(self.cfg.done_display_s, self._end_session_if, DONE, "session_ended")
        self._publish("pour_complete")
