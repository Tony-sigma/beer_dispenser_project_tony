"""Simulated reader: taps and removals come from the /api/mock/* endpoints."""

from __future__ import annotations

from .base import NFCReader, OnRemoved, OnTap


class MockReader(NFCReader):
    def __init__(self) -> None:
        self._on_tap: OnTap | None = None
        self._on_removed: OnRemoved | None = None
        self._present: str | None = None

    def start(self, on_tap: OnTap, on_removed: OnRemoved) -> None:
        self._on_tap, self._on_removed = on_tap, on_removed

    def stop(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "kind": "mock",
            "level": "info",
            "state": "ready",
            "summary": "Mock mode: cards are simulated from this page. No hardware reader is read.",
            "error": None,
            "hint": None,
        }

    def tap(self, uid: str) -> None:
        """Put a card on the reader (replacing any card already there)."""
        if self._present is not None:
            self.remove()
        self._present = uid
        self._on_tap(uid)

    def remove(self) -> None:
        if self._present is not None:
            self._present = None
            self._on_removed()
