"""Drives the import and library screens the way a user would."""

import shutil
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import openpyxl
import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QInputDialog, QMessageBox, QScrollArea

from app.data.column_mapper import suggest_mapping
from app.data.table import build_table
from app.database.models import ProductStatus
from app.schemas.listing_schema import ListingProfile
from app.schemas.starter_profiles import GENERAL
from app.services.profile_service import StoredProfile
from app.ui.importing.match_step import MatchStep
from app.ui.importing.session_page import FILE, MATCH, REVIEW, VALUES, NewSessionPage, dropped_file
from app.ui.library_page import LibraryPage

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
YES, CANCEL = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel


@pytest.fixture
def screen(qtbot, import_service):
    service = import_service
    page, library = NewSessionPage(service), LibraryPage(service)
    imported = []
    page.imported.connect(imported.append)
    for widget in (page, library):
        qtbot.addWidget(widget)
        widget.show()

    def settle():
        qtbot.waitUntil(lambda: not page._busy)

    def open_file(path):
        page.open_file(Path(path))
        settle()

    def forward():
        page.next_button.click()
        settle()

    return SimpleNamespace(
        page=page,
        library=library,
        service=service,
        imported=imported,
        open=open_file,
        forward=forward,
        settle=settle,
        pick=page.match_step.pickers,
    )


@pytest.fixture
def answer(monkeypatch):
    """Answers every question dialog, and remembers what was asked."""
    asked = []

    def _answer(button):
        monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args[2]) or button)
        return asked

    return _answer


def choose(picker, text):
    picker.choice.setCurrentText(text)
    picker.choice.activated.emit(picker.choice.currentIndex())


def titles(browser):
    return [item.text("title") for item in browser.model.items]


def test_from_file_to_library(screen, qtbot):
    page = screen.page
    assert not page.next_button.isEnabled()
    screen.open(SAMPLES / "clothing_messy.xlsx")
    assert page.stack.currentIndex() == FILE
    assert page.file_step.summary.text() == "11 products, 10 columns"
    assert page.file_step.header.currentData() == 4
    assert "2 rows above the column names" in page.file_step.notes.text()

    screen.forward()
    assert page.stack.currentIndex() == MATCH
    assert "Please check" in page.match_step.notes["title"].text()
    assert page.match_step.notes["price"].text() == "Matched by name"
    assert "Size, Colour, Fabric" in page.match_step.unused.text()

    screen.forward()
    assert page.stack.currentIndex() == REVIEW
    assert len(page.browser.model.items) == 7  # opens on the ones that need attention
    assert page.next_button.text() == "Import 11 products"

    screen.forward()
    (record,) = screen.imported
    assert page.stack.currentIndex() == FILE and not page.next_button.isEnabled()
    screen.library.refresh(record.id)
    qtbot.waitUntil(lambda: len(screen.library.browser.model.items) == 11)


def test_the_header_row_and_the_sheet_can_be_changed(screen):
    step = screen.page.file_step
    screen.open(SAMPLES / "clothing_messy.xlsx")
    step.header.setCurrentIndex(step.header.findData(0))
    step.header.activated.emit(step.header.currentIndex())
    screen.settle()
    assert step.model.headerData(0, Qt.Orientation.Horizontal).startswith("Column A")
    assert "14 products" in step.summary.text()  # 11, the names, and 2 title rows

    step.sheet.setCurrentText("Shoes")
    step.sheet.activated.emit(step.sheet.currentIndex())
    screen.settle()
    assert step.name.text() == "clothing_messy.xlsx"
    assert step.summary.text() == "2 products, 3 columns"


def test_continue_waits_for_the_required_fields(screen):
    page = screen.page
    screen.open(SAMPLES / "kitchen_clean.xlsx")
    screen.forward()
    choose(screen.pick["price"], "Not matched")
    assert not page.next_button.isEnabled()
    assert page.message.text() == "Still needed: Price."
    choose(screen.pick["price"], "Same value for every product…")
    assert not page.next_button.isEnabled()
    screen.pick["price"].value._input.setText("9.99")
    assert page.next_button.isEnabled()
    screen.forward()
    assert {item.text("price") for item in page.browser.model.items} == {"9.99"}


@pytest.mark.parametrize("text", ["x" * 400, "word " * 60, "https://example.com/" + "a-b/" * 60])
def test_long_examples_never_push_the_page_wider_than_the_window(qtbot, text):
    step = MatchStep()
    qtbot.addWidget(step)
    table = build_table([("title", "description", "price"), ("Mug", text, "1")], 1)
    step.show_table(table, GENERAL, suggest_mapping(table, GENERAL))
    step.resize(700, 600)
    step.show()
    area = step.findChild(QScrollArea)
    qtbot.wait(50)
    assert area.widget().width() <= area.viewport().width()


def test_several_image_columns_can_be_chosen(screen):
    screen.open(SAMPLES / "kitchen_clean.xlsx")
    picker = screen.pick["images"]
    assert picker.several.text().strip() == "2 columns"
    picker.several.click_choice("Main Image")
    assert picker.several.text().strip() == "Image 2"
    assert screen.page.match_step.mapping()["images"].columns == ("Image 2",)


def test_fixing_the_file_and_reloading_keeps_the_choices(screen, tmp_path):
    file = tmp_path / "stock.xlsx"
    shutil.copy(SAMPLES / "clothing_messy.xlsx", file)
    screen.open(file)
    choose(screen.pick["description"], "Fabric")
    screen.forward()
    screen.forward()
    assert screen.page.next_button.text() == "Import 11 products"

    book = openpyxl.load_workbook(file)
    book["Clothing"]["C7"] = 1299
    book.save(file)
    screen.page.back_button.click()
    screen.page.back_button.click()
    screen.page.file_step.reload_requested.emit()
    screen.settle()
    assert screen.page.match_step.mapping()["description"].columns == ("Fabric",)
    screen.forward()
    screen.forward()
    assert len(screen.page.browser.model.items) == 6


def test_an_unreadable_file_is_explained_and_the_old_one_stays(screen, tmp_path):
    screen.open(SAMPLES / "kitchen_clean.xlsx")
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"PK\x03\x04 broken")
    screen.open(bad)
    assert "is damaged" in screen.page.message.text()
    assert screen.page.message.property("role") == "problem"
    assert screen.page.file_step.name.text() == "kitchen_clean.xlsx"
    assert screen.page.next_button.isEnabled()


def test_a_file_without_products_cannot_continue(screen, tmp_path):
    file = tmp_path / "header only.csv"
    file.write_text("title,price\n")
    screen.open(file)
    assert not screen.page.next_button.isEnabled()
    assert "no products" in screen.page.message.text()


def test_a_slow_answer_never_replaces_a_newer_choice(screen, qtbot, monkeypatch):
    really_open, release, finished = screen.service.open_file, Event(), Event()

    def slow_for_clothing(path, sheet=None):
        opened = really_open(path, sheet)
        if path.name == "clothing_messy.xlsx":
            release.wait(10)
            finished.set()
        return opened

    monkeypatch.setattr(screen.service, "open_file", slow_for_clothing)
    screen.page.open_file(SAMPLES / "clothing_messy.xlsx")
    screen.page.open_file(SAMPLES / "kitchen_clean.xlsx")
    screen.settle()
    release.set()
    qtbot.waitUntil(finished.is_set)
    qtbot.wait(150)  # time for the late answer to arrive
    assert screen.page.file_step.name.text() == "kitchen_clean.xlsx"


def test_importing_the_same_file_again_asks_first(screen, answer):
    for _ in range(3):
        screen.open(SAMPLES / "electronics_europe.csv")
        screen.forward()
        screen.forward()
        asked = answer(CANCEL)
        screen.forward()
    assert len(screen.imported) == 1
    assert "already imported" in asked[0]
    answer(YES)
    screen.forward()
    assert len(screen.imported) == 2


def test_a_match_can_be_saved_used_and_deleted(screen, answer, monkeypatch, tmp_path):
    step = screen.page.match_step
    screen.open(SAMPLES / "clothing_messy.xlsx")
    choose(screen.pick["description"], "Fabric")
    monkeypatch.setattr(QInputDialog, "getText", lambda *_, **__: (" My clothes ", True))
    step.save_button.click()
    assert step.saved.currentText() == "My clothes"

    screen.open(SAMPLES / "kitchen_clean.xlsx")
    assert step.saved.currentIndex() == 0
    step.saved.setCurrentText("My clothes")
    step.saved.activated.emit(step.saved.currentIndex())
    assert "does not have these columns" in step.saved_note.text()
    assert step.mapping() == {"brand": step.mapping()["brand"]}  # the only column in common

    screen.open(SAMPLES / "clothing_messy.xlsx")
    assert step.mapping()["description"].columns == ("Fabric",)
    assert "filled in" in step.saved_note.text()
    answer(YES)
    step.delete_button.click()
    assert screen.service.mappings.all() == []
    assert step.mapping()["description"].columns == ("Fabric",)


def test_files_can_be_dropped(screen, tmp_path):
    def mime(*paths):
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        return data

    file = SAMPLES / "kitchen_clean.xlsx"
    assert dropped_file(mime(file)) == file
    assert dropped_file(mime(file, file)) is None
    assert dropped_file(mime(tmp_path / "photo.jpg")) is None
    actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    data = mime(file)
    event = QDropEvent(
        QPointF(5, 5), actions, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    screen.page.dropEvent(event)
    screen.settle()
    assert event.dropAction() == Qt.DropAction.CopyAction
    assert screen.page.file_step.name.text() == "kitchen_clean.xlsx"


# --- Profiles and dropdown values -----------------------------------------


def use_profile(screen, name):
    box = screen.page.match_step.profile
    box.setCurrentText(name)
    box.activated.emit(box.currentIndex())


def pick_option(step, value, option):
    item = next(item for item in step.choices if item.value == value)
    step.choices[item].setCurrentText(option)


def test_values_are_asked_for_in_the_order_they_become_known(screen):
    page, step = screen.page, screen.page.values_step
    screen.open(SAMPLES / "clothing_dropdowns.xlsx")
    screen.forward()
    use_profile(screen, "Clothing")
    screen.forward()
    assert page.stack.currentIndex() == VALUES
    assert {item.value for item in step.choices} == {"Womens", "Footwear", "Like new"}
    suggested = {item.value: button.text() for item, button in step.suggestions.items()}
    assert suggested == {"Womens": "Use “Women”", "Like new": "Use “Used - Like New”"}
    for button in step.suggestions.values():
        button.click()
    pick_option(step, "Footwear", "Shoes")
    screen.forward()

    # Only now is it known that "Sneakers" has to be a kind of shoe.
    assert page.stack.currentIndex() == VALUES
    ((sneakers, choice),) = step.choices.items()
    assert (sneakers.value, sneakers.parent_value) == ("Sneakers", "Shoes")
    assert [choice.itemText(n) for n in range(choice.count())] == [
        "Leave open",
        "Trainers",
        "Boots",
        "Sandals",
    ]
    choice.setCurrentText("Trainers")
    screen.forward()
    assert page.stack.currentIndex() == REVIEW
    assert "6 ready to list. 2 need attention." in page.message.text()
    page.back_button.click()
    assert page.stack.currentIndex() == MATCH  # nothing is open, so step 3 is skipped
    screen.forward()
    assert page.stack.currentIndex() == REVIEW  # and everything was remembered


def test_open_values_are_asked_about_once_and_hold_the_product(screen):
    page = screen.page
    screen.open(SAMPLES / "clothing_dropdowns.xlsx")
    screen.forward()
    use_profile(screen, "Clothing")
    screen.forward()
    pick_option(page.values_step, "Womens", "Women")
    screen.forward()
    assert page.stack.currentIndex() == REVIEW
    assert "4 ready to list. 4 need attention." in page.message.text()
    page.back_button.click()
    assert page.stack.currentIndex() == VALUES
    assert {item.value for item in page.values_step.choices} == {"Footwear", "Like new"}


def test_changing_the_profile_keeps_choices_made_by_hand(screen):
    screen.open(SAMPLES / "clothing_dropdowns.xlsx")
    screen.forward()
    choose(screen.pick["title"], "Fabric")
    use_profile(screen, "Clothing")
    mapping = screen.page.match_step.mapping()
    assert mapping["title"].columns == ("Fabric",)
    assert "fabric" not in mapping  # the column is already in use
    assert mapping["shoe_size"].columns == ("Shoe Size",)
    assert screen.page.match_step.notes["title"].text() == "Kept from your choice"
    use_profile(screen, "General")
    assert "shoe_size" not in screen.page.match_step.mapping()
    assert screen.page.match_step.mapping()["title"].columns == ("Fabric",)


def test_a_fixed_dropdown_value_is_chosen_from_the_options(screen):
    screen.open(SAMPLES / "kitchen_clean.xlsx")
    screen.forward()
    use_profile(screen, "Home products")
    picker = screen.pick["condition"]
    choose(picker, "Same value for every product…")
    options = picker.value._input
    assert [options.itemText(n) for n in range(1, 3)] == ["New", "Used - Like New"]
    options.setCurrentText("Used - Good")
    assert screen.page.match_step.mapping()["condition"].fixed == "Used - Good"


def test_the_library_applies_a_changed_profile(screen, qtbot):
    screen.open(SAMPLES / "clothing_dropdowns.xlsx")
    screen.forward()
    use_profile(screen, "Clothing")
    screen.forward()
    screen.forward()
    screen.forward()
    library = screen.library
    library.refresh(screen.imported[0].id)
    assert library.message.text() == "Checked with the “Clothing” profile."
    assert counts(screen) == [3, 5, 0]

    stored = screen.service.profiles.get("clothing")
    fields = tuple(
        f.model_copy(update={"options": (*f.options, "Womens", "Footwear", "Like new")})
        if f.id in ("gender", "category", "condition")
        else f.model_copy(update={"required_when": None})
        for f in stored.profile.fields
    )
    profile = ListingProfile(name="Clothing", fields=fields)
    screen.service.profiles.save(StoredProfile("clothing", profile))
    library.refresh()
    assert "It has changed since" in library.message.text()
    library.check_button.click()
    qtbot.waitUntil(lambda: library.message.text() == "Checked with the “Clothing” profile.")
    assert counts(screen) == [8, 0, 0]


# --- Library --------------------------------------------------------------


@pytest.fixture
def library(screen, qtbot):
    screen.open(SAMPLES / "clothing_messy.xlsx")
    for _ in range(3):
        screen.forward()
    page = screen.library
    page.refresh()
    qtbot.waitUntil(lambda: len(page.browser.model.items) == 11)
    return page


def counts(screen):
    return list(screen.service.products.imports()[0].counts.values())


def test_searching_and_filtering(library):
    browser = library.browser
    browser.search.setText("OLIVE")  # colour is not a listing field, but it is still found
    assert titles(browser) == ["Waxed jacket", ""]
    assert browser.found.text() == "2 of 11 products"
    browser.search.clear()
    browser.show_status(ProductStatus.READY)
    assert titles(browser) == ["Merino jumper", "Merino jumper", "Wool scarf", "Canvas tote bag"]


def test_skipping_several_products_and_putting_them_back(library, screen, qtbot):
    table = library.browser.table
    table.setSelectionMode(table.SelectionMode.MultiSelection)
    table.selectRow(0)
    table.selectRow(2)
    assert library.skip_button.text() == "Skip 2 products"
    library.skip_button.click()
    qtbot.waitUntil(lambda: library.skip_button.text() == "Put back 2 products")
    assert counts(screen) == [3, 6, 2]
    library.skip_button.click()
    qtbot.waitUntil(lambda: library.skip_button.text() == "Skip 2 products")
    assert counts(screen) == [4, 7, 0]


def test_list_it_anyway_is_offered_for_duplicates_only(library, screen, qtbot):
    by_row = {item.row: n for n, item in enumerate(library.browser.model.items)}
    library.browser.table.selectRow(by_row[8])  # no title
    assert library.release_button.isHidden()
    library.browser.table.selectRow(by_row[12])  # same SKU
    assert not library.release_button.isHidden()
    library.release_button.click()
    qtbot.waitUntil(lambda: library.release_button.isHidden())
    assert counts(screen) == [5, 6, 0]


@pytest.mark.parametrize(("button", "left"), [(CANCEL, 1), (YES, 0)])
def test_removing_a_spreadsheet_asks_first(library, screen, qtbot, answer, button, left):
    assert not library.remove_button.isEnabled()  # nothing chosen yet
    library.refresh(screen.imported[0].id)
    asked = answer(button)
    library.remove_button.click()
    assert "Your file itself is not deleted" in asked[0]
    assert len(screen.service.products.imports()) == left
    qtbot.waitUntil(lambda: len(library.browser.model.items) == 11 * left)
    expected = "Checked with the “General” profile." if left else "No products yet."
    assert library.message.text().startswith(expected)
