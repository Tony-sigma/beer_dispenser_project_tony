"""USB readers that speak PC/SC (e.g. ACR122U), via pyscard and pcscd.

NOT YET TESTED ON HARDWARE. See the README for the packages to install.
"""

from __future__ import annotations

from .base import PollingReader

GET_UID = [0xFF, 0xCA, 0x00, 0x00, 0x00]  # PC/SC "get data: UID" pseudo-APDU


class PcscReader(PollingReader):
    def __init__(self, options: dict, **kwargs):
        super().__init__(**kwargs)
        self._name_filter = str(options.get("reader_name", "")).lower()
        self._reader = None
        self._no_card: tuple = ()

    def open(self) -> None:
        from smartcard.Exceptions import CardConnectionException, NoCardException
        from smartcard.System import readers

        self._no_card = (NoCardException, CardConnectionException)
        found = [r for r in readers() if self._name_filter in str(r).lower()]
        if not found:
            raise RuntimeError("no PC/SC reader found (is it plugged in, is pcscd running?)")
        self._reader = found[0]

    def read_uid(self) -> str | None:
        connection = self._reader.createConnection()
        try:
            connection.connect()
            data, sw1, sw2 = connection.transmit(GET_UID)
        except self._no_card:
            return None
        finally:
            try:
                connection.disconnect()
            except Exception:
                pass
        if (sw1, sw2) != (0x90, 0x00) or not data:
            return None
        return bytes(data).hex().upper()
