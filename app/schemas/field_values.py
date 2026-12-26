"""Checks and cleans the value of one field, following its type and rules."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from app.data.values import (
    InvalidValue,
    check_file,
    check_image,
    check_url,
    is_placeholder,
    is_spreadsheet_error,
    parse_date,
    parse_decimal,
    parse_price,
    parse_whole_number,
    parse_yes_no,
    split_files,
    split_images,
)
from app.schemas.dropdown_mapper import MatchKey, OptionMatches, find_option
from app.schemas.field_types import FieldType
from app.schemas.listing_schema import ListingField, find_problems

# One text, several texts (images, choices), or named texts (attributes).
Value = str | list[str] | dict[str, str]

Cell = tuple[str, str]  # column name and its text


@dataclass
class Checked:
    """`errors` and `warnings` continue a sentence that starts with the field name."""

    value: Value
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)  # not one of the options


@dataclass(frozen=True)
class Context:
    folder: Path  # where the spreadsheet is, for relative file names
    options: tuple[str, ...] = ()  # the options that apply to this product
    parent_value: str = ""
    matches: OptionMatches = field(default_factory=dict)


def check_value(target: ListingField, cells: Sequence[Cell], context: Context) -> Checked:
    """`cells` holds at least one text, and no empty ones."""
    raw = "\n".join(text for _, text in cells)
    for _, text in cells:
        if is_spreadsheet_error(text):
            return Checked(raw, errors=[f"is a spreadsheet error: “{text}”"])
        if text.startswith("=") and len(text) > 1:
            return Checked(raw, errors=[f"is a formula without a result: “{text}”"])
    if target.type is not FieldType.ATTRIBUTES and is_placeholder(raw):
        # Some forms really offer "N/A" as an option.
        key = MatchKey.of(target.id, context.parent_value, raw)
        if find_option(raw, context.options, key, context.matches) is None:
            message = [f"is only a placeholder: “{raw}”"]
            if target.required:
                return Checked(raw, errors=message)
            return Checked(raw, warnings=message)
    return _CHECKS[target.type](target, cells, raw, context)


def as_text(value: Value) -> str:
    """For showing a value on screen."""
    if isinstance(value, dict):
        return "\n".join(f"{name}: {text}" for name, text in value.items())
    return value if isinstance(value, str) else "\n".join(value)


def as_choices(value: Value) -> list[str]:
    """For conditions: every text that a field currently holds."""
    if isinstance(value, dict):
        return list(value.values())
    return [value] if isinstance(value, str) else value


def profile_problems(name: str, fields: Iterable[ListingField]) -> list[str]:
    """Everything that is wrong with a profile, including defaults that break its own rules."""
    fields = tuple(fields)
    problems = find_problems(name, fields)
    for target in fields:
        if target.default and target.info.can_be_fixed:
            context = Context(Path(), target.all_options())
            result = check_value(target, [("", target.default)], context)
            problems += [f"The default of “{target.label}” {error}." for error in result.errors]
            problems += [
                f"The default of “{target.label}” is “{value}”, which is not one of its options."
                for value in result.unmatched
            ]
    return problems


# --- One function per type ------------------------------------------------

_Check = Callable[[ListingField, Sequence[Cell], str, Context], Checked]


def _text(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
    # A one-line field cannot hold line breaks. Only the spacing changes, never the words.
    text = " ".join(raw.split()) if target.type is FieldType.TEXT else raw
    errors = []
    low, high = target.rules.min_length, target.rules.max_length
    if high is not None and len(text) > high:
        errors.append(f"has {len(text):,} characters. The limit is {high:,}")
    if low is not None and len(text) < low:
        errors.append(f"has {len(text):,} characters. At least {low:,} are needed")
    return Checked(text, errors)


def _parsed(
    parse: Callable[[str], Decimal | int],
) -> _Check:
    def check(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
        try:
            number = parse(raw)
        except InvalidValue as error:
            return Checked(raw, [str(error)])
        result = Checked(format(number, "f") if isinstance(number, Decimal) else str(number))
        rules = target.rules
        if rules.minimum is not None and number < rules.minimum:
            result.errors.append(f"is {result.value}. The lowest allowed value is {rules.minimum}")
        if rules.maximum is not None and number > rules.maximum:
            result.errors.append(f"is {result.value}. The highest allowed value is {rules.maximum}")
        if rules.warn_if_zero and number == 0:
            result.warnings.append("is 0")
        return result

    return check


def _simple(parse: Callable[[str], str]) -> _Check:
    def check(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
        try:
            return Checked(parse(raw))
        except InvalidValue as error:
            return Checked(raw, [str(error)])

    return check


def _link(text: str) -> str:
    check_url(text)
    return text


def _one_option(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
    option, result = _match(target, raw, context), Checked(raw)
    if option is not None:
        result.value = option
    elif target.allow_custom:
        result.warnings.append(f"is not in the list and is used as a custom value: “{raw}”")
    elif context.options:
        result.unmatched.append(raw)
    # Without a list there is nothing to compare with. The agent reads the real
    # options from the page, from Phase 4, and stops if the value is not there.
    return result


def _several_options(
    target: ListingField, cells: Sequence[Cell], raw: str, context: Context
) -> Checked:
    if (whole := _match(target, raw, context)) is not None:
        return Checked([whole])  # one option can contain a comma itself
    parts = re.split(r"[|;\n]", raw)
    if len(parts) == 1:
        parts = raw.split(",")
    result, chosen = Checked([]), []
    for part in filter(None, map(str.strip, parts)):
        option = _match(target, part, context)
        if option is None and context.options:
            if target.allow_custom:
                result.warnings.append(f"has a custom value that is not in the list: “{part}”")
            else:
                result.unmatched.append(part)
        chosen.append(option or part)
    result.value = list(dict.fromkeys(chosen))
    _limit_items(target, len(result.value), result)
    return result


def _match(target: ListingField, text: str, context: Context) -> str | None:
    key = MatchKey.of(target.id, context.parent_value, text)
    return find_option(text, context.options, key, context.matches)


def _images(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
    return _each(target, split_images(raw), lambda item: check_image(item, context.folder))


def _files(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
    allowed = target.rules.file_types
    return _each(target, split_files(raw), lambda item: check_file(item, context.folder, allowed))


def _each(target: ListingField, items: list[str], check: Callable[[str], None]) -> Checked:
    result = Checked(items)
    for number, item in enumerate(items, start=1):
        try:
            check(item)
        except InvalidValue as error:
            result.errors.append(f"number {number} {error}")
    _limit_items(target, len(items), result)
    return result


def _attributes(target: ListingField, cells: Sequence[Cell], raw: str, context: Context) -> Checked:
    # A placeholder says nothing about the product, so it is not an attribute.
    pairs = {name: text for name, text in cells if not is_placeholder(text)}
    result = Checked(pairs)
    _limit_items(target, len(pairs), result)
    return result


def _limit_items(target: ListingField, number: int, result: Checked) -> None:
    limit = target.rules.max_items
    if limit is not None and number > limit:
        result.errors.append(f"has {number} values. The limit is {limit}")


_CHECKS: dict[FieldType, _Check] = {
    FieldType.TEXT: _text,
    FieldType.LONG_TEXT: _text,
    FieldType.NUMBER: _parsed(parse_whole_number),
    FieldType.DECIMAL: _parsed(parse_decimal),
    FieldType.PRICE: _parsed(parse_price),
    FieldType.URL: _simple(_link),
    FieldType.DATE: _simple(parse_date),
    FieldType.CHECKBOX: _simple(parse_yes_no),
    FieldType.DROPDOWN: _one_option,
    FieldType.RADIO: _one_option,
    FieldType.MULTI_SELECT: _several_options,
    FieldType.IMAGES: _images,
    FieldType.FILES: _files,
    FieldType.ATTRIBUTES: _attributes,
}
