"""Finds the option that a spreadsheet value stands for.

Three steps, and never a guess:
1. the same text, ignoring letter case and spacing
2. a match the user confirmed earlier
3. nothing: the user has to choose. A similar option is only a suggestion.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache

from app.schemas.listing_schema import option_key


@dataclass(frozen=True)
class MatchKey:
    """Identifies a spreadsheet value within one profile."""

    field_id: str
    parent_value: str  # for options that depend on another field, else empty
    value: str

    @classmethod
    def of(cls, field_id: str, parent_value: str, value: str) -> MatchKey:
        return cls(field_id, option_key(parent_value), option_key(value))


OptionMatches = Mapping[MatchKey, str]  # what the user chose earlier


@lru_cache(maxsize=512)
def _by_key(options: tuple[str, ...]) -> dict[str, str]:
    return {option_key(option): option for option in options}


def find_option(
    value: str, options: tuple[str, ...], key: MatchKey, matches: OptionMatches
) -> str | None:
    known = _by_key(options)
    if (option := known.get(option_key(value))) is not None:
        return option
    chosen = matches.get(key)
    # The profile may have changed since. An option that is gone no longer counts.
    return known.get(option_key(chosen)) if chosen is not None else None


def suggest_option(value: str, options: Sequence[str]) -> str | None:
    """A likely option, to show to the user. Never applied automatically.

    A wrong suggestion is worse than none, because it is one careless click away.
    "Like new" must not suggest "New", which would sell a used item as a new one.
    """
    words = _words(value)
    if not words:
        return None
    # Every word of the value is in the option: "Like new" is in "Used - Like New".
    complete = [option for option in options if words <= _words(option)]
    if len(complete) == 1:
        return complete[0]
    # The option is part of the value, no other option comes near it, and the extra
    # words do not turn it into its opposite: "Leather belt" contains "Belt".
    related = [option for option in options if words & _words(option)]
    if len(related) == 1 and _words(related[0]) <= words and not words & _NEGATIONS:
        return related[0]
    # A spelling mistake: "Traners" is "Trainers", but "Footwear" is not "Outerwear".
    key = option_key(value)
    close = [
        option
        for option in options
        if difflib.SequenceMatcher(None, key, option_key(option)).ratio() >= 0.85
        and key[0] == option_key(option)[0]  # "unwashable" is not "washable"
        and re.findall(r"\d+", key) == re.findall(r"\d+", option_key(option))
    ]
    return close[0] if len(close) == 1 else None


_NEGATIONS = {"not", "no", "non", "without", "never", "faux", "fake", "imitation"}


def _words(option: str) -> set[str]:
    return set(re.findall(r"\w+", option_key(option)))
