"""The navigation bar on the left."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.config import APP_NAME
from app.ui import icons
from app.ui.navigation import SCREENS, Screen
from app.ui.theme import Tokens
from app.ui.widgets import label


class Sidebar(QFrame):
    screen_chosen = Signal(str)
    collapsed_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("appSidebar")
        self.is_collapsed = False
        self._tokens: Tokens | None = None
        self._wide_only: list[QWidget] = []
        self.buttons: dict[str, QPushButton] = {}
        self._group = QButtonGroup(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 20, 12, 16)
        layout.setSpacing(2)
        name = label(APP_NAME, "appName")
        name.setContentsMargins(10, 0, 0, 14)
        self._wide_only.append(name)
        layout.addWidget(name)
        for screen in SCREENS:
            if screen.id == "settings":
                layout.addStretch(1)
            layout.addWidget(self._button(screen))
        version = label(f"Version {__version__}", "tag")
        version.setContentsMargins(10, 8, 0, 0)
        self._wide_only.append(version)
        layout.addWidget(version)
        self.collapse_button = QPushButton()
        self.collapse_button.setIconSize(QSize(18, 18))
        self.collapse_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.collapse_button.clicked.connect(self._toggle)
        layout.addWidget(self.collapse_button)
        self.collapse(False)

    def _button(self, screen: Screen) -> QPushButton:
        button = QPushButton(f"  {screen.title}")
        button.setCheckable(True)
        button.setIconSize(QSize(18, 18))
        # Reachable with Tab, but a mouse click does not leave a focus ring behind.
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setAccessibleName(screen.title)
        button.clicked.connect(lambda: self.screen_chosen.emit(screen.id))
        self._group.addButton(button)
        self.buttons[screen.id] = button
        return button

    def _toggle(self) -> None:
        self.collapse(not self.is_collapsed)
        self.collapsed_changed.emit(self.is_collapsed)

    def collapse(self, collapsed: bool) -> None:
        """Show only the icons, which leaves more room for the workspace."""
        self.is_collapsed = collapsed
        self.setFixedWidth(68 if collapsed else 276)
        for widget in self._wide_only:
            widget.setVisible(not collapsed)
        for screen in SCREENS:
            self.buttons[screen.id].setText("" if collapsed else f"  {screen.title}")
        self.collapse_button.setText("" if collapsed else "  Hide names")
        name = "Show names" if collapsed else "Hide names"
        self.collapse_button.setAccessibleName(name)
        self.collapse_button.setToolTip(name)
        if self._tokens:
            self.apply_tokens(self._tokens)

    def select(self, screen_id: str) -> None:
        self.buttons[screen_id].setChecked(True)

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        name = "panel-left-open" if self.is_collapsed else "panel-left-close"
        self.collapse_button.setIcon(icons.icon(name, tokens.sidebar_text))
        for screen in SCREENS:
            self.buttons[screen.id].setIcon(icons.icon(screen.icon, tokens.sidebar_text))
