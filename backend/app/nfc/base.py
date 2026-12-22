"""Reader interface shared by the mock reader and the hardware drivers."""

from __future__ import annotations

import asyncio
import logging
import threading
from abc import ABC, abstractmethod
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


class NoReader(NFCReader):
    """Button mode: there is no card reader at all."""

    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None:
        pass

    def stop(self) -> None:
        pass


class PollingReader(NFCReader):
    """Base for hardware drivers: polls the reader from a background thread.

    Subclasses implement open() and read_uid(). Both may block and may raise;
    after an error the reader is reopened, so unplugging a USB reader or a
    loose wire does not take the back end down.
    """

    RETRY_S = 3.0

    def __init__(self, poll_interval_s: float = 0.2, removal_misses: int = 3):
        self.poll_interval_s = poll_interval_s
        self.removal_misses = removal_misses
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_tap: OnTap | None = None
        self._on_removed: OnRemoved | None = None

    @abstractmethod
    def open(self) -> None:
        """Connect to the reader. Import the hardware library here, not at module level."""

    @abstractmethod
    def read_uid(self) -> str | None:
        """Return the UID of the card on the reader as upper-case hex, or None."""

    def close(self) -> None:
        """Release the hardware. Called before every re-open and when stopping."""

    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None:
        self._loop = asyncio.get_running_loop()
        self._on_tap, self._on_removed = on_tap, on_removed
        self._thread = threading.Thread(target=self._run, name="nfc-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _emit(self, callback, *args) -> None:
        try:
            self._loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:  # loop already closed during shutdown
            pass

    def _run(self) -> None:
        name = type(self).__name__
        opened = False
        current: str | None = None
        misses = 0
        last_error = ""
        while not self._stop.is_set():
            uid = None
            try:
                if not opened:
                    self.close()  # drop anything a failed attempt left claimed
                    self.open()
                    opened = True
                    log.info("%s: reader ready", name)
                uid = self.read_uid()
                last_error = ""
            except Exception as e:
                # Full traceback once per distinct error, not every retry.
                if repr(e) != last_error:
                    last_error = repr(e)
                    log.exception("%s: reader error, retrying every %.0f s", name, self.RETRY_S)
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
                    self._emit(self._on_tap, uid)
            elif current is not None:
                # Some readers miss a card that is still there now and then,
                # so require a few empty polls in a row.
                misses += 1
                if misses >= self.removal_misses:
                    current = None
                    misses = 0
                    self._emit(self._on_removed)
            self._stop.wait(self.poll_interval_s)
        try:
            self.close()
        except Exception:
            log.exception("%s: error while closing the reader", name)
