"""TikTok Shop, United States: the "Add new product" page of Seller Center.

Everything here comes from TikTok's public guide "How to Add Products to Your Shop"
(Seller University, updated 13 November 2026) and its screenshots. What the guide does not
show is not guessed. There, the agent stops and asks:
- the message after saving a draft (the user can enter it in Marketplace Settings),
- how sign-in and security pages look (some general signs are known, and all of them stop
  the agent).

The agent only saves drafts. "Submit for review" stays with the user.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial
from urllib.parse import urlsplit

from app.automation.interaction_engine import InteractionEngine, NeedsUser
from app.automation.visual_recognition import NEXT_BOX, Shape, plain
from app.config import ASSETS_DIR
from app.data.file_manager import PhotoRules
from app.marketplace.base_adapter import Entry, Files, MarketplaceAdapter, generic_entry
from app.schemas.field_values import Value, as_text
from app.schemas.listing_schema import ListingField, ListingProfile

# The fields of the TikTok profile, and the labels they have on the page.
LABELS = {
    "images": "Images",
    "title": "Product name",
    "category": "Category",
    "brand": "Brand",
    "description": "Description",
    "price": "Retail price",
    "list_price": "List price",
    "quantity": "Stock",
    "sku": "Seller SKU",
    "identifier": "Product identifier code",
    "carcinogens": "CA Prop 65: Carcinogens",
    "reproductive": "CA Prop 65: Repro. Chems",
    "dangerous": "Dangerous Goods or Hazardous Materials",
    "package_weight": "Package weight",
}
SIZES = {"package_length": "Length", "package_width": "Width", "package_height": "Height"}
# A profile without these is not meant for this form.
NEEDED = ("images", "title", "category", "price", "quantity", "package_weight")

# Labels in the main column, from top to bottom. A field below the next label is not ours.
_MAIN = ("Images", "Product name", "Category", "Brand", "Attributes", "Price & Stock")

_ASKS_FOR_PERSON = {
    "TikTok asks you to sign in. Please do that in the browser, then try again.": (
        "log in",
        "login",
        "sign in",
        "sign up",
        "scan qr code",
    ),
    "TikTok shows a security check. Please complete it yourself, then try again.": (
        "verify to continue",
        "verify you are human",
        "verify that you",
        "verify it",
        "security check",
        "security verification",
        "drag the slider",
        "drag the puzzle",
        "enter verification code",
        "enter the verification code",
        "captcha",
        "unusual activity",
    ),
    "TikTok limits what you can do right now. Please read the page before you go on.": (
        "too many attempts",
        "too many requests",
        "maximum number of attempts",
        "please try again later",
        "access denied",
        "account suspended",
        "your account has been",
        "your account is",
    ),
}


class TikTokShop(MarketplaceAdapter):
    name = "TikTok Shop US, drafts"
    saves_drafts = True
    save_buttons = ("Save as a draft", "Save as draft")
    refusals = ("Enter the",)  # in red below a field that is missing, like "Enter the price"
    save_is_at_top = True
    page_width = 1140
    photo_rules = PhotoRules(
        most=9, smallest_side=600, largest_mb=10, endings=(".jpg", ".jpeg", ".png")
    )

    def __init__(self, form_address: str, success: str = "") -> None:
        """`form_address` is the page that the user opened and chose as the listing form."""
        self._address = form_address
        self.success = success

    def new_listing_address(self, profile: ListingProfile, values: Mapping[str, Value]) -> str:
        return self._address

    @staticmethod
    def fits(profile: ListingProfile) -> bool:
        return all(profile.field(field_id) for field_id in NEEDED)

    # --- Filling in the form ----------------------------------------------

    def entries(self, profile: ListingProfile, values: Mapping[str, Value]) -> list[Entry]:
        entries: list[Entry] = []
        for target in profile.fill_order():
            value = values.get(target.id)
            if not value:
                continue
            if target.id not in SIZES:
                entries.append(self._entry(target, value))
            elif target.id == next(key for key in values if key in SIZES and values[key]):
                entries.append(_size_entry(values))
        return entries

    def _entry(self, target: ListingField, value: Value) -> Entry:
        label, text = LABELS.get(target.id, target.label), as_text(value)
        match target.id:
            case "images":
                return Entry(
                    "Upload Images",
                    lambda engine, files, again: engine.upload_to_tiles(
                        "Upload main image",
                        "Upload image",
                        "Local file",
                        files[target.id],
                        again=again,
                    ),
                    lambda engine: engine.see_tile("Upload main image", "Upload image"),
                )
            case "category":
                return Entry(
                    "Choose Category",
                    lambda engine, files, again: _choose_category(engine, text),
                    lambda engine: engine.see_field(label, _line_of(label)),
                )
            case "brand":
                return Entry(
                    "Choose Brand",
                    lambda engine, files, again: engine.choose(
                        label, text, shape=_line_of(label), again=again
                    ),
                    lambda engine: engine.see_field(label, _line_of(label)),
                )
            case "carcinogens" | "reproductive" | "dangerous":
                return Entry(
                    f"Choose {label}",
                    lambda engine, files, again: engine.choose_radio(label, text),
                    lambda engine: engine.see_options(label),
                )
        if target.id not in LABELS:  # an attribute that the user added to the profile
            return generic_entry(target, value)
        shape = {
            "title": _line_of(label),
            "description": Shape(reach=640, tall=True, not_past=("Price & Stock",)),
            "package_weight": NEXT_BOX,
            "identifier": Shape(reach=60, number=1),  # the first box is the kind of code
        }.get(target.id, Shape(reach=60))
        enter = partial(
            _enter_text,
            label,
            text,
            shape,
            lines=target.id == "description",
            unit="Pound (lb)" if target.id == "package_weight" else "",
        )
        return Entry(f"Enter {label}", enter, lambda engine: engine.see_field(label, shape))

    # --- Where the agent must stop ----------------------------------------

    def obstacle(self, address: str, texts: Sequence[str]) -> str:
        now, form = urlsplit(address), urlsplit(self._address)
        sign_in, *_ = _ASKS_FOR_PERSON
        if any(word in now.path.lower() for word in ("login", "signin", "sign-in", "register")):
            return sign_in
        for text in map(plain, texts):
            for message, signs in _ASKS_FOR_PERSON.items():
                if len(text) <= 90 and any(text.startswith(sign) for sign in signs):
                    return message
        if now.hostname != form.hostname:
            return "The browser is not on the listing page any more. Please go back to it."
        return ""


class TikTokCopy(TikTokShop):
    """The practice copy of that page, on this computer."""

    name = "TikTok practice copy"
    is_practice = True

    def __init__(self, options: str = "") -> None:
        page = (ASSETS_DIR / "practice" / "seller_form.html").as_uri()
        super().__init__(f"{page}?{options}", success="Practice draft saved")
        self._visits = 0

    def new_listing_address(self, profile: ListingProfile, values: Mapping[str, Value]) -> str:
        self._visits += 1  # a new address each time, or the browser would not load it again
        return f"{self._address}&visit={self._visits}"


def _line_of(label: str) -> Shape:
    """Suggestions can stand between these labels and their field."""
    return Shape(reach=250, full_width=True, not_past=tuple(x for x in _MAIN if x != label))


def _choose_category(engine: InteractionEngine, text: str) -> str:
    path = [part.strip() for part in text.split(">") if part.strip()]
    if len(path) < 2:
        raise NeedsUser(
            f"“{text}” is not a complete category. Write every level as TikTok shows them, "
            "for example “Level 1 > Level 2 > Level 3”."
        )
    return engine.choose_path("Category", path, shape=_line_of("Category"))


def _enter_text(
    label: str,
    text: str,
    shape: Shape,
    engine: InteractionEngine,
    files: Files,
    again: bool,
    *,
    lines: bool,
    unit: str,
) -> str:
    return engine.fill_text(label, text, lines=lines, shape=shape, unit=unit)


def _size_entry(values: Mapping[str, Value]) -> Entry:
    """Three boxes in one row. They are filled in together, because they are told apart
    by what they say while they are empty."""
    sizes = {name: as_text(values.get(field_id, "")) for field_id, name in SIZES.items()}
    label = "Package Dimensions"
    return Entry(
        f"Enter {label}",
        lambda engine, files, again: engine.fill_row(label, sizes, "inch"),
        lambda engine: engine.see_field(label),
    )
