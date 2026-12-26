"""Chooses the right action for each type of field."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from app.automation.interaction_engine import InteractionEngine
from app.schemas.field_types import FieldType
from app.schemas.field_values import Value, as_choices, as_text
from app.schemas.listing_schema import ListingField

UPLOADS = (FieldType.IMAGES, FieldType.FILES)


def fill(
    engine: InteractionEngine,
    target: ListingField,
    value: Value,
    files: Mapping[str, Sequence[Path]],
    *,
    again: bool,
) -> str:
    """Returns how the result was verified. `again` means that an earlier try was cut short."""
    label, kind = target.label, target.type
    if kind is FieldType.DROPDOWN:
        return engine.choose(label, as_text(value), own_words=target.allow_custom, again=again)
    if kind is FieldType.MULTI_SELECT:
        return engine.choose_several(label, as_choices(value))
    if kind is FieldType.RADIO:
        return engine.choose_radio(label, as_text(value))
    if kind is FieldType.CHECKBOX:
        return engine.set_checkbox(label, as_text(value) == "Yes")
    if kind in UPLOADS:
        return engine.upload(label, files[target.id], again=again)
    if isinstance(value, dict):
        return engine.fill_pairs(label, value, again=again)
    return engine.fill_text(label, as_text(value), lines=kind is FieldType.LONG_TEXT)


def describe(target: ListingField) -> str:
    """The step as the user reads it, such as "Choose Category"."""
    if target.type in UPLOADS:
        return f"Upload {target.label}"
    if target.type is FieldType.CHECKBOX:
        return f"Set {target.label}"
    return f"{'Choose' if target.info.has_options else 'Enter'} {target.label}"


def file_names(value: Value) -> list[str]:
    """The photos or files of a product. Older imports stored them as lines of text."""
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    return as_choices(value)
