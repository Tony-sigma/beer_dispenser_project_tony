"""RC522 (MFRC522) board on the Pi's SPI bus.

Hardware access uses two libraries that Raspberry Pi OS ships and supports on
current kernels (Bookworm, Trixie):

- spidev   for the SPI bus (/dev/spidev0.0; the kernel drives CE0 as chip select)
- gpiozero for the RST pin. gpiozero picks its own back end and prefers lgpio,
  which talks to the kernel's GPIO character device. The old RPi.GPIO library
  is deliberately not used.

Default wiring (BCM numbers, physical pin in brackets):
    SDA  -> GPIO8 / CE0 (24)    SCK  -> GPIO11 (23)
    MOSI -> GPIO10 (19)         MISO -> GPIO9  (21)
    RST  -> GPIO25 (22)         3.3V -> 3V3 (1 or 17), GND -> any ground
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from .base import PollingReader
from .mfrc522 import KNOWN_VERSIONS, MFRC522

log = logging.getLogger(__name__)

DEFAULTS = {"spi_bus": 0, "spi_device": 0, "rst_gpio": 25, "spi_speed_hz": 1_000_000}


@dataclass
class Rc522Hardware:
    chip: MFRC522
    version: int
    gpio_backend: str
    _spi: Any
    _rst: Any

    @property
    def version_name(self) -> str:
        return KNOWN_VERSIONS.get(self.version, "unknown chip version")

    def close(self) -> None:
        """Antenna off, SPI closed, RST released (which powers the chip down)."""
        for action in (self.chip.antenna_off, self._spi.close, self._rst.close):
            try:
                action()
            except Exception:
                pass


def open_rc522(options: dict | None = None) -> Rc522Hardware:
    """Open the SPI bus and RST pin, reset the chip and check that it answers."""
    cfg = {**DEFAULTS, **(options or {})}

    # Imported here so mock mode (and the tests) need neither library.
    import spidev
    from gpiozero import DigitalOutputDevice

    rst = DigitalOutputDevice(int(cfg["rst_gpio"]), initial_value=True)
    spi = spidev.SpiDev()
    try:
        spi.open(int(cfg["spi_bus"]), int(cfg["spi_device"]))
        spi.max_speed_hz = int(cfg["spi_speed_hz"])
        spi.mode = 0

        def pulse_reset() -> None:
            rst.off()
            time.sleep(0.01)
            rst.on()
            time.sleep(0.05)

        chip = MFRC522(spi, reset=pulse_reset)
        version = chip.init()
    except BaseException:
        spi.close()
        rst.close()
        raise
    return Rc522Hardware(chip, version, type(rst.pin_factory).__name__, spi, rst)


class Rc522Reader(PollingReader):
    def __init__(self, options: dict, **kwargs):
        super().__init__(**kwargs)
        self._options = options
        self._hardware: Rc522Hardware | None = None

    def open(self) -> None:
        self._hardware = open_rc522(self._options)
        log.info(
            "RC522 ready: chip 0x%02X (%s), GPIO via %s",
            self._hardware.version, self._hardware.version_name, self._hardware.gpio_backend,
        )

    def read_uid(self) -> str | None:
        return self._hardware.chip.read_uid()

    def close(self) -> None:
        if self._hardware is not None:
            self._hardware.close()
            self._hardware = None
