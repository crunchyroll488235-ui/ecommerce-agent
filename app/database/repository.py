"""All SQL queries live here. The rest of the app calls these methods instead."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime

from app.database.connection import Database
from app.database.models import AppRun, RunOutcome


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SettingsRepository:
    """Stores values by name. Values are JSON text; the caller decides what they mean."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def get_all(self) -> dict[str, str]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def get(self, key: str) -> str | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def save(self, values: Mapping[str, str]) -> None:
        now = _now()
        with self._db.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value,
                                                updated_at = excluded.updated_at
                """,
                [(key, value, now) for key, value in values.items()],
            )


class RunRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def start(self, run_id: str, app_version: str, log_file: str) -> AppRun | None:
        """Record a new run. Returns the previous run if it never finished properly.

        Only one copy of the app can be open at a time, so a run still marked
        "running" when another starts must have crashed or been killed.
        """
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM app_runs WHERE outcome = ? ORDER BY started_at DESC LIMIT 1",
                (RunOutcome.RUNNING,),
            ).fetchone()
            conn.execute(
                "UPDATE app_runs SET outcome = ? WHERE outcome = ?",
                (RunOutcome.INTERRUPTED, RunOutcome.RUNNING),
            )
            conn.execute(
                "INSERT INTO app_runs (id, app_version, started_at, outcome, log_file) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, app_version, _now(), RunOutcome.RUNNING, log_file),
            )
        return None if row is None else _to_run(row, RunOutcome.INTERRUPTED)

    def finish(self, run_id: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE app_runs SET outcome = ?, ended_at = ? WHERE id = ?",
                (RunOutcome.CLEAN, _now(), run_id),
            )

    def recent(self, limit: int = 50) -> list[AppRun]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM app_runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_to_run(row, RunOutcome(row["outcome"])) for row in rows]


def _to_run(row: sqlite3.Row, outcome: RunOutcome) -> AppRun:
    return AppRun(
        id=row["id"],
        app_version=row["app_version"],
        started_at=datetime.fromisoformat(row["started_at"]),
        ended_at=datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else None,
        outcome=outcome,
        log_file=row["log_file"],
    )
