"""After a crash or a stop: what is remembered, what can be continued, what must be settled."""

import os
import sqlite3
import time
from datetime import UTC, datetime

import numpy as np
import pytest
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton
from test_ui import old_run

from app.automation.frame import Frame
from app.automation.session import JobStatus, SessionState, Step, StepStatus
from app.data.problem_pictures import ProblemPictures
from app.marketplace.practice_adapter import PracticeShop
from app.services.session_service import Target, adapter_for
from app.services.settings_service import AppSettings
from app.ui import picture_dialog
from app.ui.history_page import HistoryPage
from app.ui.workspace.status_views import StepList

S = JobStatus
REAL = AppSettings(tiktok_rules_read=True, tiktok_form_address="https://example.com/new")


@pytest.fixture
def record(import_service, tmp_path):
    """Five products that are ready to be listed."""
    file = tmp_path / "products.csv"
    rows = "".join(f"Product {n},SKU-{n},{n}.50\n" for n in range(1, 6))
    file.write_text("title,sku,price\n" + rows)
    opened = import_service.open_file(file)
    start = import_service.starting_point(opened.table, "general")
    mapping = {key: item.source for key, item in start.suggestions.items()}
    products = import_service.check(opened, start.profile, mapping)
    return import_service.save(opened, start.profile, mapping, products)


def ran(service, plan, *statuses, state=SessionState.STOPPED):
    """A session that ended like this. Without a state, the app was killed."""
    store = service.begin(plan)
    for job, status in zip(plan.jobs, statuses, strict=False):
        job.status, job.started = status, datetime.now(UTC)
        store.save_job(job)
    if state:
        store.finish(state)
    return service.sessions.sessions()[0]


def titles(plan):
    return [job.title for job in plan.jobs]


# --- Continuing -----------------------------------------------------------


def test_after_a_crash_only_what_was_certainly_not_saved_is_left(session_service, record):
    plan = session_service.plan(record)
    ran(session_service, plan, S.LISTED, S.SUBMITTING, S.WORKING, state=None)
    assert session_service.unfinished() is None  # not while it is marked as running
    session_service.sessions.close_interrupted()
    session, left = session_service.unfinished()
    assert (session.state, left) == ("interrupted", 3)
    again = session_service.resume(session, AppSettings())
    assert titles(again) == ["Product 3", "Product 4", "Product 5"]
    assert {job.status for job in again.jobs} == {S.PENDING}
    assert again.adapter.name == PracticeShop.name


def test_every_way_to_end_is_either_left_or_not(session_service, record):
    plan = session_service.plan(record)
    session = ran(session_service, plan, S.FAILED, S.SKIPPED, S.ATTENTION, S.UNCERTAIN, S.LISTED)
    assert titles(session_service.resume(session, AppSettings())) == ["Product 1", "Product 3"]
    assert session_service.left(session) == 2


def test_what_a_later_session_did_is_no_longer_left(session_service, record):
    first = ran(session_service, session_service.plan(record), S.LISTED, S.FAILED)
    assert session_service.left(first) == 4
    second = session_service.resume(first, AppSettings())
    ran(session_service, second, S.LISTED, S.UNCERTAIN, S.FAILED)
    assert titles(session_service.resume(first, AppSettings())) == ["Product 4", "Product 5"]


def test_a_later_session_somewhere_else_does_not_count(session_service, record):
    real = adapter_for(Target.TIKTOK, REAL)
    first = ran(session_service, session_service.plan(record), S.FAILED)
    ran(session_service, session_service.plan(record, adapter=real), S.LISTED)
    assert session_service.left(first) == 5


def test_products_that_were_held_back_since_are_not_continued(
    session_service, import_service, record
):
    session = ran(session_service, session_service.plan(record), S.FAILED)
    products = import_service.products.products(record.id)
    import_service.products.set_skipped([products[0].id], True)
    assert session_service.left(session) == 4
    assert "Product 1" not in titles(session_service.resume(session, AppSettings()))


def test_on_a_real_marketplace_the_first_session_stays_at_one_product(session_service, record):
    """Also when it is continued, and the number on the button says so."""
    real = adapter_for(Target.TIKTOK, REAL)
    plan = session_service.plan(record, adapter=real)
    session = ran(session_service, plan, S.FAILED)
    assert titles(session_service.resume(session, REAL)) == ["Product 1"]
    assert session_service.left(session) == 1


def test_the_button_never_promises_more_than_the_session_does(session_service, record):
    real = adapter_for(Target.TIKTOK, REAL)
    first = ran(session_service, session_service.plan(record, adapter=real), S.LISTED)
    second = ran(session_service, session_service.plan(record, adapter=real), *[S.FAILED] * 4)
    assert session_service.left(second) == 4
    # The user deletes the only product that is there. So the next session is a first one again.
    session_service.sessions.allow_again(session_service.sessions.jobs(first.id)[0].id)
    assert len(session_service.resume(second, REAL).jobs) == session_service.left(second) == 1


def test_a_removed_spreadsheet_or_an_invented_product_cannot_be_continued(
    session_service, import_service, record
):
    from app.marketplace.practice_adapter import Trouble

    practice = ran(session_service, session_service.practice_plan(Trouble.NONE), S.FAILED)
    assert session_service.left(practice) == 0
    session = ran(session_service, session_service.plan(record), S.FAILED)
    import_service.products.delete_import(record.id)
    session = next(s for s in session_service.sessions.sessions() if s.id == session.id)
    assert session_service.left(session) == 0
    assert session_service.resume(session, AppSettings()) is None


# --- Steps ----------------------------------------------------------------


def test_a_crash_does_not_erase_the_steps(session_service, record):
    plan = session_service.plan(record)
    store, job = session_service.begin(plan), plan.jobs[0]
    store.save_step(job, Step(1, "Enter Title", attempt=2))
    store.save_step(job, Step(1, "Enter Title", StepStatus.COMPLETED, "read", attempt=2))
    store.save_step(job, Step(2, "Enter Price"))
    store.save_step(job, Step(2, "Enter Price", StepStatus.PAUSED))
    session_service.sessions.close_interrupted()
    first, second = session_service.sessions.steps(job.id)
    assert (first.status, first.detail, first.attempt) == (StepStatus.COMPLETED, "read", 2)
    assert (second.status, second.detail) == (
        StepStatus.STOPPED,
        "The app closed during this step.",
    )


def test_a_full_disk_is_explained_and_undoes_the_whole_change(session_service, record, database):
    def limited():
        """The database may not grow any more, like on a full disk."""
        conn = real(database.path, timeout=5, isolation_level=None)
        conn.execute("PRAGMA max_page_count = 1")
        return conn

    real = sqlite3.connect
    plan = session_service.plan(record)
    store, job = session_service.begin(plan), plan.jobs[0]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *_, **__: limited())
        with pytest.raises(sqlite3.OperationalError, match="The disk is full"):
            for number in range(1, 9999):
                store.save_step(job, Step(number, "Enter Title", detail="x" * 500))
    kept = session_service.sessions.steps(job.id)
    assert [step.number for step in kept] == list(range(1, len(kept) + 1))
    store.save_step(job, Step(len(kept) + 1, "Enter Price"))  # there is space again


def test_a_session_that_broke_off_is_put_right_by_the_next_one(session_service, record):
    plan = session_service.plan(record)
    ran(session_service, plan, S.SUBMITTING, S.WORKING, state=None)  # nothing more was stored
    session_service.begin(session_service.again(plan, plan.jobs[2:]))
    _, old = session_service.sessions.sessions()
    jobs = session_service.sessions.jobs(old.id)
    assert [job.status for job in jobs][:3] == [S.UNCERTAIN, S.PENDING, S.PENDING]


# --- Settling -------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "status"),
    [("there_button", S.LISTED), ("not_there_button", S.PENDING)],
)
def test_the_user_settles_a_product_that_may_be_listed(
    qtbot, session_service, record, tmp_path, answer, status
):
    real = adapter_for(Target.TIKTOK, REAL)
    plan = session_service.plan(record, adapter=real)
    ran(session_service, plan, S.UNCERTAIN)
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    page.show()
    assert "1 product may be in your shop" in page.message.text()
    assert not page.again_button.isVisible()
    with qtbot.waitSignal(page.changed, timeout=1000):
        getattr(page, answer).click()
    (job,) = session_service.sessions.jobs(session_service.sessions.sessions()[0].id)
    assert job.status is status
    assert not page.message.isVisible() and not page.there_button.isVisible()
    # Only a product that is not there may be listed again.
    offered = titles(session_service.plan(record, adapter=real))
    assert ("Product 1" in offered) is (status is S.PENDING)


def test_only_an_open_question_can_be_settled(session_service, record):
    session = ran(session_service, session_service.plan(record), S.LISTED, S.FAILED)
    for job in session_service.sessions.jobs(session.id):
        session_service.sessions.settle(job.id, there=False)
    statuses = [job.status for job in session_service.sessions.jobs(session.id)]
    assert statuses[:2] == [S.LISTED, S.FAILED]


def test_practice_products_do_not_nag(qtbot, session_service, record, tmp_path):
    ran(session_service, session_service.plan(record), S.UNCERTAIN)
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    page.show()
    assert not page.message.isVisible()
    assert page.there_button.isVisible()  # but it can be settled


def test_a_session_is_continued_from_the_history(qtbot, session_service, record, tmp_path):
    session = ran(session_service, session_service.plan(record), S.LISTED, S.LISTED)
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    page.show()
    assert page.continue_button.text() == "Continue with 3 products"
    with qtbot.waitSignal(page.continue_wanted, timeout=1000) as wanted:
        page.continue_button.click()
    assert wanted.args[0].id == session.id
    ran(session_service, session_service.resume(session, AppSettings()), *[S.LISTED] * 3)
    page.refresh()
    assert not page.continue_button.isVisible()


# --- Pictures -------------------------------------------------------------


def frame():
    return Frame(np.full((40, 60, 3), 200, np.uint8), 1.0)


def test_pictures_are_kept_and_deleted_with_old_logs(tmp_path):
    pictures = ProblemPictures(tmp_path / "problems")
    old, new = pictures.save(frame(), "old"), pictures.save(frame(), "new")
    long_ago = time.time() - 40 * 24 * 60 * 60
    os.utime(pictures.folder / old, (long_ago, long_ago))
    pictures.delete_older_than(30)
    assert [file.name for file in pictures.folder.iterdir()] == [new]


def test_a_picture_that_cannot_be_written_is_no_problem(tmp_path):
    (tmp_path / "problems").write_text("a file where the folder should be")
    assert ProblemPictures(tmp_path / "problems").save(frame(), "x") == ""


def test_the_steps_show_where_a_new_try_begins(qtbot):
    steps = StepList()
    qtbot.addWidget(steps)
    first = [Step(1, "Open", StepStatus.COMPLETED), Step(2, "Enter Title", StepStatus.FAILED)]
    second = [Step(3, "Open", attempt=2), Step(4, "Enter Title", attempt=2)]
    steps.show_steps([*first, *second])
    texts = [widget.text() for widget in steps.findChildren(QLabel)]
    assert "Try 2: Open" in texts
    assert texts.count("Enter Title") == 2 and "Open" in texts


def test_the_history_shows_the_picture(qtbot, session_service, record, tmp_path, monkeypatch):
    plan = session_service.plan(record)
    store, job = session_service.begin(plan), plan.jobs[0]
    name = ProblemPictures(tmp_path).save(frame(), "one")
    store.save_step(job, Step(1, "Enter Title", StepStatus.FAILED, "not found", picture=name))
    store.finish(SessionState.STOPPED)
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    page.show()
    shown = []
    monkeypatch.setattr(picture_dialog.PictureDialog, "exec", lambda self: shown.append(self))
    (button,) = [b for b in page.steps.findChildren(QPushButton) if b.text() == "See the page"]
    button.click()
    assert len(shown) == 1
    told = []
    monkeypatch.setattr(picture_dialog.QMessageBox, "information", lambda *a: told.append(a[-1]))
    (tmp_path / name).unlink()
    button.click()
    assert len(shown) == 1 and told == ["The picture does not exist any more."]


# --- In the window --------------------------------------------------------


def after_a_crash(session_service, record):
    ran(session_service, session_service.plan(record), S.LISTED, S.SUBMITTING, state=None)
    session_service.sessions.close_interrupted()


def test_after_a_crash_the_window_offers_to_go_on(build, session_service, record):
    after_a_crash(session_service, record)
    window = build(interrupted=old_run()).window
    banner = window.dashboard.banner
    assert "with 3 products left" in banner.detail.text()
    banner.proceed.click()
    workspace = window.workspace
    assert window.stack.currentWidget() is workspace
    assert workspace.again_button.text() == "Continue with the other 3"
    # What may be listed is not hidden, and "start over" is not the first choice.
    assert "1 product may be there already" in workspace.controls.text.text()
    assert workspace.again_button.property("role") == "primary"
    assert workspace.start_button.property("role") != "primary"


def test_a_crash_without_a_session_offers_nothing(build):
    assert not build(interrupted=old_run()).window.dashboard.banner.proceed.isVisible()


def test_an_older_session_is_prepared_but_not_started(build, session_service, record):
    ran(session_service, session_service.plan(record), S.LISTED, S.LISTED)
    ran(session_service, session_service.plan(record, limit=1), S.LISTED)
    window = build().window
    window.go_to("history")
    window.history.sessions_table.selectRow(1)
    window.history.continue_button.click()
    assert window.stack.currentWidget() is window.workspace
    assert titles(window.workspace.plan) == ["Product 3", "Product 4", "Product 5"]
    assert not window.workspace.is_running
    assert not window.workspace.again_button.isVisible()


def test_nothing_is_continued_while_another_session_runs(
    build, session_service, record, monkeypatch
):
    ran(session_service, session_service.plan(record), S.LISTED)
    window, told = build().window, []
    monkeypatch.setattr(window.workspace, "is_running", True)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: told.append(args[-1]))
    window.dashboard.session.continue_button.click()
    assert told == ["Finish or stop it first. Then you can continue the other one."]
    assert window.stack.currentWidget() is window.dashboard
    monkeypatch.undo()
