"""Settings, profiles and remembered matches in one file, for a backup or another computer.

Not in the file: products, history, sign-ins, and that you have read the rules of a
marketplace. Everybody has to confirm that for themselves.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import __version__
from app.data.column_mapper import MAPPING_JSON
from app.database.connection import Database
from app.database.migrations import back_up
from app.database.product_repository import MappingRepository
from app.database.profile_repository import RememberedMatch
from app.schemas.dropdown_mapper import MatchKey
from app.schemas.field_values import profile_problems
from app.schemas.listing_schema import ListingProfile
from app.services.profile_service import ProfileService, StoredProfile
from app.services.settings_service import AppSettings, SettingsService

log = logging.getLogger(__name__)

LARGEST_FILE = 20 * 1024 * 1024
_PERSONAL = {"tiktok_rules_read"}
_NOT_OURS = "This is not a settings file of Listing Agent."


class ConfigurationError(Exception):
    """A file cannot be used, explained for the user."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Choice(_Strict):
    field_id: str
    parent_value: str
    value: str
    shown_value: str
    option: str


class _Profile(_Strict):
    id: str = Field(min_length=1, max_length=100)
    profile: ListingProfile
    choices: tuple[_Choice, ...] = ()


class _Match(_Strict):
    name: str = Field(min_length=1, max_length=200)
    columns: tuple[str, ...]
    sources: dict[str, Any]
    profile_id: str


class Configuration(_Strict):
    app: Literal["Listing Agent"] = "Listing Agent"
    format: Literal[1] = 1
    version: str = __version__
    saved_at: datetime
    settings: dict[str, Any]
    profiles: tuple[_Profile, ...]
    matches: tuple[_Match, ...] = ()


@dataclass(frozen=True)
class Changes:
    """What loading a file would do. The user sees this first."""

    saved_at: datetime
    settings: list[str] = field(default_factory=list)  # names of AppSettings
    new_profiles: list[str] = field(default_factory=list)
    changed_profiles: list[str] = field(default_factory=list)
    new_matches: list[str] = field(default_factory=list)

    @property
    def nothing(self) -> bool:
        lists = (self.settings, self.new_profiles, self.changed_profiles, self.new_matches)
        return not any(lists)


class ConfigurationService:
    def __init__(
        self, database: Database, backups: Path, settings: SettingsService, profiles: ProfileService
    ) -> None:
        self._database = database
        self._backups = backups
        self._settings = settings
        self._profiles = profiles
        self._matches = MappingRepository(database)

    # --- Saving -----------------------------------------------------------

    def save(self, path: Path) -> Path:
        """Raises OSError."""
        text = self.current().model_dump_json(indent=2)
        path.write_text(text + "\n", encoding="utf-8")
        log.info("Settings and profiles saved to a file")
        return path

    def current(self) -> Configuration:
        return Configuration(
            saved_at=datetime.now(UTC),
            settings=self._settings.current.model_dump(mode="json", exclude=_PERSONAL),
            profiles=tuple(self._profile(stored) for stored in self._profiles.all()),
            matches=tuple(
                _Match(
                    name=match.name,
                    columns=match.columns,
                    sources=json.loads(match.sources),
                    profile_id=match.profile_id,
                )
                for match in self._matches.all()
            ),
        )

    def _profile(self, stored: StoredProfile) -> _Profile:
        choices = tuple(
            _Choice(
                field_id=match.key.field_id,
                parent_value=match.key.parent_value,
                value=match.key.value,
                shown_value=match.shown_value,
                option=match.option,
            )
            for match in self._profiles.all_remembered(stored.id)
        )
        return _Profile(id=stored.id, profile=stored.profile, choices=choices)

    # --- Loading ----------------------------------------------------------

    def read(self, path: Path) -> Configuration:
        """Checks everything before anything is changed. Raises ConfigurationError."""
        try:
            if path.stat().st_size > LARGEST_FILE:
                raise ConfigurationError(_NOT_OURS)
            content = json.loads(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ConfigurationError(f"The file could not be read.\n\n{error}") from error
        except ValueError as error:  # no text, or no JSON
            raise ConfigurationError(_NOT_OURS) from error
        if not isinstance(content, dict) or content.get("app") != "Listing Agent":
            raise ConfigurationError(_NOT_OURS)
        if content.get("format") != 1:
            raise ConfigurationError("This file comes from a newer version of the app.")
        try:
            result = Configuration.model_validate(content)
            AppSettings.model_validate(_known(result.settings))
            for match in result.matches:
                MAPPING_JSON.validate_python(match.sources)
        except ValidationError as error:
            first = error.errors()[0]
            place = " > ".join(str(part) for part in first["loc"])
            raise ConfigurationError(
                f"The file is damaged, so nothing was changed.\n\n{place}: {first['msg']}"
            ) from error
        for item in result.profiles:
            if problems := profile_problems(item.profile.name, item.profile.fields):
                raise ConfigurationError(f"“{item.profile.name}” cannot be used: {problems[0]}")
        return result

    def changes(self, new: Configuration) -> Changes:
        now = self.current()
        known = {item.id: item for item in now.profiles}
        target = self._where(new, now)
        settings = _known(new.settings)
        matches = {(m.name, m.columns, json.dumps(m.sources, sort_keys=True)) for m in now.matches}
        return Changes(
            saved_at=new.saved_at,
            settings=[key for key, value in settings.items() if now.settings[key] != value],
            new_profiles=[i.profile.name for i in new.profiles if target[i.id] not in known],
            changed_profiles=[
                known[target[item.id]].profile.name
                for item in new.profiles
                if (old := known.get(target[item.id]))
                and (old.profile != item.profile or not set(item.choices) <= set(old.choices))
            ],
            new_matches=[
                match.name
                for match in new.matches
                if (match.name, match.columns, json.dumps(match.sources, sort_keys=True))
                not in matches
            ],
        )

    def load(self, new: Configuration) -> str:
        """Raises sqlite3.Error or OSError. Returns the name of the copy that was made before.

        Nothing is deleted. Profiles that are not in the file stay as they are.
        """
        copy = back_up(self._database, self._backups, "before-loading-settings")
        now = self.current()
        target = self._where(new, now)
        taken = {item.id: item.profile.name for item in now.profiles}
        for item in new.profiles:
            profile_id = target[item.id]
            others = {name for key, name in taken.items() if key != profile_id}
            name = _free_name(item.profile.name, others)
            profile = item.profile.model_copy(update={"name": name})
            self._profiles.save(StoredProfile(profile_id, profile))
            self._profiles.remember(profile_id, [_remembered(choice) for choice in item.choices])
            taken[profile_id] = name
        for match in new.matches:
            if match.profile_id in target:
                sources = json.dumps(match.sources, ensure_ascii=False)
                self._matches.save(match.name, match.columns, sources, target[match.profile_id])
        self._settings.update(**_known(new.settings))
        log.info("Settings and profiles loaded from a file", extra={"context": {"copy": copy}})
        return copy

    @staticmethod
    def _where(new: Configuration, now: Configuration) -> dict[str, str]:
        """The profile of this computer that each one in the file stands for, or a new id."""
        ids = {item.id for item in now.profiles}
        names = {item.profile.name.casefold(): item.id for item in now.profiles}
        result = dict[str, str]()
        for item in new.profiles:
            same = names.get(item.profile.name.casefold())
            found = item.id if item.id in ids else same if same not in result.values() else None
            result[item.id] = found or item.id
        return result


def _known(settings: dict[str, Any]) -> dict[str, Any]:
    """Without settings that this version does not have, or that are personal."""
    names = AppSettings.model_fields.keys() - _PERSONAL
    return {key: value for key, value in settings.items() if key in names}


def _remembered(choice: _Choice) -> RememberedMatch:
    key = MatchKey(choice.field_id, choice.parent_value, choice.value)
    return RememberedMatch(key, choice.shown_value, choice.option)


def _free_name(name: str, taken: set[str]) -> str:
    lower = {other.casefold() for other in taken}
    candidate, number = name, 2
    while candidate.casefold() in lower:
        candidate, number = f"{name} ({number})", number + 1
    return candidate
