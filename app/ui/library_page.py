"""The Product Library: every imported product and its status."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QMessageBox, QPushButton

from app.database.models import ImportRecord, ProductStatus
from app.schemas.listing_schema import ListingProfile
from app.services.import_service import ImportService, can_release
from app.ui.background import run_in_background
from app.ui.product_browser import ProductBrowser, ProductItem, field_labels
from app.ui.theme import Tokens
from app.ui.widgets import ComboBox, Page, label
from app.utils.text import counted


class LibraryPage(Page):
    changed = Signal()  # products were removed or changed status
    list_wanted = Signal(str)  # import id

    def __init__(self, service: ImportService) -> None:
        super().__init__("Product Library", scrolls=False)
        self._service = service
        self._products = service.products
        self._imports: list[ImportRecord] = []
        self._request = 0

        self.message = label(role="muted", wrap=True)
        self.body.addWidget(self.message)
        self.browser = ProductBrowser()
        self.spreadsheet = ComboBox()
        self.spreadsheet.setAccessibleName("Spreadsheet")
        self.spreadsheet.setMinimumWidth(240)
        self.spreadsheet.activated.connect(self._load)
        self.browser.toolbar.insertWidget(0, self.spreadsheet)
        self.body.addWidget(self.browser, 1)

        self.remove_button = QPushButton("Remove spreadsheet")
        self.remove_button.clicked.connect(self._confirm_remove)
        self.check_button = QPushButton("Check again")
        self.check_button.setToolTip("Apply the current listing profile to this spreadsheet")
        self.check_button.clicked.connect(self._check_again)
        self.list_button = QPushButton("List these products")
        self.list_button.setProperty("role", "primary")
        self.list_button.clicked.connect(
            lambda: self.list_wanted.emit(self.spreadsheet.currentData())
        )
        self.header.addWidget(self.list_button)
        self.header.addWidget(self.check_button)
        self.header.addWidget(self.remove_button)

        self.skip_button = QPushButton("Skip")
        self.skip_button.clicked.connect(self._toggle_skipped)
        self.release_button = QPushButton("List it anyway")
        self.release_button.setToolTip("It was held back only because it looks like a duplicate")
        self.release_button.clicked.connect(self._release)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.release_button)
        buttons.addWidget(self.skip_button, 1)
        self.browser.side_layout.addLayout(buttons)
        self.browser.selection_changed.connect(self._update_buttons)
        self._update_buttons()

    # --- Loading ----------------------------------------------------------

    def refresh(self, import_id: str | None = None) -> None:
        """Read everything again. With an id, show only that spreadsheet."""
        wanted = import_id or self.spreadsheet.currentData()
        self._imports = self._products.imports()
        self.spreadsheet.clear()
        self.spreadsheet.addItem("All spreadsheets", None)
        for record in self._imports:
            when = f"{record.imported_at.astimezone():%d %b, %H:%M}"
            self.spreadsheet.addItem(f"{Path(record.file_path).name} ({when})", record.id)
        self.spreadsheet.setCurrentIndex(max(self.spreadsheet.findData(wanted), 0))
        if import_id:
            self.browser.search.clear()
            self.browser.show_status(None)
        self._load()

    def _load(self) -> None:
        self._request += 1
        request, chosen = self._request, self.spreadsheet.currentData()
        self.remove_button.setEnabled(chosen is not None)
        self._describe(self._chosen())
        imports = self._imports

        def work() -> tuple[int, list[ProductItem]]:
            shared = {
                record.id: (
                    record.columns,
                    field_labels(ListingProfile.model_validate_json(record.profile)),
                )
                for record in imports
            }
            records = self._products.products(chosen)
            return request, [
                ProductItem.from_record(record, *shared[record.import_id])
                for record in records
                if record.import_id in shared
            ]

        run_in_background(work, self._loaded, self._failed)

    def _loaded(self, answer: tuple[int, list[ProductItem]]) -> None:
        request, items = answer
        if request != self._request:
            return
        self.browser.set_items(items)

    def _chosen(self) -> ImportRecord | None:
        wanted = self.spreadsheet.currentData()
        return next((record for record in self._imports if record.id == wanted), None)

    def _describe(self, record: ImportRecord | None) -> None:
        """Say which profile was used, and whether it has changed since."""
        text = ""
        if not self._imports:
            text = "No products yet. Import a spreadsheet to fill your library."
        elif record:
            name = ListingProfile.model_validate_json(record.profile).name
            text = f"Checked with the “{name}” profile."
            if record.profile_id is None:
                text = f"Checked with the “{name}” profile, which was deleted since."
            elif self._service.is_outdated(record):
                text += " It has changed since. Choose Check again to apply it."
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.check_button.setEnabled(record is not None and record.profile_id is not None)
        ready = record.counts[ProductStatus.READY] if record else 0
        self.list_button.setEnabled(ready > 0)
        self.list_button.setToolTip(
            "" if ready else "None is ready" if record else "Choose one spreadsheet first"
        )

    def _failed(self, error: Exception) -> None:
        self.message.setText(f"The products could not be loaded: {error}. The log has the details.")
        self.message.show()

    # --- Actions ----------------------------------------------------------

    def _update_buttons(self) -> None:
        chosen = self.browser.selected()
        skipped = bool(chosen) and all(item.status is ProductStatus.SKIPPED for item in chosen)
        many = f" {counted(len(chosen), 'product')}" if len(chosen) > 1 else ""
        self.skip_button.setText(f"Put back{many}" if skipped else f"Skip{many}")
        self.skip_button.setEnabled(bool(chosen))
        self.release_button.setVisible(
            len(chosen) == 1
            and chosen[0].status is ProductStatus.HELD
            and can_release(chosen[0].issues)
        )

    def _toggle_skipped(self) -> None:
        chosen = self.browser.selected()
        skip = any(item.status is not ProductStatus.SKIPPED for item in chosen)
        self._products.set_skipped([item.id for item in chosen], skip)
        self._after_change()

    def _release(self) -> None:
        for item in self.browser.selected():
            self._products.release(item.id)
        self._after_change()

    def _check_again(self) -> None:
        if record := self._chosen():
            self.check_button.setEnabled(False)
            self.message.setText("Checking the products…")
            run_in_background(
                lambda: self._service.check_again(record), self._checked, self._failed
            )

    def _checked(self, _: None) -> None:
        self._after_change()

    def _confirm_remove(self) -> None:
        record = self._chosen()
        if record is None:
            return
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        name = Path(record.file_path).name
        answer = QMessageBox.question(
            self,
            "Remove spreadsheet",
            f"Remove “{name}” and its {counted(record.total, 'product')} from the library?\n\n"
            "Your file itself is not deleted.",
            yes | cancel,
            cancel,
        )
        if answer == yes:
            self._products.delete_import(record.id)
            self._after_change()

    def _after_change(self) -> None:
        self.refresh()
        self.changed.emit()

    def apply_tokens(self, tokens: Tokens) -> None:
        self.browser.apply_tokens(tokens)
