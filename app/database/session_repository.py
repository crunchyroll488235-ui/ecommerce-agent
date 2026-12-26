"""SQL queries for listing sessions, their products and the agent's steps."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from app.automation.session import Job, JobStatus, SessionState, Step, StepStatus
from app.database.connection import Database

STATE_WORDS = {
    "running": "Running",
    "finished": "Finished",
    "stopped": "Stopped by you",
    "interrupted": "App closed unexpectedly",
}


@dataclass(frozen=True)
class SessionRecord:
    id: str
    import_id: str | None
    source_name: str
    profile_name: str
    target_name: str
    is_practice: bool
    state: str  # running, finished, stopped or interrupted
    started_at: datetime
    ended_at: datetime | None
    counts: dict[JobStatus, int]


@dataclass(frozen=True)
class JobRecord:
    id: str
    product_id: str | None
    row: int
    title: str
    status: JobStatus
    detail: str
    attempts: int
    counts_as_listed: bool  # it will not be listed at the same place again
    identity: str = ""  # "sku:…" or "title:…"
    started_at: datetime | None = None
    ended_at: datetime | None = None


class SessionRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def create(
        self,
        jobs: Sequence[Job],
        *,
        import_id: str | None,
        source_name: str,
        profile_name: str,
        target_name: str,
        is_practice: bool,
    ) -> str:
        session_id = uuid.uuid4().hex
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO automation_sessions
                    (id, import_id, source_name, profile_name, target_name, is_practice, state,
                     started_at)
                VALUES (?, ?, ?, ?, ?, ?, 'running', ?)
                """,
                (
                    session_id,
                    import_id,
                    source_name,
                    profile_name,
                    target_name,
                    is_practice,
                    datetime.now(UTC).isoformat(),
                ),
            )
            conn.executemany(
                """
                INSERT INTO listing_jobs
                    (id, session_id, product_id, position, source_row, title, status, identity)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        job.id,
                        session_id,
                        job.product_id,
                        number,
                        job.row,
                        job.title,
                        job.status,
                        job.identity,
                    )
                    for number, job in enumerate(jobs)
                ],
            )
        return session_id

    def save_job(self, job: Job) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE listing_jobs SET status = ?, detail = ?, attempts = ?, started_at = ?, "
                "ended_at = ? WHERE id = ?",
                (
                    job.status,
                    job.detail,
                    job.attempts,
                    job.started.isoformat() if job.started else None,
                    job.ended.isoformat() if job.ended else None,
                    job.id,
                ),
            )

    def save_step(self, job: Job, step: Step) -> None:
        """Called when a step begins and whenever it changes, not only at the end."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO action_logs
                    (job_id, number, action, status, detail, at, attempt, picture)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (job_id, number) DO UPDATE SET status = excluded.status,
                    detail = excluded.detail, at = excluded.at, picture = excluded.picture
                """,
                (
                    job.id,
                    step.number,
                    step.text,
                    step.status,
                    step.detail,
                    step.time.isoformat(),
                    step.attempt,
                    step.picture,
                ),
            )

    def finish(self, session_id: str, state: SessionState) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE automation_sessions SET state = ?, ended_at = ? WHERE id = ?",
                (state, datetime.now(UTC).isoformat(), session_id),
            )

    def close_interrupted(self) -> int:
        """After a crash. Returns how many products may be listed without the app knowing.

        A product that was being submitted is UNCERTAIN: it must not simply be repeated.
        One that was still being filled in was certainly not saved.
        """
        with self._db.transaction() as conn:
            uncertain = conn.execute(
                "UPDATE listing_jobs SET status = 'uncertain', "
                "detail = 'The app closed while it was being saved. It may be listed.' "
                "WHERE status = 'submitting'"
            ).rowcount
            conn.execute(
                "UPDATE listing_jobs SET status = 'pending', "
                "detail = 'The app closed before it was finished.' WHERE status = 'working'"
            )
            conn.execute(
                "UPDATE automation_sessions SET state = 'interrupted' WHERE state = 'running'"
            )
            conn.execute(
                "UPDATE action_logs SET status = 'stopped', "
                "detail = 'The app closed during this step.' "
                "WHERE status IN ('running', 'paused', 'asking')"
            )
        return uncertain

    def settle(self, job_id: str, *, there: bool) -> None:
        """The user has looked for a product that may be listed."""
        status, detail = (
            ("listed", "Found by you.") if there else ("pending", "Not there, says you.")
        )
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE listing_jobs SET status = ?, detail = ? "
                "WHERE id = ? AND status = 'uncertain'",
                (status, detail, job_id),
            )

    def unsettled(self, import_id: str | None = None, target_name: str = "") -> int:
        """How many products may be listed, without anyone knowing.

        Everywhere on real marketplaces, or only those of one spreadsheet at one place.
        """
        where, values = "NOT is_practice", tuple[str, ...]()
        if import_id is not None:
            where, values = "import_id = ? AND target_name = ?", (import_id, target_name)
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT count(*) AS number FROM listing_jobs "
                "JOIN automation_sessions ON automation_sessions.id = session_id "
                f"WHERE listing_jobs.status = 'uncertain' AND {where}",
                values,
            ).fetchone()
        return int(row["number"])

    def left_over(self, session: SessionRecord) -> set[str]:
        """Products of a session that were certainly not listed, then or later."""
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT product_id FROM listing_jobs AS job
                WHERE session_id = ? AND product_id IS NOT NULL
                    AND status IN ('pending', 'failed', 'attention')
                    AND NOT EXISTS (
                        SELECT 1 FROM listing_jobs AS later
                        JOIN automation_sessions AS other ON other.id = later.session_id
                        WHERE later.product_id = job.product_id
                            AND other.target_name = ? AND other.started_at >= ?
                            AND later.status IN ('listed', 'uncertain', 'submitting', 'skipped')
                    )
                """,
                (session.id, session.target_name, session.started_at.isoformat()),
            ).fetchall()
        return {row["product_id"] for row in rows}

    def allow_again(self, job_id: str) -> None:
        """The user wants to list this product once more. The history itself stays."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE listing_jobs SET identity = '' WHERE id = ?", (job_id,))

    # --- Reading ----------------------------------------------------------

    def already_there(self, target_name: str) -> dict[str, tuple[JobStatus, datetime]]:
        """Products that are, or may be, at this target: identity -> status and time."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT identity, listing_jobs.status, automation_sessions.started_at "
                "FROM listing_jobs JOIN automation_sessions ON automation_sessions.id = session_id "
                "WHERE target_name = ? AND identity <> '' "
                "AND listing_jobs.status IN ('listed', 'uncertain', 'submitting') "
                "ORDER BY automation_sessions.started_at",
                (target_name,),
            ).fetchall()
        return {
            row["identity"]: (JobStatus(row["status"]), datetime.fromisoformat(row["started_at"]))
            for row in rows
        }

    def sessions(self) -> list[SessionRecord]:
        """Newest first."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM automation_sessions ORDER BY started_at DESC"
            ).fetchall()
            counts = {row["id"]: dict.fromkeys(JobStatus, 0) for row in rows}
            for row in conn.execute(
                "SELECT session_id, status, count(*) AS number FROM listing_jobs "
                "GROUP BY session_id, status"
            ):
                counts[row["session_id"]][JobStatus(row["status"])] = row["number"]
        return [_to_session(row, counts[row["id"]]) for row in rows]

    def jobs(self, session_id: str) -> list[JobRecord]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM listing_jobs WHERE session_id = ? ORDER BY position", (session_id,)
            ).fetchall()
        return [
            JobRecord(
                id=row["id"],
                product_id=row["product_id"],
                row=row["source_row"],
                title=row["title"],
                status=JobStatus(row["status"]),
                detail=row["detail"],
                attempts=row["attempts"],
                counts_as_listed=bool(row["identity"]) and row["status"] in ("listed", "uncertain"),
                identity=row["identity"],
                started_at=_time(row["started_at"]),
                ended_at=_time(row["ended_at"]),
            )
            for row in rows
        ]

    def steps(self, job_id: str) -> list[Step]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM action_logs WHERE job_id = ? ORDER BY number", (job_id,)
            ).fetchall()
        return [
            Step(
                row["number"],
                row["action"],
                StepStatus(row["status"]),
                row["detail"],
                datetime.fromisoformat(row["at"]),
                row["attempt"],
                row["picture"],
            )
            for row in rows
        ]


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


class StoredSession:
    """The progress of one session. This is what the controller writes to."""

    def __init__(self, repository: SessionRepository, session_id: str) -> None:
        self._repository = repository
        self.id = session_id

    def save_job(self, job: Job) -> None:
        self._repository.save_job(job)

    def save_step(self, job: Job, step: Step) -> None:
        self._repository.save_step(job, step)

    def finish(self, state: SessionState) -> None:
        self._repository.finish(self.id, state)


def _to_session(row: sqlite3.Row, counts: dict[JobStatus, int]) -> SessionRecord:
    return SessionRecord(
        id=row["id"],
        import_id=row["import_id"],
        source_name=row["source_name"],
        profile_name=row["profile_name"],
        target_name=row["target_name"],
        is_practice=bool(row["is_practice"]),
        state=row["state"],
        started_at=datetime.fromisoformat(row["started_at"]),
        ended_at=datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else None,
        counts=counts,
    )
