"""What happens when things go wrong, with a shop that knows what was really saved."""

import os
import signal
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from PySide6.QtGui import QPixmap
from web_shop import WebShop, use_web_shop

from app.automation import controller
from app.automation.ocr_engine import find_tesseract
from app.automation.session import JobStatus, Question, StateChanged, StepStatus
from app.database.connection import Database
from app.database.repository import SettingsRepository
from app.database.session_repository import SessionRepository
from app.marketplace.practice_adapter import Trouble
from app.services.settings_service import SettingsService
from app.ui.workspace.workspace_page import PICTURES, PRACTICE, WorkspacePage

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is not installed"),
]
LONG = 100_000


@pytest.fixture
def shop():
    result = WebShop()
    undo = use_web_shop(result.port)
    yield result
    undo()
    result.close()


@pytest.fixture
def desk(qtbot, tmp_path, database, import_service, session_service, shop, monkeypatch):
    """The workspace with three products, and a user who answers questions as told."""
    monkeypatch.setattr(controller, "RETRY_WAITS", (1, 1, 1))
    file = tmp_path / "products.csv"
    file.write_text("title,price\n" + "".join(f"Product {n},{n}.50\n" for n in (1, 2, 3)))
    opened = import_service.open_file(file)
    start = import_service.starting_point(opened.table, "general")
    mapping = {key: item.source for key, item in start.suggestions.items()}
    products = import_service.check(opened, start.profile, mapping)
    import_service.save(opened, start.profile, mapping, products)
    settings = SettingsService(SettingsRepository(database))
    settings.update(approve_each=False, seconds_between_products=0)
    page = WorkspacePage(tmp_path / "data", import_service, session_service, settings)
    page.questions, page.retries, page.answers, page.on_step = [], [], [], {}

    def happened(event):
        if isinstance(event, StateChanged) and event.question is Question.RETRY:
            page.retries.append(event.text)
        elif isinstance(event, StateChanged) and event.question:
            page.questions.append(event)
            answer = page.answers.pop(0) if page.answers else "stop"
            if callable(answer):
                answer = answer()
            page._command(answer)
        elif not isinstance(event, StateChanged):
            for text, act in list(page.on_step.items()):
                if text in str(event):
                    del page.on_step[text]
                    act()

    page._event.connect(happened)
    page.resize(1100, 720)
    page.show()
    with qtbot.waitSignal(page.browser.view.loadFinished, timeout=20_000):
        pass

    def run():
        page.start_button.click()
        qtbot.waitUntil(lambda: not page.is_running, timeout=LONG)
        return [job.status for job in page.controller.jobs]

    page.run = run
    yield page
    page.shut_down()
    page.close()
    page.deleteLater()
    qtbot.wait(50)


ALL = ["Product 1", "Product 2", "Product 3"]
LISTED = [JobStatus.LISTED] * 3


def test_a_crashed_page_is_loaded_again_and_the_product_starts_over(desk, shop):
    def crash():
        os.kill(desk.browser.page.renderProcessPid(), signal.SIGKILL)

    desk.on_step["Press “Save listing”"] = crash
    assert desk.run() == LISTED
    assert shop.saved == ALL
    assert desk.retries == ["The page in the browser crashed. Next try"]
    assert desk.questions == []


def test_a_frozen_page_is_ended_and_the_product_starts_over(desk, shop, monkeypatch):
    monkeypatch.setattr(desk.browser.surface, "ANSWER_WITHIN", 3)
    freeze = "setTimeout(() => { while (true) {} }, 0)"
    desk.on_step["Enter Price"] = lambda: desk.browser.page.runJavaScript(freeze)
    assert desk.run() == LISTED and shop.saved == ALL
    assert desk.retries == ["The page in the browser stopped responding. Next try"]


def test_a_reloaded_page_is_never_saved_half_empty(desk, shop):
    page = desk.browser.page
    desk.on_step["Enter Price"] = lambda: page.triggerAction(page.WebAction.Reload)
    assert desk.run() == LISTED and shop.saved == ALL  # with their titles
    assert desk.retries == ["The page was loaded again, so what was filled in is gone. Next try"]


def test_an_outage_does_not_use_up_the_products(desk, shop):
    """Without the pause, every product that is left would fail within a second."""

    def outage():
        shop.mode, shop.visits = "down", 0

    def solved():
        assert shop.visits <= 8  # the browser itself tries again, but nobody hammers
        shop.mode = "ok"
        return "again"

    desk.on_step["LISTED"] = outage
    desk.answers = [solved]
    assert desk.run() == LISTED and shop.saved == ALL
    (question,) = desk.questions
    assert question.question is Question.TROUBLE
    assert "tried 2 times. No other product was touched" in question.text


def test_an_error_of_the_website_is_named(desk, shop, session_service, tmp_path):
    shop.mode = "error"
    assert desk.run() == [JobStatus.PENDING] * 3 and shop.saved == []
    assert "The website answered with error 503." in desk.questions[0].text
    # The history has the steps, and a picture of the page with the problem.
    (session,) = session_service.sessions.sessions()
    steps = session_service.sessions.steps(session_service.sessions.jobs(session.id)[0].id)
    assert [step.status for step in steps[:2]] == [StepStatus.FAILED] * 2
    assert [step.attempt for step in steps[:2]] == [1, 2]
    assert not QPixmap(str(tmp_path / "data" / PICTURES / steps[0].picture)).isNull()


def test_a_lost_answer_leads_to_a_question_and_not_to_a_second_save(desk, shop):
    """The shop has saved it, but the page never heard back. Only the user can find out."""
    shop.mode = "lost"

    def look_in_the_shop():
        assert shop.saved == ["Product 1"]
        shop.mode = "ok"
        return "saved"

    desk.answers = [look_in_the_shop]
    assert desk.run() == LISTED and shop.saved == ALL
    text = desk.questions[0].text
    assert "New on the page: “No connection”" in text and "own list of products" in text


# --- The practice form, where the user can try this ------------------------


@pytest.mark.parametrize(
    ("trouble", "retries", "questions"),
    [
        (Trouble.FREEZES, 1, []),
        (Trouble.RELOADS, 1, []),
        (Trouble.UNREACHABLE, 1, [Question.TROUBLE]),
        (Trouble.SILENT, 0, [Question.RESULT]),
        (Trouble.FORGETS, 0, [Question.STEP]),
    ],
)
def test_the_practice_form_shows_every_kind_of_trouble(
    desk, monkeypatch, trouble, retries, questions
):
    monkeypatch.setattr(desk.browser.surface, "ANSWER_WITHIN", 3)
    desk.source.setCurrentIndex(desk.source.findData(PRACTICE))
    desk.source.activated.emit(desk.source.currentIndex())
    desk.trouble.setCurrentIndex(desk.trouble.findData(trouble))
    desk.trouble.activated.emit(desk.trouble.currentIndex())
    desk.answers = ["saved" if trouble is Trouble.SILENT else "again"]
    assert desk.run() == [JobStatus.LISTED]
    assert len(desk.retries) == retries
    assert [event.question for event in desk.questions] == questions
    if trouble is Trouble.FORGETS:
        assert "“Title” and “Description” is no longer there" in desk.questions[0].text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a process in another way")
def test_the_app_can_be_killed_while_saving_and_nothing_is_saved_twice(shop, tmp_path):
    """The worst moment, again and again. What the app remembers has to match the shop."""
    names = [f"Product {n}" for n in range(1, 6)]
    (tmp_path / "products.csv").write_text("title,price\n" + "".join(f"{n},5\n" for n in names))
    script = Path(__file__).with_name("session_process.py")

    def run(kill_after):
        command = [sys.executable, str(script), str(tmp_path), str(shop.port), str(kill_after)]
        folders = os.pathsep.join([str(script.parent.parent), str(script.parent)])
        return subprocess.run(
            command,
            timeout=90,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "PYTHONPATH": folders},
        )

    # At once, while the page is waiting for the shop, and after the shop has confirmed.
    for moment in (0, 200, 1500):
        assert run(moment).returncode == -signal.SIGKILL
    last = run(-1)
    assert last.returncode == 0, last.stderr
    sessions = SessionRepository(Database(tmp_path / "test.db"))
    status = {}
    for session in reversed(sessions.sessions()):
        for job in sessions.jobs(session.id):
            assert status.get(job.title) not in (JobStatus.LISTED, JobStatus.UNCERTAIN)
            status[job.title] = job.status
    saved = Counter(shop.saved)
    assert set(status) == set(names) and max(saved.values()) == 1
    assert JobStatus.UNCERTAIN in status.values()
    for name in names:
        if status[name] is not JobStatus.UNCERTAIN:
            assert (status[name], saved[name]) == (JobStatus.LISTED, 1)
