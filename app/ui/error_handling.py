"""Makes sure unexpected errors are logged and shown, never swallowed."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QMessageLogContext, QObject, QtMsgType, Signal, qInstallMessageHandler
from PySide6.QtWidgets import QMessageBox

log = logging.getLogger(__name__)

_QT_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


class ErrorReporter(QObject):
    """Catches errors that no other code handled."""

    _happened = Signal(str)

    def __init__(self, log_file: Path) -> None:
        super().__init__()
        self._log_file = log_file
        self._showing = False
        # A signal, because the error may come from a background thread.
        self._happened.connect(self._show)

    def install(self) -> None:
        sys.excepthook = self._on_error
        threading.excepthook = lambda args: self._on_error(
            args.exc_type, args.exc_value, args.exc_traceback
        )
        qInstallMessageHandler(_on_qt_message)

    def uninstall(self) -> None:
        sys.excepthook = sys.__excepthook__
        threading.excepthook = threading.__excepthook__
        qInstallMessageHandler(None)

    def _on_error(
        self,
        kind: type[BaseException],
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if error is None or issubclass(kind, KeyboardInterrupt | SystemExit):
            return
        log.critical("Unexpected error: %s", error, exc_info=(kind, error, trace))
        sys.__excepthook__(kind, error, trace)  # also print it for anyone using a terminal
        self._happened.emit(f"{kind.__name__}: {error}")

    def _show(self, summary: str) -> None:
        if self._showing:  # one dialog is enough if the same error repeats
            return
        self._showing = True
        try:
            QMessageBox.critical(
                None,
                "Something went wrong",
                "The app hit an unexpected error. You can keep going, but the last action may "
                f"not have finished.\n\n{summary}\n\nThe details are in the log:\n{self._log_file}",
            )
        finally:
            self._showing = False


def _on_qt_message(kind: QtMsgType, context: QMessageLogContext, message: str) -> None:
    logging.getLogger("app.qt").log(_QT_LEVELS.get(kind, logging.WARNING), message)
