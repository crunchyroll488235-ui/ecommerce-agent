"""Connects the agent to the embedded browser.

The agent works on a background thread, because reading the screen takes time. The
browser may only be touched on the UI thread. So every request is sent over with a
signal, and the agent waits for the answer.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from functools import partial
from pathlib import Path
from threading import Event
from typing import Any, TypeVar

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QUrl, Signal
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWebEngineCore import QWebEngineLoadingInfo, QWebEnginePage, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QWidget

from app.automation.frame import Frame
from app.automation.surface import Key, PageState, SurfaceClosed

T = TypeVar("T")

SMALLEST_ZOOM = 0.7  # below this, OCR starts to misread small text

_KEYS = {
    Key.ENTER: Qt.Key.Key_Return,
    Key.ESCAPE: Qt.Key.Key_Escape,
    Key.BACKSPACE: Qt.Key.Key_Backspace,
}

# Only reads. It runs in a world of its own that the page cannot see or change.
# Password fields are left out on purpose.
_VALUES_SCRIPT = """
JSON.stringify([...document.querySelectorAll("input, textarea, [contenteditable=true]")]
  .filter(e => !["password", "file", "checkbox", "radio", "hidden"].includes(e.type))
  .map(e => "value" in e ? e.value : e.innerText))
"""
_ROOM_SCRIPT = """
((x, y, down) => {
  for (let e = document.elementFromPoint(x, y); e; e = e.parentElement) {
    const moves = e === document.scrollingElement
      || /auto|scroll|overlay/.test(getComputedStyle(e).overflowY);
    const room = down ? e.scrollHeight - e.clientHeight - e.scrollTop : e.scrollTop;
    if (moves && room > 1) return true;
  }
  return false;
})(%f, %f, %s)
"""
_STATE_SCRIPT = """
(() => {
  const hit = document.elementFromPoint(%f, %f);
  if (!hit) return "";
  const e = hit.closest("input, select, textarea, [role=combobox], [contenteditable=true]");
  if (!e || e.type === "password") return "";
  let value = e.tagName === "SELECT" ? (e.selectedOptions[0]?.textContent ?? "")
    : "value" in e ? e.value : e.innerText;
  // The search field inside a dropdown is empty. What counts is the text beside it.
  if (!value) value = e.closest("[role=combobox]")?.innerText ?? "";
  return JSON.stringify({
    value: value.trim(),
    checked: e.type === "checkbox" || e.type === "radio" ? e.checked : null,
    files: [...(e.files ?? [])].map(file => file.name),
    cursor: e === document.activeElement && !e.matches("select, [type=checkbox], [type=radio]"),
  });
})()
"""


log = logging.getLogger(__name__)

_Loading = QWebEngineLoadingInfo.LoadStatus
_Domain = QWebEngineLoadingInfo.ErrorDomain
_REASONS = {
    _Domain.ConnectionErrorDomain: "There is no connection to the website.",
    _Domain.DnsErrorDomain: "The website was not found. Is the internet connection working?",
    _Domain.CertificateErrorDomain: "The website's security certificate is not valid.",
}


def _why_not_loaded(info: QWebEngineLoadingInfo) -> str:
    """Nothing if it loaded. Otherwise the reason, with the browser's own short code."""
    if info.status() == _Loading.LoadSucceededStatus:
        return ""
    if info.errorDomain() == _Domain.HttpStatusCodeDomain:
        return f"The website answered with error {info.errorCode()}."
    code = info.errorString().removeprefix("net::")
    reason = _REASONS.get(info.errorDomain(), "The page could not be opened.")
    if not code:
        return reason
    end = "" if reason.endswith("?") else "."
    return f"{reason.removesuffix('.')} ({code}){end}"


class _NoAnswer(SurfaceClosed):
    """The browser did not answer in time."""


class QtBrowserSurface(QObject):
    """Implements `BrowserSurface`. Its methods are called from the agent's thread."""

    _requested = Signal(object)  # (work, answer)
    ANSWER_WITHIN = 15  # seconds
    LOADS_WITHIN = 45

    def __init__(self, view: QWebEngineView, guard: Callable[[QWidget], None]) -> None:
        """`guard` keeps the user's own clicks away from a widget while the agent works."""
        super().__init__(view)
        self._view = view
        self._guard = guard
        self._closed = Event()
        self._crashed = Event()
        self._loads = 0
        view.loadStarted.connect(self._load_started)
        self.is_capturing = False
        self._offered: list[str] | None = None
        self._taken = False
        self._messages: list[str] = []
        self._requested.connect(self._answer, Qt.ConnectionType.QueuedConnection)

    # --- Crossing between the threads -------------------------------------

    def _ask(self, work: Callable[[Future[Any]], None], within: float = 0) -> Any:
        """Run `work` on the UI thread and wait until it fills in the answer."""
        loading, within = bool(within), within or self.ANSWER_WITHIN
        answer: Future[Any] = Future()
        self._requested.emit((work, answer))
        waited = 0.0
        while True:
            if self._closed.is_set():
                raise SurfaceClosed
            if self._crashed.is_set():
                raise SurfaceClosed("The page in the browser crashed.")
            try:
                return answer.result(timeout=0.1)
            except FutureTimeout:
                waited += 0.1
                if waited > within:
                    if not loading:
                        # A frozen page never comes back, and would block every later page.
                        self._requested.emit((self._end_frozen_page, Future()))
                    raise _NoAnswer("The page in the browser stopped responding.") from None

    def _do(self, work: Callable[[], T]) -> T:
        result: T = self._ask(lambda answer: answer.set_result(work()))
        return result

    def _answer(self, request: tuple[Callable[[Future[Any]], None], Future[Any]]) -> None:
        work, answer = request
        try:
            if self._closed.is_set():
                raise SurfaceClosed
            work(answer)
        except Exception as error:
            answer.set_exception(error)

    def _end_frozen_page(self, answer: Future[Any]) -> None:
        """Like "End page" in Chrome. It is the app's own process, for this page only."""
        process = self._view.page().renderProcessPid()
        log.warning("The page does not answer and is ended", extra={"context": {"pid": process}})
        if process > 0:
            os.kill(process, getattr(signal, "SIGKILL", signal.SIGTERM))
        answer.set_result(None)

    def _load_started(self) -> None:
        self._loads += 1
        self._crashed.clear()  # a new page gets a new process

    def page_crashed(self) -> None:
        """The process behind the page has ended. Only opening a page again helps."""
        self._crashed.set()

    def close(self) -> None:
        """Release an agent that is waiting for an answer."""
        self._closed.set()

    # --- Going somewhere --------------------------------------------------

    def open(self, address: str) -> str:
        def load(answer: Future[Any]) -> None:
            page = self._view.page()

            def changed(info: QWebEngineLoadingInfo) -> None:
                if info.status() in (_Loading.LoadStartedStatus, _Loading.LoadStoppedStatus):
                    return
                page.loadingChanged.disconnect(changed)
                if not answer.done():
                    answer.set_result(_why_not_loaded(info))

            self._messages.clear()
            self._view.stop()  # so that the answer is about this address, not an earlier one
            page.loadingChanged.connect(changed)
            self._view.load(QUrl(address))

        self._crashed.clear()
        try:
            return str(self._ask(load, within=self.LOADS_WITHIN))
        except _NoAnswer:
            return f"The page did not load within {self.LOADS_WITHIN} seconds."

    def address(self) -> str:
        return self._do(lambda: self._view.url().toString())

    def fit(self, width: int) -> bool:
        def zoom() -> bool:
            needed = self._view.width() / width if width else 1.0
            self._view.setZoomFactor(min(1.0, max(needed, SMALLEST_ZOOM)))
            return needed >= SMALLEST_ZOOM

        return self._do(zoom)

    # --- Seeing -----------------------------------------------------------

    def is_visible(self) -> bool:
        return self._do(lambda: self._view.isVisible() and not self._view.window().isMinimized())

    def redraw(self) -> None:
        # On a busy computer the browser sometimes accepts a scroll, a click or a key, but does
        # not draw what follows from it until something else asks for a new picture.
        self._run_script("requestAnimationFrame(() => {}), 1")

    def capture(self) -> Frame:
        def take() -> Frame:
            self.is_capturing = True  # nothing but the page may be drawn now
            try:
                return _picture(self._view)
            finally:
                self.is_capturing = False

        return self._do(take)

    def capture_list(self) -> Frame | None:
        def take() -> Frame | None:
            popup = self._popup()
            return _picture(popup) if popup else None

        return self._do(take)

    def state_at(self, x: float, y: float) -> PageState | None:
        zoom = self._view.zoomFactor()
        script = _STATE_SCRIPT % (x / zoom, y / zoom)
        text = self._run_script(script)
        if not isinstance(text, str) or not text:
            return None
        data = json.loads(text)
        return PageState(data["value"], data["checked"], tuple(data["files"]), data["cursor"])

    def values(self) -> list[str]:
        found = self._run_script(_VALUES_SCRIPT)
        return [str(value) for value in json.loads(str(found) or "[]")]

    def loads(self) -> int:
        return self._loads

    def asks_for_password(self) -> bool:
        return bool(self._run_script("!!document.querySelector('input[type=password]')"))

    def _run_script(self, script: str) -> object:
        """In a world of its own, where the scripts of the page cannot interfere."""
        world = QWebEngineScript.ScriptWorldId.ApplicationWorld.value
        result: object = self._ask(
            lambda answer: self._view.page().runJavaScript(script, world, answer.set_result)
        )
        return result

    def page_message(self) -> str | None:
        return self._do(lambda: self._messages.pop(0) if self._messages else None)

    # --- Acting -----------------------------------------------------------

    def click(self, x: float, y: float) -> None:
        self._do(lambda: _click(self._target(), x, y))

    def click_list(self, x: float, y: float) -> None:
        def click() -> None:
            if popup := self._popup():
                _click(popup, x, y)

        self._do(click)

    def can_scroll(self, distance: float, x: float, y: float) -> bool:
        zoom = self._view.zoomFactor()
        down = "true" if distance > 0 else "false"
        return bool(self._run_script(_ROOM_SCRIPT % (x / zoom, y / zoom, down)))

    def scroll(self, distance: float, x: float, y: float) -> None:
        self._do(lambda: _wheel(self._target(), distance, x, y))

    def scroll_list(self, distance: float) -> None:
        def scroll() -> None:
            if popup := self._popup():
                _wheel(popup, distance, popup.width() / 2, popup.height() / 2)

        self._do(scroll)

    def type_text(self, text: str) -> None:
        def type_part(part: str) -> None:
            for letter in part:
                key = Qt.Key.Key_Return if letter == "\n" else Qt.Key.Key_unknown
                _key(self._target(), key, "\r" if letter == "\n" else letter)

        # In small portions, so that the window can redraw while a long text is typed.
        for start in range(0, len(text), 20):
            self._do(partial(type_part, text[start : start + 20]))

    def press(self, key: Key) -> None:
        self._do(lambda: _key(self._target(), _KEYS[key], ""))

    def select_all(self) -> None:
        action = QWebEnginePage.WebAction.SelectAll
        self._do(lambda: self._view.page().triggerAction(action))

    def offer_files(self, files: Sequence[Path]) -> None:
        def offer() -> None:
            self._offered = [str(file) for file in files]
            self._taken = False

        self._do(offer)

    def files_were_taken(self) -> bool:
        return self._do(lambda: self._taken)

    # --- Called by the page, on the UI thread -----------------------------

    def take_offered_files(self) -> list[str] | None:
        files, self._offered = self._offered, None
        self._taken = self._taken or files is not None
        return files

    def add_message(self, message: str) -> None:
        self._messages.append(message)

    # --- Finding the right window -----------------------------------------

    def _target(self) -> QWidget:
        return self._view.focusProxy() or self._view

    def _popup(self) -> QWidget | None:
        """A native dropdown list. The browser opens it as a small window of its own."""
        for widget in QApplication.topLevelWidgets():
            is_popup = widget.windowType() in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
            if is_popup and widget.isVisible() and type(widget) is QWidget:
                self._guard(widget)
                return widget
        return None


def _picture(widget: QWidget) -> Frame:
    image = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)
    height, width = image.height(), image.width()
    data = np.frombuffer(image.constBits(), np.uint8)
    pixels = data.reshape(height, image.bytesPerLine())[:, : width * 3].reshape(height, width, 3)
    return Frame(pixels[:, :, ::-1].copy(), width / max(widget.width(), 1))


class _Clock:
    """The time of the agent's clicks, in milliseconds.

    Without a time, all of them would seem to happen at once. The browser would take two
    clicks on the same spot for a double click, even minutes apart, and mark the text there.
    Marked text is hard to read. So they are also kept apart if they really are that quick.
    """

    APART = 2000  # longer than any system waits for the second half of a double click

    def __init__(self) -> None:
        self._last = 0

    def next(self) -> int:
        self._last = max(round(time.monotonic() * 1000), self._last + self.APART)
        return self._last


_clock = _Clock()


def _click(widget: QWidget, x: float, y: float) -> None:
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    now = _clock.next()
    for kind, button, pressed in (
        (QEvent.Type.MouseMove, none, none),
        (QEvent.Type.MouseButtonPress, left, left),
        (QEvent.Type.MouseButtonRelease, left, none),
    ):
        spot = QPointF(x, y)
        screen = QPointF(widget.mapToGlobal(spot.toPoint()))
        modifiers = Qt.KeyboardModifier.NoModifier
        event = QMouseEvent(kind, spot, screen, button, pressed, modifiers)
        event.setTimestamp(now)
        QApplication.sendEvent(widget, event)


def _wheel(widget: QWidget, distance: float, x: float, y: float) -> None:
    """Scroll by an exact distance.

    A movement needs a beginning and an end. Without the end, the browser waits a moment
    for more, and then closes any dropdown that was opened in the meantime.
    """
    spot = QPointF(x, y)
    screen = QPointF(widget.mapToGlobal(spot.toPoint()))
    for phase, move in (
        (Qt.ScrollPhase.ScrollBegin, 0),
        (Qt.ScrollPhase.ScrollUpdate, round(-distance)),
        (Qt.ScrollPhase.ScrollEnd, 0),
    ):
        event = QWheelEvent(
            spot,
            screen,
            QPoint(0, move),
            QPoint(0, move),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            phase,
            False,
        )
        QApplication.sendEvent(widget, event)


def _key(widget: QWidget, key: Qt.Key, text: str) -> None:
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(widget, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, text))
