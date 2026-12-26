"""Writes tables to an Excel workbook or a web page. It does not know what they are about."""

from __future__ import annotations

import html
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell, MergedCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

Entry = str | int | float | datetime | None

LONGEST_CELL = 32_767  # Excel refuses to open files with longer texts
WIDEST_COLUMN = 60


@dataclass(frozen=True)
class Table:
    name: str
    columns: Sequence[str]
    rows: Sequence[Sequence[Entry]]
    note: str = ""
    only_excel: bool = False  # for working on, not for reading


def write(
    path: Path, title: str, facts: Sequence[tuple[str, Entry]], tables: Sequence[Table]
) -> None:
    """The ending of the file name decides about the kind. Raises OSError."""
    writer = _write_page if path.suffix.lower() in (".html", ".htm") else _write_workbook
    # First next to it, then in one move. So a full disk never leaves half a report behind.
    draft = path.with_name(f".{uuid.uuid4().hex}{path.suffix}")
    try:
        writer(draft, title, facts, tables)
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


# --- Excel ----------------------------------------------------------------


def _write_workbook(
    path: Path, title: str, facts: Sequence[tuple[str, Entry]], tables: Sequence[Table]
) -> None:
    book = Workbook()
    del book[book.sheetnames[0]]  # an empty sheet that every new workbook has
    summary = book.create_sheet("Summary")
    _fill(summary.cell(1, 1), title)
    summary.cell(1, 1).font = Font(bold=True, size=14)
    for number, (name, value) in enumerate(facts, start=3):
        _fill(summary.cell(number, 1), name)
        _fill(summary.cell(number, 2), value)
        summary.cell(number, 1).font = Font(bold=True)
        summary.cell(number, 2).alignment = Alignment(horizontal="left", wrap_text=True)
    summary.column_dimensions["A"].width = 28
    summary.column_dimensions["B"].width = WIDEST_COLUMN
    for table in tables:
        sheet = book.create_sheet(table.name)
        for row, entries in enumerate((table.columns, *table.rows), start=1):
            for column, entry in enumerate(entries, start=1):
                _fill(sheet.cell(row, column), entry)
        for column, name in enumerate(table.columns, start=1):
            head = sheet.cell(1, column)
            head.font = Font(bold=True)
            head.fill = PatternFill("solid", fgColor="DDECF0")
            longest = max([len(str(row[column - 1] or "")) for row in table.rows[:200]], default=0)
            width = min(max(len(name), longest) + 2, WIDEST_COLUMN)
            sheet.column_dimensions[get_column_letter(column)].width = width
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    book.save(path)


def _fill(cell: Cell | MergedCell, entry: Entry) -> None:
    if isinstance(entry, datetime):
        cell.value = entry.astimezone().replace(tzinfo=None, microsecond=0)
        cell.number_format = "yyyy-mm-dd hh:mm:ss"
    elif isinstance(entry, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", entry)[:LONGEST_CELL]
        # A title such as "=1+1" is a text. Excel must never calculate or run it.
        cell.data_type = "s"
    else:
        cell.value = entry


# --- Web page -------------------------------------------------------------

_STYLE = """
body { font: 15px/1.5 system-ui, sans-serif; color: #142125; margin: 40px auto; max-width: 1100px;
  padding: 0 24px; }
h1 { font-size: 26px; margin: 0 0 20px; } h2 { font-size: 18px; margin: 36px 0 8px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 6px 24px; margin: 0; }
dt { color: #55666C; } dd { margin: 0; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th { text-align: left; background: #F1F4F4; } p { color: #55666C; margin: 0 0 12px; }
th, td { padding: 8px 10px; border-bottom: 1px solid #DAE1E2; vertical-align: top;
  overflow-wrap: break-word; }
th { white-space: nowrap; }
@media print { body { margin: 0; max-width: none; } thead { display: table-header-group; }
  tr { break-inside: avoid; } }
"""


def _write_page(
    path: Path, title: str, facts: Sequence[tuple[str, Entry]], tables: Sequence[Table]
) -> None:
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width">',
        f"<title>{_text(title)}</title><style>{_STYLE}</style><h1>{_text(title)}</h1><dl>",
        *(f"<dt>{_text(name)}</dt><dd>{_text(value)}</dd>" for name, value in facts),
        "</dl>",
    ]
    for table in tables:
        if table.only_excel:
            continue
        parts.append(f"<h2>{_text(table.name)}</h2>")
        if table.note:
            parts.append(f"<p>{_text(table.note)}</p>")
        parts.append(f"<table><thead>{_row(table.columns, 'th')}</thead><tbody>")
        parts.extend(_row(row, "td") for row in table.rows)
        parts.append("</tbody></table>")
    path.write_text("\n".join(parts) + "\n</html>\n", encoding="utf-8")


def _row(entries: Iterable[Entry], tag: str) -> str:
    return "<tr>" + "".join(f"<{tag}>{_text(entry)}</{tag}>" for entry in entries) + "</tr>"


def _text(entry: Entry) -> str:
    if isinstance(entry, datetime):
        return f"{entry.astimezone():%d %b %Y, %H:%M:%S}"
    return "" if entry is None else html.escape(str(entry)).replace("\n", "<br>")
