"""The first screen: is everything ready, and what happened recently?"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.database.models import AppRun, ImportRecord, ProductStatus
from app.services.diagnostics_service import CheckResult, CheckStatus
from app.services.logging_service import LogEntry
from app.ui.background import run_in_background
from app.ui.product_browser import STATUS_ICONS, STATUS_WORDS, status_colour
from app.ui.session_card import SessionCard
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import Card, IconLabel, Page, clear_layout, label, number_with_icon
from app.utils.text import counted

RECENT_ENTRIES = 8
QT_MESSAGES = "app.qt"
RECENT_IMPORTS = 5
STACK_BELOW_WIDTH = 860

_CHECK_ICONS = {
    CheckStatus.OK: "circle-check",
    CheckStatus.PROBLEM: "circle-x",
}
_CHECK_WORDS = {
    CheckStatus.OK: "Ready",
    CheckStatus.PROBLEM: "Problem",
}


class InterruptedBanner(QFrame):
    """Tells the user that the previous run crashed or was killed."""

    def __init__(self, run: AppRun) -> None:
        super().__init__()
        self.setObjectName("banner")
        self.proceed = QPushButton("Continue the session")
        self.proceed.setProperty("role", "primary")
        self.proceed.hide()
        self.open_log = QPushButton("View its log")
        self.dismiss = QPushButton("Dismiss")
        self.dismiss.clicked.connect(self.hide)
        self.icon = IconLabel(20)
        started = f"{run.started_at.astimezone():%d %b %Y at %H:%M}"
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(label("The app did not close properly last time", "strong", wrap=True))
        self.detail = label(f"That run started on {started}.", "muted", wrap=True)
        text.addWidget(self.detail)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        layout.addWidget(self.icon)
        layout.addLayout(text, 1)
        layout.addWidget(self.proceed)
        layout.addWidget(self.open_log)
        layout.addWidget(self.dismiss)

    def offer_session(self, left: int) -> None:
        self.detail.setText(f"The agent was working, with {counted(left, 'product')} left.")
        self.proceed.show()


class DashboardPage(Page):
    open_logs = Signal()
    open_run_log = Signal(str)
    import_requested = Signal()
    open_import = Signal(str)

    def __init__(
        self,
        run_checks: Callable[[], list[CheckResult]],
        interrupted_run: AppRun | None,
    ) -> None:
        super().__init__("Dashboard")
        self._run_checks = run_checks
        self._results: list[CheckResult] = []
        self._entries: list[LogEntry] = []
        self._imports: list[ImportRecord] = []
        self._tokens: Tokens | None = None

        self.banner: InterruptedBanner | None = None
        if interrupted_run:
            self.banner = InterruptedBanner(interrupted_run)
            log_file = interrupted_run.log_file
            self.banner.open_log.clicked.connect(lambda: self.open_run_log.emit(log_file))
            self.body.addWidget(self.banner)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(16)
        left_layout.addWidget(self._products_card())
        self.session = SessionCard()
        left_layout.addWidget(self.session)
        left_layout.addWidget(self._activity_card())
        left_layout.addStretch(1)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self._checks_card())
        right_layout.addStretch(1)

        self._columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._columns.setSpacing(16)
        self._columns.addWidget(left, 3)
        self._columns.addWidget(right, 2)
        self.body.addLayout(self._columns)
        self.body.addStretch(1)

    # --- Products ---------------------------------------------------------

    def _products_card(self) -> Card:
        card = Card("Products")
        self.import_button = QPushButton("Import a spreadsheet")
        self.import_button.setProperty("role", "primary")
        self.import_button.clicked.connect(self.import_requested)
        card.header.addWidget(self.import_button)
        self._products = QVBoxLayout()
        self._products.setSpacing(12)
        card.body.addLayout(self._products)
        return card

    def show_imports(self, imports: list[ImportRecord]) -> None:
        self._imports = imports
        clear_layout(self._products)
        if not imports:
            self._products.addWidget(label("No products yet", "strong"))
            self._products.addWidget(
                label("Import an Excel or CSV file to fill your library.", "muted", wrap=True)
            )
            return
        totals = QHBoxLayout()
        totals.setSpacing(40)
        for status, words in STATUS_WORDS.items():
            totals.addLayout(self._total(status, words))
        totals.addStretch(1)
        self._products.addLayout(totals)
        for record in imports[:RECENT_IMPORTS]:
            self._products.addLayout(self._import_row(record))
        if len(imports) > RECENT_IMPORTS:
            more = counted(len(imports) - RECENT_IMPORTS, "older spreadsheet")
            self._products.addWidget(label(f"And {more} in the library.", "muted"))

    def _total(self, status: ProductStatus, words: str) -> QVBoxLayout:
        number = sum(record.counts[status] for record in self._imports)
        colour = status_colour(status, self._tokens or LIGHT)
        return number_with_icon(number, STATUS_ICONS[status], colour, words)

    def _import_row(self, record: ImportRecord) -> QHBoxLayout:
        row = QHBoxLayout()
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(label(Path(record.file_path).name, "strong", wrap=True))
        when = f"{record.imported_at.astimezone():%d %b, %H:%M}"
        detail = f"{counted(record.total, 'product')}, {when}"
        if held := record.counts[ProductStatus.HELD]:
            detail += f", {held:,} {'needs' if held == 1 else 'need'} attention"
        text.addWidget(label(detail, "muted", wrap=True))
        row.addLayout(text, 1)
        button = QPushButton("Open")
        button.setAccessibleName(f"Open {Path(record.file_path).name}")
        button.clicked.connect(lambda _=False, chosen=record.id: self.open_import.emit(chosen))
        row.addWidget(button)
        return row

    # --- Recent activity --------------------------------------------------

    def _activity_card(self) -> Card:
        card = Card("Recent activity")
        button = QPushButton("Open logs")
        button.clicked.connect(self.open_logs)
        card.header.addWidget(button)
        self._activity = QGridLayout()
        self._activity.setHorizontalSpacing(16)
        self._activity.setVerticalSpacing(8)
        self._activity.setColumnStretch(1, 1)
        card.body.addLayout(self._activity)
        self._activity_rows: list[tuple[QLabel, QLabel]] = []
        for row in range(RECENT_ENTRIES):
            when, message = label(role="mono"), label(wrap=True)
            when.hide()
            message.hide()
            self._activity.addWidget(when, row, 0, Qt.AlignmentFlag.AlignBaseline)
            self._activity.addWidget(message, row, 1, Qt.AlignmentFlag.AlignBaseline)
            self._activity_rows.append((when, message))
        return card

    def add_entry(self, entry: LogEntry) -> None:
        if entry.level == "DEBUG" or entry.source == QT_MESSAGES:
            return  # the window system talks about graphics cards, which helps nobody here
        self._entries = [entry, *self._entries][:RECENT_ENTRIES]
        for (when, message), item in zip(self._activity_rows, self._entries, strict=False):
            when.setText(f"{item.time.astimezone():%H:%M:%S}")
            prefix = "" if item.level == "INFO" else f"{item.level.capitalize()}: "
            message.setText(prefix + item.message)
            when.show()
            message.show()

    # --- System checks ----------------------------------------------------

    def _checks_card(self) -> Card:
        card = Card("System checks")
        self.check_button = QPushButton("Check again")
        self.check_button.clicked.connect(self.refresh_checks)
        card.header.addWidget(self.check_button)
        self._checks = QVBoxLayout()
        self._checks.setSpacing(14)
        card.body.addLayout(self._checks)
        return card

    def refresh_checks(self) -> None:
        self.check_button.setEnabled(False)
        self.check_button.setText("Checking…")
        run_in_background(self._run_checks, self._show_checks, self._checks_failed)

    def _show_checks(self, results: list[CheckResult]) -> None:
        self._results = results
        self._checks_finished()
        self._draw_checks()

    def _checks_failed(self, error: Exception) -> None:
        detail = f"{error}. The log has the details"
        self._show_checks([CheckResult("Checks did not finish", CheckStatus.PROBLEM, detail)])

    def _checks_finished(self) -> None:
        self.check_button.setEnabled(True)
        self.check_button.setText("Check again")

    def _draw_checks(self) -> None:
        clear_layout(self._checks)
        for result in self._results:
            self._checks.addWidget(self._check_row(result))

    def _check_row(self, result: CheckResult) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        mark = IconLabel(18)
        if self._tokens:
            colour = {
                CheckStatus.OK: self._tokens.ok,
                CheckStatus.PROBLEM: self._tokens.problem,
            }[result.status]
            mark.show_icon(_CHECK_ICONS[result.status], colour)
        layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(label(result.title, "strong"))
        text.addWidget(label(result.detail, "muted", wrap=True))
        layout.addLayout(text, 1)
        # The word matters: never rely on the icon colour alone.
        layout.addWidget(label(_CHECK_WORDS[result.status], "muted"), 0, Qt.AlignmentFlag.AlignTop)
        return row

    # --- Appearance -------------------------------------------------------

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.show_imports(self._imports)
        self.session.apply_tokens(tokens)
        if self.banner:
            self.banner.icon.show_icon("triangle-alert", tokens.warning)
        self._draw_checks()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        narrow = event.size().width() < STACK_BELOW_WIDTH
        self._columns.setDirection(
            QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        )
