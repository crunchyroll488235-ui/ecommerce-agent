"""Describes a listing form as data.

A `ListingProfile` is a list of fields. Each `ListingField` says what kind of
value it takes, when it is needed, and how it depends on other fields. Nothing
else in the app contains the name of a marketplace field.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.field_types import CHECKBOX_OPTIONS, TYPES, FieldType, TypeInfo
from app.utils.text import without_accents

# Products need a name everywhere in the app, so every profile keeps this field.
TITLE_ID = "title"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Rules(_Model):
    """Limits. Which ones apply depends on the field type, see TYPES."""

    min_length: int | None = Field(default=None, ge=1)
    max_length: int | None = Field(default=None, ge=1)
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    max_items: int | None = Field(default=None, ge=1)
    warn_if_zero: bool = False
    file_types: tuple[str, ...] = ()  # such as ".pdf"; empty allows every type


class Condition(_Model):
    """True when another field has one of these values. No values means any value."""

    field: str
    values: tuple[str, ...] = ()


class DependentOptions(_Model):
    """The options change with another field: Category decides the Subcategories."""

    field: str
    options: dict[str, tuple[str, ...]]


class ListingField(_Model):
    id: str
    label: str
    type: FieldType = FieldType.TEXT
    required: bool = False
    required_when: Condition | None = None
    show_when: Condition | None = None
    default: str = ""  # used when the spreadsheet has no value
    options: tuple[str, ...] = ()
    options_by: DependentOptions | None = None  # replaces `options`
    allow_custom: bool = False  # also accept values that are not in the list
    rules: Rules = Rules()
    names: tuple[str, ...] = ()  # column names that clearly mean this field
    maybe_names: tuple[str, ...] = ()  # column names that only might
    hint: str = ""  # shown while no column is matched

    @property
    def info(self) -> TypeInfo:
        return TYPES[self.type]

    @property
    def parents(self) -> set[str]:
        """The fields that must be filled in before this one."""
        links = (self.required_when, self.show_when, self.options_by)
        return {link.field for link in links if link}

    def all_options(self) -> tuple[str, ...]:
        """Every option this field can have, whatever the other fields say."""
        if self.type is FieldType.CHECKBOX:
            return CHECKBOX_OPTIONS
        if not self.info.has_options:
            return ()
        if self.options_by is None:
            return self.options
        merged = (option for options in self.options_by.options.values() for option in options)
        return tuple(dict.fromkeys(merged))

    def options_for(self, parent_values: Iterable[str]) -> tuple[str, ...]:
        """The options that apply, given what the field they depend on contains."""
        if self.options_by is None:
            return self.all_options()
        chosen = {option_key(value) for value in parent_values}
        found = (
            option
            for parent, options in self.options_by.options.items()
            if option_key(parent) in chosen
            for option in options
        )
        return tuple(dict.fromkeys(found))


class ListingProfile(_Model):
    name: str
    fields: tuple[ListingField, ...]

    @model_validator(mode="after")
    def _check(self) -> ListingProfile:
        if problems := find_problems(self.name, self.fields):
            raise ValueError("\n".join(problems))
        return self

    def field(self, field_id: str) -> ListingField | None:
        return next((field for field in self.fields if field.id == field_id), None)

    def fill_order(self) -> tuple[ListingField, ...]:
        """Parents before the fields that depend on them, otherwise in form order."""
        by_id = {field.id: field for field in self.fields}
        ordered: dict[str, ListingField] = {}

        def visit(field: ListingField) -> None:
            if field.id in ordered:
                return
            for parent in by_id:  # not `field.parents`: a set has no fixed order
                if parent in field.parents:
                    visit(by_id[parent])
            ordered[field.id] = field

        for field in self.fields:
            visit(field)
        return tuple(ordered.values())


def find_problems(name: str, fields: Iterable[ListingField]) -> list[str]:
    """Everything that makes a profile unusable, in words for the person editing it."""
    fields = tuple(fields)
    by_id = {field.id: field for field in fields}
    problems = []
    if not name.strip():
        problems.append("Give the profile a name.")
    if TITLE_ID not in by_id:
        problems.append("A profile needs a Title field.")
    if len(by_id) < len(fields):
        problems.append("Two fields have the same id.")
    seen: set[str] = set()
    for field in fields:
        label = " ".join(field.label.split()).casefold()
        if not label:
            problems.append("Every field needs a name.")
        elif label in seen:
            problems.append(f"There are two fields called “{field.label}”.")
        seen.add(label)
        problems += _field_problems(field, by_id)
    if circle := _find_circle(by_id):
        problems.append(f"These fields depend on each other in a circle: {circle}.")
    return problems


def _field_problems(field: ListingField, by_id: Mapping[str, ListingField]) -> list[str]:
    problems = []
    label = f"“{field.label}”"
    if field.id == TITLE_ID and (field.type is not FieldType.TEXT or field.show_when):
        problems.append("The Title must stay a text field that every product has.")
    for condition in (field.show_when, field.required_when):
        if condition is None:
            continue
        parent = by_id.get(condition.field)
        if parent is None:
            problems.append(f"{label} depends on a field that does not exist.")
            continue
        known = {option_key(option) for option in parent.all_options()}
        if known and not parent.allow_custom:
            problems += [
                f"{label} depends on “{value}”, which is not an option of “{parent.label}”."
                for value in condition.values
                if option_key(value) not in known
            ]
    if field.options_by:
        parent = by_id.get(field.options_by.field)
        if parent is None:
            problems.append(f"{label} takes its options from a field that does not exist.")
        elif not parent.all_options():
            problems.append(f"{label} takes its options from “{parent.label}”, which has none.")
        else:
            known = {option_key(option) for option in parent.all_options()}
            problems += [
                f"{label} has options for “{value}”, which is not an option of “{parent.label}”."
                for value in field.options_by.options
                if option_key(value) not in known
            ]
    lists = field.options_by.options.values() if field.options_by else (field.options,)
    for options in lists:
        used: dict[str, str] = {}
        for option in options:
            key = option_key(option)
            if key in used:
                problems.append(f"{label} has the option “{option}” twice.")
            used[key] = option
    rules = field.rules
    for low, high in ((rules.min_length, rules.max_length), (rules.minimum, rules.maximum)):
        if low is not None and high is not None and low > high:
            problems.append(f"In {label}, the lowest allowed value is above the highest.")
    return problems


def _find_circle(by_id: Mapping[str, ListingField]) -> str:
    """The labels of fields that depend on each other in a circle, or nothing."""

    def walk(field_id: str, path: tuple[str, ...]) -> tuple[str, ...]:
        if field_id in path:
            return (*path[path.index(field_id) :], field_id)
        for parent in sorted(by_id[field_id].parents & by_id.keys()):
            if circle := walk(parent, (*path, field_id)):
                return circle
        return ()

    for field_id in by_id:
        if circle := walk(field_id, ()):
            return ", ".join(by_id[item].label for item in dict.fromkeys(circle))
    return ""


def option_key(text: str) -> str:
    """Options that differ only in letter case, spaces or joining marks are the same.

    "T-Shirt" equals "t shirt". Signs that carry meaning stay: "-2.5" is not "2.5",
    and "50+" is not "50".
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.sub(r"(?<=\w)\s*[-\u2013\u2014_/,]\s*(?=[^\W\d])", " ", text).split())


def new_field_id(label: str, used: Iterable[str]) -> str:
    """A stable id made from the first name of a field. Renaming does not change it."""
    base = "_".join(re.findall(r"[a-z0-9]+", without_accents(label))) or "field"
    taken = set(used)
    number, candidate = 2, base
    while candidate in taken:
        candidate, number = f"{base}_{number}", number + 1
    return candidate
