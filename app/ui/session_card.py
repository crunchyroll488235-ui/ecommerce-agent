"""The card on the dashboard that says how the last session went, and what is left to do."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout

from app.automation.session import RESULT_WORDS
from app.database.session_repository import STATE_WORDS, SessionRecord
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import Card, clear_layout, label, number_with_icon
from app.ui.workspace.status_views import JOB_ICONS, job_colour
from app.utils.text import counted


class SessionCard(Card):
    continue_wanted = Signal(object)  # a SessionRecord
    history_wanted = Signal()

    def __init__(self) -> None:
        super().__init__("Last session")
        self._tokens = LIGHT
        self._session: SessionRecord | None = None
        self._left = self._open = 0
        self.history_button = QPushButton("Open history")
        self.history_button.clicked.connect(self.history_wanted)
        self.continue_button = QPushButton()
        self.continue_button.clicked.connect(lambda: self.continue_wanted.emit(self._session))
        self.header.addWidget(self.continue_button)
        self.header.addWidget(self.history_button)
        self._content = QVBoxLayout()
        self._content.setSpacing(12)
        self.body.addLayout(self._content)

    def show_session(self, session: SessionRecord | None, left: int, unsettled: int) -> None:
        """`left` can be continued. `unsettled` products may be listed, in any session."""
        self._session, self._left, self._open = session, left, unsettled
        clear_layout(self._content)
        self.history_button.setVisible(session is not None)
        self.continue_button.setVisible(left > 0)
        self.continue_button.setText(f"Continue with {counted(left, 'product')}")
        if session is None:
            self._content.addWidget(label("No sessions yet", "strong"))
            text = "Import a spreadsheet, then let the agent practise with it."
            self._content.addWidget(label(text, "muted", wrap=True))
            return
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(f"{session.source_name}, {session.target_name}", "strong", wrap=True))
        when = f"{session.started_at.astimezone():%d %b, %H:%M}"
        words.addWidget(label(f"{when}, {STATE_WORDS[session.state].lower()}", "muted"))
        self._content.addLayout(words)
        numbers = QHBoxLayout()
        numbers.setSpacing(40)
        for status, name in RESULT_WORDS.items():
            if number := session.counts[status]:
                colour = job_colour(status, self._tokens)
                numbers.addLayout(number_with_icon(number, JOB_ICONS[status], colour, name))
        numbers.addStretch(1)
        self._content.addLayout(numbers)
        if unsettled:
            verb = "is" if unsettled == 1 else "are"
            text = (
                f"{counted(unsettled, 'product')} may be in your shop, and {verb} not settled yet. "
                "Open the history."
            )
            self._content.addWidget(label(text, "warning", wrap=True))

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.show_session(self._session, self._left, self._open)
