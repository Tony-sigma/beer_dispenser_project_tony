"""PN532 breakout boards over SPI, I2C or UART, via adafruit-circuitpython-pn532.

NOT YET TESTED ON HARDWARE. See the README for the packages to install.
"""

from __future__ import annotations

from .base import PollingReader


class Pn532Reader(PollingReader):
    def __init__(self, options: dict, **kwargs):
        super().__init__(**kwargs)
        self._interface = str(options.get("interface", "spi")).lower()
        self._cs_pin = str(options.get("cs_pin", "D5"))
        self._uart_port = str(options.get("uart_port", "/dev/serial0"))
        self._pn532 = None

    def open(self) -> None:
        if self._interface == "spi":
            import board
            import busio
            from adafruit_pn532.spi import PN532_SPI
            from digitalio import DigitalInOut

            spi = busio.SPI(board.SCK, board.MOSI, board.MISO)
            self._pn532 = PN532_SPI(spi, DigitalInOut(getattr(board, self._cs_pin)), debug=False)
        elif self._interface == "i2c":
            import board
            import busio
            from adafruit_pn532.i2c import PN532_I2C

            self._pn532 = PN532_I2C(busio.I2C(board.SCL, board.SDA), debug=False)
        elif self._interface == "uart":
            import serial
            from adafruit_pn532.uart import PN532_UART

            uart = serial.Serial(self._uart_port, baudrate=115200, timeout=0.1)
            self._pn532 = PN532_UART(uart, debug=False)
        else:
            raise RuntimeError(f"nfc.pn532.interface must be spi, i2c or uart, got {self._interface!r}")
        self._pn532.SAM_configuration()

    def read_uid(self) -> str | None:
        uid = self._pn532.read_passive_target(timeout=0.1)
        return bytes(uid).hex().upper() if uid else None
