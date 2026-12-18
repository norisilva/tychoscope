"""How a run alerts a person: the port the platform adapters fill."""

from __future__ import annotations

from typing import Protocol


class Notifier(Protocol):
    def notify(self, title: str, body: str) -> None:
        """Show ``title`` and ``body`` to the person at this machine."""
        ...
