#!/usr/bin/env python3
"""Wiring check for the RC522 reader: prints the UID of every card you tap.

Run it on the Pi, with the system Python (no virtualenv, no web server):

    python3 backend/check_rc522.py

It uses the same driver and the same [nfc.rc522] settings from config.toml as
the app. If the app is already running in real mode, stop it first, because
only one program can hold the reader:

    sudo systemctl stop beer-dispenser

Press Ctrl+C to quit.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.config import load_config  # noqa: E402
from app.nfc.mfrc522 import Mfrc522Error  # noqa: E402
from app.nfc.rc522 import DEFAULTS, open_rc522  # noqa: E402

WIRING = """\
Expected wiring (RC522 pin -> Pi):
  SDA  -> GPIO8 / CE0  (pin 24)      SCK  -> GPIO11 (pin 23)
  MOSI -> GPIO10       (pin 19)      MISO -> GPIO9  (pin 21)
  RST  -> GPIO25       (pin 22)      3.3V -> pin 1 or 17  (never 5 V)
  GND  -> any ground   (e.g. pin 6)  IRQ  -> not connected"""


def fail(message: str, hint: str = "") -> int:
    print(f"\nFAILED: {message}", file=sys.stderr)
    if hint:
        print(hint, file=sys.stderr)
    return 1


def main() -> int:
    try:
        options = load_config().nfc_driver_options
    except Exception as e:  # a broken config must not stop a wiring check
        print(f"(could not read config.toml: {e}; using the default pins)")
        options = {}
    cfg = {**DEFAULTS, **options}

    print("RC522 wiring check")
    print(
        f"SPI bus {cfg['spi_bus']}, device {cfg['spi_device']}, "
        f"RST on GPIO{cfg['rst_gpio']}, {int(cfg['spi_speed_hz']) // 1000} kHz"
    )

    try:
        hardware = open_rc522(cfg)
    except ModuleNotFoundError as e:
        return fail(
            f"Python module '{e.name}' is not installed.",
            "Install the system packages:\n"
            "  sudo apt install python3-spidev python3-gpiozero python3-lgpio",
        )
    except FileNotFoundError:
        return fail(
            f"/dev/spidev{cfg['spi_bus']}.{cfg['spi_device']} does not exist: SPI is not enabled.",
            "Enable it and reboot:\n  sudo raspi-config nonint do_spi 0 && sudo reboot",
        )
    except PermissionError:
        return fail(
            "no permission to use SPI or GPIO.",
            "Your user must be in the 'spi' and 'gpio' groups:\n"
            "  sudo usermod -aG spi,gpio $USER      (then log out and in again)",
        )
    except Mfrc522Error as e:
        return fail(str(e), WIRING)
    except Exception as e:
        return fail(
            f"{type(e).__name__}: {e}",
            "If it says the GPIO or device is busy, another program holds the reader:\n"
            "  sudo systemctl stop beer-dispenser",
        )

    print(f"GPIO library: gpiozero using {hardware.gpio_backend}")
    print(f"Chip answered: version 0x{hardware.version:02X} ({hardware.version_name})")
    print("\nHold a card on the reader. Ctrl+C to quit.\n")

    current = None
    misses = 0
    try:
        while True:
            uid = hardware.chip.read_uid()
            if uid:
                misses = 0
                if uid != current:
                    current = uid
                    print(f"Card  UID {uid}  ({len(uid) // 2} bytes)", flush=True)
            elif current is not None:
                misses += 1
                if misses >= 3:
                    current = None
                    print("Card removed", flush=True)
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        hardware.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
