"""Loads, saves and copies listing profiles, and remembers dropdown choices."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from app.database.profile_repository import ProfileRepository, RememberedMatch
from app.schemas.dropdown_mapper import MatchKey, OptionMatches
from app.schemas.field_values import profile_problems
from app.schemas.listing_schema import ListingProfile
from app.schemas.starter_profiles import GENERAL_ID, STARTER_MATCHES, STARTERS

log = logging.getLogger(__name__)


class ProfileError(Exception):
    """A change to the profiles is not possible, explained for the user."""


@dataclass(frozen=True)
class StoredProfile:
    id: str
    profile: ListingProfile


class ProfileService:
    def __init__(self, repository: ProfileRepository) -> None:
        self._repository = repository
        starters = {key: (item.name, item.model_dump_json()) for key, item in STARTERS.items()}
        matches = [
            RememberedMatch(MatchKey.of("condition", "", value), value, option)
            for value, option in STARTER_MATCHES.items()
        ]
        for key in repository.add_starters(starters, GENERAL_ID):
            condition = STARTERS[key].field("condition")
            if condition and condition.options:
                repository.remember(key, matches)

    def all(self) -> list[StoredProfile]:
        """In alphabetical order. There is always at least one."""
        return [
            StoredProfile(row.id, ListingProfile.model_validate_json(row.definition))
            for row in self._repository.all()
        ]

    def get(self, profile_id: str | None) -> StoredProfile | None:
        return next((item for item in self.all() if item.id == profile_id), None)

    def for_next_import(self) -> StoredProfile:
        """The one used last, else the general one, else the first."""
        stored = {item.id: item for item in self.all()}
        for candidate in (self._repository.last_used(), GENERAL_ID):
            if candidate in stored:
                return stored[candidate]
        return next(iter(stored.values()))

    def save(self, stored: StoredProfile) -> None:
        name = stored.profile.name
        if problems := profile_problems(name, stored.profile.fields):
            raise ProfileError("\n".join(problems))
        try:
            self._repository.save(stored.id, name, stored.profile.model_dump_json())
        except sqlite3.IntegrityError as error:
            raise ProfileError(f"There is already a profile called “{name}”.") from error
        log.info("Saved a listing profile", extra={"context": {"name": name}})

    def copy(self, original: StoredProfile, name: str) -> StoredProfile:
        """A new profile with the same fields and the same remembered choices."""
        profile = ListingProfile(name=name, fields=original.profile.fields)
        stored = StoredProfile(uuid.uuid4().hex, profile)
        self.save(stored)
        self._repository.remember(stored.id, self._repository.matches(original.id))
        return stored

    def delete(self, profile_id: str) -> None:
        if len(self._repository.all()) == 1:
            raise ProfileError("This is the only profile, so it cannot be deleted.")
        self._repository.delete(profile_id)
        log.info("Deleted a listing profile", extra={"context": {"id": profile_id}})

    # --- Remembered dropdown choices --------------------------------------

    def matches(self, profile_id: str) -> OptionMatches:
        return {match.key: match.option for match in self._repository.matches(profile_id)}

    def remembered(self, profile_id: str, field_id: str) -> list[RememberedMatch]:
        matches = self._repository.matches(profile_id)
        return [match for match in matches if match.key.field_id == field_id]

    def all_remembered(self, profile_id: str) -> list[RememberedMatch]:
        return self._repository.matches(profile_id)

    def remember(self, profile_id: str, matches: Iterable[RememberedMatch]) -> None:
        self._repository.remember(profile_id, matches)

    def forget(self, profile_id: str, key: MatchKey) -> None:
        self._repository.forget(profile_id, key)
