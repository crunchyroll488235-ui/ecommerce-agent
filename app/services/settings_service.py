"""Loads, checks and saves the user's settings."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.automation.session import WhenStuck
from app.database.repository import SettingsRepository

log = logging.getLogger(__name__)


class Theme(StrEnum):
    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


class LogDetail(StrEnum):
    NORMAL = "normal"
    DETAILED = "detailed"


class AppSettings(BaseModel):
    """Every setting, its default and its allowed values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    theme: Theme = Theme.SYSTEM
    log_detail: LogDetail = LogDetail.NORMAL
    log_retention_days: int = Field(default=30, ge=1, le=365)

    # How the agent works through a session. They apply from the next session on.
    approve_each: bool = True
    when_stuck: WhenStuck = WhenStuck.ASK
    products_per_session: int = Field(default=0, ge=0, le=10_000)  # 0 means no limit
    pause_after: int = Field(default=0, ge=0, le=10_000)  # 0 means never
    seconds_between_products: int = Field(default=5, ge=0, le=3600)
    seconds_between_steps: float = Field(default=0, ge=0, le=60)
    technical_retries: int = Field(default=1, ge=0, le=5)

    # TikTok Shop. Set in Marketplace Settings, always by the user.
    tiktok_rules_read: bool = False
    tiktok_form_address: str = Field(default="", max_length=500)
    tiktok_saved_message: str = Field(default="", max_length=200)


MARKETPLACE_SETTINGS = "tiktok_"  # how their names begin

Listener = Callable[[AppSettings], None]


class SettingsService:
    def __init__(self, repository: SettingsRepository) -> None:
        self._repository = repository
        self._listeners: list[Listener] = []
        self._current = self._load()

    @property
    def current(self) -> AppSettings:
        return self._current

    def subscribe(self, listener: Listener) -> None:
        """Call `listener` with the new settings after every change."""
        self._listeners.append(listener)

    def update(self, **changes: Any) -> None:
        """Check, save, then announce. Raises ValidationError and saves nothing if invalid."""
        updated = AppSettings.model_validate({**self._current.model_dump(), **changes})
        if updated == self._current:
            return
        self._save(updated)

    def reset(self) -> None:
        """Everything on the Settings screen. What belongs to a marketplace stays."""
        kept = {
            key: value
            for key, value in self._current.model_dump().items()
            if key.startswith(MARKETPLACE_SETTINGS)
        }
        self._save(AppSettings.model_validate(kept))

    def _save(self, updated: AppSettings) -> None:
        values = updated.model_dump(mode="json")
        self._repository.save({key: json.dumps(value) for key, value in values.items()})
        self._current = updated
        log.info("Settings saved", extra={"context": values})
        for listener in self._listeners:
            listener(updated)

    def _load(self) -> AppSettings:
        """Read saved settings. A damaged value falls back to its default, and is logged."""
        stored = self._repository.get_all()
        valid: dict[str, Any] = {}
        for key in AppSettings.model_fields.keys() & stored.keys():
            try:
                value = json.loads(stored[key])
                AppSettings.model_validate({key: value})
            except (json.JSONDecodeError, ValidationError):
                log.warning(
                    "A saved setting was not valid, so its default is used",
                    extra={"context": {"setting": key, "stored": stored[key]}},
                )
            else:
                valid[key] = value
        return AppSettings.model_validate(valid)
