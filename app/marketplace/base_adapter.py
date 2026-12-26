"""What the agent needs to know about a place where it lists products.

An adapter holds everything that is special about one marketplace: how to reach the form,
how its fields are recognised, what must never be worked around, and how to tell that a
listing was saved. The controller never asks which marketplace it is working with.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.automation.field_filler import UPLOADS, describe, fill
from app.automation.interaction_engine import InteractionEngine
from app.data.file_manager import PhotoRules
from app.schemas.field_types import FieldType
from app.schemas.field_values import Value
from app.schemas.listing_schema import ListingField, ListingProfile

Files = Mapping[str, Sequence[Path]]  # field id -> the files that are ready to upload


@dataclass(frozen=True)
class Entry:
    """One step of filling in the form."""

    text: str  # as the user reads it, such as "Enter Title"
    fill: Callable[[InteractionEngine, Files, bool], str]
    look: Callable[[InteractionEngine], str]  # only checks that the field can be found


class MarketplaceAdapter(ABC):
    name: str
    is_practice: bool = False
    saves_drafts: bool = False  # so nothing is listed yet when the agent is done
    save_buttons: tuple[str, ...]  # wordings of the one button that saves the listing
    save_is_at_top: bool = False  # of a long page, so look there first
    success: str = ""  # what the page says when it worked. Empty: ask the user
    refusals: tuple[str, ...] = ()  # how the page begins when it refuses a listing
    page_width: int = 0  # what the page needs to show everything, or 0 if it adapts
    photo_rules: PhotoRules | None = None

    @abstractmethod
    def new_listing_address(self, profile: ListingProfile, values: Mapping[str, Value]) -> str:
        """The address of an empty listing form."""

    def entries(self, profile: ListingProfile, values: Mapping[str, Value]) -> list[Entry]:
        """The steps for one product. Only fields that have a value are filled in."""
        return [
            generic_entry(target, value)
            for target in profile.fill_order()
            if (value := values.get(target.id))
        ]

    def obstacle(self, address: str, texts: Sequence[str]) -> str:
        """Why only a person can go on from this page, or nothing. The agent stops there."""
        return ""


def generic_entry(target: ListingField, value: Value) -> Entry:
    """A field that looks as fields usually do: a label with its control below."""

    def look(engine: InteractionEngine) -> str:
        if target.type is FieldType.RADIO:
            return engine.see_options(target.label)
        return engine.see_field(target.label)

    def enter(engine: InteractionEngine, files: Files, again: bool) -> str:
        if target.type in UPLOADS and not files.get(target.id):
            return "nothing to upload"
        return fill(engine, target, value, files, again=again)

    return Entry(describe(target), enter, look)
