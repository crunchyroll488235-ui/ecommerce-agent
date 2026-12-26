"""Packs what helps to find a problem into one file. Nothing is sent anywhere."""

from __future__ import annotations

import json
import platform
import zipfile
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from app import __version__
from app.database.connection import Database
from app.database.session_repository import SessionRepository
from app.services.diagnostics_service import CheckResult
from app.services.settings_service import AppSettings

RUNS = 5
SESSIONS = 20
_PRIVATE = {"tiktok_form_address", "tiktok_saved_message"}


class SupportService:
    def __init__(self, database: Database, logs: Path) -> None:
        self._database = database
        self._sessions = SessionRepository(database)
        self._logs = logs

    def save(
        self,
        path: Path,
        settings: AppSettings,
        checks: Sequence[CheckResult],
        facts: Mapping[str, str],
    ) -> Path:
        """`facts` are things that only the window knows, such as the screens.

        Raises OSError or sqlite3.Error.
        """
        parts = {
            "computer.txt": self._computer(checks, facts),
            "settings.json": settings.model_dump_json(indent=2, exclude=_PRIVATE),
            "sessions.json": json.dumps(self._recent_sessions(), indent=2),
        }
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as file:
            for name, text in parts.items():
                file.writestr(name, _without_home(text))
            for log in sorted(self._logs.glob("run-*.jsonl"))[-RUNS:]:
                text = log.read_text(encoding="utf-8", errors="replace")
                file.writestr(f"logs/{log.name}", _without_home(text))
        return path

    def _computer(self, checks: Sequence[CheckResult], facts: Mapping[str, str]) -> str:
        known = {
            "Listing Agent": __version__,
            "Saved": f"{datetime.now().astimezone():%Y-%m-%d %H:%M %z}",
            "System": platform.platform(),
            "Processor": platform.machine(),
            "Python": platform.python_version(),
            "Database layout": str(self._database.version()),
            **facts,
        }
        lines = [f"{name}: {value}" for name, value in known.items()]
        lines += ["", "System checks", *(f"{c.title}: {c.status}, {c.detail}" for c in checks)]
        return "\n".join(lines) + "\n"

    def _recent_sessions(self) -> list[dict[str, object]]:
        """How the last sessions ended, without names of products or files."""
        return [
            {
                "started": session.started_at.isoformat(),
                "ended": session.ended_at.isoformat() if session.ended_at else None,
                "place": session.target_name,
                "result": session.state,
                "products": {key: number for key, number in session.counts.items() if number},
            }
            for session in self._sessions.sessions()[:SESSIONS]
        ]


def _without_home(text: str) -> str:
    """The path of the user folder contains a name, which is nobody's business."""
    home = str(Path.home())
    if len(home) < 4:  # such as "/" in some containers
        return text
    escaped = json.dumps(home)[1:-1]  # how a Windows path looks inside JSON
    return text.replace(escaped, "~").replace(home, "~")
