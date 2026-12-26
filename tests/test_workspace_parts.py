"""The parts of the workspace that need no browser: planning, files, storage and panels."""

import http.server
import threading
from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from app.automation.session import (
    JOB_WORDS,
    STEP_WORDS,
    Job,
    JobStatus,
    Question,
    SessionOptions,
    SessionState,
    StateChanged,
    Step,
    StepStatus,
)
from app.data.file_manager import FileManager, FileProblem
from app.database.session_repository import StoredSession
from app.marketplace.practice_adapter import FOLDER, PracticeShop, Trouble
from app.marketplace.tiktok_adapter import TikTokCopy
from app.services.session_service import options_from
from app.services.settings_service import AppSettings
from app.ui.history_page import HistoryPage
from app.ui.theme import LIGHT
from app.ui.workspace.control_bar import _SHOWN, ControlBar
from app.ui.workspace.progress_strip import ProgressStrip
from app.ui.workspace.spreadsheet_panel import SpreadsheetPanel
from app.ui.workspace.status_views import (
    JOB_ICONS,
    STEP_ICONS,
    job_colour,
    step_colour,
)
from app.utils.text import duration

SAMPLES = FOLDER.parent.parent / "samples"
Status = JobStatus


@pytest.fixture
def record(import_service):
    opened = import_service.open_file(SAMPLES / "clothing_messy.xlsx")
    start = import_service.starting_point(opened.table)
    mapping = {key: item.source for key, item in start.suggestions.items()}
    products = import_service.check(opened, start.profile, mapping)
    return import_service.save(opened, start.profile, mapping, products)


# --- Planning -------------------------------------------------------------


def test_a_plan_has_the_ready_products_and_explains_the_others(session_service, record):
    plan = session_service.plan(record)
    assert [job.row for job in plan.jobs] == [5, 6, 13, 16]
    assert plan.held_back[7] == "Needs attention in the library"
    assert len(plan.table.rows) == 11
    assert plan.matched["Price (GBP)"] == "Price" and "Size" not in plan.matched
    assert plan.adapter.is_practice


def test_a_limit_and_skipped_products_are_respected(session_service, import_service, record):
    first = session_service.plan(record).jobs[0]
    import_service.products.set_skipped([first.product_id], True)
    plan = session_service.plan(record, limit=2)
    assert [job.row for job in plan.jobs] == [6, 13]
    assert plan.held_back[5] == "Skipped in the library"
    assert plan.held_back[16] == "Not in this session"


def test_only_products_that_were_certainly_not_listed_are_offered_again(session_service, record):
    plan = session_service.plan(record)
    ends = (Status.LISTED, Status.UNCERTAIN, Status.FAILED, Status.PENDING)
    for job, status in zip(plan.jobs, ends, strict=True):
        job.status = status
    again = session_service.again(plan, plan.jobs)
    assert [job.row for job in again.jobs] == [13, 16]
    assert {job.status for job in again.jobs} == {Status.PENDING}
    assert not {job.id for job in again.jobs} & {job.id for job in plan.jobs}


def test_settings_become_session_options():
    shop = PracticeShop()
    assert options_from(AppSettings(), shop) == SessionOptions()
    changed = options_from(AppSettings(approve_each=False, pause_after=3), shop)
    assert not changed.approve_each and changed.pause_after == 3


def test_durations():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert duration(start, start + timedelta(seconds=65)) == "01:05"
    assert duration(start, start + timedelta(hours=2, seconds=5)) == "2:00:05"


# --- Files ----------------------------------------------------------------


@pytest.fixture
def web(tmp_path_factory):
    """A small website on this computer."""
    folder = tmp_path_factory.mktemp("web")
    (folder / "photo").write_bytes((FOLDER / "mug-front.jpg").read_bytes())
    (folder / "page.jpg").write_text("<html>Not found</html>")
    (folder / "empty.jpg").touch()
    visits = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args):
            super().__init__(*args, directory=str(folder))

        def do_GET(self):
            visits.append(self.path)
            super().do_GET()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", visits
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_proxy(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")


def test_photos_are_downloaded_once_and_get_the_right_ending(web, no_proxy, tmp_path):
    address, visits = web
    files = FileManager(tmp_path / "photos")
    (first,) = files.prepare([f"{address}/photo?size=big"], tmp_path, pictures=True)
    assert first.suffix == ".jpg"
    assert first.read_bytes() == (FOLDER / "mug-front.jpg").read_bytes()
    assert files.prepare([f"{address}/photo?size=big"], tmp_path, pictures=True) == [first]
    assert len(visits) == 1


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/missing.jpg", "404"),
        ("/page.jpg", "damaged or not a picture"),  # a web page behind an image link
        ("/empty.jpg", "is empty"),
    ],
)
def test_bad_downloads_are_explained(web, no_proxy, tmp_path, path, message):
    with pytest.raises(FileProblem, match=message):
        FileManager(tmp_path / "p").prepare([web[0] + path], tmp_path, pictures=True)


def test_local_files_are_checked_too(tmp_path):
    files = FileManager(tmp_path / "p")
    (tmp_path / "broken.jpg").write_bytes(b"\xff\xd8\xff broken")
    assert files.prepare(["manual.pdf"], FOLDER, pictures=False)[0].name == "manual.pdf"
    for name, message in (("broken.jpg", "damaged"), ("gone.jpg", "not found")):
        with pytest.raises(FileProblem, match=message):
            files.prepare([name], tmp_path, pictures=True)
    with pytest.raises(FileProblem, match="cannot be downloaded"):
        files.prepare(["file:///etc/passwd"], tmp_path, pictures=False)


# --- Storage --------------------------------------------------------------


def begin(session_service, record, number=4):
    plan = session_service.plan(record, limit=number)
    return plan, session_service.begin(plan)


def test_a_session_is_stored_step_by_step(session_service, record):
    plan, store = begin(session_service, record, 1)
    job = plan.jobs[0]
    job.status, job.detail, job.attempts = Status.LISTED, "", 2
    job.started = job.ended = datetime.now(UTC)
    job.steps = [Step(1, "Enter Title", StepStatus.COMPLETED, "read"), Step(2, "Save")]
    store.save_job(job)
    for step in job.steps:
        store.save_step(job, step)
    store.finish(SessionState.FINISHED)
    (session,) = session_service.sessions.sessions()
    assert (session.source_name, session.state) == ("clothing_messy.xlsx", "finished")
    assert session.counts[Status.LISTED] == 1 and session.is_practice
    (stored,) = session_service.sessions.jobs(session.id)
    assert (stored.row, stored.attempts, stored.status) == (5, 2, Status.LISTED)
    assert session_service.sessions.steps(stored.id) == job.steps


def test_after_a_crash_a_listing_in_flight_is_uncertain(session_service, record):
    plan, store = begin(session_service, record)
    ends = (Status.LISTED, Status.SUBMITTING, Status.WORKING)
    for job, status in zip(plan.jobs, ends, strict=False):
        job.status = status
        store.save_job(job)
    assert session_service.sessions.close_interrupted() == 1
    (session,) = session_service.sessions.sessions()
    assert session.state == "interrupted"
    jobs = session_service.sessions.jobs(session.id)
    assert [job.status for job in jobs] == [
        Status.LISTED,
        Status.UNCERTAIN,
        Status.PENDING,
        Status.PENDING,
    ]
    assert session_service.sessions.close_interrupted() == 0  # reported once


def test_the_history_outlives_the_spreadsheet(session_service, import_service, record):
    plan, _ = begin(session_service, record, 1)
    import_service.products.delete_import(record.id)
    (session,) = session_service.sessions.sessions()
    (job,) = session_service.sessions.jobs(session.id)
    assert session.source_name == "clothing_messy.xlsx"
    assert job.product_id is None and job.title == plan.jobs[0].title


# --- Panels ---------------------------------------------------------------


def test_every_status_has_a_word_an_icon_and_a_colour():
    for status in JobStatus:
        assert JOB_WORDS[status] and job_colour(status, LIGHT)
        assert (FOLDER.parent / "icons" / f"{JOB_ICONS[status]}.svg").is_file()
    for status in StepStatus:
        assert STEP_WORDS[status] and step_colour(status, LIGHT)
        assert (FOLDER.parent / "icons" / f"{STEP_ICONS[status]}.svg").is_file()


def test_the_spreadsheet_shows_matches_statuses_and_the_current_row(qtbot, session_service, record):
    panel = SpreadsheetPanel()
    qtbot.addWidget(panel)
    panel.show_plan(session_service.plan(record))
    model = panel.model
    horizontal, display = Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole
    headers = [model.headerData(n, horizontal, display) for n in range(model.columnCount())]
    assert headers[1] == "Name\nfills Title" and "Size\nnot used" in headers

    def cell(row, column, role=display):
        return model.data(model.index(model.position(row), column), role)

    assert cell(5, 0) == "Waiting" and cell(7, 0) == "Not listed"
    assert cell(7, 0, Qt.ItemDataRole.ToolTipRole) == "Needs attention in the library"
    panel.show_status(6, Status.WORKING, "")
    assert model.current == model.position(6)
    assert cell(6, 3, Qt.ItemDataRole.BackgroundRole).name().upper() == LIGHT.accent_soft
    model.set_asking(True)
    assert cell(6, 0) == "Waits for you" and cell(5, 0) == "Waiting"
    model.set_asking(False)
    assert cell(6, 0) == "Working"
    panel.show_status(6, Status.LISTED, "")
    assert model.current is None and cell(6, 0) == "Listed"
    assert cell(6, 3, Qt.ItemDataRole.BackgroundRole).name().upper() == LIGHT.ok_soft
    chosen = []
    panel.row_chosen.connect(chosen.append)
    panel.table.clicked.emit(model.index(model.position(13), 2))
    assert chosen == [13]


def test_a_saved_draft_is_not_called_listed(qtbot, session_service, record):
    panel, strip = SpreadsheetPanel(), ProgressStrip()
    qtbot.addWidget(panel)
    qtbot.addWidget(strip)
    for adapter, word in ((TikTokCopy(), "Draft saved"), (PracticeShop(), "Listed")):
        panel.show_plan(session_service.plan(record, adapter=adapter))
        panel.show_status(5, Status.LISTED, "")
        model = panel.model
        assert model.data(model.index(model.position(5), 0)) == word
        strip.say_drafts(adapter.saves_drafts)
        assert (strip._words["Listed"].text() == "Drafts") is adapter.saves_drafts


def test_progress_counts_everything_once(qtbot):
    strip = ProgressStrip()
    qtbot.addWidget(strip)
    strip.show_statuses(list(JobStatus))
    numbers = {name: int(box.text()) for name, box in strip.numbers.items()}
    assert sum(numbers.values()) == len(JobStatus)
    assert (numbers["Working"], numbers["Waiting"], numbers["Need attention"]) == (2, 1, 2)
    strip.show_statuses([Status.LISTED, Status.PENDING, Status.FAILED, Status.WORKING])
    assert strip.percent.text() == "50 %"
    strip.show_statuses([Status.LISTED, Status.WORKING], asking=True)
    assert strip.percent.text() == "50 %"  # a product that waits for the user is not done
    assert (strip.numbers["Working"].text(), strip.numbers["Need attention"].text()) == ("0", "1")
    strip.show_statuses([])
    assert strip.percent.text() == "0 %"


def test_a_narrow_window_leaves_out_zeros_first_and_then_words(qtbot):
    strip = ProgressStrip()
    qtbot.addWidget(strip)
    strip.show()

    def shown():
        numbers = {name for name, box in strip.numbers.items() if box.isVisible()}
        return numbers, any(word.isVisible() for word in strip._words.values())

    strip.resize(1200, 24)
    strip.show_statuses([Status.LISTED, Status.PENDING])
    assert shown() == (set(strip.numbers), True)
    strip.resize(420, 24)
    assert shown() == ({"Listed", "Waiting"}, True)
    strip.show_statuses(list(JobStatus))
    assert shown() == (set(strip.numbers), False)
    assert strip._groups["Failed"].toolTip() == "Failed"
    strip.resize(1200, 24)
    assert shown() == (set(strip.numbers), True)


@pytest.fixture
def bar(qtbot):
    result = ControlBar(QWidget())
    qtbot.addWidget(result)
    result.show()
    return result


def visible(bar):
    return tuple(name for name, button in bar.buttons.items() if button.isVisibleTo(bar))


def test_the_buttons_fit_the_moment(bar):
    for state in SessionState:
        if state in (SessionState.ATTENTION, SessionState.APPROVAL):
            continue
        bar.show_state(StateChanged(state, "text"))
        assert set(visible(bar)) == set(_SHOWN.get(state, ()))
        assert ("stop" in visible(bar)) == (not state.is_over)
    for question in Question:
        bar.show_state(StateChanged(SessionState.ATTENTION, "text", question))
        assert set(visible(bar)) == set(_SHOWN[question])
        assert "stop" in visible(bar)


def test_one_press_counts_once_and_the_focus_never_lands_on_stop(bar):
    pressed = []
    bar.pressed.connect(pressed.append)
    bar.show_state(StateChanged(SessionState.APPROVAL, "text", Question.APPROVE))
    bar.buttons["approve"].setFocus()
    bar.buttons["approve"].click()
    bar.buttons["approve"].click()
    assert pressed == ["approve"]
    assert bar.buttons["stop"].isEnabled() and not bar.buttons["stop"].hasFocus()


def test_before_the_first_session_nothing_looks_finished(bar, monkeypatch):
    shown = []
    monkeypatch.setattr(bar.icon, "show_icon", lambda name, colour: shown.append(name))
    bar.show_idle("Ready to start")
    bar.apply_tokens(LIGHT)  # the theme has changed
    assert shown == ["bot", "bot"] and bar.text.text() == "Ready to start"


def test_the_countdown_is_shown(bar):
    until = datetime.now(UTC) + timedelta(seconds=20)
    bar.show_state(StateChanged(SessionState.WAITING, "Next product", until=until))
    assert bar.text.text() in ("Next product in 20 seconds.", "Next product in 19 seconds.")


def test_the_history_shows_sessions_products_and_steps(qtbot, session_service, record, tmp_path):
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    page.show()
    assert "No sessions yet" in page.message.text()
    plan, store = begin(session_service, record, 2)
    job = plan.jobs[0]
    job.status, job.steps = Status.LISTED, [Step(1, "Enter Title", StepStatus.COMPLETED, "read")]
    store.save_job(job)
    for step in job.steps:
        store.save_step(job, step)
    store.finish(SessionState.STOPPED)
    page.refresh()
    assert not page.message.isVisible()
    texts = [
        page.sessions_model.data(page.sessions_model.index(0, column)) for column in range(1, 6)
    ]
    assert texts == [
        "clothing_messy.xlsx",
        "Practice shop",
        "Stopped by you",
        "1 of 2",
        "1 not listed",
    ]
    assert len(page.jobs_model.items) == 2
    assert [step.text for step in page.steps.steps.values()] == ["Enter Title"]
    page.jobs_table.selectRow(1)
    assert page.steps.steps == {}


def test_the_practice_product_is_a_plan_too(session_service):
    plan = session_service.practice_plan(Trouble.SLOW)
    assert len(plan.jobs) == 1 and plan.import_id is None
    assert "problem=slow" in plan.adapter.new_listing_address(plan.profile, {})
    cells = dict(zip(plan.table.columns, plan.table.rows[0].values, strict=True))
    assert cells["Photos"] == "mug-front.jpg, mug-side.jpg"
    assert isinstance(session_service.begin(plan), StoredSession)
    assert isinstance(plan.jobs[0], Job)
