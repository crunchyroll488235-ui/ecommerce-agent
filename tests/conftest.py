"""Shared test setup. pytest runs this before any test."""

import os

# Draw windows in memory, so tests work without a screen and nothing pops up.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
if hasattr(os, "geteuid") and os.geteuid() == 0:
    # Chromium's sandbox refuses to run as root, which is common in containers.
    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import AppPaths
from app.database.connection import Database
from app.database.migrations import migrate
from app.database.product_repository import MappingRepository, ProductRepository
from app.database.profile_repository import ProfileRepository
from app.database.repository import SettingsRepository
from app.database.session_repository import SessionRepository
from app.services.configuration_service import ConfigurationService
from app.services.diagnostics_service import CheckResult, CheckStatus
from app.services.import_service import ImportService
from app.services.profile_service import ProfileService
from app.services.session_service import SessionService
from app.services.settings_service import SettingsService
from app.services.support_service import SupportService
from app.ui.log_bridge import LogBridge
from app.ui.main_window import MainWindow
from app.ui.theme import ThemeManager


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    result = AppPaths(tmp_path / "data folder é")  # a space and an accent, on purpose
    result.create()
    return result


@pytest.fixture
def database(paths: AppPaths) -> Database:
    result = Database(paths.database)
    migrate(result, paths.backups)
    return result


@pytest.fixture
def import_service(database: Database) -> ImportService:
    return ImportService(
        ProductRepository(database),
        MappingRepository(database),
        ProfileService(ProfileRepository(database)),
    )


@pytest.fixture
def session_service(database: Database) -> SessionService:
    return SessionService(ProductRepository(database), SessionRepository(database))


@pytest.fixture
def build(qtbot, qapp, paths, database, import_service, session_service):
    """Builds the real main window, with system checks we control."""

    themes = []

    def _build(*, runs=(), interrupted=None, checks=None):
        repository = SettingsRepository(database)
        settings = SettingsService(repository)
        theme = ThemeManager(qapp)
        themes.append(theme)
        theme.apply(settings.current.theme)
        settings.subscribe(lambda current: theme.apply(current.theme))
        bridge = LogBridge()
        window = MainWindow(
            paths=paths,
            settings=settings,
            settings_repository=repository,
            runs=list(runs),
            interrupted_run=interrupted,
            run_checks=checks or (lambda: [CheckResult("Disk", CheckStatus.OK, "Fine")]),
            log_bridge=bridge,
            theme=theme,
            import_service=import_service,
            session_service=session_service,
            save_support_file=lambda path, facts: SupportService(database, paths.logs).save(
                path, settings.current, [], facts
            ),
            configuration=ConfigurationService(
                database, paths.backups, settings, import_service.profiles
            ),
        )
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(window.dashboard.check_button.isEnabled)
        return SimpleNamespace(
            window=window, settings=settings, theme=theme, bridge=bridge, repository=repository
        )

    yield _build
    # Each theme manager follows the system colours. Old ones would restyle later tests.
    for theme in themes:
        qapp.styleHints().colorSchemeChanged.disconnect(theme._refresh)
