"""The New Listing Session screen: file, match columns, match values, review, import.

Reading and checking run in the background. Every request gets a number, and an
answer is ignored if the user has asked for something newer in the meantime.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
)

from app.data.column_mapper import Mapping, Suggestion
from app.data.errors import SpreadsheetError
from app.data.product_manager import PreparedProduct
from app.data.spreadsheet import SUPPORTED
from app.data.table import build_table
from app.database.models import ImportRecord, ProductStatus, SavedMapping
from app.schemas.dropdown_mapper import MatchKey
from app.services.import_service import (
    ImportService,
    OpenedFile,
    OpenValue,
    StartingPoint,
    open_values,
)
from app.services.profile_service import StoredProfile
from app.ui.background import run_in_background
from app.ui.importing.file_step import FileStep
from app.ui.importing.match_step import MatchStep
from app.ui.importing.values_step import ValuesStep
from app.ui.product_browser import ProductBrowser, ProductItem, field_labels
from app.ui.theme import Tokens
from app.ui.widgets import Page, label, set_style
from app.utils.text import counted

FILE, MATCH, VALUES, REVIEW = range(4)
STEPS = ("1  Choose a file", "2  Match columns", "3  Match values", "4  Review")


@dataclass(frozen=True)
class CheckResult:
    products: list[PreparedProduct]
    open_values: list[OpenValue]
    items: list[ProductItem]


class NewSessionPage(Page):
    imported = Signal(object)  # ImportRecord

    def __init__(self, service: ImportService) -> None:
        super().__init__("New Listing Session", scrolls=False)
        self._service = service
        self._opened: OpenedFile | None = None
        self._profile: StoredProfile | None = None
        self._products: list[PreparedProduct] = []
        self._open_values: list[OpenValue] = []
        self._asked: set[MatchKey] = set()  # values the user has already been asked about
        self._request = 0
        self._after: Callable[[Any], None] = lambda _: None
        self._busy = False
        self.setAcceptDrops(True)

        steps = QHBoxLayout()
        steps.setSpacing(28)
        self._steps: list[QLabel] = [label(text, "step") for text in STEPS]
        for step in self._steps:
            steps.addWidget(step)
        steps.addStretch(1)
        self.body.addLayout(steps)

        self.file_step = FileStep()
        self.match_step = MatchStep()
        self.values_step = ValuesStep()
        self.browser = ProductBrowser()
        self.stack = QStackedWidget()
        for widget in (self.file_step, self.match_step, self.values_step, self.browser):
            self.stack.addWidget(widget)
        self.body.addWidget(self.stack, 1)
        self.body.addWidget(self._make_footer())

        self.file_step.file_chosen.connect(self.open_file)
        self.file_step.reload_requested.connect(self._reload)
        self.file_step.sheet_chosen.connect(self._change_sheet)
        self.file_step.header_chosen.connect(self._change_header)
        self.match_step.changed.connect(self._update_footer)
        self.match_step.profile_chosen.connect(self._change_profile)
        self.match_step.saved_chosen.connect(self._use_saved)
        self.match_step.save_requested.connect(self._save_match)
        self.match_step.delete_requested.connect(self._delete_match)
        self._go_to(FILE)

    def _make_footer(self) -> QFrame:
        footer = QFrame()
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(self._back)
        self.next_button = QPushButton("Continue")
        self.next_button.setProperty("role", "primary")
        self.next_button.clicked.connect(self._next)
        self.message = label(role="muted", wrap=True)
        row = QHBoxLayout(footer)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.back_button)
        row.addWidget(self.message, 1)
        row.addWidget(self.next_button)
        return footer

    # --- Moving between steps ---------------------------------------------

    def _go_to(self, step: int) -> None:
        self.stack.setCurrentIndex(step)
        for number, step_label in enumerate(self._steps):
            set_style(step_label, "current", "true" if number == step else "false")
        self._update_footer()

    def _next(self) -> None:
        step = self.stack.currentIndex()
        if step == FILE:
            self._go_to(MATCH)
        elif step == MATCH:
            self._asked.clear()
            self._check()
        elif step == VALUES:
            self._choose_options()
        else:
            self._import()

    def _back(self) -> None:
        step = self.stack.currentIndex()
        # Skip the values step if there is nothing to choose in it.
        self._go_to(MATCH if step == REVIEW and not self._open_values else step - 1)

    def _update_footer(self) -> None:
        step = self.stack.currentIndex()
        text, ready, action = "", False, "Continue"
        if step == FILE:
            ready = self._opened is not None and bool(self._opened.table.rows)
            if self._opened and not ready:
                text = "There are no products below the column names."
        elif step == MATCH:
            missing = self.match_step.missing_fields()
            ready = not missing
            text = f"Still needed: {', '.join(missing)}." if missing else ""
        elif step == VALUES:
            ready = True
            text = "Products with an open value are held back until you choose."
        else:
            held = sum(product.is_held for product in self._products)
            ready = bool(self._products)
            action = f"Import {counted(len(self._products), 'product')}"
            text = f"{len(self._products) - held:,} ready to list."
            if held:
                one = held == 1
                text += (
                    f" {held:,} {'needs' if one else 'need'} attention. "
                    f"{'It is' if one else 'They are'} imported too, but held back. To correct "
                    f"{'it' if one else 'them'} now, edit the file, save it, go back to step 1 "
                    "and choose Reload."
                )
        self.next_button.setText(action)
        self.next_button.setEnabled(ready and not self._busy)
        self.back_button.setVisible(step != FILE)
        self.back_button.setEnabled(not self._busy)
        self.stack.setEnabled(not self._busy)
        if not self._busy:
            self._say(text)

    def _say(self, text: str, *, problem: bool = False) -> None:
        self.message.setText(text)
        set_style(self.message, "role", "problem" if problem else "muted")

    # --- Background work --------------------------------------------------

    def _run(self, text: str, work: Callable[[], Any], after: Callable[[Any], None]) -> None:
        self._request += 1
        request = self._request
        self._after = after
        self._busy = True
        self._update_footer()
        self._say(text)

        def answer() -> tuple[int, Any]:
            try:
                return request, work()
            except SpreadsheetError as error:  # expected, and already explained
                return request, error

        run_in_background(answer, self._answered, self._failed)

    def _answered(self, answer: tuple[int, Any]) -> None:
        request, result = answer
        if request != self._request:
            return
        self._busy = False
        self._update_footer()
        if isinstance(result, SpreadsheetError):
            self._say(str(result), problem=True)
        else:
            self._after(result)
            # The screen was disabled while working, so the focus has gone elsewhere.
            if self.isVisible():
                self.next_button.setFocus()

    def _failed(self, error: Exception) -> None:
        self._busy = False
        self._update_footer()
        self._say(f"Something went wrong: {error}. The log has the details.", problem=True)

    # --- Step 1: file -----------------------------------------------------

    def open_file(self, path: Path, sheet: str | None = None) -> None:
        self._go_to(FILE)

        def work() -> tuple[OpenedFile, StartingPoint]:
            opened = self._service.open_file(path, sheet)
            return opened, self._service.starting_point(opened.table)

        self._run(f"Reading {path.name}…", work, self._file_opened)

    def _reload(self) -> None:
        if self._opened:
            sheet = self._opened.spreadsheet
            self.open_file(sheet.path, sheet.sheet or None)

    def _change_sheet(self, name: str) -> None:
        if self._opened:
            self.open_file(self._opened.spreadsheet.path, name)

    def _change_header(self, row: int) -> None:
        if self._opened is None:
            return
        spreadsheet = self._opened.spreadsheet

        def work() -> tuple[OpenedFile, StartingPoint]:
            opened = OpenedFile(spreadsheet, build_table(spreadsheet.rows, row))
            return opened, self._service.starting_point(opened.table)

        self._run("Reading the columns…", work, self._file_opened)

    def _file_opened(self, result: tuple[OpenedFile, StartingPoint]) -> None:
        opened, start = result
        # After a reload, keep the choices the user already made.
        reloaded = self._opened is not None and self._opened.table.columns == opened.table.columns
        kept = self.match_step.mapping() if reloaded else {}
        profile = self._profile if reloaded and self._profile else start.profile
        self._opened = opened
        self.file_step.show_file(opened)
        if kept:
            reason = "Kept from before the reload"
            self._show_match(profile, _certain(kept, reason))
        else:
            self._show_match(profile, start.suggestions, start.saved)
        self._update_footer()

    # --- Step 2: match ----------------------------------------------------

    def _show_match(
        self,
        profile: StoredProfile,
        suggestions: dict[str, Suggestion],
        saved: SavedMapping | None = None,
    ) -> None:
        if self._opened is None:
            return
        self._profile = profile
        self._products, self._open_values = [], []
        self.match_step.show_profiles(self._service.profiles.all(), profile.id)
        self.match_step.show_table(self._opened.table, profile.profile, suggestions)
        note = ""
        if saved:
            self._service.mappings.mark_used(saved.id)
            note = f"“{saved.name}” was made for these columns and is filled in."
        self._show_saved(saved, note)

    def _change_profile(self, profile_id: str) -> None:
        """Suggest again for the new profile, but keep what the user chose by hand."""
        if self._opened is None:
            return
        by_hand = {
            field_id: source
            for field_id, source in self.match_step.mapping().items()
            if field_id in self.match_step.touched
        }
        start = self._service.starting_point(self._opened.table, profile_id)
        used = {name for source in by_hand.values() for name in source.columns}
        suggestions = {
            field_id: suggestion
            for field_id, suggestion in start.suggestions.items()
            if not used.intersection(suggestion.source.columns)
        }
        known = {field.id for field in start.profile.profile.fields}
        kept = {field_id: source for field_id, source in by_hand.items() if field_id in known}
        self._show_match(
            start.profile, {**suggestions, **_certain(kept, "Kept from your choice")}, start.saved
        )
        self.match_step.touched.update(kept)
        self._update_footer()

    def profiles_changed(self) -> None:
        """Profiles were edited on another screen. Bring this one up to date."""
        if self._opened is None or self._profile is None:
            return
        current = self._service.profiles.get(self._profile.id)
        if current == self._profile:
            self.match_step.show_profiles(self._service.profiles.all(), current.id)
            return
        self._request += 1  # an answer that is still on its way used the old profile
        self._busy = False
        if current is None:
            start = self._service.starting_point(self._opened.table)
            self._show_match(start.profile, start.suggestions, start.saved)
        else:
            known = {field.id for field in current.profile.fields}
            mapping = {key: v for key, v in self.match_step.mapping().items() if key in known}
            start = self._service.starting_point(self._opened.table, current.id)
            used = {name for source in mapping.values() for name in source.columns}
            added = {
                field_id: suggestion
                for field_id, suggestion in start.suggestions.items()
                if field_id not in mapping and not used.intersection(suggestion.source.columns)
            }
            kept = _certain(mapping, "Kept from before the profile changed")
            self._show_match(current, {**added, **kept})
        self._go_to(min(self.stack.currentIndex(), MATCH))

    def _show_saved(self, current: SavedMapping | None, note: str = "") -> None:
        """Only the saved matches of this profile, because the fields differ."""
        profile_id = self._profile.id if self._profile else ""
        saved = [m for m in self._service.mappings.all() if m.profile_id == profile_id]
        self.match_step.show_saved(saved, current, note)

    def _use_saved(self, saved: SavedMapping) -> None:
        if self._opened is None:
            return
        mapping, missing = self._service.fit_saved(saved, self._opened.table)
        reason = f"From “{saved.name}”"
        self.match_step.show_suggestions(_certain(mapping, reason))
        self._service.mappings.mark_used(saved.id)
        note = f"This file does not have these columns: {', '.join(missing)}." if missing else ""
        self._show_saved(saved, note)
        self._update_footer()

    def _save_match(self, name: str) -> None:
        if self._opened is None or self._profile is None:
            return
        mapping = self.match_step.mapping()
        self._service.save_mapping(name, self._opened.table, self._profile.id, mapping)
        saved = next(item for item in self._service.mappings.all() if item.name == name)
        self._show_saved(saved, f"Saved as “{name}”.")

    def _delete_match(self, saved: SavedMapping) -> None:
        self._service.mappings.delete(saved.id)
        self._show_saved(None, f"“{saved.name}” was deleted. The current match is unchanged.")

    # --- Steps 3 and 4: match values, review, import ----------------------

    def _check(self) -> None:
        opened, profile, mapping = self._opened, self._profile, self.match_step.mapping()
        if opened is None or profile is None:
            return

        def work() -> CheckResult:
            products = self._service.check(opened, profile, mapping)
            labels, columns = field_labels(profile.profile), opened.table.columns
            return CheckResult(
                products,
                open_values(products, profile.profile),
                [ProductItem.from_prepared(item, columns, labels) for item in products],
            )

        self._run("Checking the products…", work, self._checked)

    def _checked(self, result: CheckResult) -> None:
        self._products, self._open_values = result.products, result.open_values
        # Choosing a category can reveal new open values in the fields that depend on it.
        # Ask about each value once. If the user leaves it open, that is their answer.
        keys = {item.key for item in result.open_values}
        unasked = keys - self._asked
        self._asked |= keys
        self.values_step.show_values(result.open_values)
        self.browser.search.clear()
        any_held = any(product.is_held for product in self._products)
        self.browser.show_status(ProductStatus.HELD if any_held else None)
        self.browser.set_items(result.items)
        self._go_to(VALUES if unasked else REVIEW)

    def _choose_options(self) -> None:
        chosen = self.values_step.chosen()
        if chosen and self._profile:
            self._service.choose_options(self._profile.id, chosen)
            self._check()
        else:
            self._go_to(REVIEW)

    def _import(self) -> None:
        opened, profile, products = self._opened, self._profile, self._products
        if opened is None or profile is None:
            return
        sheet = opened.spreadsheet
        before = self._service.products.last_import_of(sheet.file_hash, sheet.sheet)
        if before and not self._confirm_again(sheet.path.name, f"{before.astimezone():%d %b %Y}"):
            return
        mapping: Mapping = self.match_step.mapping()
        self._run(
            "Importing…",
            lambda: self._service.save(opened, profile, mapping, products),
            self._saved,
        )

    def _confirm_again(self, name: str, day: str) -> bool:
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        answer = QMessageBox.question(
            self,
            "Import this file again?",
            f"You already imported “{name}” on {day}, and it has not changed since. "
            "Importing it again adds every product a second time.",
            yes | cancel,
            cancel,
        )
        return answer == yes

    def _saved(self, record: ImportRecord) -> None:
        self._opened = self._profile = None
        self._products, self._open_values = [], []
        self.file_step.reset()
        self.browser.set_items([])
        self._go_to(FILE)
        self.imported.emit(record)

    # --- Drag and drop ----------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._busy and dropped_file(event.mimeData()):
            self.file_step.highlight_drop(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.file_step.highlight_drop(False)

    def dropEvent(self, event: QDropEvent) -> None:
        self.file_step.highlight_drop(False)
        if path := dropped_file(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)  # never let the source delete the file
            event.accept()
            self.open_file(path)

    def apply_tokens(self, tokens: Tokens) -> None:
        self.file_step.apply_tokens(tokens)
        self.match_step.apply_tokens(tokens)
        self.browser.apply_tokens(tokens)


def _certain(mapping: Mapping, reason: str) -> dict[str, Suggestion]:
    return {key: Suggestion(source, reason, certain=True) for key, source in mapping.items()}


def dropped_file(data: QMimeData) -> Path | None:
    """The dropped spreadsheet, or None if it is several files or another kind."""
    urls = data.urls()
    if len(urls) != 1 or not urls[0].isLocalFile():
        return None
    path = Path(urls[0].toLocalFile())
    return path if path.suffix.lower() in SUPPORTED else None
