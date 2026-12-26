"""A searchable list of products with a details panel. Used by the review step and the library."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.data.product_manager import ISSUES_JSON, Issue, PreparedProduct, Severity
from app.database.models import ProductRecord, ProductStatus
from app.schemas.field_values import Value, as_text
from app.schemas.listing_schema import ListingProfile
from app.ui import icons
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import ComboBox, IconLabel, clear_layout, label, make_table
from app.utils.text import counted

Index = QModelIndex | QPersistentModelIndex

COLUMNS = ("Row", "Title", "SKU", "Price", "Status")
STATUS_WORDS = {
    ProductStatus.READY: "Ready",
    ProductStatus.HELD: "Needs attention",
    ProductStatus.SKIPPED: "Skipped",
}
STATUS_ICONS = {
    ProductStatus.READY: "circle-check",
    ProductStatus.HELD: "circle-alert",
    ProductStatus.SKIPPED: "ban",
}


def status_colour(status: ProductStatus, tokens: Tokens) -> str:
    return {
        ProductStatus.READY: tokens.ok,
        ProductStatus.HELD: tokens.problem,
        ProductStatus.SKIPPED: tokens.text_muted,
    }[status]


@dataclass(frozen=True)
class ProductItem:
    """What the list needs to know about a product, saved or not."""

    id: str
    row: int
    fields: dict[str, Value]
    labels: Mapping[str, str]  # listing field id -> its name in the profile
    columns: tuple[str, ...]
    original: tuple[str, ...]
    issues: tuple[Issue, ...]
    status: ProductStatus
    search_text: str

    @classmethod
    def from_prepared(
        cls, product: PreparedProduct, columns: tuple[str, ...], labels: Mapping[str, str]
    ) -> ProductItem:
        return cls(
            id=str(product.row.number),
            row=product.row.number,
            fields=product.values,
            labels=labels,
            columns=columns,
            original=product.row.values,
            issues=tuple(product.issues),
            status=ProductStatus.HELD if product.is_held else ProductStatus.READY,
            search_text="\n".join(product.row.values).casefold(),
        )

    @classmethod
    def from_record(
        cls, record: ProductRecord, columns: tuple[str, ...], labels: Mapping[str, str]
    ) -> ProductItem:
        return cls(
            id=record.id,
            row=record.source_row,
            fields=record.fields,
            labels=labels,
            columns=columns,
            original=record.original,
            issues=tuple(ISSUES_JSON.validate_json(record.issues)),
            status=record.status,
            search_text="\n".join(record.original).casefold(),
        )

    def text(self, field_id: str) -> str:
        return as_text(self.fields.get(field_id, ""))

    @property
    def has_warning(self) -> bool:
        return any(issue.severity is Severity.WARNING for issue in self.issues)

    @property
    def status_text(self) -> str:
        """Why a product is held back matters more than the fact that it is."""
        errors = [issue for issue in self.issues if issue.severity is Severity.ERROR]
        if self.status is ProductStatus.HELD and errors:
            more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
            return errors[0].message + more
        warnings = len(self.issues) - len(errors)
        if self.status is ProductStatus.READY and warnings:
            return f"{STATUS_WORDS[self.status]}, {counted(warnings, 'warning')}"
        return STATUS_WORDS[self.status]


def field_labels(profile: ListingProfile) -> dict[str, str]:
    return {field.id: field.label for field in profile.fields}


class ProductTableModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[ProductItem] = []
        self.tokens = LIGHT

    def set_items(self, items: list[ProductItem]) -> None:
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        item = self.items[index.row()]
        column = COLUMNS[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return {
                "Row": str(item.row),
                "Title": " ".join(item.text("title").split()) or "No title",
                "SKU": item.text("sku"),
                "Price": item.text("price"),
                "Status": item.status_text,
            }[column]
        if role == Qt.ItemDataRole.ToolTipRole and column == "Status":
            return "\n".join(issue.message for issue in item.issues)
        if role == Qt.ItemDataRole.DecorationRole and column == "Status":
            return icons.icon(
                STATUS_ICONS[item.status], status_colour(item.status, self.tokens), 16
            )
        if role == Qt.ItemDataRole.ForegroundRole:
            faded = item.status is ProductStatus.SKIPPED or column == "Row"
            missing = column == "Title" and not item.text("title")
            return QColor(self.tokens.text_muted if faded or missing else self.tokens.text)
        return None


class ProductDetails(QScrollArea):
    """Everything known about one product."""

    def __init__(self) -> None:
        super().__init__()
        self._tokens = LIGHT
        self._item: ProductItem | None = None
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(280)
        card = QFrame()
        card.setObjectName("card")
        self._layout = QVBoxLayout(card)
        self._layout.setContentsMargins(16, 16, 16, 16)
        self._layout.setSpacing(10)
        self.setWidget(card)
        self.show_item(None)

    def show_item(self, item: ProductItem | None) -> None:
        self._item = item
        clear_layout(self._layout)
        if item is None:
            self._layout.addWidget(
                label("Select a product to see its details.", "muted", wrap=True)
            )
            self._layout.addStretch(1)
            return
        self._layout.addWidget(label(item.text("title") or "No title", "cardTitle", wrap=True))
        self._layout.addWidget(label(f"{STATUS_WORDS[item.status]}, row {item.row}", "muted"))
        for issue in item.issues:
            row = QHBoxLayout()
            row.setSpacing(8)
            mark = IconLabel(16)
            serious = issue.severity is Severity.ERROR
            mark.show_icon(
                "circle-alert" if serious else "triangle-alert",
                self._tokens.problem if serious else self._tokens.warning,
            )
            row.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(issue.message, wrap=True), 1)
            self._layout.addLayout(row)
        self._add_values(
            "Listing",
            [(name, item.text(key)) for key, name in item.labels.items() if key in item.fields],
        )
        self._add_values("In the spreadsheet", list(zip(item.columns, item.original, strict=False)))
        self._layout.addStretch(1)

    def _add_values(self, title: str, values: list[tuple[str, str]]) -> None:
        self._layout.addSpacing(6)
        self._layout.addWidget(label(title, "strong"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        for number, (name, value) in enumerate(values):
            name_label = label(name, "muted", wrap=True)
            name_label.setFixedWidth(104)
            text = label(value[:5000] if value.strip() else "Empty", wrap=True)
            if not value.strip():
                text.setProperty("role", "muted")
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name_label, number, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(text, number, 1)
        self._layout.addLayout(grid)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.show_item(self._item)


class ProductBrowser(QWidget):
    selection_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._items: list[ProductItem] = []
        self.status = ComboBox()
        self.status.setAccessibleName("Show")
        self.status.addItem("All products", None)
        for status, words in STATUS_WORDS.items():
            self.status.addItem(words, status)
        self.status.addItem("With warnings", "warnings")
        self.status.currentIndexChanged.connect(self._filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search all columns")
        self.search.setAccessibleName("Search products")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.found = label(role="muted")
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(8)
        self.toolbar.addWidget(self.status)
        self.toolbar.addWidget(self.search, 1)
        self.toolbar.addWidget(self.found)

        self.model = ProductTableModel()
        self.table = make_table(self.model, "Products")
        header = self.table.horizontalHeader()
        for name in ("Title", "Status"):
            header.setSectionResizeMode(COLUMNS.index(name), QHeaderView.ResizeMode.Stretch)
        for name, width in (("Row", 58), ("SKU", 92), ("Price", 80)):
            self.table.setColumnWidth(COLUMNS.index(name), width)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        self.details = ProductDetails()
        self.side = QWidget()  # the library adds its buttons under the details
        self.side_layout = QVBoxLayout(self.side)
        self.side_layout.setContentsMargins(0, 0, 0, 0)
        self.side_layout.setSpacing(8)
        self.side_layout.addWidget(self.details, 1)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.table)
        splitter.addWidget(self.side)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([660, 290])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addLayout(self.toolbar)
        layout.addWidget(splitter, 1)

    def set_items(self, items: list[ProductItem]) -> None:
        """Show these products, keeping the selection and the scroll position if possible."""
        self._items = items
        self._filter()

    def show_status(self, status: ProductStatus | None) -> None:
        self.status.setCurrentIndex(self.status.findData(status))

    def selected(self) -> list[ProductItem]:
        rows = sorted(index.row() for index in self.table.selectionModel().selectedRows())
        return [self.model.items[row] for row in rows]

    def _filter(self) -> None:
        wanted = self.status.currentData()
        text = self.search.text().strip().casefold()
        keep = {item.id for item in self.selected()}
        scroll = self.table.verticalScrollBar().value()
        shown = [
            item
            for item in self._items
            if (
                wanted is None
                or item.status == wanted
                or (wanted == "warnings" and item.has_warning)
            )
            and (not text or text in item.search_text)
        ]
        self.model.set_items(shown)
        total = counted(len(self._items), "product")
        self.found.setText(
            total if len(shown) == len(self._items) else f"{len(shown):,} of {total}"
        )
        self._select(keep)
        self.table.verticalScrollBar().setValue(scroll)
        self._selection_changed()

    def _select(self, ids: Sequence[str] | set[str]) -> None:
        if not ids:
            return
        selection = self.table.selectionModel()
        flags = selection.SelectionFlag.Select | selection.SelectionFlag.Rows
        for row, item in enumerate(self.model.items):
            if item.id in ids:
                selection.select(self.model.index(row, 0), flags)

    def _selection_changed(self) -> None:
        chosen = self.selected()
        self.details.show_item(chosen[0] if chosen else None)
        self.selection_changed.emit()

    def apply_tokens(self, tokens: Tokens) -> None:
        self.model.tokens = tokens
        self.table.viewport().update()
        self.details.apply_tokens(tokens)
