"""Settings and profiles in a file: complete, checked first, and nothing gets lost."""

import json
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from app.database.connection import Database
from app.database.migrations import migrate
from app.database.product_repository import MappingRepository
from app.database.profile_repository import ProfileRepository, RememberedMatch
from app.database.repository import SettingsRepository
from app.schemas.dropdown_mapper import MatchKey
from app.schemas.listing_schema import ListingField, ListingProfile
from app.services.configuration_service import ConfigurationError, ConfigurationService
from app.services.profile_service import ProfileService, StoredProfile
from app.services.settings_service import SettingsService, Theme
from app.ui import files, settings_page


@pytest.fixture
def computer(tmp_path):
    """Everything about settings on one computer. Call it twice to have two of them."""

    def _computer(name):
        folder = tmp_path / name
        folder.mkdir()
        database = Database(folder / "app.db")
        migrate(database, folder)
        settings = SettingsService(SettingsRepository(database))
        profiles = ProfileService(ProfileRepository(database))
        service = ConfigurationService(database, folder, settings, profiles)
        matches = MappingRepository(database)
        return SimpleNamespace(
            folder=folder, settings=settings, profiles=profiles, service=service, matches=matches
        )

    return _computer


def profile(name, *labels):
    fields = [ListingField(id="title", label="Title", required=True)]
    fields += [ListingField(id=text.lower(), label=text) for text in labels]
    return ListingProfile(name=name, fields=tuple(fields))


def by_name(computer):
    return {item.profile.name: item for item in computer.profiles.all()}


def test_everything_arrives_on_the_other_computer(computer, tmp_path):
    old, new = computer("old"), computer("new")
    old.settings.update(theme=Theme.DARK, technical_retries=3, tiktok_rules_read=True)
    old.profiles.save(StoredProfile("candles", profile("Candles", "Scent")))
    choice = RememberedMatch(MatchKey.of("scent", "", "Lav."), "Lav.", "Lavender")
    old.profiles.remember("candles", [choice])
    old.matches.save("My supplier", ("Name",), '{"title": {"columns": ["Name"]}}', "candles")

    file = old.service.save(tmp_path / "s.json")
    configuration = new.service.read(file)
    changes = new.service.changes(configuration)
    assert sorted(changes.settings) == ["technical_retries", "theme"]
    assert (changes.new_profiles, changes.changed_profiles) == (["Candles"], [])
    assert changes.new_matches == ["My supplier"]
    new.service.load(configuration)

    assert new.settings.current.theme is Theme.DARK
    assert not new.settings.current.tiktok_rules_read  # everybody has to read them
    assert by_name(new)["Candles"].profile == profile("Candles", "Scent")
    assert new.profiles.all_remembered("candles") == [choice]
    (match,) = new.matches.all()
    assert (match.name, match.profile_id) == ("My supplier", "candles")
    assert new.service.changes(configuration).nothing


def test_reading_the_rules_can_not_be_passed_on(computer, tmp_path):
    here, file = computer("here"), tmp_path / "s.json"
    here.settings.update(tiktok_rules_read=True)
    content = json.loads(here.service.save(file).read_text())
    assert "tiktok_rules_read" not in content["settings"]
    content["settings"]["tiktok_rules_read"] = True  # added by hand
    file.write_text(json.dumps(content))
    there = computer("there")
    configuration = there.service.read(file)
    assert there.service.changes(configuration).settings == []
    there.service.load(configuration)
    assert not there.settings.current.tiktok_rules_read


def test_a_copy_is_made_first_and_nothing_is_deleted(computer, tmp_path):
    old, new = computer("old"), computer("new")
    new.profiles.save(StoredProfile("mine", profile("Only here")))
    file = old.service.save(tmp_path / "s.json")
    copy = new.service.load(new.service.read(file))
    assert (new.folder / copy).is_file() and (new.folder / copy).stat().st_size > 0
    assert "Only here" in by_name(new)


def test_profiles_with_the_same_name_or_id_do_not_double(computer, tmp_path):
    old, new = computer("old"), computer("new")
    old.profiles.save(StoredProfile("a", profile("Candles", "Scent")))
    new.profiles.save(StoredProfile("b", profile("candles")))
    before = len(new.profiles.all())
    configuration = new.service.read(old.service.save(tmp_path / "s.json"))
    assert new.service.changes(configuration).changed_profiles == ["candles"]
    new.service.load(configuration)
    assert len(new.profiles.all()) == before
    assert new.profiles.get("b").profile == profile("Candles", "Scent")


def test_a_name_that_is_taken_by_another_profile_gets_a_number(computer, tmp_path):
    old, new = computer("old"), computer("new")
    home = new.profiles.get("home")
    old.profiles.save(StoredProfile("home", home.profile.model_copy(update={"name": "Mine"})))
    new.profiles.save(StoredProfile("x", profile("Mine")))
    new.service.load(new.service.read(old.service.save(tmp_path / "s.json")))
    assert new.profiles.get("x").profile == profile("Mine")
    assert new.profiles.get("home").profile.name == "Mine (2)"


def test_settings_of_an_older_version_are_no_problem(computer, tmp_path):
    here = computer("here")
    content = json.loads(here.service.save(tmp_path / "s.json").read_text())
    content["settings"] = {"theme": "dark", "gone_since": 5}
    (tmp_path / "s.json").write_text(json.dumps(content))
    here.service.load(here.service.read(tmp_path / "s.json"))
    assert here.settings.current.theme is Theme.DARK


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c: "no json", "not a settings file"),
        (lambda c: [1], "not a settings file"),
        (lambda c: c | {"app": "Other"}, "not a settings file"),
        (lambda c: c | {"format": 2}, "newer version"),
        (lambda c: c | {"settings": {"technical_retries": 99}}, "technical_retries"),
        (lambda c: c | {"profiles": [{"id": "x"}]}, "damaged"),
        (lambda c: c | {"matches": [{"name": "x"}]}, "damaged"),
        (lambda c: c | {"surprise": 1}, "damaged"),
    ],
)
def test_a_wrong_file_changes_nothing(computer, tmp_path, change, message):
    here, file = computer("here"), tmp_path / "s.json"
    content = change(json.loads(here.service.save(file).read_text()))
    file.write_text(content if isinstance(content, str) else json.dumps(content))
    before = here.service.current().model_dump(exclude={"saved_at"})
    with pytest.raises(ConfigurationError, match=message):
        here.service.read(file)
    assert here.service.current().model_dump(exclude={"saved_at"}) == before


def test_a_missing_file_is_explained(computer, tmp_path):
    with pytest.raises(ConfigurationError, match="could not be read"):
        computer("here").service.read(tmp_path / "nowhere.json")


# --- On the Settings screen -----------------------------------------------


@pytest.fixture
def boxes(monkeypatch):
    """Every message box that would appear, answered with a button of the given name."""
    seen = SimpleNamespace(texts=[], press="Load")
    for kind in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args: seen.texts.append(args[-1]))

    def run(box):
        seen.texts.append(box.text())
        wanted = [button for button in box.buttons() if button.text().strip("&") == seen.press]
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda _: wanted[0] if wanted else None)

    monkeypatch.setattr(QMessageBox, "exec", run)
    return seen


def test_the_settings_screen_saves_and_loads(build, computer, tmp_path, monkeypatch, boxes):
    window = build().window
    page, file = window.settings, tmp_path / "s.json"
    monkeypatch.setattr(files.QFileDialog, "getSaveFileName", lambda *_: (str(file), ""))
    monkeypatch.setattr(settings_page.QFileDialog, "getOpenFileName", lambda *_: (str(file), ""))
    page.save_file_button.click()
    assert file.is_file() and boxes.texts == [str(file)]
    page.load_file_button.click()
    assert boxes.texts[-1] == "Everything in it is here already."

    other = computer("other")
    other.settings.update(theme=Theme.DARK)
    other.profiles.save(StoredProfile("candles", profile("Candles")))
    other.service.save(file)
    boxes.press = "Cancel"
    page.load_file_button.click()
    assert "Settings that change: Theme" in boxes.texts[-1]
    assert "New profiles: Candles" in boxes.texts[-1]
    assert window.profiles.profile.findText("Candles") == -1
    boxes.press = "Load"
    page.load_file_button.click()
    assert window.profiles.profile.findText("Candles") >= 0
    assert page.theme_buttons[Theme.DARK].isChecked()


def test_unsaved_changes_of_a_profile_come_first(build, tmp_path, monkeypatch, boxes):
    window = build().window
    asked = []
    window.settings.may_load = lambda: asked.append(True) or False
    monkeypatch.setattr(settings_page.QFileDialog, "getOpenFileName", lambda *_: pytest.fail())
    window.settings.load_file_button.click()
    assert asked == [True]


def test_restoring_defaults_keeps_what_belongs_to_the_marketplace(build):
    """The button says so. Reading the rules again and finding the form again is work."""
    built = build()
    built.settings.update(
        theme=Theme.DARK, tiktok_rules_read=True, tiktok_saved_message="Draft saved"
    )
    built.settings.reset()
    current = built.settings.current
    assert current.theme is Theme.SYSTEM
    assert current.tiktok_rules_read and current.tiktok_saved_message == "Draft saved"
