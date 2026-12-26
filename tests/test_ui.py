import json
import logging
import sqlite3
import sys
import threading
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import QThread
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from app.config import ASSETS_DIR
from app.database.models import AppRun, RunOutcome
from app.database.repository import SettingsRepository
from app.marketplace.practice_adapter import PracticeShop
from app.marketplace.tiktok_adapter import TikTokCopy, TikTokShop
from app.services.diagnostics_service import CheckResult, CheckStatus
from app.services.logging_service import LogEntry
from app.services.settings_service import SettingsService, Theme
from app.ui import theme as theme_module
from app.ui.background import run_in_background
from app.ui.browser.browser_panel import BrowserPanel
from app.ui.error_handling import ErrorReporter
from app.ui.log_bridge import LogBridge
from app.ui.navigation import SCREENS
from app.ui.theme import DARK, LIGHT
from app.ui.widgets import Page, label


def entry(message="Something happened", level="INFO", **context):
    return LogEntry(datetime.now(UTC), level, "app.test", message, context)


def old_run(log_file="run-old.jsonl", outcome=RunOutcome.INTERRUPTED):
    return AppRun("old", "0.1", datetime.now(UTC), None, outcome, log_file)


def shown_text(widget):
    from PySide6.QtWidgets import QLabel

    return "\n".join(w.text() for w in widget.findChildren(QLabel) if w.isVisible())


# --- Navigation -----------------------------------------------------------


def test_every_sidebar_button_opens_its_own_screen(build):
    window = build().window
    for screen in SCREENS:
        window.sidebar.buttons[screen.id].click()
        page = window.stack.currentWidget()
        assert page is window.pages[screen.id]
        assert screen.title in shown_text(page)
        assert window.sidebar.buttons[screen.id].isChecked()


def test_a_system_shutdown_does_not_wait_for_an_answer(build, monkeypatch, qtbot):
    window = build().window
    window.workspace.is_running = True
    open_question = QMessageBox(window)
    open_question.show()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: pytest.fail("asked"))
    monkeypatch.setattr(QApplication, "quit", lambda: None)
    window.close_without_asking()
    assert not window.isVisible() and not open_question.isVisible()
    window.workspace.is_running = False


def test_every_screen_opens(build, qtbot):
    window = build().window
    window.show()
    for screen in SCREENS:
        window.go_to(screen.id)
        assert window.stack.currentWidget() is window.pages[screen.id]
        assert screen.title in shown_text(window.pages[screen.id])


def test_every_icon_used_exists():
    for screen in SCREENS:
        assert (ASSETS_DIR / "icons" / f"{screen.icon}.svg").is_file()


# --- Dashboard ------------------------------------------------------------


def test_checks_show_their_result_in_words(build, qtbot):
    results = [
        CheckResult("Database", CheckStatus.PROBLEM, "It is damaged"),
        CheckResult("Disk", CheckStatus.OK, "Plenty of space"),
    ]
    dashboard = build(checks=lambda: results).window.dashboard
    for expected in ("Database", "It is damaged", "Problem", "Ready"):
        qtbot.waitUntil(lambda text=expected: text in shown_text(dashboard))


def test_checks_that_crash_are_reported_and_can_be_run_again(build, qtbot):
    answers = [RuntimeError("boom"), [CheckResult("Disk", CheckStatus.OK, "All good")]]

    def checks():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    dashboard = build(checks=checks).window.dashboard
    qtbot.waitUntil(lambda: "boom" in shown_text(dashboard))
    dashboard.check_button.click()
    qtbot.waitUntil(lambda: "All good" in shown_text(dashboard))
    assert "boom" not in shown_text(dashboard)


def test_recent_activity_is_newest_first_and_skips_debug(build):
    app = build()
    for item in (entry("first"), entry("noise", "DEBUG"), entry("second", "WARNING")):
        app.bridge.receive(item)
    text = shown_text(app.window.dashboard)
    assert "noise" not in text
    assert text.index("Warning: second") < text.index("first")


def test_no_banner_after_a_normal_close(build):
    assert build().window.dashboard.banner is None


def test_the_crash_banner_opens_the_log_of_that_run(build, paths, qtbot):
    (paths.logs / "run-old.jsonl").write_text(entry("last words").to_json() + "\n")
    run = old_run()
    window = build(runs=[run], interrupted=run).window
    window.dashboard.banner.open_log.click()
    assert window.stack.currentWidget() is window.logs
    qtbot.waitUntil(lambda: window.logs.model.rowCount() == 1)
    assert window.logs.filter.index(0, 2).data() == "last words"


def test_an_import_updates_the_dashboard_and_opens_the_library(build, qtbot):
    window = build().window
    assert "No products yet" in shown_text(window.dashboard)
    window.dashboard.import_button.click()
    page = window.new_session
    assert window.stack.currentWidget() is page
    page.open_file(ASSETS_DIR.parent / "samples" / "clothing_messy.xlsx")
    for _ in range(3):
        qtbot.waitUntil(page.next_button.isEnabled)
        page.next_button.click()
    qtbot.waitUntil(lambda: window.stack.currentWidget() is window.library)
    qtbot.waitUntil(lambda: len(window.library.browser.model.items) == 11)
    window.go_to("dashboard")
    qtbot.waitUntil(lambda: "7 need attention" in shown_text(window.dashboard))


def test_a_changed_profile_reaches_the_import_and_the_library(build, qtbot):
    window = build().window
    page, editor = window.new_session, window.profiles
    page.open_file(ASSETS_DIR.parent / "samples" / "kitchen_clean.xlsx")
    qtbot.waitUntil(page.next_button.isEnabled)
    page.next_button.click()
    assert page.match_step.profile.currentText() == "General"
    editor._name = "My shop"
    assert editor.save()
    assert page.match_step.profile.currentText() == "My shop"


@pytest.mark.parametrize(
    ("answer", "closed", "name"),
    [("Cancel", False, "General"), ("Discard", True, "General"), ("Save", True, "Changed")],
)
def test_closing_with_an_unsaved_profile_asks(build, monkeypatch, answer, closed, name):
    app = build()
    button = getattr(QMessageBox.StandardButton, answer)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: button)
    app.window.profiles._name = "Changed"
    app.window.close()
    assert app.window.isVisible() is not closed
    names = [item.profile.name for item in app.window.profiles._service.all()]
    assert name in names
    app.window.profiles._show(app.window.profiles._stored)  # nothing unsaved is left


def test_from_the_library_straight_to_the_workspace(build, qtbot):
    window = build().window
    page = window.new_session
    page.open_file(ASSETS_DIR.parent / "samples" / "kitchen_clean.xlsx")
    for _ in range(3):
        qtbot.waitUntil(page.next_button.isEnabled)
        page.next_button.click()
    qtbot.waitUntil(lambda: window.stack.currentWidget() is window.library)
    window.library.list_button.click()
    assert window.stack.currentWidget() is window.workspace
    assert window.workspace.start_button.text() == "List 12 products"
    window.settings._settings.update(products_per_session=5)
    assert window.workspace.start_button.text() == "List 5 products"
    window.settings._settings.update(products_per_session=0)


def test_the_chosen_target_is_the_one_that_is_used(build, qtbot):
    """Through the real dropdown: Qt turns the choice into plain text on the way."""
    window = build().window
    page = window.new_session
    page.open_file(ASSETS_DIR.parent / "samples" / "tiktok_home.xlsx")
    qtbot.waitUntil(page.next_button.isEnabled)
    page.next_button.click()
    box = page.match_step.profile
    box.setCurrentIndex(box.findText("TikTok Shop US"))
    box.activated.emit(box.currentIndex())
    qtbot.waitUntil(page.next_button.isEnabled)
    for _ in range(2):
        page.next_button.click()
        qtbot.wait(50)
    window.library.list_button.click()
    workspace = window.workspace

    def choose(text):
        workspace.target.setCurrentIndex(workspace.target.findText(text))
        workspace.target.activated.emit(workspace.target.currentIndex())
        return workspace.plan.adapter

    assert type(workspace.plan.adapter) is TikTokCopy  # the usual choice for this profile
    assert "TikTok practice copy" in workspace.controls.text.text()
    assert workspace.check_button.isVisibleTo(workspace)
    assert type(choose("Practice shop")) is PracticeShop
    assert not workspace.check_button.isVisibleTo(workspace)

    # The real shop: not before the user has done the steps for it.
    assert type(choose("TikTok Shop, save drafts")) is TikTokShop
    assert not workspace.start_button.isVisibleTo(workspace)
    workspace.setup_button.click()
    assert window.stack.currentWidget() is window.marketplaces
    window.marketplaces.rules_box.click()
    window.marketplaces.use_address("https://seller-us.tiktok.com/product/create")
    assert workspace.start_button.isVisibleTo(workspace)
    assert workspace.start_button.text() == "List 1 product"
    assert "save a draft, after your approval" in workspace.controls.text.text()
    assert workspace.plan.adapter.new_listing_address(workspace.plan.profile, {}).startswith(
        "https://seller-us.tiktok.com/product"
    )


def test_clearing_browser_data_reaches_the_sign_ins_of_earlier_versions(build, paths, monkeypatch):
    cleared = []
    monkeypatch.setattr(BrowserPanel, "clear_storage_later", cleared.append)
    build().window.settings.clear_browser_data.emit()
    assert cleared == [paths.root / "browser"]


def test_the_sidebar_can_show_only_its_icons_and_remembers_it(build):
    app = build()
    sidebar = app.window.sidebar
    assert sidebar.width() == 276 and "Dashboard" in sidebar.buttons["dashboard"].text()
    sidebar.collapse_button.click()
    assert sidebar.width() == 68 and sidebar.buttons["dashboard"].text() == ""
    assert "Dashboard" in sidebar.buttons["dashboard"].toolTip()
    assert build().window.sidebar.is_collapsed


# --- Settings -------------------------------------------------------------


def test_choosing_a_theme_applies_and_saves_it(build, qapp):
    app = build()
    app.window.settings.theme_buttons[Theme.DARK].click()
    assert app.theme.tokens is DARK
    assert qapp.palette().window().color() == QColor(DARK.background)
    assert SettingsService(app.repository).current.theme is Theme.DARK


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (QMessageBox.StandardButton.Cancel, Theme.DARK),
        (QMessageBox.StandardButton.RestoreDefaults, Theme.SYSTEM),
    ],
)
def test_restoring_defaults_asks_first(build, monkeypatch, answer, expected):
    app = build()
    app.settings.update(theme=Theme.DARK)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: answer)
    app.window.settings.reset_button.click()
    assert app.settings.current.theme is expected
    assert app.window.settings.theme_buttons[expected].isChecked()


def test_a_failed_save_is_shown_and_the_control_goes_back(build, monkeypatch):
    app = build()
    warnings = []

    def fail(_):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(app.repository, "save", fail)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    app.window.settings.theme_buttons[Theme.DARK].click()
    assert "disk is full" in warnings[0]
    assert app.window.settings.theme_buttons[Theme.SYSTEM].isChecked()
    monkeypatch.undo()  # so that closing the window can save its position


def test_every_agent_setting_can_be_chosen_and_is_kept(build):
    app = build()
    for name, box in app.window.settings.choices.items():
        for position in range(box.count()):
            box.setCurrentIndex(position)
            box.activated.emit(position)
            stored = getattr(SettingsService(app.repository).current, name)
            assert stored == box.itemData(position)


@pytest.mark.parametrize("width", [960, 1280, 1700])
def test_no_help_text_in_the_settings_is_cut_off(build, qtbot, width):
    window = build().window
    window.resize(width, 700)
    window.go_to("settings")
    window.show()
    qtbot.wait(50)
    texts = [item for item in window.settings.findChildren(QLabel) if item.wordWrap()]
    assert len(texts) > 5
    for text in texts:
        assert text.height() >= text.heightForWidth(text.width()), text.text()


def test_an_unusual_but_valid_value_is_displayed(build, database):
    SettingsRepository(database).save({"log_retention_days": json.dumps(45)})
    assert build().window.settings.retention.currentText() == "45 days"


# --- Logs -----------------------------------------------------------------


def test_new_entries_appear_live_and_can_be_filtered(build):
    app = build()
    logs = app.window.logs
    app.window.go_to("logs")
    app.bridge.receive(entry("Uploaded image", product="SKU-1"))
    app.bridge.receive(entry("Upload failed", "ERROR", product="SKU-2"))
    assert logs.filter.rowCount() == 2

    logs.level_choice.setCurrentText("Errors only")
    assert [logs.filter.index(0, 2).data(), logs.filter.rowCount()] == ["Upload failed", 1]
    logs.level_choice.setCurrentText("All levels")
    logs.search.setText("sku-1")  # finds text inside the details, in any letter case
    assert [logs.filter.index(0, 2).data(), logs.filter.rowCount()] == ["Uploaded image", 1]
    logs.search.setText("nothing like this")
    assert "No entries match" in shown_text(logs)


def test_details_can_be_read_and_copied(build):
    app = build()
    logs = app.window.logs
    assert not logs.copy_button.isEnabled()
    app.bridge.receive(entry("Uploaded image", product="SKU-1"))
    logs.table.selectRow(0)
    assert '"product": "SKU-1"' in logs.details.toPlainText()
    logs.copy_button.click()
    assert QGuiApplication.clipboard().text() == logs.details.toPlainText()


def test_a_deleted_log_is_explained(build, qtbot):
    window = build(runs=[old_run("run-gone.jsonl")]).window
    window.go_to("logs")
    window.logs.show_run("run-gone.jsonl")
    qtbot.waitUntil(lambda: "no longer exists" in shown_text(window.logs))


def test_live_entries_do_not_mix_into_an_older_log(build, paths, qtbot):
    (paths.logs / "run-old.jsonl").write_text(entry("from before").to_json() + "\n")
    app = build(runs=[old_run()])
    logs = app.window.logs
    logs.show_run("run-old.jsonl")
    qtbot.waitUntil(lambda: logs.model.rowCount() == 1)
    app.bridge.receive(entry("happening now"))
    assert logs.model.rowCount() == 1
    logs.run_choice.setCurrentIndex(0)
    assert logs.filter.index(logs.filter.rowCount() - 1, 2).data() == "happening now"


def test_log_text_is_never_treated_as_html(build):
    app = build()
    app.bridge.receive(entry("<b>bold</b> <img src='x'>"))
    assert "<b>bold</b>" in shown_text(app.window.dashboard)
    from PySide6.QtCore import Qt

    assert label("<b>x</b>").textFormat() is Qt.TextFormat.PlainText


# --- Threads, errors, window ----------------------------------------------


class Receiver(Page):
    def __init__(self):
        super().__init__("Test")
        self.seen = []

    def done(self, result):
        self.seen.append((result, QThread.currentThread() is QApplication.instance().thread()))

    def failed(self, error):
        self.seen.append((str(error), QThread.currentThread() is QApplication.instance().thread()))


def test_background_work_runs_elsewhere_and_answers_on_the_ui_thread(qtbot):
    receiver = Receiver()
    qtbot.addWidget(receiver)
    ui_thread = threading.get_ident()
    run_in_background(threading.get_ident, receiver.done, receiver.failed)
    qtbot.waitUntil(lambda: bool(receiver.seen))
    (worker_thread, answered_on_ui_thread) = receiver.seen[0]
    assert worker_thread != ui_thread
    assert answered_on_ui_thread


def test_log_entries_from_other_threads_arrive_on_the_ui_thread(qtbot):
    bridge, receiver = LogBridge(), Receiver()
    qtbot.addWidget(receiver)
    bridge.entry_added.connect(receiver.done)
    thread = threading.Thread(target=bridge.receive, args=(entry(),))
    thread.start()
    thread.join()
    qtbot.waitUntil(lambda: bool(receiver.seen))
    assert receiver.seen[0][1]


def test_unexpected_errors_are_logged_and_shown(qtbot, tmp_path, monkeypatch, caplog):
    shown = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: shown.append(args[-1]))
    reporter = ErrorReporter(tmp_path / "log.jsonl")
    reporter.install()
    try:
        with caplog.at_level(logging.CRITICAL):
            sys.excepthook(ValueError, ValueError("boom"), None)
            thread = threading.Thread(target=lambda: 1 / 0)
            thread.start()
            thread.join()
        qtbot.waitUntil(lambda: len(shown) == 2)
    finally:
        reporter.uninstall()
    assert "ValueError: boom" in shown[0] and "ZeroDivisionError" in shown[1]
    assert "Unexpected error: boom" in caplog.text


def test_the_window_size_is_remembered(build):
    first = build().window
    assert first.height() != 650
    first.resize(960, 650)  # has to fit the 800x800 screen that Qt simulates for tests
    first.close()
    assert build().window.height() == 650


def test_a_damaged_window_position_is_ignored(build, database):
    SettingsRepository(database).save({"window_geometry": "%%% not valid"})
    assert build().window.isVisible()


def test_dashboard_columns_stack_in_a_narrow_window(build, qtbot):
    from PySide6.QtWidgets import QBoxLayout

    window = build().window
    window.resize(1300, 700)
    qtbot.waitUntil(
        lambda: window.dashboard._columns.direction() is QBoxLayout.Direction.LeftToRight
    )
    window.resize(960, 700)
    qtbot.waitUntil(
        lambda: window.dashboard._columns.direction() is QBoxLayout.Direction.TopToBottom
    )


# --- Colours --------------------------------------------------------------


def contrast(one, two):
    def brightness(colour):
        channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    light, dark = sorted((brightness(one), brightness(two)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("tokens", [LIGHT, DARK], ids=lambda t: t.name)
def test_text_is_readable_in_both_themes(tokens):
    """4.5 is the WCAG AA minimum for normal text."""
    pairs = [
        ("text", "background"),
        ("text", "surface"),
        ("text", "accent_soft"),
        ("text", "warning_soft"),
        ("text", "ok_soft"),
        ("text_muted", "background"),
        ("text_muted", "surface"),
        ("text_muted", "surface_alt"),
        ("text_muted", "accent_soft"),
        ("text_muted", "warning_soft"),
        ("text_muted", "ok_soft"),
        ("on_accent", "accent"),
        ("ok", "surface"),
        ("warning", "surface"),
        ("problem", "surface"),
        ("sidebar_text", "sidebar"),
        ("sidebar_muted", "sidebar"),
        ("sidebar_muted", "sidebar_active"),
    ]
    low = {
        f"{fore} on {back}": round(contrast(getattr(tokens, fore), getattr(tokens, back)), 2)
        for fore, back in pairs
        if contrast(getattr(tokens, fore), getattr(tokens, back)) < 4.5
    }
    assert low == {}


def test_bundled_fonts_load(qapp, caplog):
    theme_module._load_fonts()
    assert "could not be loaded" not in caplog.text
