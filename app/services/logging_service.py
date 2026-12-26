"""Structured logging.

Each run of the app writes its own file, with one JSON object per line. That
keeps the log readable by people and by programs, and makes "what happened in
the run that crashed?" easy to answer.

Anywhere in the app:

    log = logging.getLogger(__name__)
    log.info("Uploaded an image", extra={"context": {"product": "SKU-1", "retry": 0}})
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HIDDEN = "[hidden]"

_SECRET_WORDS = r"(?:passw(?:or)?d|passwd|secret|token|cookie|authorization|api[_-]?key|credential)"
_SECRET_KEY = re.compile(_SECRET_WORDS, re.IGNORECASE)
# Matches `password=abc`, `"token": "abc def"` and `Authorization: Bearer abc`.
_SECRET_IN_TEXT = re.compile(
    rf"""([\w-]*{_SECRET_WORDS}[\w-]*["']?\s*[:=]\s*)"""
    r"""("[^"]*"|'[^']*'|(?:bearer|basic)\s+\S+|\S+)""",
    re.IGNORECASE,
)


def hide_secrets(value: Any, key: str = "") -> Any:
    """Return a JSON-friendly copy of `value` with passwords, tokens and cookies removed."""
    if key and _SECRET_KEY.search(key):
        return HIDDEN
    if isinstance(value, dict):
        return {str(k): hide_secrets(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [hide_secrets(item) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return _SECRET_IN_TEXT.sub(rf"\g<1>{HIDDEN}", str(value))


@dataclass(frozen=True)
class LogEntry:
    time: datetime
    level: str
    source: str
    message: str
    context: dict[str, Any] = field(default_factory=dict)
    traceback: str = ""

    @classmethod
    def from_record(cls, record: logging.LogRecord) -> LogEntry:
        trace = logging.Formatter().formatException(record.exc_info) if record.exc_info else ""
        return cls(
            time=datetime.fromtimestamp(record.created, UTC),
            level=record.levelname,
            source=record.name,
            message=hide_secrets(record.getMessage()),
            context=hide_secrets(getattr(record, "context", {})),
            traceback=hide_secrets(trace),
        )

    def to_json(self) -> str:
        data: dict[str, Any] = {
            "time": self.time.isoformat(),
            "level": self.level,
            "source": self.source,
            "message": self.message,
        }
        if self.context:
            data["context"] = self.context
        if self.traceback:
            data["traceback"] = self.traceback
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def from_json(cls, line: str) -> LogEntry:
        data = json.loads(line)
        return cls(
            time=datetime.fromisoformat(data["time"]),
            level=data["level"],
            source=data["source"],
            message=data["message"],
            context=data.get("context", {}),
            traceback=data.get("traceback", ""),
        )


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return LogEntry.from_record(record).to_json()


class _ListenerHandler(logging.Handler):
    def __init__(self, listener: Callable[[LogEntry], None]) -> None:
        super().__init__()
        self._listener = listener

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._listener(LogEntry.from_record(record))
        except Exception:
            self.handleError(record)


class LoggingService:
    """Owns the log file of the current run."""

    def __init__(self, folder: Path, run_id: str) -> None:
        self.folder = folder
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        self.file = folder / f"run-{stamp}-{run_id[:8]}.jsonl"
        self._handlers: list[logging.Handler] = []
        self._root = logging.getLogger()
        self._app = logging.getLogger("app")

    def start(self, *, detailed: bool = False) -> None:
        handler = logging.FileHandler(self.file, encoding="utf-8")
        handler.setFormatter(_JsonFormatter())
        self._add(handler)
        self.set_detailed(detailed)

    def set_detailed(self, detailed: bool) -> None:
        # Only our own loggers change. Libraries stay at Python's default, warnings and up.
        self._app.setLevel(logging.DEBUG if detailed else logging.INFO)

    def add_listener(self, listener: Callable[[LogEntry], None]) -> None:
        """Also send every entry to `listener`. It may be called from any thread."""
        self._add(_ListenerHandler(listener))

    def delete_older_than(self, days: int) -> int:
        """Delete old log files, never the current one. Returns how many were deleted."""
        cutoff = time.time() - days * 24 * 60 * 60
        deleted = 0
        for file in self.folder.glob("run-*.jsonl"):
            try:
                if file != self.file and file.stat().st_mtime < cutoff:
                    file.unlink()
                    deleted += 1
            except OSError as error:
                self._app.warning(
                    "An old log file could not be deleted",
                    extra={"context": {"file": file.name, "error": str(error)}},
                )
        if deleted:
            self._app.info("Deleted old log files", extra={"context": {"count": deleted}})
        return deleted

    def stop(self) -> None:
        for handler in self._handlers:
            self._root.removeHandler(handler)
            handler.close()
        self._handlers.clear()

    def _add(self, handler: logging.Handler) -> None:
        self._root.addHandler(handler)
        self._handlers.append(handler)


def read_log_file(file: Path, limit: int = 5000) -> list[LogEntry]:
    """The last `limit` entries of a log file, oldest first.

    A crash can cut the final line short. Such a line is shown as it is, marked
    as damaged, so that nothing disappears without a trace.
    """
    with file.open(encoding="utf-8", errors="replace") as stream:
        lines = deque(stream, maxlen=limit)
    entries: list[LogEntry] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            entries.append(LogEntry.from_json(line))
        except (ValueError, KeyError, TypeError, AttributeError):
            when = entries[-1].time if entries else datetime.fromtimestamp(0, UTC)
            entries.append(LogEntry(when, "WARNING", "log", f"Damaged log line: {line.strip()}"))
    return entries
