"""Drives the Listing Profiles screen the way a user would."""

import pytest
from PySide6.QtWidgets import QInputDialog, QMessageBox

from app.schemas.dropdown_mapper import MatchKey
from app.schemas.field_types import TYPES, FieldType
from app.schemas.listing_schema import Condition
from app.ui.profiles.profiles_page import ProfilesPage


@pytest.fixture
def page(qtbot, import_service):
    result = ProfilesPage(import_service.profiles)
    qtbot.addWidget(result)
    result.show()
    open_profile(result, "Clothing")
    return result


def open_profile(page, name):
    page.profile.setCurrentText(name)
    page.profile.activated.emit(page.profile.currentIndex())


def open_field(page, label):
    row = next(n for n, field in enumerate(page.model.fields) if field.label == label)
    page.table.selectRow(row)
    return page.editor


def choose(box, text):
    assert box.findText(text) != -1, text
    box.setCurrentText(text)
    box.activated.emit(box.currentIndex())


def type_into(box, text):
    box.setText(text)
    box.textEdited.emit(text)


def saved(page, field_id):
    return page._service.get(page._stored.id).profile.field(field_id)


def answer(monkeypatch, button):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: asked.append(args[2]) or button)
    return asked


def name_dialog(monkeypatch, name):
    monkeypatch.setattr(QInputDialog, "getText", lambda *_, **__: (name, True))


def test_looking_at_every_field_of_every_profile_changes_nothing(page):
    for number in range(page.profile.count()):
        open_profile(page, page.profile.itemText(number))
        for row in range(len(page.model.fields)):
            page.table.selectRow(row)
            assert page.editor.value() == page.model.fields[row]
        assert not page.is_dirty
        assert not page.save_button.isEnabled()


@pytest.mark.parametrize("kind", list(FieldType))
def test_every_type_can_be_chosen_and_shows_only_its_own_settings(page, kind):
    editor = open_field(page, "Fabric")
    choose(editor.type, TYPES[kind].label)
    info = TYPES[kind]
    assert editor.options.isVisibleTo(editor) == info.has_options
    assert editor.default.isVisibleTo(editor) == info.can_be_fixed
    for rule, box in editor.limits.items():
        assert box.isVisibleTo(editor) == (rule in info.rules)
    page.save_button.click()
    assert saved(page, "fabric").type is kind


def test_adding_a_field_with_rules_and_a_condition(page, monkeypatch):
    name_dialog(monkeypatch, " Heel  height ")
    page.add_button.click()
    editor = page.editor
    assert editor.name.text() == "Heel height"
    choose(editor.type, "Whole number")
    type_into(editor.limits["maximum"], "200")
    choose(editor.shown, "Only when…")
    choose(editor.show_when.parent_field, "Category")
    editor.show_when.options.click_choice("Shoes")
    choose(editor.required, "Always required")
    type_into(editor.names, "heel, heel mm")
    page.save_button.click()
    field = saved(page, "heel_height")
    assert field.type is FieldType.NUMBER and field.required
    assert field.show_when == Condition(field="category", values=("Shoes",))
    assert str(field.rules.maximum) == "200"
    assert field.names == ("heel", "heel mm")
    assert page.message.text() == "Saved."


def test_options_can_depend_on_another_field(page):
    editor = open_field(page, "Garment type")
    choose(editor.parent_value, "When Category is Shoes")
    assert editor.options.toPlainText() == "Trainers\nBoots\nSandals"
    editor.options.setPlainText("Trainers\n\n  Clogs ")
    choose(editor.parent_value, "When Category is Tops")
    assert editor.options.toPlainText().startswith("T-shirt")
    page.save_button.click()
    options = saved(page, "garment_type").options_by.options
    assert options["Shoes"] == ("Trainers", "Clogs")
    assert options["Tops"][0] == "T-shirt"

    choose(open_field(page, "Garment type").options_mode, "The same for every product")
    editor.options.setPlainText("Any\nOther")
    page.save_button.click()
    assert saved(page, "garment_type").options_by is None
    assert saved(page, "garment_type").options == ("Any", "Other")


def test_an_option_that_another_field_needs_cannot_be_removed_unnoticed(page):
    editor = open_field(page, "Category")
    editor.options.setPlainText("Tops\nTrousers\nOuterwear\nAccessories")
    assert not page.save_button.isEnabled()
    assert "which is not an option of “Category”" in page.message.text()
    editor = open_field(page, "Garment type")
    choose(editor.parent_value, "When Category is Shoes (no longer exists)")
    editor.options.setPlainText("")
    editor = open_field(page, "Shoe size")
    choose(editor.shown, "For every product")
    choose(editor.required, "Optional")
    assert page.save_button.isEnabled()


def test_a_limit_that_is_not_a_number_blocks_saving(page):
    editor = open_field(page, "Fabric")
    type_into(editor.limits["max_length"], "eighty")
    assert "“Longest length” is not a number" in page.message.text()
    assert not page.save_button.isEnabled()
    type_into(editor.limits["max_length"], "80")
    page.save_button.click()
    assert saved(page, "fabric").rules.max_length == 80


def test_a_default_must_be_one_of_the_options(page):
    editor = open_field(page, "Condition")
    editor.default._input.setCurrentText("Used - Good")
    page.save_button.click()
    assert saved(page, "condition").default == "Used - Good"
    open_field(page, "Condition").options.setPlainText("New")
    assert "which is not one of its options" in page.message.text()


def test_fields_can_be_moved_and_removed(page, monkeypatch):
    open_field(page, "Price")
    page.up_button.click()
    assert [field.label for field in page.model.fields[:3]] == ["Title", "Price", "Description"]
    assert page.editor.name.text() == "Price"

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: shown.append(args[2]))
    open_field(page, "Category")
    page.remove_button.click()
    assert "Garment type, Size, Shoe size" in shown[0]
    open_field(page, "Pattern")
    page.remove_button.click()
    page.save_button.click()
    assert saved(page, "pattern") is None and saved(page, "category")


def test_the_title_is_protected(page):
    editor = open_field(page, "Title")
    assert not page.remove_button.isEnabled()
    assert not editor.type.isEnabled() and not editor.shown.isEnabled()


def test_discarding_brings_the_saved_version_back(page):
    editor = open_field(page, "Fabric")
    type_into(editor.name, "Cloth")
    assert page.model.fields[page._row()].label == "Cloth"
    assert page.message.text() == "There are unsaved changes."
    page.discard_button.click()
    assert not page.is_dirty
    assert "Fabric" in [field.label for field in page.model.fields]


def test_switching_profiles_with_unsaved_changes_asks(page, monkeypatch):
    buttons = QMessageBox.StandardButton
    type_into(open_field(page, "Fabric").name, "Cloth")
    asked = answer(monkeypatch, buttons.Cancel)
    open_profile(page, "Electronics")
    assert "unsaved changes" in asked[0]
    assert page.profile.currentText() == "Clothing" and page.is_dirty
    answer(monkeypatch, buttons.Save)
    open_profile(page, "Electronics")
    assert page.profile.currentText() == "Electronics"
    assert page._service.get("clothing").profile.field("fabric").label == "Cloth"


def test_copying_renaming_and_deleting(page, monkeypatch, qtbot):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    name_dialog(monkeypatch, "Shoes only")
    with qtbot.waitSignal(page.changed):
        page.copy_button.click()
    assert page.profile.currentText() == "Shoes only"
    name_dialog(monkeypatch, "electronics")
    page.rename_button.click()
    page.save_button.click()
    assert "already a profile" in warnings[0]
    name_dialog(monkeypatch, "Footwear")
    page.rename_button.click()
    page.save_button.click()
    names = [item.profile.name for item in page._service.all()]
    assert "Footwear" in names and "Shoes only" not in names

    answer(monkeypatch, QMessageBox.StandardButton.Cancel)
    page.delete_button.click()
    assert len(page._service.all()) == len(names)
    answer(monkeypatch, QMessageBox.StandardButton.Yes)
    page.delete_button.click()
    assert "Footwear" not in [item.profile.name for item in page._service.all()]


def test_remembered_values_can_be_forgotten(page):
    editor = open_field(page, "Condition")
    assert editor.remembered.count() == 2  # a heading and "Brand New"
    editor.forget_requested.emit(MatchKey.of("condition", "", "Brand New"))
    assert editor.remembered.count() == 0
    assert page._service.matches("clothing") == {}
