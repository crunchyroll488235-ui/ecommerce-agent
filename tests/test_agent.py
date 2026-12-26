"""The agent in the real embedded browser, on the two practice pages."""

import json
import threading
import time

import pytest
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEngineScript
from PySide6.QtWidgets import QMessageBox

from app.automation.field_filler import describe, file_names, fill
from app.automation.frame import Rect, changed_areas
from app.automation.interaction_engine import InteractionEngine, NeedsUser
from app.automation.ocr_engine import OcrEngine, OcrError, find_tesseract
from app.automation.session import JobStatus, SessionState, StepStatus
from app.automation.surface import Key
from app.data.file_manager import FileManager
from app.database.repository import SettingsRepository
from app.marketplace.practice_adapter import (
    FOLDER,
    PRACTICE_PRODUCT,
    PRACTICE_PROFILE,
    PracticeForm,
    PracticeShop,
    Trouble,
)
from app.services.settings_service import SettingsService
from app.ui.background import wait_for_background_work
from app.ui.workspace.workspace_page import PRACTICE, WorkspacePage

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is not installed"),
]

LONG = 100_000  # milliseconds
SHOP_ITEMS = """title,price,category,type,size,shoe size,photo,condition
Slim jeans,60,Trousers,Jeans,32,,mug-front.jpg,New
Trail runners,95,Shoes,Trainers,,43,mug-side.jpg,New
"""


@pytest.fixture
def make_page(qtbot, tmp_path, database, import_service, session_service):
    """Not `qtbot.addWidget`: it would delete the page before it can shut down."""
    pages = []

    def _make(**settings):
        service = SettingsService(SettingsRepository(database))
        quick = {"approve_each": False, "seconds_between_products": 0}
        service.update(**{**quick, **settings})
        page = WorkspacePage(tmp_path / "agent", import_service, session_service, service)
        pages.append(page)
        page.resize(1180, 760)
        page.show()
        with qtbot.waitSignal(page.browser.view.loadFinished, timeout=20_000):
            pass
        return page

    yield _make
    for page in pages:
        page.shut_down()
        qtbot.waitUntil(lambda page=page: not page.is_running, timeout=5_000)
        page.close()
        page.deleteLater()
        qtbot.wait(50)  # Qt deletes it in its next free moment


@pytest.fixture
def page(make_page):
    return make_page()


def practise(page, trouble=Trouble.NONE):
    """Choose the invented product and press Start."""
    page.source.setCurrentIndex(page.source.findData(PRACTICE))
    page.source.activated.emit(page.source.currentIndex())
    page.trouble.setCurrentIndex(page.trouble.findData(trouble))
    page.trouble.activated.emit(page.trouble.currentIndex())
    page.start_button.click()
    assert page.is_running


def ask_page(qtbot, page, script):
    """What the page really contains, without going through the agent."""
    answers = []
    world = QWebEngineScript.ScriptWorldId.MainWorld.value
    page.browser.page.runJavaScript(f"JSON.stringify({script})", world, answers.append)
    qtbot.waitUntil(lambda: bool(answers))
    return json.loads(answers[0])


def open_form(qtbot, page, trouble=Trouble.NONE):
    address = PracticeForm(trouble).new_listing_address(PRACTICE_PROFILE, {})
    with qtbot.waitSignal(page.browser.view.loadFinished, timeout=20_000):
        page.browser.open(QUrl(address))


def fill_some(qtbot, page, only, trouble=Trouble.NONE, **changes):
    """Fill in some fields of a fresh form. Returns what happened to each."""
    open_form(qtbot, page, trouble)
    page.browser.lock()
    results, done = {}, []
    engine = InteractionEngine(page.browser.surface, OcrEngine(), patience=4)
    values = {key: PRACTICE_PRODUCT[key] for key in only} | changes

    def work():
        for target in PRACTICE_PROFILE.fill_order():
            if target.id in values:
                try:
                    how = fill(engine, target, values[target.id], {}, again=False)
                    results[describe(target)] = (True, how)
                except NeedsUser as problem:
                    results[describe(target)] = (False, str(problem))
                    break
        done.append(True)

    thread = threading.Thread(target=work)
    thread.start()
    qtbot.waitUntil(lambda: bool(done), timeout=LONG)
    thread.join()
    page.browser.unlock()
    return results


def in_agent_thread(qtbot, work):
    """The result of `work`, or its exception, so that a failure never just hangs."""
    results = []

    def run():
        try:
            results.append((work(), None))
        except Exception as error:
            results.append((None, error))

    thread = threading.Thread(target=run)
    thread.start()
    qtbot.waitUntil(lambda: bool(results), timeout=LONG)
    thread.join()
    answer, error = results[0]
    if error:
        raise error
    return answer


# --- The practice form ----------------------------------------------------


def test_the_whole_form_is_filled_in_and_the_page_agrees(page, qtbot):
    practise(page)
    qtbot.waitUntil(lambda: not page.is_running, timeout=LONG)
    assert page.controls.text.text() == "Finished: 1 of 1 product listed."
    assert {step.status for step in page.steps.steps.values()} == {StepStatus.COMPLETED}
    found = ask_page(
        qtbot,
        page,
        """({
          title: title.value, description: description.value, category: category.value,
          material: $("extra-material").value, capacity: $("extra-capacity").value,
          brand: brand.value, colours: colours.textContent.split(", "),
          condition: document.querySelector(":checked[name]").parentNode.textContent.trim(),
          price: price.value, quantity: quantity.value, available: available.value,
          dishwasher: dishwasher.checked ? "Yes" : "No",
          photos: [...photos.files].map(f => f.name), manual: [...manual.files].map(f => f.name),
        })""",
    )
    product = dict(PRACTICE_PRODUCT)
    product["photos"] = ["mug-front.jpg", "mug-side.jpg"]
    product["manual"] = ["manual.pdf"]
    assert found == product


def test_a_missing_option_is_reported_with_what_the_page_offers(page, qtbot):
    steps = fill_some(qtbot, page, ["category", "material"], Trouble.MISSING_OPTION)
    worked, detail = steps["Choose Material"]
    assert not worked
    assert "no option “Ceramic”" in detail and "Glass, Stainless steel, Wood" in detail
    assert ask_page(qtbot, page, '$("extra-material").value') == ""


def test_a_field_that_changes_the_text_is_not_reported_as_done(page, qtbot):
    worked, detail = fill_some(qtbot, page, ["price"], Trouble.IGNORES_TYPING)["Enter Price"]
    assert not worked and "the field contains “14”" in detail


def test_a_notice_is_described_to_the_user(page, qtbot):
    worked, detail = fill_some(qtbot, page, ["title"], Trouble.NOTICE)["Enter Title"]
    assert not worked and "We have updated our terms" in detail


def test_fields_that_load_slowly_are_waited_for(page, qtbot):
    steps = fill_some(qtbot, page, ["category", "material"], Trouble.SLOW)
    assert steps["Choose Material"][0]


def test_scrolling_and_searching_lists(page, qtbot):
    steps = fill_some(
        qtbot, page, ["brand", "colours"], brand="Oakridge", colours=["Yellow", "Beige"]
    )
    assert [step for step in steps.items() if not step[1][0]] == []
    assert ask_page(qtbot, page, "[brand.value, colours.textContent]") == [
        "Oakridge",
        "Beige, Yellow",
    ]


def test_two_clicks_on_the_same_spot_are_no_double_click(page, qtbot):
    """A double click marks the text there, and the agent cannot read marked text well."""
    open_form(qtbot, page)
    count = "(window.clicks = [], addEventListener('click', e => clicks.push(e.detail)), 0)"
    ask_page(qtbot, page, count)
    place = ask_page(qtbot, page, "document.querySelector('h1').getBoundingClientRect()")

    def three_times():
        for _ in range(3):
            page.browser.surface.click(place["x"] + 20, place["y"] + 8)

    in_agent_thread(qtbot, three_times)
    assert ask_page(qtbot, page, "clicks") == [1, 1, 1]
    assert ask_page(qtbot, page, "getSelection().toString()") == ""


@pytest.mark.parametrize(
    ("field", "value", "step"),
    [("brand", "Unknown Ltd", "Choose Brand"), ("colours", ["Blue", "Purple"], "Choose Colours")],
)
def test_an_option_that_is_nowhere_in_a_long_list_is_reported(page, qtbot, field, value, step):
    worked, detail = fill_some(qtbot, page, [field], **{field: value})[step]
    assert not worked and "no option" in detail


def test_a_list_that_is_still_open_does_not_confuse_the_agent(page, qtbot):
    """That is how the page looks when control was taken while the agent was choosing."""
    open_form(qtbot, page)
    page.browser.lock()
    surface = page.browser.surface
    engine = InteractionEngine(surface, OcrEngine(), patience=4)

    def work():
        box, before = engine._find_box("Category")
        surface.click(*box.center)
        engine._wait_for_list(before, box)
        assert surface.capture_list() is not None
        return engine.choose("Category", "Kitchen")

    assert "read" in in_agent_thread(qtbot, work)
    assert ask_page(qtbot, page, "category.value") == "Kitchen"


def test_clearing_a_search_never_selects_the_whole_page(page, qtbot):
    """A whole page that is marked blue cannot be read. That stopped a session once."""
    open_form(qtbot, page)
    page.browser.lock()
    engine = InteractionEngine(page.browser.surface, OcrEngine(), patience=4)

    def work():
        for label in ("Category", "Brand"):  # a native dropdown, and a field that is not active
            box, _ = engine._find_box(label)
            engine._clear_search(box)
        return engine.see_field("Title")

    assert "found" in in_agent_thread(qtbot, work)
    assert ask_page(qtbot, page, "String(getSelection())") == ""


def test_the_frame_around_a_field_is_only_for_the_user(page, qtbot):
    """It once hid a label from the agent, and once looked like a fourth field."""
    open_form(qtbot, page)
    page.resize(page.width() + 10, page.height())  # now it lies on top of the page
    qtbot.wait(400)
    view, surface = page.browser.view, page.browser.surface
    before, shown = in_agent_thread(qtbot, surface.capture), view.grab().toImage()
    page.browser.pointer.show_area(Rect(100, 100, 300, 40))
    qtbot.wait(100)
    assert view.grab().toImage() != shown  # the user sees it
    assert changed_areas(before, in_agent_thread(qtbot, surface.capture)) == []


def test_a_dropdown_opens_right_after_scrolling(page, qtbot):
    """The browser used to close it again, because it took the scrolling for unfinished."""
    surface = page.browser.surface
    engine = InteractionEngine(surface, OcrEngine(), patience=4)
    for _ in range(4):
        open_form(qtbot, page)
        page.browser.lock()

        def work():
            box, _ = engine._find_box("Category")  # this scrolls the page
            surface.click(*box.center)  # with no time in between
            time.sleep(0.9)
            opened = surface.capture_list() is not None
            surface.press(Key.ESCAPE)
            return opened

        assert in_agent_thread(qtbot, work)
        assert ask_page(qtbot, page, "scrollY") > 0


def test_a_list_that_opens_very_late_is_still_used(page, qtbot, monkeypatch):
    """On a busy computer. The first two times, the agent does not get to see the list."""
    open_form(qtbot, page)
    page.browser.lock()
    surface = page.browser.surface
    engine = InteractionEngine(surface, OcrEngine(), patience=4)
    real, waits = engine._wait_for_list, []

    def too_early(before, box, seconds=1.2):
        waits.append(seconds)
        if len(waits) < 3:
            monkeypatch.setattr(surface, "capture_list", lambda: None)
            return before
        monkeypatch.undo()
        return real(before, box, seconds)

    engine._wait_for_list = too_early
    chosen = in_agent_thread(qtbot, lambda: engine.choose("Category", "Kitchen"))
    assert "read" in chosen and ask_page(qtbot, page, "category.value") == "Kitchen"
    assert waits == sorted(waits) and len(waits) == 3


def test_a_word_that_was_only_searched_for_is_not_a_choice(page, qtbot):
    """Control was taken after the agent had typed into the search field of a list."""
    open_form(qtbot, page)
    page.browser.lock()
    surface = page.browser.surface
    engine = InteractionEngine(surface, OcrEngine(), patience=4)

    def work():
        box, _ = engine._find_box("Brand")
        surface.click(*box.center)
        surface.type_text("Oakridge")
        engine._settle()
        return engine.choose("Brand", "Oakridge", again=True)

    assert "already chosen" not in in_agent_thread(qtbot, work)
    assert ask_page(qtbot, page, "brand.value") == "Oakridge"
    # And one that does not exist must leave nothing behind.
    problem = []

    def fail():
        try:
            engine.choose("Brand", "Unknown Ltd")
        except NeedsUser as error:
            problem.append(str(error))
        return True

    in_agent_thread(qtbot, fail)
    assert "no option “Unknown Ltd”" in problem[0]
    assert ask_page(qtbot, page, "brand.value") != "Unknown Ltd"


def test_a_tick_that_is_already_right_is_left_alone(page, qtbot):
    steps = fill_some(qtbot, page, ["title", "dishwasher"], dishwasher="No")
    assert [step for step in steps.items() if not step[1][0]] == []
    assert ask_page(qtbot, page, "dishwasher.checked") is False


def test_photos_are_not_added_a_second_time(page, qtbot):
    open_form(qtbot, page)
    page.browser.lock()
    engine = InteractionEngine(page.browser.surface, OcrEngine(), patience=4)
    front, side = FOLDER / "mug-front.jpg", FOLDER / "mug-side.jpg"
    assert "recognised" in in_agent_thread(qtbot, lambda: engine.upload("Photos", [front]))
    again = in_agent_thread(qtbot, lambda: engine.upload("Photos", [front], again=True))
    assert "already there" in again

    def add_both():
        try:
            return engine.upload("Photos", [front, side], again=True)
        except NeedsUser as problem:
            return str(problem)

    assert "some are not" in in_agent_thread(qtbot, add_both)
    assert ask_page(qtbot, page, "photos.files.length") == 1


# --- Who is in control ----------------------------------------------------


def test_the_users_own_clicks_and_keys_only_work_when_the_agent_does_not(page, qtbot):
    target = page.browser.view.focusProxy()
    spot = ask_page(qtbot, page, "(r => [r.x + 40, r.y + 15])(title.getBoundingClientRect())")

    def type_like_a_user(text):
        # QTest marks its events as coming from the system, like real ones.
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(*map(int, spot)))
        QTest.keyClicks(target, text)
        qtbot.wait(150)
        return ask_page(qtbot, page, "title.value")

    page.browser.lock()
    assert not page.browser.address.isEnabled()
    assert "agent is in control" in page.browser.control_text.text()
    assert type_like_a_user("intruder") == ""
    page.browser.unlock()
    assert type_like_a_user("mine") == "mine"


def test_stop_ends_the_session_and_gives_the_browser_back(page, qtbot):
    practise(page)
    assert page.controls.hasFocus() or not page.browser.view.hasFocus()
    qtbot.waitUntil(lambda: len(page.steps.steps) >= 5, timeout=LONG)
    page.controls.buttons["stop"].click()
    qtbot.waitUntil(lambda: not page.is_running, timeout=5_000)
    assert page.controls.text.text() == "Stopped by you: 0 of 1 product listed."
    assert page.browser.address.isEnabled()
    assert ask_page(qtbot, page, "price.value") == ""
    assert page.again_button.isVisibleTo(page)
    page.settings_changed()  # this must not lose what is left to do
    assert page.again_button.isVisibleTo(page) and "Stopped by you" in page.controls.text.text()


def test_the_agent_waits_while_the_browser_is_hidden(page, qtbot):
    practise(page)
    qtbot.waitUntil(lambda: len(page.steps.steps) >= 4, timeout=LONG)
    page.hide()
    qtbot.waitUntil(lambda: "not visible" in page.controls.text.text(), timeout=5_000)
    before = len(page.steps.steps)
    qtbot.wait(1500)
    assert len(page.steps.steps) == before
    page.show()
    qtbot.waitUntil(lambda: len(page.steps.steps) > before, timeout=20_000)


def test_nothing_keeps_running_when_the_app_ends_while_the_agent_waits(page, qtbot):
    practise(page, Trouble.NOTICE)
    qtbot.waitUntil(lambda: page.controls.buttons["again"].isVisibleTo(page), timeout=LONG)
    page.shut_down()
    page.shut_down()  # a second time does no harm
    assert wait_for_background_work(5_000)


def test_closing_the_app_during_a_session_asks_first(page, monkeypatch):
    practise(page)
    answers = {"No": QMessageBox.StandardButton.Cancel, "Yes": QMessageBox.StandardButton.Yes}
    for text, button in answers.items():
        monkeypatch.setattr(QMessageBox, "question", lambda *_, chosen=button: chosen)
        assert page.may_leave() is (text == "Yes")


# --- A session with a spreadsheet, in the practice shop -------------------


@pytest.fixture
def import_items(tmp_path, import_service):
    for name in ("mug-front.jpg", "mug-side.jpg"):
        (tmp_path / name).write_bytes((FOLDER / name).read_bytes())

    def _import(text=SHOP_ITEMS, profile="clothing"):
        file = tmp_path / "items.csv"
        file.write_text(text)
        opened = import_service.open_file(file)
        start = import_service.starting_point(opened.table, profile)
        mapping = {key: item.source for key, item in start.suggestions.items()}
        products = import_service.check(opened, start.profile, mapping)
        return import_service.save(opened, start.profile, mapping, products)

    return _import


def test_a_supervised_session_from_the_spreadsheet_to_the_history(
    make_page, import_items, session_service, qtbot
):
    record = import_items()
    page = make_page(approve_each=True)
    page.refresh(record.id)
    buttons = page.controls.buttons
    assert page.start_button.text() == "List 2 products"
    page.start_button.click()

    # Take control in the middle, change something, and give control back.
    qtbot.waitUntil(lambda: "Choose Garment type" in str(page.steps.steps), timeout=LONG)
    buttons["manual"].click()
    qtbot.waitUntil(lambda: page.controller.state is SessionState.MANUAL, timeout=10_000)
    qtbot.waitUntil(lambda: buttons["return"].isVisibleTo(page))
    assert page.browser.address.isEnabled()
    ask_page(qtbot, page, "(formValues.title = 'Changed by hand', 1)")
    buttons["return"].click()
    assert not page.browser.address.isEnabled()  # at once

    qtbot.waitUntil(lambda: buttons["approve"].isVisibleTo(page), timeout=LONG)
    assert page.spreadsheet.model.current == 0
    assert page.progress.numbers["Need attention"].text() == "1"
    assert ask_page(qtbot, page, "document.title") == "Practice shop"  # nothing saved yet
    values = ask_page(qtbot, page, "formValues")
    assert (values["title"], values["size"], values["garment_type"]) == (
        "Changed by hand",
        "32",
        "Jeans",
    )
    buttons["approve"].click()
    qtbot.waitUntil(lambda: page.spreadsheet.model.current == 1, timeout=LONG)

    qtbot.waitUntil(lambda: buttons["approve"].isVisibleTo(page), timeout=LONG)
    values = ask_page(qtbot, page, "formValues")
    assert (values["title"], values["shoe_size"], values.get("size")) == (
        "Trail runners",
        "43",
        None,
    )
    buttons["approve"].click()
    qtbot.waitUntil(lambda: not page.is_running, timeout=LONG)
    assert ask_page(qtbot, page, "document.title") == "Practice shop, saved 1 times"
    assert page.progress.percent.text() == "100 %"
    assert not page.again_button.isVisibleTo(page)

    (session,) = session_service.sessions.sessions()
    assert session.state == "finished" and session.counts[JobStatus.LISTED] == 2
    first, _ = session_service.sessions.jobs(session.id)
    steps = {step.text: step.status for step in session_service.sessions.steps(first.id)}
    assert steps["Your approval"] is StepStatus.BY_USER
    assert steps["Upload Images"] is StepStatus.COMPLETED


ONE_ITEM = "title,price\nMug,5\n"


def test_a_page_that_says_nothing_is_never_sent_twice(make_page, import_items, qtbot):
    record = import_items(ONE_ITEM, "general")
    page = make_page()
    page.refresh(record.id)
    page.plan.adapter._problem = "silent"
    page.start_button.click()
    buttons = page.controls.buttons
    qtbot.waitUntil(lambda: buttons["not_saved"].isVisibleTo(page), timeout=LONG)
    assert ask_page(qtbot, page, "document.title") == "Practice shop, saved 1 times"
    buttons["look"].click()
    qtbot.waitUntil(lambda: page.controller.state is SessionState.WORKING)
    qtbot.waitUntil(lambda: buttons["not_saved"].isVisibleTo(page), timeout=LONG)
    assert ask_page(qtbot, page, "document.title") == "Practice shop, saved 1 times"
    buttons["skip"].click()
    qtbot.waitUntil(lambda: not page.is_running, timeout=10_000)
    assert "1 may be listed" in page.controls.text.text()
    assert not page.again_button.isVisibleTo(page)


def test_a_refused_form_can_be_corrected_and_sent_again(make_page, import_items, qtbot):
    record = import_items(ONE_ITEM, "general")
    page = make_page()
    page.refresh(record.id)
    del page.plan.jobs[0].values["price"]  # the page will ask for it
    page.start_button.click()
    buttons = page.controls.buttons
    qtbot.waitUntil(lambda: buttons["again"].isVisibleTo(page), timeout=LONG)
    assert "Please fill in: Price" in page.controls.text.text()
    assert not buttons["leave"].isVisibleTo(page)
    ask_page(qtbot, page, "(formValues.price = '5', 1)")
    buttons["again"].click()
    qtbot.waitUntil(lambda: not page.is_running, timeout=LONG)
    assert page.controls.text.text() == "Finished: 1 of 1 product listed."
    assert ask_page(qtbot, page, "document.title") == "Practice shop, saved 2 times"


def test_extra_attributes_are_added_as_pairs(page, qtbot):
    profile = PRACTICE_PROFILE.model_validate(
        {
            "name": "P",
            "fields": [
                {"id": "title", "label": "Title"},
                {"id": "extra", "label": "Extra attributes", "type": "attributes"},
            ],
        }
    )
    with qtbot.waitSignal(page.browser.view.loadFinished, timeout=20_000):
        page.browser.open(QUrl(PracticeShop().new_listing_address(profile, {})))
    page.browser.lock()
    engine = InteractionEngine(page.browser.surface, OcrEngine())
    pairs = {"Made in": "Portugal", "Dishwasher safe": "Yes"}
    how = in_agent_thread(qtbot, lambda: engine.fill_pairs("Extra attributes", pairs))
    assert how == "2 rows checked"
    assert sorted(ask_page(qtbot, page, "formValues.extra")) == [
        "Dishwasher safe: Yes",
        "Made in: Portugal",
    ]


# --- Safety ---------------------------------------------------------------


def test_a_message_from_the_page_stops_the_agent(page, qtbot):
    open_form(qtbot, page)
    page.browser.page.agent_works = True
    page.browser.page.runJavaScript('window.answer = confirm("Leave this page?")')
    qtbot.waitUntil(lambda: bool(page.browser.surface._messages))
    assert ask_page(qtbot, page, "answer") is False  # the agent never says yes
    assert page.browser.surface._messages == ["Leave this page?"]


def test_passwords_are_never_read(page, qtbot):
    ask_page(
        qtbot,
        page,
        "(document.body.innerHTML = '<input type=password value=secret "
        'style="position:fixed;left:0;top:0;width:300px;height:60px">\', 1)',
    )
    answers = []
    thread = threading.Thread(target=lambda: answers.append(page.browser.surface.state_at(50, 30)))
    thread.start()
    qtbot.waitUntil(lambda: bool(answers))
    assert answers == [None]


def test_without_tesseract_the_session_does_not_start(page):
    def missing():
        raise OcrError("Tesseract is not installed.")

    page._make_ocr = missing
    page.start_button.click()
    assert not page.is_running
    assert "not installed" in page.controls.text.text()


def test_clearing_browser_data_takes_effect_at_the_next_start(
    tmp_path, qtbot, import_service, session_service, database
):
    folder = tmp_path / "agent"
    cookies = folder / "browser" / "storage" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_text("old")
    settings = SettingsService(SettingsRepository(database))
    page = WorkspacePage(folder, import_service, session_service, settings)
    page.clear_browser_data()
    assert cookies.exists()
    page.show()
    assert not cookies.exists() or cookies.read_bytes() != b"old"
    page.shut_down()
    page.deleteLater()
    qtbot.wait(50)


def test_the_practice_files_are_usable(tmp_path):
    files = FileManager(tmp_path)
    photos = file_names(PRACTICE_PRODUCT["photos"])
    assert len(files.prepare(photos, FOLDER, pictures=True)) == 2
