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
