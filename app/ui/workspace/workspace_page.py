"""The Live Agent Workspace: the browser, your spreadsheet, and the agent between them.

The agent runs on its own thread. It reports with events, which arrive here through a Qt
signal. The buttons send commands back to the controller.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.automation.controller import SessionController
from app.automation.form_check import CHECK, FormCheck, FormReport
from app.automation.frame import Rect
from app.automation.interaction_engine import InteractionEngine
from app.automation.ocr_engine import OcrEngine, OcrError
from app.automation.session import (
    Job,
    JobChanged,
    JobStatus,
    SessionEvent,
    SessionState,
    StateChanged,
    Step,
    StepChanged,
)
from app.data.file_manager import FileManager
from app.data.problem_pictures import ProblemPictures
from app.database.models import ImportRecord, ProductStatus
from app.database.session_repository import SessionRecord
from app.marketplace.base_adapter import MarketplaceAdapter
from app.marketplace.practice_adapter import FOLDER, Trouble
from app.marketplace.tiktok_adapter import TikTokShop
from app.schemas.listing_schema import ListingProfile
from app.services.import_service import ImportService
from app.services.session_service import (
    REPEATABLE,
    TARGET_NAMES,
    TARGET_OF,
    SessionPlan,
    SessionService,
    Target,
    adapter_for,
    missing_setup,
    options_from,
    targets_for,
)
from app.services.settings_service import SettingsService
from app.ui.background import run_in_background
from app.ui.browser.browser_panel import BrowserPanel
from app.ui.picture_dialog import show_picture
from app.ui.theme import LIGHT, Tokens
from app.ui.widgets import ComboBox, Page, label, set_style
from app.ui.workspace.control_bar import ControlBar
from app.ui.workspace.progress_strip import ProgressStrip
from app.ui.workspace.spreadsheet_panel import SpreadsheetPanel
from app.ui.workspace.status_views import StepList
from app.utils.text import counted

log = logging.getLogger(__name__)

PRACTICE = "practice"
PICTURES = "problems"  # the folder with pictures of pages where the agent got stuck
COMFORTABLE_ZOOM = 0.8
TOO_NARROW = "The browser is too narrow for this page. Make the window wider, then try again."
_TROUBLES = {
    Trouble.NONE: "The form works normally",
    Trouble.SLOW: "The page is slow",
    Trouble.MISSING_OPTION: "A dropdown option is missing",
    Trouble.IGNORES_TYPING: "The price field cuts off what is typed",
    Trouble.NOTICE: "A notice covers the form",
    Trouble.FREEZES: "The page freezes once",
    Trouble.RELOADS: "The page loads again halfway, once",
    Trouble.FORGETS: "The form empties itself halfway, once",
    Trouble.UNREACHABLE: "The website cannot be reached at first",
    Trouble.SILENT: "The page does not confirm the save",
}


class WorkspacePage(Page):
    session_ended = Signal()
    settings_wanted = Signal()
    marketplace_wanted = Signal()
    # Sent from the agent's thread. Qt delivers them on the UI thread, in order.
    _event = Signal(object)
    _pointed = Signal(object)
    _hidden = Signal(bool)

    def __init__(
        self,
        folder: Path,
        imports: ImportService,
        sessions: SessionService,
        settings: SettingsService,
        make_ocr: Callable[[], OcrEngine] = OcrEngine,
    ) -> None:
        """`folder` keeps the browser's sign-ins and the downloaded photos."""
        super().__init__("Live Agent Workspace", scrolls=False)
        self._folder = folder
        self._imports = imports
        self._sessions = sessions
        self._settings = settings
        self._make_ocr = make_ocr
        self._tokens = LIGHT
        self.controller: SessionController | None = None
        self.plan: SessionPlan | None = None
        self.is_running = False
        self._records: list[ImportRecord] = []
        self._jobs: dict[str, Job] = {}  # copies for the screen; the agent has its own
        self._steps: dict[str, list[Step]] = {}
        self._shown_job = ""  # whose steps are on screen
        self._following = True  # show the product the agent is working on
        self._asking = False  # the agent waits for the user
        self._check: FormCheck | None = None
        self._released = False  # the browser is gone, because the app is closing
        self._target_for = ""  # the import that the chosen target belongs to
        self._unfinished: tuple[SessionRecord, int] | None = None  # and how many are left
        self._pictures = ProblemPictures(folder / PICTURES)
        self.browser: BrowserPanel | None = None  # made on first use: a browser is heavy

        self.progress = ProgressStrip()
        self.body.setSpacing(12)
        self.body.addWidget(self.progress)
        self._browser_side = QWidget()
        browser_layout = QVBoxLayout(self._browser_side)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        self.spreadsheet = SpreadsheetPanel()
        self.spreadsheet.row_chosen.connect(self._row_chosen)
        right = QSplitter(Qt.Orientation.Vertical)
        right.setHandleWidth(12)
        right.setChildrenCollapsible(False)
        right.addWidget(self.spreadsheet)
        right.addWidget(self._activity())
        right.setSizes([260, 300])
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._browser_side)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([580, 400])
        self._splitter = splitter
        self.body.addWidget(splitter, 1)
        self.controls = ControlBar(self._setup())
        self.controls.pressed.connect(self._command)
        self.body.addWidget(self.controls)

        self._event.connect(self._show_event)
        self._pointed.connect(self._show_pointer)
        self._hidden.connect(self._show_hidden)
        self.refresh()

    # --- Building ---------------------------------------------------------

    def _activity(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        self.activity_title = label("Activity", "cardTitle", wrap=True)
        self.follow_button = QPushButton("Back to the current product")
        self.follow_button.clicked.connect(self._follow)
        self.follow_button.hide()
        heading.addWidget(self.activity_title, 1)
        heading.addWidget(self.follow_button)
        layout.addLayout(heading)
        self.steps = StepList()
        self.steps.picture_wanted.connect(
            lambda name: show_picture(self._pictures.folder / name, self)
        )
        layout.addWidget(self.steps, 1)
        return panel

    def _setup(self) -> QWidget:
        """What to list, shown while no session is running."""
        setup = QWidget()
        row = QHBoxLayout(setup)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.source = ComboBox()
        self.source.setAccessibleName("What to list")
        self.source.setMinimumWidth(220)
        self.source.activated.connect(self._source_chosen)
        self.target = ComboBox()
        self.target.setAccessibleName("Where to list")
        self.target.activated.connect(self._target_chosen)
        self.trouble = ComboBox()
        self.trouble.setAccessibleName("How the practice form behaves")
        for kind, text in _TROUBLES.items():
            self.trouble.addItem(text, kind)
        self.trouble.activated.connect(self._source_chosen)
        self.start_button = QPushButton("Start")
        self.start_button.setProperty("role", "primary")
        self.start_button.clicked.connect(self.start)
        self.again_button = QPushButton()
        self.again_button.clicked.connect(self._start_again)
        self.again_button.hide()
        self.setup_button = QPushButton("Open Marketplace Settings")
        self.setup_button.setProperty("role", "primary")
        self.setup_button.clicked.connect(self.marketplace_wanted)
        self.check_button = QPushButton("Check the form")
        self.check_button.setToolTip("Looks for every field. Clicks and types nothing.")
        self.check_button.clicked.connect(self.check_form)
        settings = QPushButton("Settings")
        settings.clicked.connect(self.settings_wanted)
        for widget in (
            self.source,
            self.target,
            self.trouble,
            self.start_button,
            self.again_button,
            self.setup_button,
            self.check_button,
            settings,
        ):
            row.addWidget(widget)
        row.addStretch(1)
        return setup

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.browser is None:
            self.browser = BrowserPanel(self._folder / "browser")
            self.browser.apply_tokens(self._tokens)
            self.browser.crashed.connect(self._browser_crashed)
            layout = self._browser_side.layout()
            if layout:
                layout.addWidget(self.browser)
            self.browser.open(QUrl.fromLocalFile(str(FOLDER / "form.html")))

    # --- Choosing what to list --------------------------------------------

    def refresh(self, import_id: str | None = None) -> None:
        """The library has changed, or the user wants to list a certain spreadsheet."""
        if self.is_running:
            return
        self._unfinished = self._sessions.unfinished()
        first_time = self.source.count() == 0
        wanted = import_id or self.source.currentData()
        if first_time and self._unfinished and not import_id:
            wanted = self._unfinished[0].import_id  # go on where the user was
        self._records = self._imports.products.imports()
        self.source.clear()
        for record in self._records:
            ready = counted(record.counts[ProductStatus.READY], "product")
            self.source.addItem(f"{Path(record.file_path).name}, {ready} ready", record.id)
        self.source.addItem("Practice product, invented", PRACTICE)
        self.source.setCurrentIndex(max(self.source.findData(wanted), 0))
        self._source_chosen()

    def settings_changed(self) -> None:
        """Keeps the result of a session that has just ended, and its Continue button."""
        if self.controller is None:
            self.refresh()

    def _source_chosen(self) -> None:
        record = self._record()
        self.trouble.setVisible(record is None)
        self.target.setVisible(record is not None)
        if record is not None:
            # A choice belongs to its spreadsheet. Another one starts with its usual target.
            same = self._target_for == record.id
            before = self.target.currentData() if same else None
            self._target_for = record.id
            self.target.clear()
            for target in targets_for(ListingProfile.model_validate_json(record.profile)):
                self.target.addItem(TARGET_NAMES[target], target)
            if not same and self._unfinished and self._unfinished[0].import_id == record.id:
                name = self._unfinished[0].target_name
                before = TARGET_OF.get(name)
            self.target.setCurrentIndex(max(self.target.findData(before), 0))
        self._show_plan(self._make_plan())

    def _target_chosen(self) -> None:
        self._show_plan(self._make_plan())

    def _target(self) -> Target:
        """Qt hands back plain text. An unknown one raises an error instead of being ignored."""
        return Target(self.target.currentData())

    def _record(self) -> ImportRecord | None:
        chosen = self.source.currentData()
        return next((item for item in self._records if item.id == chosen), None)

    def _make_plan(self) -> SessionPlan:
        record, settings = self._record(), self._settings.current
        if record is None:
            return self._sessions.practice_plan(Trouble(self.trouble.currentData()))
        adapter = adapter_for(self._target(), settings)
        return self._sessions.plan(record, settings.products_per_session, adapter)

    def _show_plan(self, plan: SessionPlan) -> None:
        self.plan = plan
        self.controller = None
        self._jobs = {job.id: job for job in plan.jobs}
        self._steps = {job.id: [] for job in plan.jobs}
        self._shown_job, self._following = "", True
        self.spreadsheet.show_plan(plan)
        self.progress.say_drafts(plan.adapter.saves_drafts)
        self.steps.show_steps([])
        self.activity_title.setText("Activity")
        self.follow_button.hide()
        self.progress.show_statuses(job.status for job in plan.jobs)
        self.start_button.setText(f"List {counted(len(plan.jobs), 'product')}")
        set_style(self.start_button, "role", "primary")
        self.start_button.setEnabled(bool(plan.jobs))
        target = self._target() if plan.import_id else None
        unready = target is not None and missing_setup(target, self._settings.current)
        self.setup_button.setVisible(unready)
        self.start_button.setVisible(not unready)
        self.check_button.setVisible(isinstance(plan.adapter, TikTokShop) and not unready)
        left = self._left_from_last_time(plan) if not unready else 0
        self._offer_to_continue(left)
        text = self._reminder(left) if left else _introduction(plan, unready)
        self.controls.show_idle(text + self._open_questions(plan))

    def _left_from_last_time(self, plan: SessionPlan) -> int:
        """Only for the spreadsheet and the place of that session."""
        if self._unfinished is None:
            return 0
        session, left = self._unfinished
        same = (session.import_id, session.target_name) == (plan.import_id, plan.adapter.name)
        return left if same else 0

    def _open_questions(self, plan: SessionPlan) -> str:
        if plan.import_id is None:
            return ""
        number = self._sessions.sessions.unsettled(plan.import_id, plan.adapter.name)
        if not number:
            return ""
        return f" {counted(number, 'product')} may be there already. See Automation History."

    def _reminder(self, left: int) -> str:
        crashed = self._unfinished is not None and self._unfinished[0].state == "interrupted"
        return (
            f"{'The app closed during the last session' if crashed else 'The last session ended'} "
            f"with {counted(left, 'product')} left. What was saved is not repeated."
        )

    def _offer_to_continue(self, left: int) -> None:
        self.again_button.setVisible(left > 0)
        others = f"the other {left:,}" if left > 1 else "the other one"
        self.again_button.setText(f"Continue with {others}")
        # Going on comes first: starting over would list finished products once more.
        set_style(self.again_button, "role", "primary")
        set_style(self.start_button, "role", "" if left else "primary")

    def prepare_to_continue(self, session: SessionRecord) -> None:
        """Chosen in the history. The user still presses Start."""
        if self.is_running:
            return
        plan = self._sessions.resume(session, self._settings.current)
        if plan is None:
            self.controls.say("The spreadsheet of that session was removed.", "problem")
            return
        index = self.source.findData(session.import_id)
        self.source.setCurrentIndex(index)
        self._target_for = ""
        self._source_chosen()
        self.target.setCurrentIndex(max(self.target.findData(TARGET_OF[session.target_name]), 0))
        self._unfinished = None  # the user has chosen, so do not suggest something else
        self._show_plan(plan)

    # --- Running ----------------------------------------------------------

    def start(self) -> None:
        if not self.is_running and self.browser:
            if self.controller:  # a session has just ended; begin with a fresh plan
                self._show_plan(self._make_plan())
            self._run()

    def _start_again(self) -> None:
        if self.is_running or self.plan is None:
            return
        if self.controller:  # a session has just ended
            plan = self._sessions.again(self.plan, self.controller.jobs)
        elif self._unfinished:  # it ended before the app was started
            resumed = self._sessions.resume(self._unfinished[0], self._settings.current)
            if resumed is None:
                return
            plan = resumed
        else:
            return
        self._unfinished = None
        self._show_plan(plan)
        self._run()

    def _run(self) -> None:
        if self.plan is None or self.browser is None or not self.plan.jobs:
            return
        try:
            ocr = self._make_ocr()
            store = self._sessions.begin(self.plan)
        except (OcrError, sqlite3.Error) as error:
            log.error("A session could not start", extra={"context": {"error": str(error)}})
            self.controls.say(str(error), "problem")
            return
        surface, adapter = self.browser.surface, self.plan.adapter
        self._make_room(adapter.page_width)
        controller = SessionController(
            [Job(**{**vars(job), "steps": []}) for job in self.plan.jobs],
            self.plan.profile,
            adapter,
            surface,
            lambda checkpoint: self._engine(ocr, checkpoint, adapter),
            FileManager(self._folder / "photos"),
            store,
            options_from(self._settings.current, adapter),
            self._event.emit,
            self._pictures,
        )
        self.controller = controller
        self.is_running = True
        self._keep_focus()
        self.browser.lock()
        self.progress.start()
        log.info(
            "Session started",
            extra={"context": {"source": self.plan.source_name, "products": len(self.plan.jobs)}},
        )
        run_in_background(controller.run, self._ended, self._broke)

    def check_form(self) -> None:
        """Only look: which fields of the form can the agent find?"""
        if self.is_running or self.browser is None or self.plan is None:
            return
        try:
            ocr = self._make_ocr()
        except OcrError as error:
            self.controls.say(str(error), "problem")
            return
        plan, surface = self.plan, self.browser.surface
        self._show_plan(plan)
        self._steps[CHECK], self._shown_job = [], CHECK
        self.activity_title.setText("Check of the form")
        self._make_room(plan.adapter.page_width)
        check = FormCheck(
            plan.profile,
            plan.adapter,
            lambda checkpoint: self._engine(ocr, checkpoint, plan.adapter),
            self._event.emit,
        )
        self._check = check
        self.is_running = True
        self._keep_focus()
        self.browser.lock()

        def look() -> FormReport:
            if plan.adapter.is_practice:
                surface.open(plan.adapter.new_listing_address(plan.profile, {}))
            if not surface.fit(plan.adapter.page_width):
                return FormReport(0, (), TOO_NARROW)
            return check.run()

        run_in_background(look, self._checked, self._broke)

    def _checked(self, report: FormReport) -> None:
        self.is_running, self._check = False, None
        if self.browser:
            self.browser.unlock()
        self.controls.show_idle(report.summary)

    def _engine(
        self, ocr: OcrEngine, checkpoint: Callable[[], None], adapter: MarketplaceAdapter
    ) -> InteractionEngine:
        if self.browser is None:
            raise RuntimeError("The agent needs the browser")
        return InteractionEngine(
            self.browser.surface,
            ocr,
            point_at=self._pointed.emit,
            on_waiting=self._hidden.emit,
            checkpoint=checkpoint,
            obstacle=adapter.obstacle,
        )

    def _keep_focus(self) -> None:
        """The start buttons disappear now. Without this, the focus would move on to the page
        and land on its first button, where the space bar could press it."""
        self.controls.setFocus()

    def _make_room(self, width: int) -> None:
        """Give the browser the space that a wide page needs, if the window has it."""
        total = sum(self._splitter.sizes())
        wanted = min(round(width * COMFORTABLE_ZOOM) + 12, total - 300)
        if width and self._splitter.sizes()[0] < wanted:
            self._splitter.setSizes([wanted, total - wanted])

    def visit(self, address: str) -> None:
        """Open a page for the user. The agent is not involved."""
        if self.browser and not self.is_running:
            self.browser.open(QUrl(address))

    @property
    def address(self) -> str:
        return self.browser.view.url().toString() if self.browser else ""

    def _command(self, name: str) -> None:
        if self._check is not None:
            self._check.stop()  # the only button there is during a check
            return
        if self.controller is None:
            return
        controller = self.controller
        if name in ("return", "again", "look", "approve", "not_saved") and self.browser:
            self.browser.lock()  # at once, not only when the agent answers
        {
            "approve": controller.approve,
            "resume": controller.resume,
            "return": controller.resume,
            "again": controller.try_again,
            "look": controller.try_again,
            "saved": controller.leave_as_it_is,
            "not_saved": controller.was_not_saved,
            "leave": controller.leave_as_it_is,
            "continue": controller.continue_now,
            "pause": controller.pause,
            "manual": controller.take_control,
            "skip": controller.skip_product,
            "stop": controller.stop,
        }[name]()
        if name in ("pause", "manual", "stop", "skip"):
            self.controls.say("The agent finishes its current look, then does this…")

    # --- Events from the agent --------------------------------------------

    def _show_event(self, event: SessionEvent) -> None:
        if isinstance(event, StateChanged):
            self._show_state(event)
        elif isinstance(event, JobChanged):
            self._show_job(event)
        else:
            self._show_step(event)

    def _show_state(self, change: StateChanged) -> None:
        if self.browser:
            if change.state.user_has_browser:
                self.browser.unlock()
            else:
                self.browser.lock()
        self._asking = change.state in (SessionState.ATTENTION, SessionState.APPROVAL)
        self.spreadsheet.model.set_asking(self._asking)
        self._show_progress()
        if not change.state.is_over:  # the end is shown by _ended, with a summary
            self.controls.show_state(change)

    def _show_job(self, change: JobChanged) -> None:
        job = self._jobs[change.job_id]
        job.status, job.detail = change.status, change.detail
        self.spreadsheet.show_status(job.row, change.status, change.detail)
        self._show_progress()
        if change.status is JobStatus.WORKING and self._following:
            self._show_activity(job.id)

    def _show_progress(self) -> None:
        statuses = [job.status for job in self._jobs.values()]
        self.progress.show_statuses(statuses, asking=self._asking)

    def _show_step(self, change: StepChanged) -> None:
        steps = self._steps[change.job_id]
        if change.step.number > len(steps):
            steps.append(change.step)
        else:
            steps[change.step.number - 1] = change.step
        if change.job_id == self._shown_job:
            self.steps.show_step(change.step)

    def _show_pointer(self, area: Rect) -> None:
        if self.browser and self.is_running:
            self.browser.pointer.show_area(area)

    def _show_hidden(self, hidden: bool) -> None:
        if self.is_running:
            self.controls.say(
                "The agent waited, because the browser was not visible."
                if hidden
                else "The agent is working."
            )

    # --- Looking at one product -------------------------------------------

    def _show_activity(self, job_id: str) -> None:
        job = self._jobs[job_id]
        self._shown_job = job_id
        self.activity_title.setText(f"Row {job.row}: {job.title or 'No title'}")
        self.steps.show_steps(self._steps[job_id])

    def _row_chosen(self, row: int) -> None:
        job = next((item for item in self._jobs.values() if item.row == row), None)
        if job is None:
            return
        self._show_activity(job.id)
        busy = (JobStatus.WORKING, JobStatus.SUBMITTING)
        self._following = job.status in busy or not self.is_running
        self.follow_button.setVisible(not self._following)

    def _follow(self) -> None:
        self._following = True
        self.follow_button.hide()
        busy = (JobStatus.WORKING, JobStatus.SUBMITTING)
        current = next((job for job in self._jobs.values() if job.status in busy), None)
        if current:
            self._show_activity(current.id)

    # --- The end ----------------------------------------------------------

    def _ended(self, state: SessionState) -> None:
        self.is_running = False
        self._asking = False
        self.spreadsheet.model.set_asking(False)
        self._show_progress()
        self.progress.stop()
        self.follow_button.hide()
        self._following = True
        if self.browser:
            self.browser.unlock()
        statuses = [job.status for job in self._jobs.values()]
        listed = statuses.count(JobStatus.LISTED)
        text = f"{'Stopped by you' if state is SessionState.STOPPED else 'Finished'}: "
        drafts = self.plan is not None and self.plan.adapter.saves_drafts
        done = "saved as a draft" if drafts else "listed"
        text += f"{listed:,} of {counted(len(statuses), 'product')} {done}."
        if drafts and listed and self.plan and not self.plan.adapter.is_practice:
            text += " Look at them in Seller Center, and submit them for review there."
        if uncertain := statuses.count(JobStatus.UNCERTAIN):
            text += (
                f" {uncertain:,} may be listed. Please check on the page before listing "
                f"{'it' if uncertain == 1 else 'them'} again."
            )
        self.controls.show_state(StateChanged(state, text))
        self._offer_to_continue(sum(status in REPEATABLE for status in statuses))
        self.start_button.setText("Start over with all")
        self.session_ended.emit()

    def _broke(self, error: Exception) -> None:
        """The controller itself failed, for example because the disk is full."""
        self._ended(SessionState.STOPPED)
        self.controls.say(
            f"The session ended because of a problem. {str(error).rstrip('.')}. "
            "The log has the details.",
            "problem",
        )

    def _browser_crashed(self) -> None:
        if not self.is_running:
            self.controls.say("The page in the browser crashed. Press Reload.", "problem")
        elif self.controller and self.controller.state.user_has_browser:
            # The agent notices it as soon as it goes on. Until then, the page is just empty.
            self.controls.say(
                "The page in the browser crashed. Choose how to go on, and the agent opens it "
                "again if that is needed.",
                "problem",
            )

    # --- Closing ----------------------------------------------------------

    def may_leave(self) -> bool:
        """Closing the app ends the session, so ask first."""
        if not self.is_running:
            return True
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        answer = QMessageBox.question(
            self,
            "The agent is working",
            "Stop the session and close the app?\n\nThe current product will not be finished.",
            yes | cancel,
            cancel,
        )
        return answer == yes

    def shut_down(self) -> None:
        """Stop the agent and release the browser before the app ends."""
        if self._check:
            self._check.stop()
        if self.controller:
            self.controller.stop()
        if self.browser and not self._released:
            self._released = True
            self.browser.shut_down()

    def clear_browser_data(self) -> None:
        """Sign out everywhere in the app's own browser."""
        if self.browser:
            self.browser.clear_data()
        else:
            BrowserPanel.clear_storage_later(self._folder / "browser")

    def apply_tokens(self, tokens: Tokens) -> None:
        self._tokens = tokens
        for part in (self.progress, self.spreadsheet, self.steps, self.controls):
            part.apply_tokens(tokens)
        if self.browser:
            self.browser.apply_tokens(tokens)


def _introduction(plan: SessionPlan, unready: bool) -> str:
    """What will happen, in a sentence or two, before the user presses Start."""
    if unready:
        return "Before the agent may work in your shop, there are two steps for you to do."
    if not plan.jobs:
        if any("there" in reason for reason in plan.held_back.values()):
            return "There is nothing left to list here. The spreadsheet shows why for each row."
        return "This spreadsheet has no products that are ready. Look at them in the library."
    if plan.adapter.is_practice:
        where = plan.adapter.name.replace("Practice", "practice")
        return f"The agent will fill in the {where}, on this computer. Nothing is sent anywhere."
    return (
        "The agent will fill in TikTok's form and save a draft, after your approval. "
        f"You submit it for review yourself. {plan.note}"
    ).strip()
