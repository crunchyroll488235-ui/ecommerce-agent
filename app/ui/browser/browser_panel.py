"""The embedded browser: a real Chromium that the user and the agent share.

Exactly one of them is in control. While the agent works, the user's clicks and keys
are kept away from the page, because both at once would confuse the form.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Sequence
from pathlib import Path

import shiboken6
from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEnginePermission, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.automation.frame import Rect
from app.ui.browser.qt_surface import QtBrowserSurface
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import IconLabel, label, set_style

log = logging.getLogger(__name__)

CLEAR_MARKER = "clear-at-next-start"

_USER_INPUT = {
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.MouseMove,
    QEvent.Type.Wheel,
    QEvent.Type.KeyPress,
    QEvent.Type.KeyRelease,
    QEvent.Type.InputMethod,
    QEvent.Type.ContextMenu,
    QEvent.Type.DragEnter,
    QEvent.Type.Drop,
    QEvent.Type.TouchBegin,
}


class AgentPage(QWebEnginePage):
    """A page whose questions go to the agent while it works, and to the user otherwise."""

    def __init__(self, profile: QWebEngineProfile, parent: QObject) -> None:
        super().__init__(profile, parent)
        self.surface: QtBrowserSurface | None = None
        self.agent_works = False
        # Pages may not use the camera, location or notifications.
        self.permissionRequested.connect(self._deny)

    def _deny(self, permission: QWebEnginePermission) -> None:
        permission.deny()

    def chooseFiles(
        self,
        mode: QWebEnginePage.FileSelectionMode,
        old_files: Sequence[str],
        accepted_types: Sequence[str],
    ) -> list[str]:
        if self.agent_works and self.surface:
            return self.surface.take_offered_files() or []
        return super().chooseFiles(mode, old_files, accepted_types)

    def javaScriptAlert(self, origin: QUrl | str, message: str) -> None:
        if self.agent_works and self.surface:
            self.surface.add_message(message)
        else:
            super().javaScriptAlert(origin, message)

    def javaScriptConfirm(self, origin: QUrl | str, message: str) -> bool:
        if self.agent_works and self.surface:
            self.surface.add_message(message)
            return False  # the agent never agrees to something on its own
        return super().javaScriptConfirm(origin, message)

    def createWindow(self, kind: QWebEnginePage.WebWindowType) -> QWebEnginePage:
        return self  # links that want a new window open here, where the user can see them


class AgentPointer(QWidget):
    """Draws a frame around the element the agent is using. It never reaches the page.

    It is only for the user. In the agent's own pictures it could hide a label, or look
    like one more field.
    """

    def __init__(self, parent: QWidget, surface: QtBrowserSurface) -> None:
        super().__init__(parent)
        self._surface = surface
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._area: Rect | None = None
        self.colour = QColor(LIGHT.accent)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear)

    def show_area(self, area: Rect) -> None:
        self._area = area
        self._timer.start(1500)
        self.update()

    def clear(self) -> None:
        self._area = None
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._area is None or self._surface.is_capturing:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = self._area.inset(-4)
        painter.setPen(QPen(self.colour, 3))
        painter.drawRoundedRect(QRectF(area.x, area.y, area.width, area.height), 8, 8)


class BrowserPanel(QWidget):
    crashed = Signal()

    def __init__(self, storage: Path) -> None:
        """`storage` keeps cookies and sign-ins, separate from the user's own browser."""
        super().__init__()
        self._locked = False
        self._storage = storage
        if (storage / CLEAR_MARKER).exists():
            shutil.rmtree(storage, ignore_errors=True)
        self._profile = QWebEngineProfile("listing-agent", self)
        self._profile.setPersistentStoragePath(str(storage / "storage"))
        self._profile.setCachePath(str(storage / "cache"))
        self.view = QWebEngineView()
        self.page = AgentPage(self._profile, self.view)
        self.view.setPage(self.page)
        self.surface = QtBrowserSurface(self.view, self.guard)
        self.page.surface = self.surface

        self.back = QPushButton("Back")
        self.back.clicked.connect(self.view.back)
        self.reload = QPushButton("Reload")
        self.reload.clicked.connect(self.view.reload)
        self.address = QLineEdit()
        self.address.setAccessibleName("Address")
        self.address.setPlaceholderText("Web address")
        self.address.returnPressed.connect(self._go)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        for widget in (self.back, self.reload, self.address):
            bar.addWidget(widget)

        self.control_icon = IconLabel(16)
        self.control_text = label(role="strong")
        control = QHBoxLayout()
        control.setSpacing(8)
        control.addWidget(self.control_icon)
        control.addWidget(self.control_text, 1)

        self.stage = QWidget()
        self.stage.setObjectName("browserStage")
        self.stage.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        stage_layout = QVBoxLayout(self.stage)
        stage_layout.setContentsMargins(3, 3, 3, 3)
        stage_layout.addWidget(self.view)
        self.pointer = AgentPointer(self.view, self.surface)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(bar)
        layout.addWidget(self.stage, 1)
        layout.addLayout(control)

        self.view.urlChanged.connect(self._show_address)
        self.view.installEventFilter(self)
        self.page.renderProcessTerminated.connect(self._page_crashed)
        self._tokens = LIGHT
        self._show_control()

    # --- Who is in control ------------------------------------------------

    def lock(self) -> None:
        """The agent takes over. The user can watch, but not touch the page."""
        self._locked = self.page.agent_works = True
        self._guard_view()
        self._show_control()

    def unlock(self) -> None:
        self._locked = self.page.agent_works = False
        self.pointer.clear()
        self._show_control()

    def _guard_view(self) -> None:
        """Watch the widgets inside the view. The browser can replace them at any time."""
        for widget in self.view.findChildren(QWidget):
            if widget is not self.pointer:
                self.guard(widget)

    def guard(self, widget: QWidget) -> None:
        widget.installEventFilter(self)  # Qt keeps only one entry if it is installed twice

    def _show_control(self) -> None:
        for widget in (self.back, self.reload, self.address):
            widget.setEnabled(not self._locked)
        set_style(self.stage, "agent", "true" if self._locked else "false")
        self.control_text.setText(
            "The agent is in control. Your clicks do not reach the page."
            if self._locked
            else "You are in control of the browser."
        )
        name, colour = ("bot", self._tokens.accent) if self._locked else ("user", self._tokens.text)
        self.control_icon.show_icon(name, colour)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self.view:
            if kind == QEvent.Type.Resize:
                self.pointer.setGeometry(self.view.rect())
                self.pointer.raise_()
            elif kind == QEvent.Type.ChildPolished:
                self._guard_view()
        # Real input comes from the system and is marked "spontaneous". The agent's is not.
        return self._locked and kind in _USER_INPUT and event.spontaneous()

    # --- Pages ------------------------------------------------------------

    def open(self, address: QUrl) -> None:
        self.view.load(address)

    def _go(self) -> None:
        address = QUrl.fromUserInput(self.address.text().strip())
        if address.isValid() and not address.isEmpty():
            self.open(address)

    def _show_address(self, address: QUrl) -> None:
        self.address.setText(address.toString())
        self.address.setCursorPosition(0)

    def _page_crashed(self, status: object, code: int) -> None:
        log.error("The browser page crashed", extra={"context": {"code": code}})
        self.surface.page_crashed()
        self.crashed.emit()

    def clear_data(self) -> None:
        """Cookies and cache go now. The rest is locked by the browser until the next start."""
        self._profile.cookieStore().deleteAllCookies()
        self._profile.clearHttpCache()
        self.clear_storage_later(self._storage)

    @staticmethod
    def clear_storage_later(storage: Path) -> None:
        storage.mkdir(parents=True, exist_ok=True)
        (storage / CLEAR_MARKER).touch()

    def shut_down(self) -> None:
        """Release a waiting agent, and the page before its profile, as Qt requires."""
        self.unlock()
        self.surface.close()
        shiboken6.delete(self.page)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.pointer.setGeometry(self.view.rect())

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self.pointer.colour = QColor(LIGHT.accent)  # pages are light in both themes
        self._show_control()
