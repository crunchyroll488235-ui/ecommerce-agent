"""Carries log entries to the UI.

Code on any thread can write a log entry, but only the UI thread may touch
widgets. A Qt signal crosses that gap safely.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.services.logging_service import LogEntry


class LogBridge(QObject):
    entry_added = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.history: list[LogEntry] = []
        self.entry_added.connect(self._remember)

    def receive(self, entry: LogEntry) -> None:
        """Called by the logging service, possibly from a background thread."""
        self.entry_added.emit(entry)

    def _remember(self, entry: LogEntry) -> None:
        self.history.append(entry)
        del self.history[:-5000]
