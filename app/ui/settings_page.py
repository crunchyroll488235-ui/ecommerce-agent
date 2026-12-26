"""Settings. Every change is saved and applied immediately."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.automation.session import WhenStuck
from app.config import AppPaths
from app.services.configuration_service import (
    Changes,
    Configuration,
    ConfigurationError,
    ConfigurationService,
)
from app.services.profile_service import ProfileError
from app.services.settings_service import AppSettings, LogDetail, SettingsService, Theme
from app.ui.files import ask_where_to_save, documents, why_not_saved
from app.ui.widgets import Card, ComboBox, Page, label, limited
from app.utils.text import counted

log = logging.getLogger(__name__)

RETENTION_CHOICES = (7, 14, 30, 90, 365)


def _products(none: str) -> tuple[tuple[str, int], ...]:
    numbers = (1, 5, 10, 25, 50, 100)
    return ((none, 0), *((counted(number, "product"), number) for number in numbers))


_AUTOMATION: tuple[tuple[str, str, str, tuple[tuple[str, object], ...]], ...] = (
    (
        "approve_each",
        "Before saving a listing",
        "With approval, you check every listing in the browser first.",
        (("Ask for my approval", True), ("Save without asking", False)),
    ),
    (
        "when_stuck",
        "When a step cannot be verified",
        "The agent never guesses. It can wait for you, or go on with the next product.",
        (("Wait for me", WhenStuck.ASK), ("Set the product aside", WhenStuck.SET_ASIDE)),
    ),
    (
        "seconds_between_products",
        "Time between two products",
        "Respect the limits of the marketplace.",
        (
            ("None", 0),
            ("5 seconds", 5),
            ("15 seconds", 15),
            ("30 seconds", 30),
            ("1 minute", 60),
            ("2 minutes", 120),
            ("5 minutes", 300),
        ),
    ),
    (
        "seconds_between_steps",
        "Time between two steps",
        "Slows the agent down, so that you can follow it more easily.",
        (("None", 0.0), ("Half a second", 0.5), ("1 second", 1.0), ("3 seconds", 3.0)),
    ),
    ("products_per_session", "Products per session", "", _products("No limit")),
    ("pause_after", "Pause after", "The agent holds still until you resume.", _products("Never")),
    (
        "technical_retries",
        "After a technical problem",
        "For example, when a page does not load. The agent waits a little longer before every "
        "new try. A listing that may be saved is never repeated.",
        (("Do not try again", 0), ("Try once more", 1), ("Try up to 3 times more", 3)),
    ),
)


_NAMES = {name: title for name, title, *_ in _AUTOMATION} | {
    "theme": "Theme",
    "log_detail": "Log detail",
    "log_retention_days": "Keep logs for",
    "tiktok_form_address": "Address of your listing form",
    "tiktok_saved_message": "Message after saving",
}


class SettingsPage(Page):
    clear_browser_data = Signal()
    configuration_loaded = Signal()  # profiles may have changed

    def __init__(
        self, settings: SettingsService, paths: AppPaths, configuration: ConfigurationService
    ) -> None:
        super().__init__("Settings")
        self._settings = settings
        self._configuration = configuration
        self.may_load: Callable[[], bool] = lambda: True  # are there no unsaved changes?
        self._paths = paths
        column = QWidget()
        cards = QVBoxLayout(column)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(16)
        for card in (
            self._automation(),
            self._appearance(),
            self._logging(),
            self._storage(),
            self._file(),
            self._defaults(),
        ):
            cards.addWidget(card)
        self.body.addLayout(limited(column, 760))
        self.body.addStretch(1)
        self._show(settings.current)
        settings.subscribe(self._show)

    def _automation(self) -> Card:
        card = Card("Agent")
        card.body.addWidget(label("Changes apply from the next session on.", "muted", wrap=True))
        self.choices: dict[str, ComboBox] = {}
        for name, title, help_text, options in _AUTOMATION:
            box = ComboBox()
            for text, value in options:
                box.addItem(text, value)
            box.activated.connect(
                lambda _=0, key=name, chosen=box: self._save(**{key: chosen.currentData()})
            )
            self.choices[name] = box
            card.body.addWidget(_row(title, help_text, box))
        return card

    def _appearance(self) -> Card:
        card = Card("Appearance")
        self.theme_buttons: dict[Theme, QPushButton] = {}
        self._theme_group = QButtonGroup(self)
        segments = QHBoxLayout()
        segments.setSpacing(0)
        places = {Theme.SYSTEM: "first", Theme.LIGHT: "", Theme.DARK: "last"}
        for theme, place in places.items():
            button = QPushButton(theme.value.capitalize())
            button.setCheckable(True)
            button.setProperty("role", "segment")
            button.setProperty("place", place)
            button.setAccessibleName(f"{theme.value.capitalize()} theme")
            button.clicked.connect(lambda _=False, chosen=theme: self._save(theme=chosen))
            self._theme_group.addButton(button)
            self.theme_buttons[theme] = button
            segments.addWidget(button)
        holder = QWidget()
        segments.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(segments)
        card.body.addWidget(
            _row("Theme", "System follows your computer's light or dark mode.", holder)
        )
        return card

    def _logging(self) -> Card:
        card = Card("Logging")
        self.detail = ComboBox()
        self.detail.addItem("Normal", LogDetail.NORMAL)
        self.detail.addItem("Detailed", LogDetail.DETAILED)
        self.detail.activated.connect(lambda: self._save(log_detail=self.detail.currentData()))
        card.body.addWidget(
            _row("Log detail", "Choose Detailed when you are tracking down a problem.", self.detail)
        )
        self.retention = ComboBox()
        for days in RETENTION_CHOICES:
            self.retention.addItem(f"{days} days", days)
        self.retention.activated.connect(
            lambda: self._save(log_retention_days=self.retention.currentData())
        )
        card.body.addWidget(
            _row("Keep logs for", "Older log files are deleted at startup.", self.retention)
        )
        return card

    def _storage(self) -> Card:
        card = Card("Storage")
        button = QPushButton("Open folder")
        button.clicked.connect(lambda: open_folder(self, str(self._paths.root)))
        card.body.addWidget(
            _row("Data folder", "Your settings, logs and backups stay on this computer.", button)
        )
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self._confirm_clear)
        card.body.addWidget(
            _row(
                "Browser data",
                "Cookies and sign-ins of the app's own browser. It is separate from yours.",
                self.clear_button,
            )
        )
        path = label(str(self._paths.root), "mono", wrap=True)
        path.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        path.setAccessibleName("Data folder location")
        card.body.addWidget(path)
        return card

    def _file(self) -> Card:
        card = Card("Settings file")
        self.save_file_button = QPushButton("Save to a file")
        self.save_file_button.clicked.connect(self._save_file)
        card.body.addWidget(
            _row(
                "Save settings and profiles",
                "As a backup, or for another computer. Products, history and sign-ins are not "
                "in the file.",
                self.save_file_button,
            )
        )
        self.load_file_button = QPushButton("Load from a file")
        self.load_file_button.clicked.connect(self._load_file)
        card.body.addWidget(
            _row(
                "Load settings and profiles",
                "You see what would change first. Your other profiles stay.",
                self.load_file_button,
            )
        )
        return card

    def _save_file(self) -> None:
        name = f"listing-agent-settings {datetime.now():%Y-%m-%d}"
        path = ask_where_to_save(self, "Save settings and profiles", name, {"Settings": ".json"})
        if path is None:
            return
        try:
            self._configuration.save(path)
        except OSError as error:
            log.exception("The settings file could not be written")
            QMessageBox.warning(self, "Settings not saved", why_not_saved(error))
            return
        QMessageBox.information(self, "Settings saved", str(path))

    def _load_file(self) -> None:
        if not self.may_load():
            return
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Load settings and profiles", documents(), "Settings (*.json)"
        )
        if not chosen:
            return
        try:
            new = self._configuration.read(Path(chosen))
            changes = self._configuration.changes(new)
        except ConfigurationError as error:
            QMessageBox.warning(self, "File not loaded", str(error))
            return
        if changes.nothing:
            QMessageBox.information(self, "Nothing to load", "Everything in it is here already.")
        elif self._confirm_load(changes):
            self._load(new)

    def _confirm_load(self, changes: Changes) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "Load this file?", _describe(changes))
        box.setParent(self, box.windowFlags())
        load = box.addButton("Load", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is load

    def _load(self, new: Configuration) -> None:
        try:
            copy = self._configuration.load(new)
        except (sqlite3.Error, OSError, ProfileError) as error:
            log.exception("The settings file could not be loaded completely")
            QMessageBox.warning(self, "Not everything was loaded", str(error))
        else:
            QMessageBox.information(
                self, "Loaded", f"A copy of how it was before is in the folder “backups”:\n\n{copy}"
            )
        self.configuration_loaded.emit()

    def _defaults(self) -> Card:
        card = Card("Defaults")
        self.reset_button = QPushButton("Restore defaults")
        self.reset_button.clicked.connect(self._confirm_reset)
        card.body.addWidget(
            _row(
                "Restore default settings",
                "Changes this page only. Marketplace settings, profiles and data are kept.",
                self.reset_button,
            )
        )
        return card

    def _show(self, current: AppSettings) -> None:
        self.theme_buttons[current.theme].setChecked(True)
        self.detail.setCurrentIndex(self.detail.findData(current.log_detail))
        for name, box in self.choices.items():
            value = getattr(current, name)
            if box.findData(value) == -1:  # a valid value that is not one of our presets
                box.addItem(str(value), value)
            box.setCurrentIndex(box.findData(value))
        index = self.retention.findData(current.log_retention_days)
        if index == -1:  # a valid value that is not one of our presets
            self.retention.addItem(f"{current.log_retention_days} days", current.log_retention_days)
            index = self.retention.count() - 1
        self.retention.setCurrentIndex(index)

    def _save(self, **changes: Any) -> None:
        try:
            self._settings.update(**changes)
        except sqlite3.Error as error:
            self._save_failed(error)

    def _confirm_reset(self) -> None:
        answer = QMessageBox.question(
            self,
            "Restore defaults",
            "Restore every setting on this page to its default?",
            QMessageBox.StandardButton.RestoreDefaults | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.RestoreDefaults:
            return
        try:
            self._settings.reset()
        except sqlite3.Error as error:
            self._save_failed(error)

    def _confirm_clear(self) -> None:
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        answer = QMessageBox.question(
            self,
            "Clear browser data",
            "Sign out everywhere in the app's own browser? Your normal browser is not affected.\n\n"
            "Cookies are deleted now, and the rest when the app starts next.",
            yes | cancel,
            cancel,
        )
        if answer == yes:
            self.clear_browser_data.emit()
            log.info("Browser data cleared")

    def _save_failed(self, error: sqlite3.Error) -> None:
        log.error("Settings could not be saved", extra={"context": {"error": str(error)}})
        self._show(self._settings.current)  # put the controls back to what is really saved
        QMessageBox.warning(
            self,
            "Settings not saved",
            f"The change could not be saved, so it was undone.\n\n{error}",
        )


def _describe(changes: Changes) -> str:
    names = [_NAMES.get(key, key) for key in changes.settings]
    parts = [
        ("Settings that change", names),
        ("New profiles", changes.new_profiles),
        ("Profiles that change", changes.changed_profiles),
        ("Saved column matches", changes.new_matches),
    ]
    lines = [f"{title}: {', '.join(items)}" for title, items in parts if items]
    saved = f"Saved on {changes.saved_at.astimezone():%d %b %Y at %H:%M}."
    return "\n\n".join([saved, *lines, "Everything else stays as it is."])


def _row(title: str, help_text: str, control: QWidget) -> QWidget:
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(24)
    text = QVBoxLayout()
    text.setSpacing(2)
    name: QLabel = label(title, "strong")
    name.setBuddy(control)
    text.addWidget(name)
    if help_text:
        text.addWidget(label(help_text, "muted", wrap=True))
    layout.addLayout(text, 1)
    layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    if not control.accessibleName():
        control.setAccessibleName(title)
    return row


def open_folder(parent: QWidget, path: str) -> None:
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
        QMessageBox.information(
            parent,
            "Folder not opened",
            f"Your file manager did not respond. The folder is:\n\n{path}",
        )
