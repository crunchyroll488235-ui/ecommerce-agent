"""Lists products like the real app, in a process of its own that a test can kill.

usage: python session_process.py <data folder> <port of the web shop> <milliseconds>

It kills itself that long after the first click on Save, or never if the number is negative.

It starts a session, or continues the one that was interrupted, as the user would.
"""

import os
import signal
import sys
import time
from pathlib import Path

import conftest  # noqa: F401  (sets up drawing in memory)
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from web_shop import use_web_shop

from app.automation.session import JobChanged, JobStatus
from app.database.connection import Database
from app.database.migrations import migrate
from app.database.product_repository import MappingRepository, ProductRepository
from app.database.profile_repository import ProfileRepository
from app.database.repository import SettingsRepository
from app.database.session_repository import SessionRepository
from app.services.import_service import ImportService
from app.services.profile_service import ProfileService
from app.services.session_service import SessionService
from app.services.settings_service import SettingsService
from app.ui.workspace.workspace_page import WorkspacePage

folder, port, kill_after = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
use_web_shop(port)
qt = QApplication([])
database = Database(folder / "test.db")
migrate(database, folder)
products = ProductRepository(database)
sessions = SessionRepository(database)
sessions.close_interrupted()
imports = ImportService(
    products, MappingRepository(database), ProfileService(ProfileRepository(database))
)
if not products.imports():
    file = imports.open_file(folder / "products.csv")
    start = imports.starting_point(file.table, "general")
    mapping = {key: item.source for key, item in start.suggestions.items()}
    imports.save(file, start.profile, mapping, imports.check(file, start.profile, mapping))
settings = SettingsService(SettingsRepository(database))
settings.update(approve_each=False, seconds_between_products=0)
page = WorkspacePage(folder, imports, SessionService(products, sessions), settings)


def die_while_saving(event):
    saving = isinstance(event, JobChanged) and event.status is JobStatus.SUBMITTING
    if saving and kill_after >= 0:
        QTimer.singleShot(kill_after, lambda: os.kill(os.getpid(), signal.SIGKILL))


page._event.connect(die_while_saving)
page.resize(1100, 720)
page.show()
end = time.monotonic() + 1.2
while time.monotonic() < end:
    qt.processEvents(QEventLoop.ProcessEventsFlag.WaitForMoreEvents, 30)
if page.again_button.isVisibleTo(page):
    page.again_button.click()
elif not sessions.sessions():
    page.start_button.click()
while page.is_running:
    qt.processEvents(QEventLoop.ProcessEventsFlag.WaitForMoreEvents, 30)
print(page.controls.text.text())
os._exit(0)
