"""The spreadsheet beside the browser. It shows which product the agent is working on."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView, QVBoxLayout, QWidget

from app.automation.session import JOB_WORDS, JobStatus
from app.services.session_service import SessionPlan
from app.ui import icons
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import TintDelegate, label, make_table
from app.ui.workspace.status_views import JOB_ICONS, job_colour
from app.utils.text import counted

Index = QModelIndex | QPersistentModelIndex


class SessionTableModel(QAbstractTableModel):
    """Column 0 is the status. The others are the spreadsheet's own, unchanged."""

    def __init__(self) -> None:
        super().__init__()
        self.plan: SessionPlan | None = None
        self.current: int | None = None  # the row of the table the agent works on
        self.asking = False  # the agent waits for the user, on the current row
        self.tokens = LIGHT
        self._status: dict[int, tuple[JobStatus, str]] = {}  # spreadsheet row -> status, detail

    def set_plan(self, plan: SessionPlan | None) -> None:
        self.beginResetModel()
        self.plan = plan
        self.current, self.asking = None, False
        self._status = {job.row: (job.status, job.detail) for job in plan.jobs} if plan else {}
        self.endResetModel()

    def set_status(self, source_row: int, status: JobStatus, detail: str) -> int | None:
        """Returns the position in the table."""
        self._status[source_row] = (status, detail)
        position = self.position(source_row)
        if position is not None:
            if status in (JobStatus.WORKING, JobStatus.SUBMITTING):
                self.current = position
            elif self.current == position:
                self.current = None
            last = self.columnCount() - 1
            self.dataChanged.emit(self.index(position, 0), self.index(position, last))
        return position

    def set_asking(self, asking: bool) -> None:
        if asking != self.asking:
            self.asking = asking
            if self.current is not None:
                cell = self.index(self.current, 0)
                self.dataChanged.emit(cell, cell)

    def position(self, source_row: int) -> int | None:
        rows = self.plan.table.rows if self.plan else ()
        return next((n for n, row in enumerate(rows) if row.number == source_row), None)

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return len(self.plan.table.rows) if self.plan and not parent.isValid() else 0

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return len(self.plan.table.columns) + 1 if self.plan and not parent.isValid() else 0

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if self.plan is None:
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Horizontal:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return str(self.plan.table.rows[section].number)
        if section == 0:
            return "Status\n "
        column = self.plan.table.columns[section - 1]
        target = self.plan.matched.get(column)
        return f"{column}\n{f'fills {target}' if target else 'not used'}"

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if self.plan is None:
            return None
        row = self.plan.table.rows[index.row()]
        known = self._status.get(row.number)
        if index.column() == 0:
            return self._status_cell(row.number, known, role) or self._background(index, role)
        value = row.values[index.column() - 1]
        if role == Qt.ItemDataRole.DisplayRole:
            return " ".join(value[:200].split())
        if role == Qt.ItemDataRole.ToolTipRole:
            return value[:1000] if value.strip() else "Empty"
        if role == Qt.ItemDataRole.ForegroundRole and known is None:
            return QColor(self.tokens.text_muted)
        if role == Qt.ItemDataRole.BackgroundRole and not value.strip():
            return QColor(self.tokens.warning_soft)
        return self._background(index, role)

    def _status_cell(self, number: int, known: tuple[JobStatus, str] | None, role: int) -> Any:
        if self.plan is None:
            return None
        reason = self.plan.held_back.get(number, "")
        asks = self.asking and self.current is not None and self.current == self.position(number)
        if known and asks:
            known = (JobStatus.ATTENTION, "The agent waits for you.")
        if role == Qt.ItemDataRole.DisplayRole:
            if asks:
                return "Waits for you"
            if known and known[0] is JobStatus.LISTED and self.plan.adapter.saves_drafts:
                return "Draft saved"
            return JOB_WORDS[known[0]] if known else "Not listed"
        if role == Qt.ItemDataRole.ToolTipRole:
            return (known[1] or JOB_WORDS[known[0]]) if known else reason
        if role == Qt.ItemDataRole.DecorationRole:
            name = JOB_ICONS[known[0]] if known else "ban"
            colour = job_colour(known[0], self.tokens) if known else self.tokens.text_muted
            return icons.icon(name, colour, 16)
        if role == Qt.ItemDataRole.ForegroundRole and known is None:
            return QColor(self.tokens.text_muted)
        return None

    def _background(self, index: Index, role: int) -> Any:
        if role == Qt.ItemDataRole.BackgroundRole and index.row() == self.current:
            return QColor(self.tokens.accent_soft)
        if role == Qt.ItemDataRole.BackgroundRole and self.plan:
            status = self._status.get(self.plan.table.rows[index.row()].number)
            if status and status[0] is JobStatus.LISTED:
                return QColor(self.tokens.ok_soft)
        return None


class SpreadsheetPanel(QWidget):
    row_chosen = Signal(int)  # the row number in the spreadsheet

    def __init__(self) -> None:
        super().__init__()
        self.title = label("No spreadsheet yet", "cardTitle")
        self.model = SessionTableModel()
        self.table = make_table(self.model, "Products of this session")
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.verticalHeader().show()
        self.table.setItemDelegate(TintDelegate(self.table))
        self.table.clicked.connect(self._clicked)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.title)
        layout.addWidget(self.table, 1)

    def show_plan(self, plan: SessionPlan | None) -> None:
        self.model.set_plan(plan)
        if plan is None:
            self.title.setText("No spreadsheet yet")
            return
        self.title.setText(f"{plan.source_name}: {counted(len(plan.jobs), 'product')} to list")
        self.table.resizeColumnsToContents()
        for column in range(self.model.columnCount()):
            width = self.table.columnWidth(column) + 16
            self.table.setColumnWidth(column, max(80, min(width, 240)))
        self.table.setColumnWidth(0, 150)

    def show_status(self, source_row: int, status: JobStatus, detail: str) -> None:
        position = self.model.set_status(source_row, status, detail)
        if position is not None and status is JobStatus.WORKING:
            # Bring the current product into view, without moving sideways.
            self.table.scrollTo(self.model.index(position, 0))

    def _clicked(self, index: QModelIndex) -> None:
        if self.model.plan:
            self.row_chosen.emit(self.model.plan.table.rows[index.row()].number)

    def apply_tokens(self, tokens: Tokens) -> None:
        self.model.tokens = tokens
        self.table.viewport().update()
