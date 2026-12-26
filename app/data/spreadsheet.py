"""Opens a spreadsheet of any supported kind and returns its cells as text.

Every value stays exactly as the seller wrote it. We do not use pandas here,
because it guesses types: it turns the SKU "00123" into 123 and the brand "NA"
into an empty cell, without saying so.

The file is only ever read, never written to.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from app.data.csv_reader import read_csv
from app.data.errors import SpreadsheetError
from app.data.excel_reader import read_xls, read_xlsx

SUPPORTED = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".txt")

Row = tuple[str, ...]


@dataclass(frozen=True)
class Spreadsheet:
    path: Path
    file_hash: str  # identifies the content, to notice when the same file is imported again
    sheets: tuple[str, ...]  # empty for CSV files
    sheet: str
    rows: tuple[Row, ...]  # rows[0] is row 1 of the file
    notes: tuple[str, ...]  # things the user should know about how it was read


def open_spreadsheet(path: Path, sheet: str | None = None) -> Spreadsheet:
    """Read one sheet. Without a name, the first visible sheet that has data."""
    try:
        # Reading everything at once means the file is not kept open, so it can
        # still be edited in Excel while the app is showing it.
        content = path.read_bytes()
    except PermissionError as error:
        raise SpreadsheetError(
            f"“{path.name}” could not be opened. Close it in other programs and try again."
        ) from error
    except OSError as error:
        raise SpreadsheetError(f"“{path.name}” could not be opened: {error.strerror}") from error
    if not content.strip():
        raise SpreadsheetError(f"“{path.name}” is empty.")

    # Trust the content, not the name: many shops export CSV files named ".xls".
    if content.startswith(b"PK\x03\x04"):
        result = read_xlsx(content, path.name, sheet)
    elif content.startswith(b"\xd0\xcf\x11\xe0"):
        result = read_xls(content, path.name, sheet)
    else:
        result = read_csv(content, path.name)

    return Spreadsheet(
        path=path,
        file_hash=hashlib.sha256(content).hexdigest(),
        sheets=result.sheets,
        sheet=result.sheet,
        rows=tuple(result.rows),
        notes=tuple(result.notes),
    )
