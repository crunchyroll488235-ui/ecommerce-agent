import sqlite3

import pytest
from pydantic import ValidationError

from app.database.repository import SettingsRepository
from app.services.settings_service import AppSettings, LogDetail, SettingsService, Theme


@pytest.fixture
def repository(database):
    return SettingsRepository(database)


def test_a_first_start_uses_the_defaults(repository):
    assert SettingsService(repository).current == AppSettings()


def test_changes_survive_a_restart(repository):
    SettingsService(repository).update(theme=Theme.DARK, log_retention_days=7)
    reloaded = SettingsService(repository).current
    assert reloaded.theme is Theme.DARK
    assert reloaded.log_retention_days == 7
    assert reloaded.log_detail is LogDetail.NORMAL


@pytest.mark.parametrize(
    "change", [{"theme": "pink"}, {"log_retention_days": 0}, {"no_such_setting": 1}]
)
def test_an_invalid_change_is_refused_and_nothing_is_saved(repository, change):
    service = SettingsService(repository)
    with pytest.raises(ValidationError):
        service.update(**change)
    assert service.current == AppSettings()
    assert repository.get_all() == {}


@pytest.mark.parametrize("damaged", ["not json", '"pink"', "null"])
def test_one_damaged_value_does_not_affect_the_others(repository, damaged, caplog):
    SettingsService(repository).update(theme=Theme.DARK, log_retention_days=7)
    repository.save({"theme": damaged})
    service = SettingsService(repository)
    assert service.current.theme is Theme.SYSTEM
    assert service.current.log_retention_days == 7
    assert "A saved setting was not valid" in caplog.text


def test_listeners_hear_about_real_changes_only(repository):
    service = SettingsService(repository)
    heard = []
    service.subscribe(heard.append)
    service.update(theme=Theme.DARK)
    service.update(theme=Theme.DARK)
    assert [settings.theme for settings in heard] == [Theme.DARK]


def test_reset_restores_defaults_and_leaves_other_stored_values(repository):
    service = SettingsService(repository)
    service.update(theme=Theme.DARK)
    repository.save({"window_geometry": "abc"})
    service.reset()
    assert SettingsService(repository).current == AppSettings()
    assert repository.get("window_geometry") == "abc"


def test_a_failed_save_does_not_change_the_current_settings(repository, monkeypatch):
    service = SettingsService(repository)

    def fail(_):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(repository, "save", fail)
    with pytest.raises(sqlite3.OperationalError):
        service.update(theme=Theme.DARK)
    assert service.current.theme is Theme.SYSTEM
