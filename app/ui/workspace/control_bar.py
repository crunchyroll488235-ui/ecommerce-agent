"""The buttons that fit the moment, and a sentence that says what is going on."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from app.automation.session import Question, SessionState, StateChanged
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import IconLabel, label, set_style
from app.utils.text import counted

State = SessionState

# name -> text on the button
_BUTTONS = {
    "approve": "Approve listing",
    "resume": "Resume",
    "return": "Return control to agent",
    "again": "Try again",
    "look": "Look again",
    "saved": "It was saved",
    "not_saved": "It was not saved",
    "leave": "Leave it as it is",
    "continue": "Continue now",
    "pause": "Pause",
    "manual": "Take control",
    "skip": "Skip product",
    "stop": "Stop",
}
_SHOWN: dict[SessionState | Question, tuple[str, ...]] = {
    State.WORKING: ("pause", "manual", "skip", "stop"),
    State.PAUSED: ("resume", "manual", "skip", "stop"),
    State.MANUAL: ("return", "skip", "stop"),
    State.WAITING: ("continue", "pause", "stop"),
    State.LOOKING: ("stop",),
    Question.APPROVE: ("approve", "skip", "stop"),
    Question.STEP: ("again", "leave", "skip", "stop"),
    Question.REFUSED: ("again", "skip", "stop"),
    Question.RESULT: ("look", "saved", "not_saved", "skip", "stop"),
    Question.TROUBLE: ("again", "skip", "stop"),
    Question.BY_USER: ("not_saved", "saved", "skip", "stop"),
    Question.RETRY: ("continue", "skip", "pause", "stop"),
}
_PRIMARY = {"approve", "resume", "return", "again", "look", "continue"}
_ICONS = {
    State.WORKING: "bot",
    State.PAUSED: "pause",
    State.MANUAL: "user",
    State.ATTENTION: "circle-alert",
    State.APPROVAL: "circle-question-mark",
    State.WAITING: "clock",
    State.LOOKING: "bot",
    State.FINISHED: "circle-check",
    State.STOPPED: "circle-stop",
}


class ControlBar(QFrame):
    pressed = Signal(str)  # one of the names in _BUTTONS

    def __init__(self, setup: QWidget) -> None:
        """`setup` is shown while no session is running."""
        super().__init__()
        self.setObjectName("card")
        self._tokens = LIGHT
        self._change: StateChanged | None = None
        self._idle = False  # no session has run yet
        self._setup = setup
        self.icon = IconLabel(20)
        self.text = label(wrap=True)
        self.buttons: dict[str, QPushButton] = {}
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for name, text in _BUTTONS.items():
            button = QPushButton(text)
            if name in _PRIMARY:
                button.setProperty("role", "primary")
            button.clicked.connect(lambda _=False, chosen=name: self._press(chosen))
            button.hide()
            self.buttons[name] = button
            buttons.addWidget(button)
        buttons.addStretch(1)
        sentence = QHBoxLayout()
        sentence.setSpacing(10)
        sentence.addWidget(self.icon)
        sentence.addWidget(self.text, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)
        layout.addLayout(sentence)
        layout.addLayout(buttons)
        layout.addWidget(setup)
        self._countdown = QTimer(self)
        self._countdown.setInterval(250)
        self._countdown.timeout.connect(self._show_text)

    def _press(self, name: str) -> None:
        # Away from the buttons. Otherwise the focus moves on by itself, for example to
        # "Stop", and the next press of the space bar would end the session.
        self.setFocus()
        # One press counts once. The next state brings the buttons back.
        for button in self.buttons.values():
            button.setEnabled(button.text() == _BUTTONS["stop"] and name != "stop")
        self.pressed.emit(name)

    def show_state(self, change: StateChanged, *, idle: bool = False) -> None:
        self._change, self._idle = change, idle
        shown = _SHOWN.get(change.question or change.state, ())
        for name, button in self.buttons.items():
            button.setVisible(name in shown)
            button.setEnabled(True)
        self._setup.setVisible(change.state.is_over)
        if change.until:
            self._countdown.start()
        else:
            self._countdown.stop()
        self._show_text()

    def show_idle(self, text: str) -> None:
        self.show_state(StateChanged(SessionState.FINISHED, text), idle=True)

    def say(self, text: str, role: str = "") -> None:
        self.text.setText(text)
        set_style(self.text, "role", role)

    def _show_text(self) -> None:
        if self._change is None:
            return
        text = self._change.text
        if self._change.until:
            left = max(0, round((self._change.until - datetime.now(UTC)).total_seconds()))
            text = f"{text} in {counted(left, 'second')}."
        if self._idle:
            self.say(text)
            self.icon.show_icon("bot", self._tokens.text_muted)
            return
        worry = self._change.state is SessionState.ATTENTION
        self.say(text, "warning" if worry else "")
        colour = {
            SessionState.ATTENTION: self._tokens.warning,
            SessionState.APPROVAL: self._tokens.accent,
            SessionState.WORKING: self._tokens.accent,
            SessionState.FINISHED: self._tokens.ok,
        }.get(self._change.state, self._tokens.text_muted)
        self.icon.show_icon(_ICONS[self._change.state], colour)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._show_text()
