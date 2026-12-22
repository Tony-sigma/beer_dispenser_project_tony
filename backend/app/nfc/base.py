"""Reader interface shared by the mock reader and the hardware drivers."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Callable

log = logging.getLogger(__name__)

OnTap = Callable[[str], None]
OnRemoved = Callable[[], None]


class NFCReader(ABC):
    """Reports a card arriving (with its UID as upper-case hex) and leaving.

    start() is called on the event loop; both callbacks must be invoked on
    that loop's thread.
    """

    @abstractmethod
    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def status(self) -> dict:
        """What the admin page and the log say about the reader.

        level:   "ok" | "info" | "warning" | "error"
        state:   "ready" | "starting" | "error"
        summary: one line on what is running
        error / hint: what went wrong and what to do about it, or None
        """


class NoReader(NFCReader):
    """Button mode: there is no card reader at all."""

    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None:
        pass

    def stop(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "kind": "none",
            "level": "info",
            "state": "ready",
            "summary": "Button mode: no card reader is used. A Continuar button starts each session.",
            "error": None,
            "hint": None,
        }


class PollingReader(NFCReader):
    """Base for hardware drivers: polls the reader from a background thread.

    Subclasses implement open() and read_uid(). Both may block and may raise;
    after an error the reader is reopened, so unplugging a USB reader or a
    loose wire does not take the back end down. Nothing fails silently: every
    error is logged, repeated once a minute while it lasts, and shown by
    status().
    """

    KIND = "reader"
    RETRY_S = 3.0
    REMIND_S = 60.0  # how often a lasting error is logged again

    def __init__(self, poll_interval_s: float = 0.2, removal_misses: int = 3):
        self.poll_interval_s = poll_interval_s
        self.removal_misses = removal_misses
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_tap: OnTap | None = None
        self._on_removed: OnRemoved | None = None

        # Read by status() from the event-loop thread; plain assignments only.
        self._state = "starting"
        self._summary = f"{self.KIND}: starting"
        self._error: str | None = None
        self._hint: str | None = None
        self._last_uid: str | None = None
        self._last_seen: str | None = None

    @abstractmethod
    def open(self) -> None:
        """Connect to the reader. Import the hardware library here, not at module level."""

    @abstractmethod
    def read_uid(self) -> str | None:
        """Return the UID of the card on the reader as upper-case hex, or None."""

    def close(self) -> None:
        """Release the hardware. Called before every re-open and when stopping."""

    def describe(self) -> str:
        """One line about the opened reader, for the log and the admin page."""
        return f"{self.KIND} ready"

    def explain(self, error: Exception) -> str | None:
        """What the person should do about this error, if we can tell."""
        return None

    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None:
        self._loop = asyncio.get_running_loop()
        self._on_tap, self._on_removed = on_tap, on_removed
        self._thread = threading.Thread(target=self._run, name="nfc-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def status(self) -> dict:
        state = self._state
        return {
            "kind": self.KIND,
            "level": {"ready": "ok", "starting": "info"}.get(state, "error"),
            "state": state,
            "summary": self._summary,
            "error": self._error,
            "hint": self._hint,
            "last_uid": self._last_uid,
            "last_seen": self._last_seen,
        }

    def _emit(self, callback, *args) -> None:
        try:
            self._loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:  # loop already closed during shutdown
            pass

    def _run(self) -> None:
        opened = False
        current: str | None = None
        misses = 0
        last_error = ""
        last_logged = 0.0
        while not self._stop.is_set():
            uid = None
            try:
                if not opened:
                    self.close()  # drop anything a failed attempt left claimed
                    self.open()
                    opened = True
                    self._summary = self.describe()
                    self._state, self._error, self._hint = "ready", None, None
                    log.info("CARD READER READY: %s", self._summary)
                uid = self.read_uid()
                last_error = ""
            except Exception as e:
                reason = f"{type(e).__name__}: {e}"
                hint = self.explain(e)
                self._summary = f"{self.KIND}: NOT working"
                self._state, self._error, self._hint = "error", reason, hint
                now = time.monotonic()
                if reason != last_error or now - last_logged >= self.REMIND_S:
                    log.error(
                        "CARD READER NOT WORKING (%s): %s%s Retrying every %.0f s.",
                        self.KIND, reason, f" -> {hint}" if hint else "", self.RETRY_S,
                        exc_info=reason != last_error,  # full traceback once per distinct error
                    )
                    last_error, last_logged = reason, now
                opened = False
                if current is not None:
                    current = None
                    self._emit(self._on_removed)
                self._stop.wait(self.RETRY_S)
                continue

            if uid:
                misses = 0
                if uid != current:
                    if current is not None:
                        self._emit(self._on_removed)
                    current = uid
                    self._last_uid = uid
                    self._last_seen = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    log.info("card reader: card on the reader, UID %s", uid)
                    self._emit(self._on_tap, uid)
            elif current is not None:
                # Some readers miss a card that is still there now and then,
                # so require a few empty polls in a row.
                misses += 1
                if misses >= self.removal_misses:
                    current = None
                    misses = 0
                    log.info("card reader: card removed")
                    self._emit(self._on_removed)
            self._stop.wait(self.poll_interval_s)
        try:
            self.close()
        except Exception:
            log.exception("%s: error while closing the reader", self.KIND)
