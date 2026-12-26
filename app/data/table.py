"""Turns raw rows into a table with named columns."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from app.utils.text import counted

NO_HEADER = 0
ROWS_TO_SEARCH = 25

_NUMBER_OR_LINK = re.compile(r"[^\w]*[\d.,\s]+[^\w]*|https?://.*", re.IGNORECASE)


@dataclass(frozen=True)
class TableRow:
    number: int  # the row number shown in Excel
    values: tuple[str, ...]  # always one value per column


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[TableRow, ...]
    header_row: int  # NO_HEADER if the file has no column names
    notes: tuple[str, ...]
    empty_cells: tuple[int, ...]  # per column

    def column(self, name: str) -> list[str]:
        position = self.columns.index(name)
        return [row.values[position] for row in self.rows]


def detect_header_row(rows: Sequence[tuple[str, ...]]) -> int:
    """Find the row that holds the column names. Row numbers start at 1.

    Files often begin with a title or notes. The header is the first row that is
    about as wide as the data below it and contains names, not numbers or links.
    """
    sample = rows[:200]
    widths = sorted(filled for row in sample if (filled := sum(bool(v.strip()) for v in row)))
    if not widths:
        return NO_HEADER
    typical_width = widths[len(widths) * 3 // 4]
    for number, row in enumerate(sample[:ROWS_TO_SEARCH], start=1):
        names = [value.strip() for value in row if value.strip()]
        if len(names) < max(1, typical_width / 2):
            continue
        look_like_names = all(
            len(name) <= 80 and not _NUMBER_OR_LINK.fullmatch(name) for name in names
        )
        return number if look_like_names else NO_HEADER
    return NO_HEADER


def build_table(rows: Sequence[tuple[str, ...]], header_row: int) -> Table:
    """Name the columns and collect the products. Anything left out is noted."""
    header = rows[header_row - 1] if header_row != NO_HEADER else ()
    body = rows[header_row:]
    width = max((len(row) for row in (header, *body)), default=0)
    notes = []

    columns = _unique_names([*header, *[""] * (width - len(header))])
    if header_row > 1 and (above := sum(any(row) for row in rows[: header_row - 1])):
        notes.append(f"{counted(above, 'row')} above the column names will not be imported.")
    products, blank = [], 0
    for number, row in enumerate(body, start=header_row + 1):
        if any(value.strip() for value in row):
            products.append(TableRow(number, row + ("",) * (width - len(row))))
        else:
            blank += 1
    if blank:
        notes.append(f"{counted(blank, 'blank row')} skipped.")
    empty = [0] * width
    for product in products:
        for position, value in enumerate(product.values):
            if not value.strip():
                empty[position] += 1
    return Table(tuple(columns), tuple(products), header_row, tuple(notes), tuple(empty))


def _unique_names(header: Sequence[str]) -> list[str]:
    names: list[str] = []
    used: Counter[str] = Counter()
    for position, raw in enumerate(header):
        name = " ".join(raw.split()) or f"Column {column_letter(position)}"
        used[name] += 1
        candidate = name if used[name] == 1 else f"{name} ({used[name]})"
        while candidate in names:
            used[name] += 1
            candidate = f"{name} ({used[name]})"
        names.append(candidate)
    return names


def column_letter(position: int) -> str:
    """0 is A, 25 is Z, 26 is AA, as in Excel."""
    letters = ""
    position += 1
    while position:
        position, remainder = divmod(position - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters
