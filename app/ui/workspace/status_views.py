"""Icons, words and colours for the states of steps and products, and the list of steps."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from app.automation.session import STEP_WORDS, JobStatus, Step, StepStatus
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import IconLabel, clear_layout, label

JOB_ICONS = {
    JobStatus.PENDING: "clock",
    JobStatus.WORKING: "loader",
    JobStatus.SUBMITTING: "loader",
    JobStatus.LISTED: "circle-check",
    JobStatus.ATTENTION: "circle-alert",
    JobStatus.FAILED: "circle-x",
    JobStatus.SKIPPED: "ban",
    JobStatus.UNCERTAIN: "circle-question-mark",
}
STEP_ICONS = {
    StepStatus.RUNNING: "loader",
    StepStatus.PAUSED: "pause",
    StepStatus.ASKING: "circle-question-mark",
    StepStatus.COMPLETED: "circle-check",
    StepStatus.BY_USER: "user",
    StepStatus.ATTENTION: "circle-alert",
    StepStatus.STOPPED: "circle-stop",
    StepStatus.FAILED: "circle-x",
}


def job_colour(status: JobStatus, tokens: Tokens) -> str:
    return {
        JobStatus.WORKING: tokens.accent,
        JobStatus.SUBMITTING: tokens.accent,
        JobStatus.LISTED: tokens.ok,
        JobStatus.ATTENTION: tokens.warning,
        JobStatus.UNCERTAIN: tokens.warning,
        JobStatus.FAILED: tokens.problem,
    }.get(status, tokens.text_muted)


def step_colour(status: StepStatus, tokens: Tokens) -> str:
    return {
        StepStatus.RUNNING: tokens.accent,
        StepStatus.ASKING: tokens.accent,
        StepStatus.COMPLETED: tokens.ok,
        StepStatus.BY_USER: tokens.ok,
        StepStatus.ATTENTION: tokens.warning,
        StepStatus.FAILED: tokens.problem,
    }.get(status, tokens.text_muted)


class StepList(QScrollArea):
    """One row per step of the agent. It follows the newest step."""

    picture_wanted = Signal(str)  # a file name

    def __init__(self) -> None:
        super().__init__()
        self._tokens = LIGHT
        self.steps: dict[int, Step] = {}
        self._rows: dict[int, tuple[IconLabel, QWidget]] = {}
        self.setObjectName("stepList")
        self.viewport().setObjectName("stepList")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("stepList")
        outer = QVBoxLayout(content)
        outer.setContentsMargins(0, 0, 8, 0)
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(1, 1)
        outer.addLayout(self._grid)
        outer.addStretch(1)
        self.setWidget(content)
        # The range grows once a new row has its size. That is the moment to scroll.
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(lambda _, end: bar.setValue(end))

    def show_steps(self, steps: list[Step]) -> None:
        self.steps.clear()
        self._rows.clear()
        clear_layout(self._grid)
        for step in steps:
            self.show_step(step)

    def show_step(self, step: Step) -> None:
        self.steps[step.number] = step
        if old := self._rows.pop(step.number, None):
            for widget in old:
                self._grid.removeWidget(widget)
                widget.hide()
                widget.deleteLater()
        icon = IconLabel(18)
        icon.show_icon(STEP_ICONS[step.status], step_colour(step.status, self._tokens))
        text = QWidget()
        lines = QVBoxLayout(text)
        lines.setContentsMargins(0, 0, 0, 0)
        lines.setSpacing(1)
        before = self.steps.get(step.number - 1)
        starts_over = before is not None and step.attempt > before.attempt
        title = f"Try {step.attempt}: {step.text}" if starts_over else step.text
        lines.addWidget(label(title, "strong", wrap=True))
        words = STEP_WORDS[step.status]
        if step.detail:
            words += f": {step.detail}"
        words += f" ({step.time.astimezone():%H:%M:%S})"
        lines.addWidget(label(words, "muted", wrap=True))
        if step.picture:
            see = QPushButton("See the page")
            lines.addSpacing(5)
            see.clicked.connect(lambda _=False, name=step.picture: self.picture_wanted.emit(name))
            lines.addWidget(see, 0, Qt.AlignmentFlag.AlignLeft)
        self._grid.addWidget(icon, step.number, 0, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(text, step.number, 1)
        self._rows[step.number] = (icon, text)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        for step in list(self.steps.values()):
            self.show_step(step)
