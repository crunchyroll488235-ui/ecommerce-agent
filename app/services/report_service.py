"""Collects everything about a session for a report that you can keep or pass on."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from app.automation.session import RESULT_WORDS, STEP_WORDS, JobStatus, StepStatus
from app.data.report_writer import Entry, Table, write
from app.database.models import ImportRecord, ProductRecord
from app.database.product_repository import ProductRepository
from app.database.session_repository import (
    STATE_WORDS,
    JobRecord,
    SessionRecord,
    SessionRepository,
)
from app.schemas.field_values import as_text
from app.utils.text import duration

_WORTH_TELLING = (
    StepStatus.FAILED,
    StepStatus.ATTENTION,
    StepStatus.BY_USER,
    StepStatus.STOPPED,
)
_NOT_THERE = (JobStatus.PENDING, JobStatus.FAILED, JobStatus.ATTENTION, JobStatus.SKIPPED)


class ReportService:
    def __init__(self, products: ProductRepository, sessions: SessionRepository) -> None:
        self._products = products
        self._sessions = sessions

    def file_name(self, session: SessionRecord) -> str:
        source = Path(session.source_name).stem
        return f"{source} {session.started_at.astimezone():%Y-%m-%d %H-%M}"

    def save(self, session: SessionRecord, path: Path) -> Path:
        """An Excel workbook or a web page, depending on the ending. Raises OSError."""
        jobs = self._sessions.jobs(session.id)
        record = next((r for r in self._products.imports() if r.id == session.import_id), None)
        products = {p.id: p for p in self._products.products(record.id)} if record else {}
        tables = [_all_products(jobs, products), self._problems(jobs)]
        if record and (missing := _not_there(record, products, jobs)).rows:
            tables.append(missing)
        write(path, "Listing report", _facts(session, jobs), tables)
        return path

    def _problems(self, jobs: list[JobRecord]) -> Table:
        rows: list[list[Entry]] = [
            [
                job.row,
                job.title,
                step.attempt,
                step.text,
                STEP_WORDS[step.status],
                step.detail,
                step.time,
            ]
            for job in jobs
            for step in self._sessions.steps(job.id)
            if step.status in _WORTH_TELLING
        ]
        columns = ("Row", "Title", "Try", "Step", "Result", "Detail", "Time")
        return Table(
            "Problems and your answers",
            columns,
            rows,
            "Every step that failed, needed you, or was done by you.",
        )


def _all_products(jobs: list[JobRecord], products: Mapping[str, ProductRecord]) -> Table:
    rows: list[list[Entry]] = []
    for job in jobs:
        product = products.get(job.product_id or "")
        sku = as_text(product.fields.get("sku", "")) if product else ""
        result = RESULT_WORDS[job.status]
        times = (job.started_at, job.ended_at)
        rows.append([job.row, job.title, sku, result, job.detail, job.attempts, *times])
    columns = ("Row", "Title", "SKU", "Result", "Detail", "Tries", "Started", "Ended")
    return Table("Products", columns, rows)


def _not_there(
    record: ImportRecord, products: Mapping[str, ProductRecord], jobs: list[JobRecord]
) -> Table:
    """The rows of the spreadsheet as they were, ready to be corrected and imported again.

    Products that may be listed are left out. Importing them again could list them twice.
    """
    rows: list[list[Entry]] = [
        [*product.original, RESULT_WORDS[job.status], job.detail]
        for job in jobs
        if job.status in _NOT_THERE and (product := products.get(job.product_id or ""))
    ]
    return Table("Not listed", (*record.columns, "Result", "Reason"), rows, only_excel=True)


def _facts(session: SessionRecord, jobs: list[JobRecord]) -> list[tuple[str, Entry]]:
    facts: list[tuple[str, Entry]] = [
        ("Spreadsheet", session.source_name),
        ("Listed on", session.target_name),
        ("Profile", session.profile_name),
        ("Result", STATE_WORDS[session.state]),
        ("Started", session.started_at),
    ]
    if session.ended_at:
        facts.append(("Ended", session.ended_at))
        facts.append(("Time", duration(session.started_at, session.ended_at)))
    facts.append(("Products", len(jobs)))
    for status, word in RESULT_WORDS.items():
        if number := sum(job.status is status for job in jobs):
            facts.append((word, number))
    times = [
        (job.ended_at - job.started_at).total_seconds()
        for job in jobs
        if job.status is JobStatus.LISTED and job.started_at and job.ended_at
    ]
    if times:
        facts.append(("Seconds per listed product", round(sum(times) / len(times))))
    return facts
