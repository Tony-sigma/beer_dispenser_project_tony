"""The RC522 hardware layer and real mode end to end, without a Pi.

gpiozero is the real library, running on its built-in mock pins, so the calls
made on the RST pin are checked against the actual gpiozero API. spidev is
replaced by a stub that routes SPI traffic to the simulated chip.
"""

import sys
import time
import types

import pytest
from fastapi.testclient import TestClient

gpiozero = pytest.importorskip("gpiozero")
from gpiozero.pins.mock import MockFactory  # noqa: E402

from app.main import create_app  # noqa: E402
from app.nfc.rc522 import open_rc522  # noqa: E402

from test_flow import make_config, wait_for  # noqa: E402
from test_mfrc522 import FakeCard, FakeChip  # noqa: E402


@pytest.fixture
def bench(monkeypatch):
    """A simulated chip on SPI0.0 with RST on a mock GPIO25. Yields the chip and the pin factory."""
    chip = FakeChip()
    opened = []

    class SpiDev:
        def open(self, bus, device):
            opened.append((bus, device))

        def xfer2(self, data):
            return chip.xfer2(data)

        def close(self):
            opened.append("closed")

    monkeypatch.setitem(sys.modules, "spidev", types.SimpleNamespace(SpiDev=SpiDev))
    factory = MockFactory()
    monkeypatch.setattr(gpiozero.Device, "pin_factory", factory)
    chip.opened = opened
    yield chip, factory
    factory.reset()


def test_open_drives_rst_high_and_close_releases_everything(bench):
    chip, factory = bench
    chip.card = FakeCard(bytes.fromhex("04A1B2C3"))

    hardware = open_rc522({"rst_gpio": 25})
    rst = factory.pin(25)
    assert rst.function == "output" and rst.state == 1  # chip held out of reset
    assert chip.opened == [(0, 0)]
    assert (hardware.version, hardware.version_name) == (0x92, "MFRC522 v2.0")
    assert hardware.gpio_backend == "MockFactory"
    assert hardware.chip.read_uid() == "04A1B2C3"

    hardware.close()
    assert chip.opened[-1] == "closed"
    open_rc522().close()  # GPIO25 is free again: no "pin in use" error


def test_open_cleans_up_when_the_chip_does_not_answer(bench):
    chip, _ = bench
    chip.version = 0x00
    with pytest.raises(Exception, match="no answer from the RC522"):
        open_rc522()
    assert chip.opened[-1] == "closed"
    chip.version = 0x92
    open_rc522().close()  # the failed attempt left the pin free


def test_real_mode_end_to_end_with_a_simulated_card(bench, tmp_path):
    chip, _ = bench
    cfg = make_config(
        tmp_path, nfc_mode="real", nfc_driver="rc522", nfc_poll_interval_s=0.01, nfc_removal_misses=2
    )
    with TestClient(create_app(cfg)) as client:
        assert client.post("/api/mock/tap", json={"uid": "04A1B2C3"}).status_code in (404, 405)

        chip.card = FakeCard(bytes.fromhex("04112233445566"))   # an unregistered 7-byte card
        state = wait_for(client, "unknown_card")
        assert state["card_uid"] == "04112233445566"
        assert client.get("/api/admin/overview").json()["last_seen_uid"] == "04112233445566"

        chip.card = None
        wait_for(client, "idle")
        r = client.post("/api/admin/cards", json={"uid": "04112233445566", "name": "Eva", "balance_cents": 500})
        assert r.status_code == 200

        chip.card = FakeCard(bytes.fromhex("04112233445566"))
        state = wait_for(client, "ready")
        assert state["user"] == {"name": "Eva", "balance_cents": 500}
        time.sleep(0.1)  # the card rests on the reader over many polls...
        assert client.get("/api/state").json()["session_id"] == state["session_id"]  # ...same session

        chip.card = None  # card taken away
        wait_for(client, "idle")


def test_real_mode_auto_registers_a_new_card(bench, tmp_path):
    chip, _ = bench
    cfg = make_config(
        tmp_path, nfc_mode="real", nfc_driver="rc522", nfc_poll_interval_s=0.01, nfc_removal_misses=2,
        auto_register_cards=True, auto_register_balance_cents=50000,
    )
    with TestClient(create_app(cfg)) as client:
        chip.card = FakeCard(bytes.fromhex("04112233445566"))
        state = wait_for(client, "ready")
        assert state["user"] == {"name": "Test user 5566", "balance_cents": 50000}
