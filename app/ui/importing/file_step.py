"""Step 1: choose a file and see what is in it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.data.spreadsheet import SUPPORTED
from app.data.table import NO_HEADER, ROWS_TO_SEARCH, Table
from app.services.import_service import OpenedFile
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import ComboBox, IconLabel, TintDelegate, label, make_table, set_style
from app.utils.text import counted

Index = QModelIndex | QPersistentModelIndex


class SheetModel(QAbstractTableModel):
    """Shows a table the way the spreadsheet does, with its own row numbers."""

    def __init__(self) -> None:
        super().__init__()
        self._table: Table | None = None
        self.tokens = LIGHT

    def set_table(self, table: Table | None) -> None:
        self.beginResetModel()
        self._table = table
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return len(self._table.rows) if self._table and not parent.isValid() else 0

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return len(self._table.columns) if self._table and not parent.isValid() else 0

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if self._table is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Vertical:
                return str(self._table.rows[section].number)
            empty = self._table.empty_cells[section]
            return f"{self._table.columns[section]}\n{f'{empty:,} empty' if empty else ' '}"
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if self._table is None:
            return None
        value = self._table.rows[index.row()].values[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return " ".join(value[:300].split())
        if role == Qt.ItemDataRole.ToolTipRole:
            return value[:1000] if value.strip() else "Empty"
        if role == Qt.ItemDataRole.BackgroundRole and not value.strip():
            return QColor(self.tokens.warning_soft)
        return None


class FileStep(QWidget):
    file_chosen = Signal(object)  # Path
    sheet_chosen = Signal(str)
    header_chosen = Signal(int)
    reload_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._folder = ""
        self._stack = QStackedWidget()
        self._stack.addWidget(self._empty_view())
        self._stack.addWidget(self._loaded_view())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._stack)

    def _empty_view(self) -> QWidget:
        self.drop_area = QFrame()
        self.drop_area.setObjectName("dropArea")
        layout = QVBoxLayout(self.drop_area)
        layout.setSpacing(10)
        self._icon = IconLabel(36)
        self.choose_button = QPushButton("Choose a file")
        self.choose_button.setProperty("role", "primary")
        self.choose_button.clicked.connect(self.ask_for_file)
        centre = Qt.AlignmentFlag.AlignHCenter
        layout.addStretch(1)
        layout.addWidget(self._icon, 0, centre)
        layout.addWidget(label("Drop a spreadsheet here", "cardTitle"), 0, centre)
        layout.addWidget(
            label("Excel (.xlsx, .xls) or CSV. Your file is only read, never changed.", "muted"),
            0,
            centre,
        )
        layout.addSpacing(6)
        layout.addWidget(self.choose_button, 0, centre)
        layout.addStretch(1)
        return self.drop_area

    def _loaded_view(self) -> QWidget:
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.name = label(role="cardTitle")
        self.summary = label(role="muted")
        reload_button = QPushButton("Reload")
        reload_button.setToolTip("Read the file again after you changed it in Excel")
        reload_button.clicked.connect(self.reload_requested)
        other_button = QPushButton("Choose another file")
        other_button.clicked.connect(self.ask_for_file)
        top = QHBoxLayout()
        top.setSpacing(8)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addWidget(self.name)
        names.addWidget(self.summary)
        top.addLayout(names, 1)
        top.addWidget(reload_button)
        top.addWidget(other_button)
        layout.addLayout(top)

        self.sheet = ComboBox()
        self.sheet.setAccessibleName("Sheet")
        self.sheet.activated.connect(lambda: self.sheet_chosen.emit(self.sheet.currentText()))
        self.sheet_label = label("Sheet", "strong")
        self.header = ComboBox()
        self.header.setAccessibleName("Column names are in")
        self.header.activated.connect(lambda: self.header_chosen.emit(self.header.currentData()))
        options = QHBoxLayout()
        options.setSpacing(8)
        options.addWidget(self.sheet_label)
        options.addWidget(self.sheet)
        options.addSpacing(12)
        options.addWidget(label("Column names are in", "strong"))
        options.addWidget(self.header)
        options.addStretch(1)
        layout.addLayout(options)

        self.notes = label(role="muted", wrap=True)
        layout.addWidget(self.notes)

        self.model = SheetModel()
        self.table = make_table(self.model, "Spreadsheet preview")
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectItems)
        self.table.verticalHeader().show()
        self.table.setItemDelegate(TintDelegate(self.table))
        layout.addWidget(self.table, 1)
        return view

    def ask_for_file(self) -> None:
        kinds = " ".join(f"*{kind}" for kind in SUPPORTED)
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Choose a spreadsheet", self._folder, f"Spreadsheets ({kinds});;All files (*)"
        )
        if chosen:
            self.file_chosen.emit(Path(chosen))

    def show_file(self, opened: OpenedFile) -> None:
        sheet, table = opened.spreadsheet, opened.table
        self._folder = str(sheet.path.parent)
        self.name.setText(sheet.path.name)
        self.summary.setText(
            f"{counted(len(table.rows), 'product')}, {counted(len(table.columns), 'column')}"
        )
        self.sheet.clear()
        self.sheet.addItems(sheet.sheets)
        self.sheet.setCurrentText(sheet.sheet)
        several = len(sheet.sheets) > 1
        self.sheet.setVisible(several)
        self.sheet_label.setVisible(several)

        self.header.clear()
        for number in range(1, max(min(len(sheet.rows), ROWS_TO_SEARCH), table.header_row) + 1):
            self.header.addItem(f"Row {number}", number)
        self.header.addItem("No row, there are no names", NO_HEADER)
        self.header.setCurrentIndex(self.header.findData(table.header_row))

        notes = [*sheet.notes, *table.notes]
        self.notes.setText("\n".join(notes))
        self.notes.setVisible(bool(notes))
        self.model.set_table(table)
        self.table.resizeColumnsToContents()
        for column in range(len(table.columns)):
            width = self.table.columnWidth(column)
            self.table.setColumnWidth(column, max(90, min(width + 16, 320)))
        self.table.scrollToTop()
        self._stack.setCurrentIndex(1)

    def reset(self) -> None:
        self.model.set_table(None)
        self._stack.setCurrentIndex(0)

    def highlight_drop(self, active: bool) -> None:
        set_style(self.drop_area, "active", "true" if active else "false")

    def apply_tokens(self, tokens: Tokens) -> None:
        self._icon.show_icon("file-spreadsheet", tokens.text_muted)
        self.model.tokens = tokens
