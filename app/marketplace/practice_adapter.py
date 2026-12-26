"""Two practice targets that run on this computer and send nothing."""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping
from enum import StrEnum
from urllib.parse import quote

from app.config import ASSETS_DIR
from app.marketplace.base_adapter import MarketplaceAdapter
from app.schemas.field_types import FieldType
from app.schemas.field_values import Value, as_choices
from app.schemas.listing_schema import Condition, ListingField, ListingProfile

FOLDER = ASSETS_DIR / "practice"


class PracticeShop(MarketplaceAdapter):
    """Builds its form from your listing profile, so your own products fit."""

    name = "Practice shop"
    is_practice = True
    save_buttons = ("Save listing",)
    success = "Listing saved"
    refusals = ("Please fill in",)

    def __init__(self, problem: str = "") -> None:
        self._problem = problem
        self._visits = itertools.count(1)

    def new_listing_address(self, profile: ListingProfile, values: Mapping[str, Value]) -> str:
        fields = []
        for field in profile.fields:
            data = field.model_dump(mode="json")
            if field.info.has_options and not field.all_options():
                # The profile does not know the options. A real page would, so make some up.
                data["options"] = ["Another option", *as_choices(values.get(field.id, []))]
            fields.append(data)
        page = quote(json.dumps({"fields": fields, "problem": self._problem}))
        # The number makes every address new. Otherwise the browser would not load it again.
        return f"{(FOLDER / 'shop.html').as_uri()}?visit={next(self._visits)}#{page}"


class Trouble(StrEnum):
    """The practice form can misbehave on purpose, to show what the agent does then."""

    NONE = "normal"
    SLOW = "slow"
    MISSING_OPTION = "missing-option"
    IGNORES_TYPING = "ignores-typing"
    NOTICE = "notice"
    FREEZES = "freezes"
    RELOADS = "reloads"
    FORGETS = "forgets"
    UNREACHABLE = "unreachable"
    SILENT = "silent"


# These happen only once, or twice, so that you can see how the agent recovers.
_ONLY_AT_FIRST = {
    Trouble.FREEZES: 1,
    Trouble.RELOADS: 1,
    Trouble.FORGETS: 1,
    Trouble.UNREACHABLE: 2,
}
_NOWHERE = "http://127.0.0.1:47391/new"  # this computer, where nobody answers


class PracticeForm(MarketplaceAdapter):
    """A fixed form with one invented product. It shows every kind of field."""

    name = "Practice form"
    is_practice = True
    save_buttons = ("Save draft",)
    success = "Draft saved"
    refusals = ("Please fill in",)

    def __init__(self, trouble: Trouble = Trouble.NONE) -> None:
        self._trouble = trouble
        self._visits = itertools.count(1)

    def new_listing_address(self, profile: ListingProfile, values: Mapping[str, Value]) -> str:
        visit, trouble = next(self._visits), self._trouble
        if visit > _ONLY_AT_FIRST.get(trouble, visit):
            trouble = Trouble.NONE
        if trouble is Trouble.UNREACHABLE:
            return _NOWHERE
        return f"{(FOLDER / 'form.html').as_uri()}?problem={trouble}&visit={visit}"


_IN_KITCHEN = Condition(field="category", values=("Kitchen",))

PRACTICE_PROFILE = ListingProfile(
    name="Practice form",
    fields=(
        ListingField(id="title", label="Title", required=True),
        ListingField(id="description", label="Description", type=FieldType.LONG_TEXT),
        ListingField(
            id="category",
            label="Category",
            type=FieldType.DROPDOWN,
            options=("Clothing", "Electronics", "Kitchen"),
        ),
        ListingField(
            id="material",
            label="Material",
            type=FieldType.DROPDOWN,
            options=("Ceramic", "Glass", "Stainless steel", "Wood"),
            show_when=_IN_KITCHEN,
        ),
        ListingField(
            id="capacity", label="Capacity in ml", type=FieldType.NUMBER, show_when=_IN_KITCHEN
        ),
        ListingField(id="brand", label="Brand", type=FieldType.DROPDOWN),
        ListingField(id="colours", label="Colours", type=FieldType.MULTI_SELECT),
        ListingField(
            id="condition",
            label="Condition",
            type=FieldType.RADIO,
            options=("New", "Used - Like New", "Used - Good"),
        ),
        ListingField(id="price", label="Price", type=FieldType.PRICE),
        ListingField(id="quantity", label="Quantity", type=FieldType.NUMBER),
        ListingField(id="available", label="Available from", type=FieldType.DATE),
        ListingField(id="dishwasher", label="Dishwasher safe", type=FieldType.CHECKBOX),
        ListingField(id="photos", label="Photos", type=FieldType.IMAGES),
        ListingField(id="manual", label="Manual", type=FieldType.FILES),
    ),
)

PRACTICE_PRODUCT: dict[str, Value] = {
    "title": "Stoneware mug, ocean blue, 350 ml",
    "description": "Hand-glazed stoneware mug in ocean blue.\nHolds 350 ml. Every piece is unique.",
    "category": "Kitchen",
    "material": "Ceramic",
    "capacity": "350",
    "brand": "Harbour & Pine",
    "colours": ["Blue", "White"],
    "condition": "New",
    "price": "14.50",
    "quantity": "24",
    "available": "2027-01-15",
    "dishwasher": "Yes",
    "photos": [str(FOLDER / "mug-front.jpg"), str(FOLDER / "mug-side.jpg")],
    "manual": [str(FOLDER / "manual.pdf")],
}
