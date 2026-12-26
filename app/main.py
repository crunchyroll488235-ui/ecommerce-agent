"""Starts the app: builds each part in order and connects them.

This is the only file that knows about every layer.
"""

from __future__ import annotations

import argparse
import logging
import os
import platform
import signal
import sqlite3
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

from PySide6 import __version__ as qt_version
from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app import __version__
from app.config import APP_NAME, AppPaths
from app.data.problem_pictures import ProblemPictures
from app.database.connection import Database, DatabaseError
from app.database.migrations import migrate
from app.database.product_repository import MappingRepository, ProductRepository
from app.database.profile_repository import ProfileRepository
from app.database.repository import RunRepository, SettingsRepository
from app.database.session_repository import SessionRepository
from app.services.configuration_service import ConfigurationService
from app.services.diagnostics_service import run_checks
from app.services.import_service import ImportService
from app.services.logging_service import LoggingService
from app.services.profile_service import ProfileService
from app.services.session_service import SessionService
from app.services.settings_service import AppSettings, LogDetail, SettingsService, Theme
from app.services.support_service import SupportService
from app.ui.background import wait_for_background_work
from app.ui.error_handling import ErrorReporter
from app.ui.log_bridge import LogBridge
from app.ui.main_window import MainWindow
from app.ui.theme import ThemeManager
from app.ui.workspace.workspace_page import PICTURES

log = logging.getLogger(__name__)


# Python runs one thread at a time and lets a busy one keep going for 5 ms. Drawing the
# window takes hundreds of short turns, so with a busy worker it would visibly stutter.
THREAD_TURN_SECONDS = 0.0005


def main(arguments: Sequence[str] | None = None) -> int:
    sys.setswitchinterval(THREAD_TURN_SECONDS)
    options = _parse(arguments)
    app = QApplication([APP_NAME])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    theme = ThemeManager(app)
    theme.apply(Theme.SYSTEM)  # so that even startup messages look right
    paths = AppPaths(options.data_dir or _default_data_dir())

    try:
        paths.create()
    except OSError as error:
        return _refuse(f"The data folder could not be created.\n\n{paths.root}\n\n{error}")

    # Two copies working on the same products could list something twice.
    lock = QLockFile(str(paths.lock_file))
    lock.setStaleLockTime(0)  # a lock only expires when the program that made it is gone
    if not lock.tryLock(100):
        if lock.error() == QLockFile.LockError.LockFailedError:
            return _refuse(f"{APP_NAME} is already open. Look for its window on your taskbar.")
        return _refuse(f"The data folder cannot be written to.\n\n{paths.root}")

    try:
        return _run(app, paths, theme)
    finally:
        lock.unlock()


def _run(app: QApplication, paths: AppPaths, theme: ThemeManager) -> int:
    requests = _CloseRequests()
    run_id = uuid.uuid4().hex
    logs = LoggingService(paths.logs, run_id)
    try:
        logs.start()
    except OSError as error:
        return _refuse(f"The log file could not be created.\n\n{logs.file}\n\n{error}")
    bridge = LogBridge()
    logs.add_listener(bridge.receive)
    errors = ErrorReporter(logs.file)
    errors.install()
    log.info(
        "App started",
        extra={
            "context": {
                "version": __version__,
                "python": platform.python_version(),
                "qt": qt_version,
                "system": platform.platform(),
            }
        },
    )

    try:
        database = Database(paths.database)
        runs = RunRepository(database)
        try:
            migrate(database, paths.backups)
            interrupted = runs.start(run_id, __version__, logs.file.name)
            settings_repository = SettingsRepository(database)
            settings = SettingsService(settings_repository)
            recent_runs = runs.recent()
            sessions = SessionRepository(database)
            uncertain = sessions.close_interrupted()
        except (DatabaseError, sqlite3.Error) as error:
            log.critical("The database could not be opened", exc_info=error)
            return _refuse(str(error))
        if interrupted:
            log.warning(
                "The previous run did not close properly",
                extra={"context": {"log_file": interrupted.log_file}},
            )

        if uncertain:
            log.warning(
                "The app closed while a listing was being saved. It may be listed already",
                extra={"context": {"products": uncertain}},
            )

        def apply_settings(current: AppSettings) -> None:
            theme.apply(current.theme)
            logs.set_detailed(current.log_detail is LogDetail.DETAILED)

        apply_settings(settings.current)
        settings.subscribe(apply_settings)
        logs.delete_older_than(settings.current.log_retention_days)
        ProblemPictures(paths.root / PICTURES).delete_older_than(
            settings.current.log_retention_days
        )

        profiles = ProfileService(ProfileRepository(database))
        window = MainWindow(
            paths=paths,
            settings=settings,
            settings_repository=settings_repository,
            runs=recent_runs,
            interrupted_run=interrupted,
            run_checks=lambda: run_checks(paths, database),
            save_support_file=lambda path, facts: SupportService(database, paths.logs).save(
                path, settings.current, run_checks(paths, database), facts
            ),
            log_bridge=bridge,
            theme=theme,
            session_service=SessionService(ProductRepository(database), sessions),
            import_service=ImportService(
                ProductRepository(database),
                MappingRepository(database),
                profiles,
            ),
            configuration=ConfigurationService(database, paths.backups, settings, profiles),
        )
        window.show()
        requests.watch(window)
        exit_code = app.exec()
        requests.stop()

        window.release()  # however the app ended, nobody may keep waiting for it
        finished = wait_for_background_work()
        if not finished:
            log.warning("Closed while background work was still running")
        runs.finish(run_id)
        log.info("App closed")
    finally:
        errors.uninstall()
        logs.stop()
    if not finished:
        # Everything is stored. A process that stays behind would block the next start.
        os._exit(exit_code)
    return exit_code


class _CloseRequests:
    """Lets Ctrl+C in the terminal, or a system shutdown, close the app cleanly.

    It listens from the very start. A request that comes before there is a window is
    remembered. Python only notices these signals while it is running Python code, and Qt
    can wait for a long time without doing so. The timer gives Python a regular turn.
    """

    def __init__(self) -> None:
        self._window: MainWindow | None = None
        self._requested = False
        for name in (signal.SIGINT, signal.SIGTERM):
            signal.signal(name, lambda *_: self._close())
        self._timer = QTimer()
        self._timer.timeout.connect(lambda: None)
        self._timer.start(500)

    def _close(self) -> None:
        self._requested = True
        if self._window:
            self._window.close_without_asking()

    def watch(self, window: MainWindow) -> None:
        self._window = window
        if self._requested:
            QTimer.singleShot(0, window.close_without_asking)

    def stop(self) -> None:
        self._timer.stop()


def _refuse(message: str) -> int:
    """Explain why the app cannot start."""
    print(message, file=sys.stderr)
    QMessageBox.warning(None, f"{APP_NAME} cannot start", message)
    return 1


def _default_data_dir() -> Path:
    location = QStandardPaths.StandardLocation.AppDataLocation
    return Path(QStandardPaths.writableLocation(location))


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app", description=APP_NAME)
    parser.add_argument(
        "--data-dir",
        type=lambda text: Path(text).expanduser().resolve(),
        help="keep the database and logs in this folder instead of the default one",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser.parse_args(arguments)


if __name__ == "__main__":
    sys.exit(main())
