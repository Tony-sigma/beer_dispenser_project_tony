"""MFRC522 (the chip on RC522 boards): just enough of it to read a card's UID.

Pure Python and hardware-agnostic: it is handed an SPI object with an
xfer2() method (spidev.SpiDev on the Pi, a fake in the tests) and a function
that pulses the RST pin. Opening the real SPI bus and GPIO pin happens in
rc522.py.

The card side follows ISO 14443-3 type A: wake the card (WUPA), run the
anticollision/select loop for each cascade level (4, 7 and 10-byte UIDs),
then halt the card so the next poll finds it in a known state.
"""

from __future__ import annotations

import time
from typing import Callable, Protocol

# Chip registers (datasheet section 9).
COMMAND_REG = 0x01
COM_IRQ_REG = 0x04
ERROR_REG = 0x06
FIFO_DATA_REG = 0x09
FIFO_LEVEL_REG = 0x0A
CONTROL_REG = 0x0C
BIT_FRAMING_REG = 0x0D
COLL_REG = 0x0E
MODE_REG = 0x11
TX_MODE_REG = 0x12
RX_MODE_REG = 0x13
TX_CONTROL_REG = 0x14
TX_ASK_REG = 0x15
MOD_WIDTH_REG = 0x24
T_MODE_REG = 0x2A
T_PRESCALER_REG = 0x2B
T_RELOAD_REG_H = 0x2C
T_RELOAD_REG_L = 0x2D
VERSION_REG = 0x37

# Chip commands.
CMD_IDLE = 0x00
CMD_TRANSCEIVE = 0x0C
CMD_SOFT_RESET = 0x0F

# Card (PICC) commands.
PICC_WUPA = 0x52
PICC_HLTA = 0x50
PICC_SELECT = (0x93, 0x95, 0x97)  # cascade levels 1 to 3
CASCADE_TAG = 0x88

# ComIrqReg bits.
IRQ_TIMER = 0x01
IRQ_RX_OR_IDLE = 0x30

# VersionReg values seen on genuine chips and common clones.
KNOWN_VERSIONS = {
    0x91: "MFRC522 v1.0",
    0x92: "MFRC522 v2.0",
    0x88: "FM17522 (clone)",
    0x12: "clone",
    0x82: "RC522-compatible clone",
    0xB2: "FM17522E (clone)",
}

TRANSCEIVE_DEADLINE_S = 0.06  # the chip's own timer gives up after 25 ms


class Mfrc522Error(Exception):
    pass


class SpiPort(Protocol):
    def xfer2(self, data: list[int]) -> list[int]: ...


def crc_a(data: bytes) -> bytes:
    """ISO 14443-3 type A checksum, low byte first, as sent on the air."""
    crc = 0x6363
    for byte in data:
        byte ^= crc & 0xFF
        byte = (byte ^ (byte << 4)) & 0xFF
        crc = ((crc >> 8) ^ (byte << 8) ^ (byte << 3) ^ (byte >> 4)) & 0xFFFF
    return bytes([crc & 0xFF, crc >> 8])


class MFRC522:
    def __init__(self, spi: SpiPort, reset: Callable[[], None] | None = None):
        self._spi = spi
        self._reset = reset

    # -- register access ------------------------------------------------------

    def _write(self, reg: int, value: int) -> None:
        self._spi.xfer2([(reg << 1) & 0x7E, value])

    def _read(self, reg: int) -> int:
        return self._spi.xfer2([((reg << 1) & 0x7E) | 0x80, 0])[1]

    def _set_bits(self, reg: int, mask: int) -> None:
        self._write(reg, self._read(reg) | mask)

    def _clear_bits(self, reg: int, mask: int) -> None:
        self._write(reg, self._read(reg) & ~mask & 0xFF)

    # -- set-up ---------------------------------------------------------------

    def version(self) -> int:
        return self._read(VERSION_REG)

    def init(self) -> int:
        """Reset and configure the chip and switch the antenna on. Returns the chip version.

        Raises Mfrc522Error if nothing answers on the SPI bus.
        """
        if self._reset:
            self._reset()
        self._write(COMMAND_REG, CMD_SOFT_RESET)
        time.sleep(0.05)

        version = self.version()
        if version in (0x00, 0xFF):
            raise Mfrc522Error(
                f"no answer from the RC522 (version register reads 0x{version:02X}). "
                "Check the wiring, the 3.3 V supply, and that SPI is enabled."
            )

        self._write(TX_MODE_REG, 0x00)  # 106 kBd, no CRC added by the chip
        self._write(RX_MODE_REG, 0x00)
        self._write(MOD_WIDTH_REG, 0x26)
        # Timer: 25 us ticks, 1000 ticks = 25 ms to wait for a card's answer.
        self._write(T_MODE_REG, 0x80)
        self._write(T_PRESCALER_REG, 0xA9)
        self._write(T_RELOAD_REG_H, 0x03)
        self._write(T_RELOAD_REG_L, 0xE8)
        self._write(TX_ASK_REG, 0x40)   # 100 % ASK modulation
        self._write(MODE_REG, 0x3D)
        self._set_bits(TX_CONTROL_REG, 0x03)  # antenna on
        return version

    def antenna_off(self) -> None:
        self._clear_bits(TX_CONTROL_REG, 0x03)

    # -- talking to a card ----------------------------------------------------

    def _transceive(self, data: bytes, tx_last_bits: int = 0) -> bytes | None:
        """Send a frame and return the card's answer, or None if there is none or it is garbled."""
        self._write(COMMAND_REG, CMD_IDLE)
        self._write(COM_IRQ_REG, 0x7F)        # clear all interrupt flags
        self._write(FIFO_LEVEL_REG, 0x80)     # empty the FIFO
        self._spi.xfer2([(FIFO_DATA_REG << 1) & 0x7E, *data])
        self._write(BIT_FRAMING_REG, tx_last_bits)
        self._write(COMMAND_REG, CMD_TRANSCEIVE)
        self._set_bits(BIT_FRAMING_REG, 0x80)  # start sending

        deadline = time.monotonic() + TRANSCEIVE_DEADLINE_S
        while True:
            irq = self._read(COM_IRQ_REG)
            if irq & IRQ_RX_OR_IDLE:
                break
            if irq & IRQ_TIMER or time.monotonic() > deadline:
                return None  # no card answered
            time.sleep(0.001)  # an answer takes a few ms; no need to spin the CPU
        self._clear_bits(BIT_FRAMING_REG, 0x80)

        if self._read(ERROR_REG) & 0x1B:  # buffer overflow, collision, parity or protocol error
            return None
        count = self._read(FIFO_LEVEL_REG)
        if count == 0 or self._read(CONTROL_REG) & 0x07:  # nothing, or an incomplete last byte
            return None
        address = ((FIFO_DATA_REG << 1) & 0x7E) | 0x80
        return bytes(self._spi.xfer2([address] * count + [0])[1:])

    def read_uid(self) -> str | None:
        """UID of the card in the field as upper-case hex, or None.

        Safe to call over and over while the same card stays put: the card is
        halted at the end and woken again on the next call.
        """
        self._clear_bits(COLL_REG, 0x80)
        atqa = self._transceive(bytes([PICC_WUPA]), tx_last_bits=7)  # a 7-bit short frame
        if atqa is None or len(atqa) != 2:
            return None

        uid = bytearray()
        for select in PICC_SELECT:
            self._clear_bits(COLL_REG, 0x80)
            part = self._transceive(bytes([select, 0x20]))  # anticollision: "send your UID"
            if part is None or len(part) != 5:
                return None
            if part[0] ^ part[1] ^ part[2] ^ part[3] != part[4]:  # check byte
                return None

            frame = bytes([select, 0x70]) + part
            sak = self._transceive(frame + crc_a(frame))
            if sak is None or len(sak) != 3 or crc_a(sak[:1]) != sak[1:]:
                return None

            if sak[0] & 0x04:  # UID not complete: these were 3 bytes after a cascade tag
                if part[0] != CASCADE_TAG:
                    return None
                uid += part[1:4]
                continue
            uid += part[:4]
            self._halt()
            return uid.hex().upper()
        return None

    def _halt(self) -> None:
        frame = bytes([PICC_HLTA, 0x00])
        self._transceive(frame + crc_a(frame))  # a card acknowledges HLTA with silence
