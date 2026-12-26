"""Browse the log of this run, live, or of any earlier run."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelection,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
    qVersion,
)
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWebEngineCore import qWebEngineChromiumVersion
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.database.models import AppRun, RunOutcome
from app.services.logging_service import LogEntry, read_log_file
from app.ui.background import run_in_background
from app.ui.files import ask_where_to_save, offer_to_open, why_not_saved
from app.ui.settings_page import open_folder
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import ComboBox, Page, label, make_table

Index = QModelIndex | QPersistentModelIndex

ENTRY_ROLE = Qt.ItemDataRole.UserRole
COLUMNS = ("Time", "Level", "Message", "Source")
SUPPORT_TEXT = (
    "It contains the logs of the last runs, your settings, and facts about this computer. "
    "Logs can mention your files and texts of your products. Nothing was sent. Look into the "
    "file before you pass it on."
)
LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_OUTCOMES = {RunOutcome.CLEAN: "closed normally", RunOutcome.INTERRUPTED: "ended unexpectedly"}


class LogTableModel(QAbstractTableModel):
    """Supplies the table with data. Qt only asks for the rows that are visible."""

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[LogEntry] = []
        self.tokens = LIGHT

    def set_entries(self, entries: Sequence[LogEntry]) -> None:
        self.beginResetModel()
        self._entries = list(entries)
        self.endResetModel()

    def append(self, entry: LogEntry) -> None:
        row = len(self._entries)
        self.beginInsertRows(QModelIndex(), row, row)
        self._entries.append(entry)
        self.endInsertRows()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLUMNS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        entry = self._entries[index.row()]
        column = COLUMNS[index.column()]
        if role == ENTRY_ROLE:
            return entry
        if role == Qt.ItemDataRole.DisplayRole:
            return {
                "Time": f"{entry.time.astimezone():%H:%M:%S}",
                "Level": entry.level.capitalize(),
                "Message": entry.message.partition("\n")[0],
                "Source": entry.source,
            }[column]
        if role == Qt.ItemDataRole.ForegroundRole:
            if column == "Level" and entry.level == "WARNING":
                return QColor(self.tokens.warning)
            if column == "Level" and LEVELS.get(entry.level, 0) >= LEVELS["ERROR"]:
                return QColor(self.tokens.problem)
            return QColor(self.tokens.text if column == "Message" else self.tokens.text_muted)
        return None


class LogFilter(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self._minimum = 0
        self._text = ""

    def set_filter(self, minimum_level: int, text: str) -> None:
        self.beginResetModel()
        self._minimum = minimum_level
        self._text = text.strip().casefold()
        self.endResetModel()

    def filterAcceptsRow(self, row: int, parent: Index) -> bool:
        entry: LogEntry = self.sourceModel().index(row, 0, parent).data(ENTRY_ROLE)
        # A level we do not recognise is shown rather than hidden.
        if LEVELS.get(entry.level, LEVELS["CRITICAL"]) < self._minimum:
            return False
        return not self._text or self._text in entry_details(entry).casefold()


def entry_details(entry: LogEntry) -> str:
    lines = [
        f"{entry.time.astimezone():%Y-%m-%d %H:%M:%S}  {entry.level}  {entry.source}",
        "",
        entry.message,
    ]
    if entry.context:
        lines += ["", json.dumps(entry.context, indent=2, ensure_ascii=False)]
    if entry.traceback:
        lines += ["", entry.traceback]
    return "\n".join(lines)


class LogsPage(Page):
    def __init__(
        self,
        folder: Path,
        runs: list[AppRun],
        live_history: list[LogEntry],
        save_support_file: Callable[[Path, Mapping[str, str]], Path],
    ) -> None:
        super().__init__("Logs and Diagnostics", scrolls=False)
        self._folder = folder
        self._live_history = live_history
        self._requested: str | None = None  # the older log being shown, None for this run

        open_button = QPushButton("Open log folder")
        open_button.clicked.connect(lambda: open_folder(self, str(folder)))
        self.header.addWidget(open_button)
        self._save_support_file = save_support_file
        self.support_button = QPushButton("Save support file")
        self.support_button.setToolTip("Logs, settings and facts about this computer in one file")
        self.support_button.clicked.connect(self._save_support)
        self.header.addWidget(self.support_button)

        self.run_choice = ComboBox()
        self.run_choice.setAccessibleName("Run")
        self.run_choice.setMinimumWidth(320)
        self.run_choice.addItem("This run (live)", None)
        for run in runs:
            if run.outcome is not RunOutcome.RUNNING:
                started = f"{run.started_at.astimezone():%d %b %Y, %H:%M}"
                self.run_choice.addItem(f"{started}, {_OUTCOMES[run.outcome]}", run.log_file)
        self.run_choice.currentIndexChanged.connect(self._load_chosen_run)

        self.level_choice = ComboBox()
        self.level_choice.setAccessibleName("Minimum level")
        for text, level in (("All levels", 0), ("Warnings and errors", 30), ("Errors only", 40)):
            self.level_choice.addItem(text, level)
        self.level_choice.currentIndexChanged.connect(self._apply_filter)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search messages and details")
        self.search.setAccessibleName("Search logs")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        toolbar.addWidget(self.run_choice)
        toolbar.addWidget(self.level_choice)
        toolbar.addWidget(self.search, 1)
        self.body.addLayout(toolbar)

        self.message = label(role="muted", wrap=True)
        self.message.hide()
        self.body.addWidget(self.message)

        self.model = LogTableModel()
        self.filter = LogFilter()
        self.filter.setSourceModel(self.model)
        self.table = self._make_table()
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.table)
        splitter.addWidget(self._make_details())
        splitter.setSizes([420, 200])
        self.body.addWidget(splitter, 1)

        self.model.set_entries(live_history)
        self._update_message()

    def _make_table(self) -> QTableView:
        table = make_table(self.filter, "Log entries")
        table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        header = table.horizontalHeader()
        header.setSectionResizeMode(COLUMNS.index("Message"), QHeaderView.ResizeMode.Stretch)
        for name, width in (("Time", 96), ("Level", 96), ("Source", 280)):
            table.setColumnWidth(COLUMNS.index(name), width)
        table.selectionModel().selectionChanged.connect(self._show_details)
        self.filter.modelReset.connect(self._show_details)
        return table

    def _make_details(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        title: QLabel = label("Details", "cardTitle")
        heading.addWidget(title, 1)
        self.details = QPlainTextEdit()
        self.copy_button = QPushButton("Copy details")
        self.copy_button.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.details.toPlainText())
        )
        heading.addWidget(self.copy_button)
        layout.addLayout(heading)
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Entry details")
        self.details.setPlaceholderText("Select an entry to see its details.")
        layout.addWidget(self.details, 1)
        self.copy_button.setEnabled(False)
        return holder

    # --- The support file -------------------------------------------------

    def _save_support(self) -> None:
        name = f"listing-agent-support {datetime.now():%Y-%m-%d %H-%M}"
        path = ask_where_to_save(self, "Save support file", name, {"Zip file": ".zip"})
        if path is None:
            return
        facts = _facts()
        self.support_button.setEnabled(False)
        run_in_background(
            lambda: self._save_support_file(path, facts), self._support_saved, self._support_failed
        )

    def _support_saved(self, path: Path) -> None:
        self.support_button.setEnabled(True)
        offer_to_open(self, "Support file saved", path, SUPPORT_TEXT)

    def _support_failed(self, error: Exception) -> None:
        self.support_button.setEnabled(True)
        QMessageBox.warning(self, "Support file not saved", why_not_saved(error))

    # --- Choosing what to show --------------------------------------------

    def add_entry(self, entry: LogEntry) -> None:
        """A new entry was logged in this run."""
        if self._requested is not None:
            return  # an older run is on screen; the live history still remembers this
        bar = self.table.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum()
        self.model.append(entry)
        self._update_message()
        if at_bottom:
            self.table.scrollToBottom()

    def show_run(self, log_file: str) -> None:
        index = self.run_choice.findData(log_file)
        if index != -1:
            self.run_choice.setCurrentIndex(index)

    def _load_chosen_run(self) -> None:
        self._requested = self.run_choice.currentData()
        if self._requested is None:
            self.model.set_entries(self._live_history)
            self._update_message()
            self.table.scrollToBottom()
            return
        name = self._requested
        self.model.set_entries([])
        self._show_message("Loading…")
        # Send the name along, so a slow answer for an earlier choice can be ignored.
        run_in_background(
            lambda: (name, _read(self._folder / name)), self._loaded, self._load_failed
        )

    def _loaded(self, answer: tuple[str, list[LogEntry] | str]) -> None:
        name, result = answer
        if name != self._requested:
            return
        if isinstance(result, str):
            self._show_message(result)
            return
        self.model.set_entries(result)
        self._update_message()
        self.table.scrollToBottom()

    def _load_failed(self, error: Exception) -> None:
        self._show_message(f"This log could not be shown: {error}")

    def _apply_filter(self) -> None:
        self.filter.set_filter(self.level_choice.currentData(), self.search.text())
        self._update_message()

    # --- Messages and details ---------------------------------------------

    def _update_message(self) -> None:
        if self.filter.rowCount():
            self.message.hide()
        elif self.model.rowCount():
            self._show_message("No entries match. Try another level or search.")
        else:
            self._show_message("This log is empty.")

    def _show_message(self, text: str) -> None:
        self.message.setText(text)
        self.message.show()

    def _show_details(self, *_: QItemSelection) -> None:
        rows = self.table.selectionModel().selectedRows()
        self.details.setPlainText(entry_details(rows[0].data(ENTRY_ROLE)) if rows else "")
        self.copy_button.setEnabled(bool(rows))

    def apply_tokens(self, tokens: Tokens) -> None:
        self.model.tokens = tokens
        self.table.viewport().update()


def _facts() -> dict[str, str]:
    """What only the window system knows. It explains many problems with positions."""
    chromium: object = qWebEngineChromiumVersion()  # a text, although its type says bytes
    facts = {
        "Qt": f"{qVersion()} ({QGuiApplication.platformName()})",
        "Browser": f"Chromium {chromium}",
    }
    for number, screen in enumerate(QGuiApplication.screens(), start=1):
        size = screen.size()
        zoom = f"{screen.devicePixelRatio():.0%}"
        facts[f"Screen {number}"] = f"{size.width()} x {size.height()} at {zoom}"
    return facts


def _read(file: Path) -> list[LogEntry] | str:
    """The entries, or a sentence explaining why there are none."""
    try:
        return read_log_file(file)
    except FileNotFoundError:
        return (
            "This log file no longer exists. "
            "It may have been older than your 'Keep logs for' setting."
        )
    except OSError as error:
        return f"This log file could not be read: {error}"
