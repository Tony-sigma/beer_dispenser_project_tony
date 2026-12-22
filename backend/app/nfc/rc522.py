"""MFRC522 / RC522 boards on SPI0, via the mfrc522 library (its default wiring).

NOT YET TESTED ON HARDWARE. See the README for the packages to install.
The library only reads the first four UID bytes; for 7-byte cards that is
still a stable identifier, but it is not the full UID.
"""

from __future__ import annotations

from .base import PollingReader


class Rc522Reader(PollingReader):
    def __init__(self, options: dict, **kwargs):
        super().__init__(**kwargs)
        self._reader = None

    def open(self) -> None:
        from mfrc522 import MFRC522

        self._reader = MFRC522()

    def read_uid(self) -> str | None:
        r = self._reader
        status, _ = r.MFRC522_Request(r.PICC_REQIDL)
        if status != r.MI_OK:
            return None
        status, uid = r.MFRC522_Anticoll()
        if status != r.MI_OK:
            return None
        return bytes(uid[:4]).hex().upper()
