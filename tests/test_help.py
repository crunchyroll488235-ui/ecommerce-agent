"""The guide in the app, and the card that tells how the last session went."""

import re
from datetime import UTC, datetime

import pytest
from PySide6.QtWidgets import QPushButton
from test_ui import shown_text

from app.automation.session import JobStatus, SessionState
from app.marketplace.practice_adapter import Trouble
from app.services.logging_service import LogEntry
from app.ui import help_page
from app.ui.help_page import CHAPTER_OF, GUIDE, HelpPage, read_guide
from app.ui.navigation import SCREENS
from app.ui.theme import DARK, LIGHT
from app.ui.workspace import control_bar, workspace_page

TITLES = [chapter.title for chapter in read_guide()]


@pytest.fixture
def page(qtbot):
    result = HelpPage()
    qtbot.addWidget(result)
    result.apply_tokens(LIGHT)
    result.show()
    return result


def test_every_screen_has_a_chapter_that_exists():
    assert set(CHAPTER_OF) == {screen.id for screen in SCREENS} - {"help"}
    assert set(CHAPTER_OF.values()) <= set(TITLES)


def test_the_guide_only_names_buttons_that_exist():
    """A guide that describes an older version is worse than none."""
    source = "\n".join(
        file.read_text(encoding="utf-8")
        for file in (GUIDE.parent.parent / "app").rglob("*.py")
        if file.name != "help_page.py"
    )
    bold = set(re.findall(r"\*\*([^*]+)\*\*", GUIDE.read_text(encoding="utf-8")))
    # Words of the app begin with a capital letter and are no sentence.
    names = {" ".join(name.split()) for name in bold if not name.endswith((".", ":", ",", "?"))}
    tiktok = {"Add new product", "Save as a draft"}
    prose = {
        "Several photos",
        "First practise",
        "the agent is in control",
        "List 4 products",
        "Then your own shop",
    }
    missing = {name for name in names - tiktok - prose if name not in source}
    assert missing == set()


def test_all_questions_of_the_agent_are_explained():
    guide = GUIDE.read_text(encoding="utf-8")
    for name in ("again", "leave", "saved", "not_saved", "approve", "manual", "return"):
        assert control_bar._BUTTONS[name] in guide
    assert set(workspace_page._TROUBLES) == set(Trouble)  # each can be tried out


def test_a_chapter_is_shown_with_its_table(page):
    page.show_chapter("The live workspace")
    assert page.text.toPlainText().startswith("The live workspace\n")
    html = page.text.toHtml()
    assert "<table" in html and "Take control" in html
    page.apply_tokens(DARK)
    assert page.text.toPlainText().startswith("The live workspace\n")


def test_the_search_finds_chapters(page):
    page.search.setText("prop 65")
    visible = [i for i in range(page.list.count()) if not page.list.item(i).isHidden()]
    assert [TITLES[i] for i in visible] == ["TikTok Shop, United States"]
    assert page.list.currentRow() == visible[0]
    page.search.setText("no such words")
    assert all(page.list.item(i).isHidden() for i in range(page.list.count()))
    page.search.clear()
    assert not any(page.list.item(i).isHidden() for i in range(page.list.count()))


def test_a_missing_guide_is_said(tmp_path):
    (chapter,) = help_page.read_guide(tmp_path / "gone.md")
    assert "could not be read" in chapter.text


def test_f1_opens_the_chapter_for_this_screen(build):
    window = build().window
    window.go_to("history")
    window._shortcut("help")
    assert window.stack.currentWidget() is window.help
    assert TITLES[window.help.list.currentRow()] == "After a session"
    window._shortcut("help")  # once more changes nothing
    assert TITLES[window.help.list.currentRow()] == "After a session"


def test_recent_activity_leaves_out_messages_of_the_window_system(build):
    dashboard = build().window.dashboard
    for source, text in (
        ("app.qt", "GLX: No DRI3"),
        ("app.automation.controller", "Row 2: Listed"),
    ):
        dashboard.add_entry(LogEntry(datetime.now(UTC), "WARNING", source, text, {}))
    text = shown_text(dashboard)
    assert "Row 2: Listed" in text and "GLX" not in text


# --- The last session, on the dashboard -----------------------------------


def test_the_dashboard_before_the_first_session(build):
    card = build().window.dashboard.session
    assert "No sessions yet" in shown_text(card)
    assert not any(button.isVisible() for button in card.findChildren(QPushButton))


def test_the_dashboard_tells_how_the_last_session_went(
    build, session_service, import_service, tmp_path
):
    file = tmp_path / "p.csv"
    file.write_text("title,price\n" + "".join(f"P{n},5\n" for n in range(4)))
    opened = import_service.open_file(file)
    start = import_service.starting_point(opened.table, "general")
    mapping = {key: item.source for key, item in start.suggestions.items()}
    products = import_service.check(opened, start.profile, mapping)
    plan = session_service.plan(import_service.save(opened, start.profile, mapping, products))
    store = session_service.begin(plan)
    for job, status in zip(plan.jobs, (JobStatus.LISTED, JobStatus.FAILED), strict=False):
        job.status = status
        store.save_job(job)
    store.finish(SessionState.STOPPED)

    window = build().window
    card = window.dashboard.session
    text = shown_text(card)
    assert "p.csv, Practice shop" in text and "stopped by you" in text
    assert "Listed" in text and "Failed" in text and "Skipped" not in text
    assert card.continue_button.text() == "Continue with 3 products"
    card.continue_button.click()
    assert window.stack.currentWidget() is window.workspace
    assert len(window.workspace.plan.jobs) == 3
