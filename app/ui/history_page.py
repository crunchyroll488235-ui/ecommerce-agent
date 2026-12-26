"""Automation History: what happened in earlier sessions, down to every step."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.automation.session import RESULT_WORDS, JobStatus
from app.database.session_repository import STATE_WORDS, JobRecord, SessionRecord
from app.services.session_service import SessionService
from app.ui import icons
from app.ui.background import run_in_background
from app.ui.files import ask_where_to_save, offer_to_open, why_not_saved
from app.ui.picture_dialog import show_picture
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import Page, label, make_table
from app.ui.workspace.status_views import JOB_ICONS, StepList, job_colour
from app.utils.text import counted, duration

Index = QModelIndex | QPersistentModelIndex

KINDS = {"Excel workbook": ".xlsx", "Web page, for reading and printing": ".html"}


class _TableModel(QAbstractTableModel):
    """A read-only table of texts, with an icon in front of one column."""

    COLUMNS: tuple[str, ...] = ()

    def __init__(self) -> None:
        super().__init__()
        self.items: list[Any] = []
        self.tokens = LIGHT

    def set_items(self, items: list[Any]) -> None:
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None


class SessionsModel(_TableModel):
    COLUMNS = ("Started", "Products from", "Listed on", "Result", "Listed", "Other", "Time")

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        item: SessionRecord = self.items[index.row()]
        total = sum(item.counts.values())
        listed = item.counts[JobStatus.LISTED]
        others = [
            f"{number} {RESULT_WORDS[status].lower()}"
            for status, number in item.counts.items()
            if number and status is not JobStatus.LISTED
        ]
        spent = duration(item.started_at, item.ended_at) if item.ended_at else ""
        if item.state == "running":
            spent = duration(item.started_at, datetime.now(UTC))
        return (
            f"{item.started_at.astimezone():%d %b %Y, %H:%M}",
            item.source_name,
            item.target_name,
            STATE_WORDS[item.state],
            f"{listed} of {total}",
            ", ".join(others),
            spent,
        )[index.column()]


class JobsModel(_TableModel):
    COLUMNS = ("Row", "Title", "Status", "Detail")

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        item: JobRecord = self.items[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return (
                str(item.row),
                item.title or "No title",
                RESULT_WORDS[item.status],
                item.detail,
            )[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == 3:
            return item.detail
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 2:
            return icons.icon(JOB_ICONS[item.status], job_colour(item.status, self.tokens), 16)
        if role == Qt.ItemDataRole.ForegroundRole and index.column() in (0, 3):
            return QColor(self.tokens.text_muted)
        return None


class HistoryPage(Page):
    changed = Signal()  # products may be listed again
    continue_wanted = Signal(object)  # a SessionRecord

    def __init__(self, service: SessionService, pictures: Path) -> None:
        """`pictures` is the folder with pictures of pages where the agent had a problem."""
        super().__init__("Automation History", scrolls=False)
        self._service = service
        self._sessions = service.sessions
        self._reports = service.reports
        self.continue_button = QPushButton("Continue this session")
        self.continue_button.clicked.connect(self._continue)
        self.header.addWidget(self.continue_button)
        self.report_button = QPushButton("Save report")
        self.report_button.clicked.connect(self._save_report)
        self.header.addWidget(self.report_button)
        self.message = label(role="muted", wrap=True)
        self.body.addWidget(self.message)

        self.sessions_model = SessionsModel()
        self.sessions_table = self._table(self.sessions_model, "Sessions", stretch="Other")
        for name, width in (
            ("Started", 150),
            ("Products from", 165),
            ("Listed on", 170),
            ("Result", 175),
            ("Listed", 70),
            ("Time", 75),
        ):
            self.sessions_table.setColumnWidth(SessionsModel.COLUMNS.index(name), width)
        self.jobs_model = JobsModel()
        self.jobs_table = self._table(self.jobs_model, "Products", stretch="Detail")
        for name, width in (("Row", 60), ("Title", 220), ("Status", 160)):
            self.jobs_table.setColumnWidth(JobsModel.COLUMNS.index(name), width)
        self.steps = StepList()
        self.steps.picture_wanted.connect(lambda name: show_picture(pictures / name, self))

        lower = QSplitter(Qt.Orientation.Horizontal)
        lower.setHandleWidth(12)
        lower.setChildrenCollapsible(False)
        products = _titled("Products of this session", self.jobs_table)
        self.again_button = QPushButton("Allow listing again")
        self.again_button.setToolTip("For products that were saved, but that you have deleted")
        self.again_button.clicked.connect(self._allow_again)
        self.there_button = QPushButton("It is there")
        self.there_button.clicked.connect(lambda: self._settle(there=True))
        self.not_there_button = QPushButton("It is not there")
        self.not_there_button.clicked.connect(lambda: self._settle(there=False))
        self.question = label("Look for this product in your shop. Is it there?", wrap=True)
        answers = QHBoxLayout()
        answers.setSpacing(8)
        answers.addWidget(self.question, 100)
        answers.addStretch(1)  # keeps the button small when there is no question
        for button in (self.there_button, self.not_there_button, self.again_button):
            answers.addWidget(button)
        layout = products.layout()
        if isinstance(layout, QVBoxLayout):
            layout.addLayout(answers)
        lower.addWidget(products)
        lower.addWidget(_titled("What the agent did", self.steps))
        lower.setSizes([620, 360])
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.sessions_table)
        splitter.addWidget(lower)
        splitter.setSizes([240, 400])
        self.body.addWidget(splitter, 1)
        self.sessions_table.selectionModel().selectionChanged.connect(self._session_selected)
        self.jobs_table.selectionModel().selectionChanged.connect(self._job_selected)
        self.refresh()

    def _table(self, model: _TableModel, name: str, stretch: str) -> QTableView:
        table = make_table(model, name)
        table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        header = table.horizontalHeader()
        header.setSectionResizeMode(model.COLUMNS.index(stretch), QHeaderView.ResizeMode.Stretch)
        return table

    def refresh(self) -> None:
        self.sessions_model.set_items(self._sessions.sessions())
        some = bool(self.sessions_model.items)
        unsettled = self._sessions.unsettled()
        if unsettled:
            text = (
                f"{counted(unsettled, 'product')} may be in your shop, but the app could not "
                "see it. Select each one below that says “May be listed”, and settle it."
            )
        else:
            text = "" if some else "No sessions yet. Start one in the workspace."
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.jobs_model.set_items([])
        self.steps.show_steps([])
        self.report_button.setEnabled(some)
        if some:
            self.sessions_table.selectRow(0)

    def _session_selected(self) -> None:
        rows = self.sessions_table.selectionModel().selectedRows()
        self.steps.show_steps([])
        self._show_answers(None)
        self.continue_button.setVisible(False)
        self.report_button.setEnabled(bool(rows))
        if rows:
            session: SessionRecord = self.sessions_model.items[rows[0].row()]
            left = self._service.left(session)
            self.continue_button.setVisible(left > 0)
            self.continue_button.setText(f"Continue with {counted(left, 'product')}")
            self.jobs_model.set_items(self._sessions.jobs(session.id))
            self.jobs_table.selectRow(0)

    def _job_selected(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if rows:
            job: JobRecord = self.jobs_model.items[rows[0].row()]
            self.steps.show_steps(self._sessions.steps(job.id))
            self._show_answers(job)

    def _show_answers(self, job: JobRecord | None) -> None:
        """What the user can decide about a product depends on how it ended."""
        uncertain = job is not None and job.status is JobStatus.UNCERTAIN
        for widget in (self.question, self.there_button, self.not_there_button):
            widget.setVisible(uncertain)
        self.again_button.setVisible(not uncertain)
        self.again_button.setEnabled(job is not None and job.counts_as_listed)

    def _continue(self) -> None:
        rows = self.sessions_table.selectionModel().selectedRows()
        if rows:
            self.continue_wanted.emit(self.sessions_model.items[rows[0].row()])

    def _save_report(self) -> None:
        rows = self.sessions_table.selectionModel().selectedRows()
        if not rows:
            return
        session: SessionRecord = self.sessions_model.items[rows[0].row()]
        path = ask_where_to_save(self, "Save report", self._reports.file_name(session), KINDS)
        if path:
            self.report_button.setEnabled(False)
            run_in_background(
                lambda: self._reports.save(session, path), self._report_saved, self._report_failed
            )

    def _report_saved(self, path: Path) -> None:
        self.report_button.setEnabled(True)
        offer_to_open(self, "Report saved", path)

    def _report_failed(self, error: Exception) -> None:
        self.report_button.setEnabled(True)
        QMessageBox.warning(self, "Report not saved", why_not_saved(error))

    def _settle(self, *, there: bool) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if rows:
            self._sessions.settle(self.jobs_model.items[rows[0].row()].id, there=there)
            self._show_change()

    def _show_change(self) -> None:
        """The same session and product stay selected."""
        session = self.sessions_table.selectionModel().selectedRows()[0].row()
        job = self.jobs_table.selectionModel().selectedRows()[0].row()
        self.refresh()
        self.sessions_table.selectRow(session)
        self.jobs_table.selectRow(job)
        self.changed.emit()

    def _allow_again(self) -> None:
        rows = self.jobs_table.selectionModel().selectedRows()
        if not rows:
            return
        job: JobRecord = self.jobs_model.items[rows[0].row()]
        answer = QMessageBox.question(
            self,
            "List this product again?",
            f"{job.title}\n\nThe agent will offer it again, although it may already be there. "
            "Do this if you have deleted the draft or the listing.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._sessions.allow_again(job.id)
            self._show_change()

    def apply_tokens(self, tokens: Tokens) -> None:
        self.jobs_model.tokens = tokens
        self.jobs_table.viewport().update()
        self.steps.apply_tokens(tokens)


def _titled(title: str, content: QWidget) -> QWidget:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(label(title, "cardTitle"))
    layout.addWidget(content, 1)
    return holder
