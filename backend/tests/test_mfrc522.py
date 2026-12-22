"""The MFRC522 driver against a simulated chip and card.

The simulation is written from the MFRC522 datasheet and ISO 14443-3, by the
same hand as the driver, so these tests prove the driver is self-consistent
(register sequence, cascade levels, checksums, polling a resting card). They
are not a substitute for trying a real reader with backend/check_rc522.py.
"""

import pytest

from app.nfc import mfrc522 as m
from app.nfc.mfrc522 import MFRC522, Mfrc522Error, crc_a


class FakeCard:
    """An ISO 14443-3 type A card: IDLE -> READY (per cascade level) -> ACTIVE -> HALT."""

    def __init__(self, uid: bytes, corrupt_check_byte: bool = False):
        assert len(uid) in (4, 7, 10)
        self.uid = uid
        self.corrupt = corrupt_check_byte
        if len(uid) == 4:
            self.levels = [uid]
        elif len(uid) == 7:
            self.levels = [b"\x88" + uid[:3], uid[3:]]
        else:
            self.levels = [b"\x88" + uid[:3], b"\x88" + uid[3:6], uid[6:]]
        self.state = "idle"
        self.level = 0

    def respond(self, frame: bytes, last_bits: int) -> bytes | None:
        if last_bits == 7 and frame == b"\x52":  # WUPA
            if self.state in ("idle", "halt"):
                self.state, self.level = "ready", 0
                return b"\x04\x00"
            self.state = "idle"  # a selected card drops out and stays silent
            return None
        if last_bits == 7 and frame == b"\x26":  # REQA: ignored by a halted card
            if self.state == "idle":
                self.state, self.level = "ready", 0
                return b"\x04\x00"
            self.state = "halt" if self.state == "halt" else "idle"
            return None

        select = m.PICC_SELECT[self.level] if self.state == "ready" else None
        part = self.levels[self.level] if self.state == "ready" else b""
        check = bytes([part[0] ^ part[1] ^ part[2] ^ part[3]]) if part else b""

        if select is not None and frame == bytes([select, 0x20]):
            return part + (bytes([check[0] ^ 0xFF]) if self.corrupt else check)
        if select is not None and frame == bytes([select, 0x70]) + part + check + crc_a(
            bytes([select, 0x70]) + part + check
        ):
            last = self.level == len(self.levels) - 1
            if last:
                self.state = "active"
            else:
                self.level += 1
            sak = b"\x08" if last else b"\x04"
            return sak + crc_a(sak)
        if self.state == "active" and frame == b"\x50\x00" + crc_a(b"\x50\x00"):
            self.state = "halt"
            return None
        self.state = "idle"
        return None


class FakeChip:
    """Register-level stand-in for the MFRC522, reached through xfer2() like spidev."""

    def __init__(self, card: FakeCard | None = None, version: int = 0x92):
        self.card = card
        self.version = version
        self.reg = [0] * 64
        self.fifo = bytearray()
        self.irq = 0
        self.frames: list[bytes] = []  # everything sent to the card

    def xfer2(self, data: list[int]) -> list[int]:
        address = data[0]
        reg = (address >> 1) & 0x3F
        if address & 0x80:  # read: each later byte clocks out one value
            return [0] + [self._read(reg) for _ in data[1:]]
        for value in data[1:]:
            self._write(reg, value)
        return [0] * len(data)

    def _read(self, reg: int) -> int:
        if reg == m.VERSION_REG:
            return self.version
        if reg == m.FIFO_DATA_REG:
            return self.fifo.pop(0) if self.fifo else 0
        if reg == m.FIFO_LEVEL_REG:
            return len(self.fifo)
        if reg == m.COM_IRQ_REG:
            return self.irq
        if reg in (m.ERROR_REG, m.CONTROL_REG):
            return 0
        return self.reg[reg]

    def _write(self, reg: int, value: int) -> None:
        if reg == m.COMMAND_REG and value == m.CMD_SOFT_RESET:
            self.reg = [0] * 64
            self.fifo.clear()
            return
        if reg == m.COM_IRQ_REG:
            self.irq &= ~value & 0x7F
            return
        if reg == m.FIFO_LEVEL_REG and value & 0x80:
            self.fifo.clear()
            return
        if reg == m.FIFO_DATA_REG:
            self.fifo.append(value)
            return
        self.reg[reg] = value
        if reg == m.BIT_FRAMING_REG and value & 0x80 and self.reg[m.COMMAND_REG] == m.CMD_TRANSCEIVE:
            frame = bytes(self.fifo)
            self.fifo.clear()
            self.frames.append(frame)
            antenna_on = self.reg[m.TX_CONTROL_REG] & 0x03 == 0x03
            answer = self.card.respond(frame, value & 0x07) if self.card and antenna_on else None
            if answer is None:
                self.irq |= m.IRQ_TIMER
            else:
                self.fifo.extend(answer)
                self.irq |= m.IRQ_RX_OR_IDLE


def reader_with(card: FakeCard | None, **chip_args) -> tuple[MFRC522, FakeChip]:
    chip = FakeChip(card, **chip_args)
    reader = MFRC522(chip)
    reader.init()
    return reader, chip


def test_crc_a_matches_the_iso_14443_3_examples():
    assert crc_a(b"\x00\x00") == bytes([0xA0, 0x1E])
    assert crc_a(b"\x12\x34") == bytes([0x26, 0xCF])


@pytest.mark.parametrize(
    "uid",
    ["04A1B2C3", "04112233445566", "0411223344556677889A"],
    ids=["4-byte", "7-byte", "10-byte"],
)
def test_reads_uids_of_every_length(uid):
    reader, _ = reader_with(FakeCard(bytes.fromhex(uid)))
    assert reader.read_uid() == uid


def test_a_card_left_on_the_reader_is_seen_on_every_poll():
    reader, _ = reader_with(FakeCard(bytes.fromhex("04A1B2C3")))
    assert [reader.read_uid() for _ in range(5)] == ["04A1B2C3"] * 5


def test_no_card_gives_none_and_a_new_card_is_picked_up():
    reader, chip = reader_with(None)
    assert reader.read_uid() is None
    chip.card = FakeCard(bytes.fromhex("DEADBEEF"))
    assert reader.read_uid() == "DEADBEEF"
    chip.card = None
    assert reader.read_uid() is None


def test_a_garbled_answer_is_not_reported_as_a_card():
    reader, _ = reader_with(FakeCard(bytes.fromhex("04A1B2C3"), corrupt_check_byte=True))
    assert reader.read_uid() is None


def test_init_resets_then_switches_the_antenna_on():
    pulses = []
    chip = FakeChip()
    version = MFRC522(chip, reset=lambda: pulses.append(1)).init()
    assert version == 0x92 and pulses == [1]
    assert chip.reg[m.TX_CONTROL_REG] & 0x03 == 0x03
    assert chip.reg[m.TX_ASK_REG] == 0x40


@pytest.mark.parametrize("dead_bus_value", [0x00, 0xFF])
def test_init_reports_a_chip_that_does_not_answer(dead_bus_value):
    with pytest.raises(Mfrc522Error, match="no answer from the RC522"):
        MFRC522(FakeChip(version=dead_bus_value)).init()


def test_first_frame_is_a_seven_bit_wake_up():
    reader, chip = reader_with(FakeCard(bytes.fromhex("04A1B2C3")))
    reader.read_uid()
    assert chip.frames[0] == b"\x52"
    assert chip.frames[1] == b"\x93\x20"
    assert chip.frames[-1][:2] == b"\x50\x00"  # the card is halted at the end
