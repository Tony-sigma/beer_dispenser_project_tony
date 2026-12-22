"""The polling loop that every hardware driver shares, driven by a scripted fake."""

import asyncio

from app.nfc.base import PollingReader


class ScriptedReader(PollingReader):
    """read_uid() returns the next scripted value; an Exception instance is raised."""

    RETRY_S = 0.01

    def __init__(self, script):
        super().__init__(poll_interval_s=0.001, removal_misses=2)
        self.script = list(script)
        self.opens = 0

    def open(self):
        self.opens += 1

    def read_uid(self):
        if not self.script:
            self._stop.set()
            return None
        value = self.script.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def run(script):
    async def main():
        events = []
        reader = ScriptedReader(script)
        reader.start(lambda uid: events.append(("tap", uid)), lambda: events.append(("removed",)))
        while reader._thread.is_alive():
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.01)  # let the last callbacks land
        return events, reader

    return asyncio.run(main())


def test_tap_is_reported_once_while_card_stays():
    events, _ = run(["AA", "AA", "AA"])
    assert events == [("tap", "AA")]


def test_single_missed_poll_is_not_a_removal():
    events, _ = run(["AA", None, "AA", None, None])
    assert events == [("tap", "AA"), ("removed",)]


def test_swapping_cards_reports_removal_then_new_tap():
    events, _ = run(["AA", "BB"])
    assert events == [("tap", "AA"), ("removed",), ("tap", "BB")]


def test_reader_error_removes_card_and_reopens():
    events, reader = run(["AA", RuntimeError("unplugged"), "AA"])
    assert events == [("tap", "AA"), ("removed",), ("tap", "AA")]
    assert reader.opens == 2


# -- status and logging: a failing reader must never be silent ------------------


class FlakyReader(PollingReader):
    """Fails to open a set number of times, then works."""

    KIND = "TEST"
    RETRY_S = 0.01

    def __init__(self, failures, remind_s=60.0):
        super().__init__(poll_interval_s=0.001)
        self.failures = failures
        self.REMIND_S = remind_s
        self.statuses = []

    def open(self):
        self.statuses.append(self.status())
        if self.failures:
            self.failures -= 1
            raise FileNotFoundError("/dev/spidev0.0")

    def describe(self):
        return "TEST reader on bus 0"

    def explain(self, error):
        return "enable SPI"

    def read_uid(self):
        self.statuses.append(self.status())
        self._stop.set()
        return None


def run_flaky(reader):
    async def main():
        reader.start(lambda uid: None, lambda: None)
        while reader._thread.is_alive():
            await asyncio.sleep(0.005)

    asyncio.run(main())
    return reader


def test_status_reports_starting_then_error_with_hint_then_ready(caplog):
    with caplog.at_level("INFO"):
        reader = run_flaky(FlakyReader(failures=2))
    first, during_error, ready = reader.statuses[0], reader.statuses[1], reader.statuses[-1]
    assert (first["state"], first["level"]) == ("starting", "info")
    assert (during_error["state"], during_error["level"]) == ("error", "error")
    assert "FileNotFoundError" in during_error["error"] and during_error["hint"] == "enable SPI"
    assert (ready["state"], ready["level"], ready["error"]) == ("ready", "ok", None)
    assert ready["summary"] == "TEST reader on bus 0"

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1  # the same error is not repeated on every retry...
    assert "CARD READER NOT WORKING" in errors[0].getMessage() and "enable SPI" in errors[0].getMessage()
    assert any("CARD READER READY: TEST reader on bus 0" in r.getMessage() for r in caplog.records)


def test_a_lasting_error_is_logged_again_after_the_reminder_interval(caplog):
    with caplog.at_level("INFO"):
        run_flaky(FlakyReader(failures=3, remind_s=0.0))
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 3  # ...but it is not forgotten


def test_status_remembers_the_last_card():
    events, reader = run(["AA", "AA"])
    status = reader.status()
    assert status["last_uid"] == "AA" and status["last_seen"]
