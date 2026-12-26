"""Runs slow work off the UI thread.

Qt draws the window and handles clicks on one thread. If that thread is busy, the
window freezes. It is the same problem as blocking the event loop in JavaScript,
except that Python can use real threads for the slow part:

    run_in_background(slow_function, on_done=self._show, on_error=self._failed)

`on_done` and `on_error` must be methods of a QObject (any widget). Qt then calls
them on the UI thread, where touching widgets is safe.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)


class _Signals(QObject):
    done = Signal(object)
    error = Signal(object)


class _Task(QRunnable):
    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self._work = work
        self.signals = _Signals()
        self.setAutoDelete(False)

    def run(self) -> None:
        try:
            result = self._work()
        except Exception as error:
            log.exception("Background work failed")
            self.signals.error.emit(error)
        else:
            self.signals.done.emit(result)


# Python would otherwise free a task while Qt is still using it.
_active: set[_Task] = set()


def run_in_background(
    work: Callable[[], Any],
    on_done: Callable[[Any], None],
    on_error: Callable[[Exception], None],
) -> None:
    task = _Task(work)
    _active.add(task)
    task.signals.done.connect(on_done)
    task.signals.error.connect(on_error)
    task.signals.done.connect(lambda _: _active.discard(task))
    task.signals.error.connect(lambda _: _active.discard(task))
    QThreadPool.globalInstance().start(task)


def wait_for_background_work(milliseconds: int = 12_000) -> bool:
    """Give running work time to finish before the app closes."""
    return QThreadPool.globalInstance().waitForDone(milliseconds)
