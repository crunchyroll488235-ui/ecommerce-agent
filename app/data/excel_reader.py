"""Reads .xlsx and .xls files."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterable
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from xml.etree.ElementTree import ParseError

import openpyxl
import xlrd
from openpyxl.utils.exceptions import InvalidFileException

from app.data.errors import ReadResult, SpreadsheetError
from app.utils.text import counted

_LEADING_ZEROS = re.compile(r"0{2,}")


def read_xlsx(content: bytes, name: str, wanted: str | None) -> ReadResult:
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
        # A formula is stored next to its last result. This first pass shows the
        # formulas. The results need a second pass, done only when there are any.
        results_book = None
        sheets = [sheet for sheet in book.worksheets if sheet.sheet_state == "visible"]
        sheets = sheets or list(book.worksheets)
        if not sheets:
            raise SpreadsheetError(f"“{name}” has no sheets with cells.")
        notes = _hidden_note([s.title for s in book.worksheets if s not in sheets])

        rows: list[tuple[str, ...]] = []
        chosen = sheets[0]
        for sheet in sheets:
            if wanted is not None and sheet.title != wanted:
                continue
            chosen = sheet
            rows, has_formulas = _xlsx_rows(sheet)
            if has_formulas:
                results_book = results_book or openpyxl.load_workbook(
                    io.BytesIO(content), read_only=True, data_only=True
                )
                results, _ = _xlsx_rows(results_book[sheet.title])
                rows, missing = _use_results(rows, results)
                if missing:
                    notes.append(
                        f"{counted(missing, 'cell')} with a formula but no saved result. "
                        "The formula is shown instead. Open the file in Excel, save it, "
                        "and reload it here."
                    )
            if rows or wanted is not None:
                break
    except SpreadsheetError:
        raise
    except (InvalidFileException, zipfile.BadZipFile, ParseError, KeyError, ValueError) as error:
        raise SpreadsheetError(
            f"“{name}” is damaged or is not an Excel file. "
            "Try opening it in Excel and saving a new copy."
        ) from error
    return ReadResult(rows, tuple(sheet.title for sheet in sheets), chosen.title, notes)


def _xlsx_rows(sheet: Any) -> tuple[list[tuple[str, ...]], bool]:
    # Some programs store a wrong sheet size. Ignore it and read what is there.
    sheet.reset_dimensions()
    rows: list[tuple[str, ...]] = []
    has_formulas = False
    for cells in sheet.iter_rows():
        values = []
        for cell in cells:
            value, kind = cell.value, cell.data_type
            if value is None:
                values.append("")
            elif kind == "s":
                values.append(value)
            elif kind == "f":
                has_formulas = True
                # Array formulas arrive as objects that hold their text.
                formula = getattr(value, "text", None) or value
                values.append(formula if isinstance(formula, str) else "=(formula)")
            else:
                values.append(to_text(value, cell.number_format if kind == "n" else ""))
        rows.append(_trimmed(values))
    return _without_empty_end(rows), has_formulas


def _use_results(
    rows: list[tuple[str, ...]], results: list[tuple[str, ...]]
) -> tuple[list[tuple[str, ...]], int]:
    """Replace each formula by its saved result, and count formulas that have none."""
    missing = 0
    combined = []
    for number, row in enumerate(rows):
        result_row = results[number] if number < len(results) else ()
        values = []
        for position, value in enumerate(row):
            if value.startswith("="):
                result = result_row[position] if position < len(result_row) else ""
                missing += not result
                value = result or value
            values.append(value)
        combined.append(tuple(values))
    return combined, missing


def read_xls(content: bytes, name: str, wanted: str | None) -> ReadResult:
    try:
        book = xlrd.open_workbook(
            file_contents=content, formatting_info=True, logfile=io.StringIO()
        )
    except Exception as error:  # xlrd raises many kinds of error for unreadable files
        raise SpreadsheetError(
            f"“{name}” could not be read. If it has a password, remove the password in Excel "
            "(File, Info, Protect Workbook) and try again."
        ) from error
    sheets = [sheet for sheet in book.sheets() if sheet.visibility == 0] or book.sheets()
    notes = _hidden_note([s.name for s in book.sheets() if s not in sheets])

    rows: list[tuple[str, ...]] = []
    chosen = sheets[0]
    for sheet in sheets:
        if wanted is not None and sheet.name != wanted:
            continue
        chosen = sheet
        rows = _without_empty_end(
            [
                _trimmed([_xls_text(book, cell) for cell in sheet.row(number)])
                for number in range(sheet.nrows)
            ]
        )
        if rows or wanted is not None:
            break
    return ReadResult(rows, tuple(sheet.name for sheet in sheets), chosen.name, notes)


def _xls_text(book: xlrd.Book, cell: Any) -> str:
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return str(xlrd.error_text_from_code.get(cell.value, "#ERROR!"))
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return to_text(bool(cell.value))
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return to_text(xlrd.xldate_as_datetime(cell.value, book.datemode))
        except (ValueError, OverflowError):
            return to_text(cell.value)
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        style = book.format_map.get(book.xf_list[cell.xf_index].format_key)
        return to_text(cell.value, style.format_str if style else "")
    return str(cell.value)


def to_text(value: Any, number_format: str = "") -> str:
    """Write a cell value the way Excel shows it, without losing digits."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        # Excel keeps 15 digits. Going further would show 0.30000000000000004 for 0.3.
        number = Decimal(format(value, ".15g")) if isinstance(value, float) else Decimal(value)
        text = format(number, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
            if re.fullmatch(r"-?[1-9]\d{0,2}\.\d{3}", text):
                # Read as text, 1.125 could also be a European 1125. Excel told us that
                # it is a number, so write it in a way that has only one meaning.
                text += "0"
        if _LEADING_ZEROS.fullmatch(number_format or "") and text.isdigit():
            text = text.zfill(len(number_format))  # a SKU stored as 123 and shown as 00123
        return text
    if isinstance(value, datetime):
        midnight = value.time() == time(0)
        return value.date().isoformat() if midnight else value.isoformat(" ", "seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _hidden_note(names: list[str]) -> list[str]:
    if not names:
        return []
    return [f"Hidden sheets are not listed: {', '.join(names)}."]


def _trimmed(values: Iterable[str]) -> tuple[str, ...]:
    """Drop empty cells at the end of a row."""
    result = list(values)
    while result and not result[-1].strip():
        result.pop()
    return tuple(result)


def _without_empty_end(rows: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    while rows and not rows[-1]:
        rows.pop()
    return rows
