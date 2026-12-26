"""The main window: navigation on the left, the chosen screen on the right."""

from __future__ import annotations

import binascii
import logging
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path

from PySide6.QtCore import QByteArray
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QWidget,
)

from app.config import APP_NAME, AppPaths
from app.database.models import AppRun
from app.database.repository import SettingsRepository
from app.database.session_repository import SessionRecord
from app.services.configuration_service import ConfigurationService
from app.services.diagnostics_service import CheckResult
from app.services.import_service import ImportService
from app.services.logging_service import LogEntry
from app.services.session_service import SessionService
from app.services.settings_service import SettingsService
from app.ui.dashboard import DashboardPage
from app.ui.help_page import CHAPTER_OF, HelpPage
from app.ui.history_page import HistoryPage
from app.ui.importing.session_page import NewSessionPage
from app.ui.library_page import LibraryPage
from app.ui.log_bridge import LogBridge
from app.ui.logs_page import LogsPage
from app.ui.marketplace_page import MarketplacePage
from app.ui.navigation import SCREENS
from app.ui.profiles.profiles_page import ProfilesPage
from app.ui.settings_page import SettingsPage
from app.ui.sidebar import Sidebar
from app.ui.theme import ThemeManager
from app.ui.widgets import Page
from app.ui.workspace.workspace_page import PICTURES, WorkspacePage

log = logging.getLogger(__name__)

GEOMETRY_KEY = "window_geometry"
SIDEBAR_KEY = "sidebar_collapsed"


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        paths: AppPaths,
        settings: SettingsService,
        settings_repository: SettingsRepository,
        runs: list[AppRun],
        interrupted_run: AppRun | None,
        run_checks: Callable[[], list[CheckResult]],
        log_bridge: LogBridge,
        theme: ThemeManager,
        import_service: ImportService,
        session_service: SessionService,
        configuration: ConfigurationService,
        save_support_file: Callable[[Path, Mapping[str, str]], Path],
    ) -> None:
        super().__init__()
        self._asks = True  # before closing, if there is something to lose
        self._settings_repository = settings_repository
        self._theme = theme
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(960, 600)
        self.resize(1280, 800)

        self.dashboard = DashboardPage(run_checks, interrupted_run)
        self.logs = LogsPage(paths.logs, runs, log_bridge.history, save_support_file)
        self.settings = SettingsPage(settings, paths, configuration)
        self._products = import_service.products
        self._sessions = session_service
        self.new_session = NewSessionPage(import_service)
        self.library = LibraryPage(import_service)
        self.profiles = ProfilesPage(import_service.profiles)
        self.workspace = WorkspacePage(paths.root, import_service, session_service, settings)
        self.history = HistoryPage(session_service, paths.root / PICTURES)
        self.marketplaces = MarketplacePage(settings)
        self.help = HelpPage()
        built: dict[str, Page] = {
            "dashboard": self.dashboard,
            "new_session": self.new_session,
            "products": self.library,
            "profiles": self.profiles,
            "workspace": self.workspace,
            "history": self.history,
            "marketplaces": self.marketplaces,
            "logs": self.logs,
            "settings": self.settings,
            "help": self.help,
        }

        self.sidebar = Sidebar()
        self.stack = QStackedWidget()
        self.pages: dict[str, Page] = {}
        for screen in SCREENS:
            page = built[screen.id]
            self.pages[screen.id] = page
            self.stack.addWidget(page)
            shortcut = QShortcut(QKeySequence(screen.keys), self)
            shortcut.activated.connect(lambda chosen=screen.id: self._shortcut(chosen))
            self.sidebar.buttons[screen.id].setToolTip(
                f"{screen.title} ("
                f"{shortcut.key().toString(QKeySequence.SequenceFormat.NativeText)})"
            )

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.sidebar.screen_chosen.connect(self.go_to)
        self.dashboard.open_logs.connect(lambda: self.go_to("logs"))
        self.dashboard.open_run_log.connect(self._open_run_log)
        self.dashboard.import_requested.connect(lambda: self.go_to("new_session"))
        self.dashboard.open_import.connect(self._open_import)
        self.new_session.imported.connect(lambda record: self._open_import(record.id))
        self.library.changed.connect(self._refresh_dashboard)
        self.settings.clear_browser_data.connect(self.workspace.clear_browser_data)
        self.library.changed.connect(self.workspace.refresh)
        self.library.list_wanted.connect(self._list)
        self.workspace.session_ended.connect(self.history.refresh)
        self.workspace.session_ended.connect(self._show_last_session)
        self.history.changed.connect(self._show_last_session)
        self.dashboard.session.history_wanted.connect(lambda: self.go_to("history"))
        self.dashboard.session.continue_wanted.connect(self._continue)
        self.workspace.settings_wanted.connect(lambda: self.go_to("settings"))
        self.workspace.marketplace_wanted.connect(lambda: self.go_to("marketplaces"))
        self.history.changed.connect(self.workspace.settings_changed)
        self.history.continue_wanted.connect(self._continue)
        unfinished = session_service.unfinished()
        if self.dashboard.banner and unfinished and unfinished[0].state == "interrupted":
            self.dashboard.banner.offer_session(unfinished[1])
            self.dashboard.banner.proceed.clicked.connect(lambda: self.go_to("workspace"))
        self.marketplaces.open_seller_center.connect(self._visit)
        self.marketplaces.address_wanted.connect(
            lambda: self.marketplaces.use_address(self.workspace.address)
        )
        settings.subscribe(lambda _: self.workspace.settings_changed())
        self.sidebar.collapsed_changed.connect(self._remember_sidebar)
        self.sidebar.collapse(settings_repository.get(SIDEBAR_KEY) == "true")
        self.profiles.changed.connect(self.new_session.profiles_changed)
        self.profiles.changed.connect(self.library.refresh)
        self.settings.may_load = self.profiles.may_leave
        self.settings.configuration_loaded.connect(self.profiles.reload)
        for entry in log_bridge.history:
            self.dashboard.add_entry(entry)
        log_bridge.entry_added.connect(self._add_entry)
        theme.changed.connect(self._apply_tokens)

        self._refresh_dashboard()
        self.library.refresh()
        self._apply_tokens()
        self._restore_geometry()
        self.go_to("dashboard")
        self.dashboard.refresh_checks()

    def _shortcut(self, screen_id: str) -> None:
        if screen_id == "help":  # at the chapter for the screen that is open now
            here = next(key for key, page in self.pages.items() if page.isVisible())
            if here in CHAPTER_OF:
                self.help.show_chapter(CHAPTER_OF[here])
        self.go_to(screen_id)

    def go_to(self, screen_id: str) -> None:
        self.stack.setCurrentWidget(self.pages[screen_id])
        self.sidebar.select(screen_id)
        self.stack.setFocus()  # otherwise Qt picks a button in the sidebar

    def _add_entry(self, entry: LogEntry) -> None:
        self.dashboard.add_entry(entry)
        self.logs.add_entry(entry)

    def _open_import(self, import_id: str) -> None:
        self.library.refresh(import_id)
        self._refresh_dashboard()
        self.workspace.refresh(import_id)
        self.go_to("products")

    def _continue(self, session: SessionRecord) -> None:
        if self.workspace.is_running:
            QMessageBox.information(
                self,
                "A session is running",
                "Finish or stop it first. Then you can continue the other one.",
            )
            return
        self.workspace.prepare_to_continue(session)
        self.go_to("workspace")

    def _visit(self, address: str) -> None:
        self.go_to("workspace")  # this also creates the browser, on first use
        self.workspace.visit(address)

    def _list(self, import_id: str) -> None:
        self.workspace.refresh(import_id)
        self.go_to("workspace")

    def _remember_sidebar(self, collapsed: bool) -> None:
        try:
            self._settings_repository.save({SIDEBAR_KEY: "true" if collapsed else "false"})
        except sqlite3.Error as error:
            log.warning("The sidebar was not remembered", extra={"context": {"error": str(error)}})

    def _refresh_dashboard(self) -> None:
        self.dashboard.show_imports(self._products.imports())
        self._show_last_session()

    def _show_last_session(self) -> None:
        session = next(iter(self._sessions.sessions.sessions()), None)
        left = self._sessions.left(session) if session else 0
        self.dashboard.session.show_session(session, left, self._sessions.sessions.unsettled())

    def _open_run_log(self, log_file: str) -> None:
        self.logs.show_run(log_file)
        self.go_to("logs")

    def _apply_tokens(self) -> None:
        self.sidebar.apply_tokens(self._theme.tokens)
        for page in self.pages.values():
            page.apply_tokens(self._theme.tokens)

    def _restore_geometry(self) -> None:
        saved = self._settings_repository.get(GEOMETRY_KEY)
        if saved is None:
            return
        try:
            data = binascii.a2b_base64(saved.encode())
        except ValueError:
            data = b""
        # Qt checks the data itself, and moves the window back if a monitor is gone.
        if not self.restoreGeometry(QByteArray(data)):
            log.warning("The saved window position was not valid, so it was ignored")

    def close_without_asking(self) -> None:
        """For a system shutdown, when nobody may be there to answer a question."""
        self._asks = False
        for dialog in QApplication.topLevelWidgets():
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()
        self.close()
        QApplication.quit()

    def release(self) -> None:
        """Stop the agent and let go of the browser. Harmless if that happened already."""
        self.workspace.shut_down()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._asks and not (self.workspace.may_leave() and self.profiles.may_leave()):
            event.ignore()
            return
        self.release()
        geometry = bytes(self.saveGeometry().data())
        try:
            self._settings_repository.save(
                {GEOMETRY_KEY: binascii.b2a_base64(geometry, newline=False).decode()}
            )
        except sqlite3.Error as error:
            # Losing the window position is no reason to keep someone from closing the app.
            log.warning(
                "The window position could not be saved", extra={"context": {"error": str(error)}}
            )
        event.accept()
