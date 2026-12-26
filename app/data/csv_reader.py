"""Reads CSV files, which come in many dialects.

Programs disagree on the separator (Excel uses ";" in much of Europe) and on the
text encoding. Both are detected from the content.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from itertools import islice

from app.data.errors import ReadResult, SpreadsheetError

SEPARATORS = {",": "commas", ";": "semicolons", "\t": "tabs", "|": "vertical bars"}

# Product descriptions can be long. Python's own limit is 131,072 characters.
csv.field_size_limit(10_000_000)


def read_csv(content: bytes, name: str) -> ReadResult:
    text, notes = _decode(content, name)
    if text.lstrip()[:1] == "<":
        raise SpreadsheetError(
            f"“{name}” is a web page, not a spreadsheet. "
            "Open it in Excel, choose Save As, and pick “Excel Workbook (.xlsx)”."
        )
    separator = ""
    first_line, _, rest = text.partition("\n")
    if first_line.lower().startswith("sep=") and len(first_line.strip()) == 5:
        # Excel writes this line to announce the separator. Keep the row numbers right.
        separator, text = first_line[4], "\n" + rest
    separator = separator or _detect_separator(text)
    try:
        rows = [
            _row(record)
            for record in csv.reader(io.StringIO(text, newline=""), delimiter=separator)
        ]
    except csv.Error as error:
        raise SpreadsheetError(f"“{name}” could not be read as CSV: {error}.") from error
    while rows and not rows[-1]:
        rows.pop()
    if separator != ",":
        notes.append(f"Columns are separated by {SEPARATORS.get(separator, repr(separator))}.")
    return ReadResult(rows, notes=notes)


def _decode(content: bytes, name: str) -> tuple[str, list[str]]:
    is_utf16 = content.startswith((b"\xff\xfe", b"\xfe\xff"))
    if not is_utf16 and b"\x00" in content[:4096]:
        raise SpreadsheetError(f"“{name}” is not a spreadsheet this app can read.")
    try:
        return content.decode("utf-16" if is_utf16 else "utf-8-sig"), []
    except UnicodeDecodeError:
        note = "This file uses an older text format. Check that letters like é and £ look right."
    try:
        return content.decode("cp1252"), [note]
    except UnicodeDecodeError:
        return content.decode("latin-1"), [note]  # accepts every byte, so nothing is lost


def _detect_separator(text: str) -> str:
    """Pick the separator that splits the first rows into the most regular columns."""

    def score(separator: str) -> tuple[float, int]:
        try:
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
            widths = [len(row) for row in islice(reader, 100) if any(row)]
        except csv.Error:
            return (0, 0)
        if not widths:
            return (0, 0)
        width, rows = Counter(widths).most_common(1)[0]
        return (rows / len(widths) if width > 1 else 0, width)

    return max(SEPARATORS, key=score)


def _row(record: list[str]) -> tuple[str, ...]:
    while record and not record[-1].strip():
        record.pop()
    return tuple(record)
