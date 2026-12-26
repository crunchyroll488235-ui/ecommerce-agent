"""How far the session is: a bar, the numbers, and the time."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime

from PySide6.QtCore import QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QWidget

from app.automation.session import JobStatus
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import IconLabel, label
from app.ui.workspace.status_views import JOB_ICONS, job_colour
from app.utils.text import duration

_GROUPS = (
    ("Listed", JobStatus.LISTED, (JobStatus.LISTED,)),
    ("Working", JobStatus.WORKING, (JobStatus.WORKING, JobStatus.SUBMITTING)),
    ("Waiting", JobStatus.PENDING, (JobStatus.PENDING,)),
    ("Need attention", JobStatus.ATTENTION, (JobStatus.ATTENTION, JobStatus.UNCERTAIN)),
    ("Failed", JobStatus.FAILED, (JobStatus.FAILED,)),
    ("Skipped", JobStatus.SKIPPED, (JobStatus.SKIPPED,)),
)
_BUSY = (JobStatus.WORKING, JobStatus.SUBMITTING)


class ProgressStrip(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._tokens = LIGHT
        self._started: datetime | None = None
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setAccessibleName("Progress of the session")
        self.bar.setMinimumWidth(48)
        self.percent = label("0 %", "strong")
        self.time = label("00:00", "mono")
        self.numbers = {name: label("0", "strong") for name, _, _ in _GROUPS}
        self._icons = {name: IconLabel(16) for name, _, _ in _GROUPS}
        self._words = {name: label(name, "muted") for name, _, _ in _GROUPS}
        self._row = row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        row.addWidget(self.bar, 1)
        row.addWidget(self.percent)
        self._groups = {name: self._group(name) for name, _, _ in _GROUPS}
        for group in self._groups.values():
            row.addWidget(group)
        row.addWidget(self.time)
        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick)

    def _group(self, name: str) -> QWidget:
        """Icon, number and word of one status."""
        group = QWidget()
        group.setToolTip(name)
        self.numbers[name].setAccessibleName(name)
        row = QHBoxLayout(group)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        for part in (self._icons[name], self.numbers[name], self._words[name]):
            row.addWidget(part)
        return group

    def say_drafts(self, drafts: bool) -> None:
        """A saved draft is not listed yet, so do not call it that."""
        self._words["Listed"].setText("Drafts" if drafts else "Listed")
        self._groups["Listed"].setToolTip("Drafts saved" if drafts else "Listed")

    def start(self) -> None:
        self._started = datetime.now(UTC)
        self._clock.start()
        self._tick()

    def stop(self) -> None:
        self._tick()
        self._clock.stop()

    def _tick(self) -> None:
        if self._started:
            self.time.setText(duration(self._started, datetime.now(UTC)))

    def show_statuses(self, statuses: Iterable[JobStatus], *, asking: bool = False) -> None:
        """`asking`: the agent waits for the user, so its product needs attention now."""
        counts = Counter(statuses)
        total = sum(counts.values())
        for name, _, members in _GROUPS:
            number = sum(counts[status] for status in members)
            if asking and name == "Working":
                number = 0
            elif asking and name == "Need attention":
                number += sum(counts[status] for status in _BUSY)
            self.numbers[name].setText(f"{number:,}")
        done = total - counts[JobStatus.PENDING] - sum(counts[status] for status in _BUSY)
        self.bar.setMaximum(max(total, 1))
        self.bar.setValue(done)
        self.percent.setText(f"{round(100 * done / total) if total else 0} %")
        self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """In a narrow window, leave out the zeros first and then the words."""
        for zeros, words in ((True, True), (False, True), (False, False)):
            for name, number in self.numbers.items():
                shown = zeros or number.text() != "0" or name == "Listed"
                self._groups[name].setVisible(shown)
                self._words[name].setVisible(words)
            if self._row.sizeHint().width() <= self.width():
                return

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        for name, status, _ in _GROUPS:
            self._icons[name].show_icon(JOB_ICONS[status], job_colour(status, tokens))
