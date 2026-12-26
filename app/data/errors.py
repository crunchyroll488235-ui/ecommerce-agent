"""Shared by the file readers."""

from __future__ import annotations

from dataclasses import dataclass, field


class SpreadsheetError(Exception):
    """The file cannot be read, explained in words the user can act on."""


@dataclass
class ReadResult:
    rows: list[tuple[str, ...]]
    sheets: tuple[str, ...] = ()
    sheet: str = ""
    notes: list[str] = field(default_factory=list)
