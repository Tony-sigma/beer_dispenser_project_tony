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
import os
import time
from dataclasses import dataclass
from typing import Any

from .base import PollingReader
from .mfrc522 import KNOWN_VERSIONS, MFRC522, Mfrc522Error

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
        # The version byte is only a label. Every chip that answers is driven
        # the same way, whatever it reports.
        return KNOWN_VERSIONS.get(self.version, "RC522-compatible, version not in our list")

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


def explain_error(error: Exception, options: dict | None = None) -> str:
    """Turn an error from open_rc522() or a read into what to do about it."""
    cfg = {**DEFAULTS, **(options or {})}
    text = str(error).lower()
    if isinstance(error, ModuleNotFoundError):
        return (
            f"Python module '{error.name}' is missing for the Python that runs this. Install the "
            "system packages: sudo apt install python3-spidev python3-gpiozero python3-lgpio. "
            "For the app, .venv/pyvenv.cfg must also say include-system-site-packages = true "
            "(running deploy/deploy.sh again sets both)."
        )
    if "lgd-nfy" in text:
        return (
            "The lgpio GPIO library could not create its helper file. The program's working "
            "directory must be writable by the user it runs as."
        )
    spidev = f"/dev/spidev{cfg['spi_bus']}.{cfg['spi_device']}"
    if isinstance(error, FileNotFoundError) and not os.path.exists(spidev):
        return (
            f"{spidev} does not exist, so SPI is not enabled. "
            "Run: sudo raspi-config nonint do_spi 0 && sudo reboot"
        )
    if isinstance(error, PermissionError) or "permission" in text:
        return (
            "The user running this may not use SPI or GPIO. It must be in the 'spi' and 'gpio' "
            "groups: sudo usermod -aG spi,gpio <user>, then reboot."
        )
    if "busy" in text or "in use" in text:
        return (
            "Another program already holds the reader's SPI device or RST pin. Only one can use "
            "it: stop check_rc522.py, or stop the app with sudo systemctl stop beer-dispenser."
        )
    if isinstance(error, Mfrc522Error):
        return (
            "The chip did not answer. Check the wiring (SDA=GPIO8, SCK=GPIO11, MOSI=GPIO10, "
            f"MISO=GPIO9, RST=GPIO{cfg['rst_gpio']}, 3.3 V, GND) and the [nfc.rc522] settings."
        )
    if "pin factory" in text:
        return (
            "gpiozero found no working GPIO back end. Install it: "
            "sudo apt install python3-lgpio"
        )
    return "Run python3 backend/check_rc522.py (with the app stopped) to test the reader on its own."


class Rc522Reader(PollingReader):
    KIND = "RC522"

    def __init__(self, options: dict, **kwargs):
        super().__init__(**kwargs)
        self._options = options
        self._hardware: Rc522Hardware | None = None

    def open(self) -> None:
        self._hardware = open_rc522(self._options)

    def describe(self) -> str:
        cfg = {**DEFAULTS, **self._options}
        hw = self._hardware
        return (
            f"RC522 on SPI {cfg['spi_bus']}.{cfg['spi_device']}, RST GPIO{cfg['rst_gpio']}, "
            f"chip version 0x{hw.version:02X} ({hw.version_name}), GPIO via {hw.gpio_backend}"
        )

    def explain(self, error: Exception) -> str | None:
        return explain_error(error, self._options)

    def read_uid(self) -> str | None:
        return self._hardware.chip.read_uid()

    def close(self) -> None:
        if self._hardware is not None:
            self._hardware.close()
            self._hardware = None
