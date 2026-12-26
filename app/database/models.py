"""Plain objects that represent database rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class RunOutcome(StrEnum):
    RUNNING = "running"
    CLEAN = "clean"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class AppRun:
    """One start-to-finish use of the app."""

    id: str
    app_version: str
    started_at: datetime
    ended_at: datetime | None
    outcome: RunOutcome
    log_file: str


class ProductStatus(StrEnum):
    READY = "ready"
    HELD = "held"  # has a problem that must be solved first
    SKIPPED = "skipped"  # the user decided not to list it


@dataclass(frozen=True)
class SavedMapping:
    id: int
    name: str
    columns: tuple[str, ...]
    sources: str  # JSON, see app/data/column_mapper.py
    profile_id: str


@dataclass(frozen=True)
class ImportRecord:
    id: str
    file_path: str
    file_hash: str
    sheet: str
    header_row: int
    columns: tuple[str, ...]
    sources: str
    profile_id: str | None  # None if the profile was deleted since
    profile: str  # JSON: the profile as it was when the products were checked
    imported_at: datetime
    counts: dict[ProductStatus, int]

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass(frozen=True)
class ProductRecord:
    id: str
    import_id: str
    source_row: int
    original: tuple[str, ...]
    fields: dict[str, Any]  # listing field -> Value, see app/schemas/field_values.py
    issues: str  # JSON, see app/data/product_manager.py
    status: ProductStatus
    is_released: bool = False  # the user chose "List it anyway"
