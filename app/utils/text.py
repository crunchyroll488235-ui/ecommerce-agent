"""Small helpers for writing sentences."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime


def counted(number: int, noun: str, plural: str = "") -> str:
    """counted(1, "row") is "1 row". counted(1200, "row") is "1,200 rows"."""
    return f"{number:,} {noun if number == 1 else plural or noun + 's'}"


def any_of(values: Sequence[str]) -> str:
    """any_of(["a", "b", "c"]) is "a, b or c"."""
    return " or ".join(filter(None, (", ".join(values[:-1]), values[-1])))


def without_accents(text: str) -> str:
    """Lower case letters without accents: "Größe" becomes "grosse"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(letter for letter in decomposed if not unicodedata.combining(letter))


def duration(start: datetime, end: datetime) -> str:
    seconds = max(0, int((end - start).total_seconds()))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"
