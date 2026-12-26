"""The kinds of field a listing form can have.

`TYPES` describes each kind once: its name on screen and which settings make
sense for it. The profile editor is built from this table, and `field_values.py`
holds the matching check. Adding a type means adding one entry in each place.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class FieldType(StrEnum):
    TEXT = "text"
    LONG_TEXT = "long_text"
    NUMBER = "number"
    DECIMAL = "decimal"
    PRICE = "price"
    URL = "url"
    DATE = "date"
    DROPDOWN = "dropdown"
    MULTI_SELECT = "multi_select"
    CHECKBOX = "checkbox"
    RADIO = "radio"
    IMAGES = "images"
    FILES = "files"
    ATTRIBUTES = "attributes"


@dataclass(frozen=True)
class TypeInfo:
    label: str
    description: str
    has_options: bool = False
    takes_many_columns: bool = False
    can_be_fixed: bool = True  # one value for every product, or a default, makes sense
    rules: tuple[str, ...] = ()  # names of the settings in `Rules` that apply


TYPES: dict[FieldType, TypeInfo] = {
    FieldType.TEXT: TypeInfo("Text", "One line of text", rules=("min_length", "max_length")),
    FieldType.LONG_TEXT: TypeInfo(
        "Long text", "Text that can have several lines", rules=("min_length", "max_length")
    ),
    FieldType.NUMBER: TypeInfo(
        "Whole number", "For example 12", rules=("minimum", "maximum", "warn_if_zero")
    ),
    FieldType.DECIMAL: TypeInfo("Decimal number", "For example 0.25", rules=("minimum", "maximum")),
    FieldType.PRICE: TypeInfo(
        "Price", "More than 0, with at most two decimals", rules=("minimum", "maximum")
    ),
    FieldType.URL: TypeInfo("Web link", "Starts with http:// or https://"),
    FieldType.DATE: TypeInfo("Date", "Stored as year-month-day"),
    FieldType.DROPDOWN: TypeInfo("Dropdown", "One option from a list", has_options=True),
    FieldType.MULTI_SELECT: TypeInfo(
        "Dropdown, several choices",
        "Several options from a list. Separate them with commas in the spreadsheet",
        has_options=True,
        rules=("max_items",),
    ),
    FieldType.CHECKBOX: TypeInfo("Checkbox", "Yes or no"),
    FieldType.RADIO: TypeInfo("Radio buttons", "One option from a short list", has_options=True),
    FieldType.IMAGES: TypeInfo(
        "Images",
        "Image files or links, from one or more columns",
        takes_many_columns=True,
        can_be_fixed=False,
        rules=("max_items",),
    ),
    FieldType.FILES: TypeInfo(
        "Files",
        "Documents or other files, from one or more columns",
        takes_many_columns=True,
        can_be_fixed=False,
        rules=("max_items", "file_types"),
    ),
    FieldType.ATTRIBUTES: TypeInfo(
        "Extra attributes",
        "Pairs such as “Colour: Navy”, made from column names and their values",
        takes_many_columns=True,
        can_be_fixed=False,
        rules=("max_items",),
    ),
}

CHECKBOX_OPTIONS = ("Yes", "No")
