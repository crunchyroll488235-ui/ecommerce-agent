"""Matches spreadsheet columns to listing fields.

Suggestions are only that. Each one says why it was made, and whether the user
should look at it twice.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter

from app.data.table import Table
from app.data.values import (
    IMAGE_TYPES,
    InvalidValue,
    UnclearValue,
    check_url,
    parse_date,
    parse_decimal,
    parse_price,
    parse_whole_number,
    parse_yes_no,
    split_images,
)
from app.schemas.field_types import FieldType
from app.schemas.listing_schema import ListingField, ListingProfile
from app.utils.text import without_accents

SAMPLE_SIZE = 50
_IMAGE_NAME = re.compile(
    r"(?:(?:main|additional|extra|product|item|primary) )*"
    r"(?:image|images|photo|photos|picture|pictures|pic|pics|img)"
    r"(?: (?:url|urls|link|links|path|src|file))?(?: \d+)?(?: (?:url|link|path))?"
)
_IGNORED_WORDS = {"usd", "eur", "gbp", "cad", "aud", "required", "optional", "c"}


class FieldSource(BaseModel):
    """Where a listing field gets its value: from columns, or the same for every product."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    columns: tuple[str, ...] = ()
    fixed: str | None = None

    @property
    def is_empty(self) -> bool:
        return not self.columns and not (self.fixed or "").strip()


Mapping = dict[str, FieldSource]  # listing field id -> source

MAPPING_JSON: TypeAdapter[Mapping] = TypeAdapter(Mapping)


@dataclass(frozen=True)
class Suggestion:
    source: FieldSource
    reason: str
    certain: bool


def suggest_mapping(table: Table, profile: ListingProfile) -> dict[str, Suggestion]:
    suggestions: dict[str, Suggestion] = {}
    free = list(table.columns)
    samples = {name: _sample(table.column(name)) for name in table.columns}

    def take(field: ListingField, columns: Iterable[str], reason: str, certain: bool) -> None:
        chosen = tuple(columns)
        suggestions[field.id] = Suggestion(FieldSource(columns=chosen), reason, certain)
        for name in chosen:
            free.remove(name)

    # Clear names first, for every field, so that a vague match never takes a
    # column that clearly belongs to another field.
    for field in profile.fields:
        if _is_main_images(field):
            if images := [name for name in free if _IMAGE_NAME.fullmatch(_plain(name))]:
                fits = all(_fits(field.type, samples[name]) for name in images)
                take(field, images, "Matched by name" if fits else _MISFIT[field.type], fits)
            continue
        names = [_plain(name) for name in (field.label, *field.names)]
        matches = sorted(
            (name for name in free if _plain(name) in names),
            key=lambda name: names.index(_plain(name)),
        )
        if not matches:
            continue
        best, *others = matches
        if not samples[best]:
            take(field, [best], "This column is empty", False)
        elif not _fits(field.type, samples[best]):
            take(field, [best], _MISFIT[field.type], False)
        elif others and not field.info.takes_many_columns:
            take(field, [best], f"“{others[0]}” could also fit", False)
        else:
            chosen = matches if field.info.takes_many_columns else [best]
            take(field, chosen, "Matched by name", True)

    for field in profile.fields:
        if field.id in suggestions:
            continue
        maybe = [_plain(name) for name in field.maybe_names]
        for name in sorted(
            (name for name in free if _plain(name) in maybe),
            key=lambda name: maybe.index(_plain(name)),
        ):
            if samples[name] and _fits(field.type, samples[name]):
                take(field, [name], "This is a guess from the column name", False)
                break
        else:
            if _is_main_images(field) or field.type is FieldType.URL:
                by_value = [n for n in free if samples[n] and _fits(field.type, samples[n])]
                if by_value:
                    chosen = by_value if field.type is FieldType.IMAGES else by_value[:1]
                    take(field, chosen, "This is a guess from the values", False)
    return suggestions


def _is_main_images(field: ListingField) -> bool:
    """The product photos, and not for example a "Size chart" picture."""
    return field.type is FieldType.IMAGES and bool(_IMAGE_NAME.fullmatch(_plain(field.label)))


def usable_part(mapping: Mapping, columns: Iterable[str]) -> tuple[Mapping, list[str]]:
    """Fit a saved mapping to a new file. Also returns the columns the file lacks."""
    available = set(columns)
    fitted: Mapping = {}
    missing: list[str] = []
    for field_id, source in mapping.items():
        missing += [name for name in source.columns if name not in available]
        kept = FieldSource(
            columns=tuple(name for name in source.columns if name in available), fixed=source.fixed
        )
        if not kept.is_empty:
            fitted[field_id] = kept
    return fitted, missing


def _plain(name: str) -> str:
    """ "*Product_Name (EN)" becomes "product name"."""
    name = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", name)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)  # productName
    words = re.findall(r"[^\W_]+", without_accents(name))
    return " ".join([word for word in words if word not in _IGNORED_WORDS] or words)


def _sample(values: Iterable[str]) -> list[str]:
    return list(islice((value for value in values if value.strip()), SAMPLE_SIZE))


def _fits(kind: FieldType, sample: list[str]) -> bool:
    """Do most of the values look right for this kind of field?"""
    test = _TESTS.get(kind)
    return test is None or not sample or sum(map(test, sample)) >= 0.6 * len(sample)


def _accepts(parse: Callable[[str], object]) -> Callable[[str], bool]:
    def test(value: str) -> bool:
        try:
            parse(value)
        except UnclearValue:
            return True  # still a number, only an ambiguous one
        except InvalidValue:
            return False
        return True

    return test


def _looks_like_images(value: str) -> bool:
    parts = split_images(value)
    return bool(parts) and all(
        Path(part.partition("?")[0]).suffix.lower() in IMAGE_TYPES
        or re.search(r"image|img|photo|cdn", part, re.IGNORECASE)
        for part in parts
    )


_TESTS: dict[FieldType, Callable[[str], bool]] = {
    FieldType.PRICE: _accepts(parse_price),
    FieldType.NUMBER: _accepts(parse_whole_number),
    FieldType.DECIMAL: _accepts(parse_decimal),
    FieldType.DATE: _accepts(parse_date),
    FieldType.CHECKBOX: _accepts(parse_yes_no),
    FieldType.URL: _accepts(check_url),
    FieldType.IMAGES: _looks_like_images,
}
_MISFIT = {
    FieldType.PRICE: "Many values are not prices",
    FieldType.NUMBER: "Many values are not whole numbers",
    FieldType.DECIMAL: "Many values are not numbers",
    FieldType.DATE: "Many values are not dates",
    FieldType.CHECKBOX: "Many values are not yes or no",
    FieldType.URL: "Many values are not web addresses",
    FieldType.IMAGES: "Many values do not look like images",
}
