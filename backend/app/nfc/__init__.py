"""NFC readers. create_reader() picks the mock or a hardware driver from the config."""

from __future__ import annotations

from ..config import Config
from .base import NFCReader
from .mock import MockReader


def create_reader(cfg: Config) -> NFCReader:
    if cfg.mock:
        return MockReader()

    # Imported lazily so mock mode needs none of the hardware libraries.
    if cfg.nfc_driver == "pcsc":
        from .pcsc import PcscReader as Driver
    elif cfg.nfc_driver == "pn532":
        from .pn532 import Pn532Reader as Driver
    elif cfg.nfc_driver == "rc522":
        from .rc522 import Rc522Reader as Driver
    else:
        raise ValueError(f"unknown nfc.driver {cfg.nfc_driver!r}")
    return Driver(
        cfg.nfc_driver_options,
        poll_interval_s=cfg.nfc_poll_interval_s,
        removal_misses=cfg.nfc_removal_misses,
    )


__all__ = ["NFCReader", "MockReader", "create_reader"]
