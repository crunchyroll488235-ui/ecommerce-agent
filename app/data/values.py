"""Understands prices, quantities, links and image lists written as text.

When a value could mean two things, these functions refuse it and say why. A
wrong guess about a price costs real money.
"""

from __future__ import annotations

import contextlib
import re
import unicodedata
from collections.abc import Collection
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".avif")

_SPACE = re.compile(r"\s")
_AMOUNT = re.compile(r"\d[\d.,]*")
_CODE_AT_ENDS = re.compile(r"^[A-Z]{2,3}(?=\W|\d)|(?<=[\W\d])[A-Z]{3}$")
_PLACEHOLDERS = {"n/a", "na", "none", "null", "nan", "nil", "-", "--", "tbd", "tba", "#n/a", "?"}
_EXCEL_ERRORS = {"#n/a", "#ref!", "#value!", "#div/0!", "#name?", "#num!", "#null!", "#error!"}
# "a.jpg, b.jpg" and "https://x/1, https://x/2". A comma inside one link is kept.
_IMAGE_SPLIT = re.compile(
    r"[|\n]+|[,;]\s*(?=https?://)"
    + "".join(rf"|(?<={re.escape(kind)})\s*[,;]" for kind in IMAGE_TYPES),
    re.IGNORECASE,
)


class InvalidValue(ValueError):
    """Completes the sentence "Price …", for example "is not a number"."""


class UnclearValue(InvalidValue):
    """A number that could be read in two ways."""


def is_placeholder(text: str) -> bool:
    return text.strip().casefold() in _PLACEHOLDERS


def is_spreadsheet_error(text: str) -> bool:
    return text.strip().casefold() in _EXCEL_ERRORS


def parse_price(text: str) -> Decimal:
    amount = _number(text, allow_currency=True)
    if amount <= 0:
        raise InvalidValue("must be more than 0")
    if amount != round(amount, 2):
        raise InvalidValue(f"has more than two decimals: “{text.strip()}”")
    return round(amount, 2)


def parse_whole_number(text: str) -> int:
    amount = _number(text, allow_currency=False)
    if amount != amount.to_integral_value():
        raise InvalidValue(f"is not a whole number: “{text.strip()}”")
    return int(amount)


def parse_decimal(text: str) -> Decimal:
    amount = _number(text, allow_currency=False)
    # 0.250 and 0.25 are the same weight. normalize() alone would write 100 as 1E+2.
    return (
        amount.quantize(Decimal(1)) if amount == amount.to_integral_value() else amount.normalize()
    )


_YES = {"yes", "y", "true", "1", "on", "x", "\N{CHECK MARK}"}
_NO = {"no", "n", "false", "0", "off"}


def parse_yes_no(text: str) -> str:
    word = text.strip().casefold()
    if word in _YES:
        return "Yes"
    if word in _NO:
        return "No"
    raise InvalidValue(f"must be yes or no: “{text.strip()}”")


_MONTH_NAMES = ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%d-%b-%Y")


def parse_date(text: str) -> str:
    """Returns year-month-day."""
    original = text.strip()
    if found := re.fullmatch(
        r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]\d{2}:\d{2}.*)?", original
    ):
        year, month, day = map(int, found.groups())
        return _date(year, month, day, original)
    if found := re.fullmatch(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4})", original):
        first, second, year = int(found[1]), int(found[3]), int(found[4])
        if first <= 12 and second <= 12 and first != second:
            raise UnclearValue(
                f"is unclear: “{original}” could mean {_date(year, second, first, original)} "
                f"or {_date(year, first, second, original)}"
            )
        day, month = (first, second) if second <= 12 else (second, first)
        return _date(year, month, day, original)
    for pattern in _MONTH_NAMES:
        with contextlib.suppress(ValueError):
            return datetime.strptime(original.replace(",", ""), pattern).date().isoformat()
    raise InvalidValue(f"is not a date: “{original}”. Write it as 2026-12-31")


def _date(year: int, month: int, day: int, original: str) -> str:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        raise InvalidValue(f"is not a date that exists: “{original}”") from None


def _number(text: str, *, allow_currency: bool) -> Decimal:
    original = text.strip()
    cleaned = "".join(
        character
        for character in original
        if not (allow_currency and unicodedata.category(character) == "Sc")
    ).strip()
    if allow_currency:
        cleaned = _CODE_AT_ENDS.sub("", cleaned).strip()
    negative = cleaned.startswith(("-", "\N{MINUS SIGN}"))
    if negative:
        cleaned = cleaned[1:].strip()
    # Spaces and apostrophes only ever group thousands: 1 299,00 or 1'299.00
    grouped = re.sub(r"(?<=\d)[\s'\N{RIGHT SINGLE QUOTATION MARK}](?=\d{3}(?:\D|$))", "", cleaned)
    if not _AMOUNT.fullmatch(grouped):
        raise InvalidValue(f"is not a number: “{original}”")
    amount = _with_decimal_point(grouped, original)
    return -amount if negative else amount


def _with_decimal_point(text: str, original: str) -> Decimal:
    """Work out which of "." and "," separates the decimals."""
    marks = [character for character in text if character in ".,"]
    if not marks:
        return Decimal(text)
    if len(set(marks)) == 2:
        decimal_mark = marks[-1]
        whole, _, decimals = text.rpartition(decimal_mark)
        thousands_mark = "," if decimal_mark == "." else "."
        if decimal_mark in whole or not _is_grouped(whole, thousands_mark):
            raise InvalidValue(f"is not a number: “{original}”")
        return Decimal(f"{whole.replace(thousands_mark, '')}.{decimals or 0}")
    mark = marks[0]
    if len(marks) > 1:
        if not _is_grouped(text, mark):
            raise InvalidValue(f"is not a number: “{original}”")
        return Decimal(text.replace(mark, ""))
    whole, _, decimals = text.partition(mark)
    if len(decimals) == 3 and len(whole) <= 3 and whole.strip("0"):
        raise UnclearValue(
            f"is unclear: “{original}” could mean {whole}{decimals} or {whole}.{decimals}"
        )
    return Decimal(f"{whole}.{decimals or 0}")


def _is_grouped(text: str, mark: str) -> bool:
    first, *rest = text.split(mark)
    return 1 <= len(first) <= 3 and all(len(group) == 3 for group in rest)


def check_url(text: str) -> None:
    text = text.strip()
    if _SPACE.search(text):
        raise InvalidValue(f"contains a space: “{text}”")
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:
        host, parts = "", urlsplit("")
    if parts.scheme.lower() not in ("http", "https"):
        raise InvalidValue(f"must start with http:// or https://: “{text}”")
    if "." not in host.strip("."):
        raise InvalidValue(f"is not a complete web address: “{text}”")


def split_images(text: str) -> list[str]:
    return [part.strip() for part in _IMAGE_SPLIT.split(text) if part.strip(" ,;\t\r")]


def split_files(text: str) -> list[str]:
    """Commas can be part of a file name, so only "|", ";" and new lines separate files."""
    return [part.strip() for part in re.split(r"[|;\n]", text) if part.strip()]


def check_image(text: str, folder: Path) -> None:
    """Check a link's form, or that a local file exists. Nothing is downloaded."""
    if _is_link(text):
        check_url(text)
    elif not text.lower().endswith(IMAGE_TYPES):
        raise InvalidValue(f"is not an image file or link: “{text}”")
    else:
        _must_exist(text, folder)


def check_file(text: str, folder: Path, allowed: Collection[str] = ()) -> None:
    name = urlsplit(text).path if _is_link(text) else text
    if allowed and not name.lower().endswith(tuple(kind.lower() for kind in allowed)):
        raise InvalidValue(f"must be of type {', '.join(allowed)}: “{text}”")
    if _is_link(text):
        check_url(text)
    else:
        _must_exist(text, folder)


def _is_link(text: str) -> bool:
    return "://" in text or text.lower().startswith("www.")


def _must_exist(text: str, folder: Path) -> None:
    try:
        # Paths in the spreadsheet can be relative to the spreadsheet itself.
        found = (folder / text).is_file() or (folder / PureWindowsPath(text).as_posix()).is_file()
    except (OSError, ValueError):
        found = False
    if not found:
        raise InvalidValue(f"was not found on this computer: “{text}”")
