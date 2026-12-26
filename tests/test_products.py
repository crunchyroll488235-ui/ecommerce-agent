from pathlib import Path

import pytest

from app.data.column_mapper import FieldSource
from app.data.product_manager import IssueCode, Severity, prepare_products
from app.data.table import build_table
from app.schemas.starter_profiles import GENERAL

COLUMNS = ("Title", "Price", "SKU", "Qty", "Brand")
MAPPING = {
    "title": FieldSource(columns=("Title",)),
    "price": FieldSource(columns=("Price",)),
    "sku": FieldSource(columns=("SKU",)),
    "quantity": FieldSource(columns=("Qty",)),
    "brand": FieldSource(columns=("Brand",)),
}
GOOD = ("Mug", "12.50", "A-1", "3", "Acme")


def prepare(*rows, mapping=MAPPING, columns=COLUMNS, known=()):
    table = build_table([columns, *rows], 1)
    return prepare_products(table, GENERAL, mapping, Path(), known)


def messages(product):
    return [issue.message for issue in product.issues]


def test_a_good_row_has_no_issues_and_clean_values():
    (product,) = prepare((" Mug ", "£12,50", "A-1", "3.0", "Acme"))
    assert product.issues == []
    assert product.values == {
        "title": "Mug",
        "price": "12.50",
        "sku": "A-1",
        "quantity": "3",
        "brand": "Acme",
    }
    assert product.row.values[1] == "£12,50"  # the original is untouched


def test_missing_required_values_hold_a_product_and_optional_ones_do_not():
    first, second = prepare(("", "12", "A-1", "3", "Acme"), ("Mug", "12", "A-2", "3", ""))
    assert first.is_held and messages(first) == ["Title is empty"]
    assert not second.is_held and messages(second) == ["Brand is empty"]


@pytest.mark.parametrize(
    ("position", "value", "message"),
    [
        (1, "free", "Price is not a number: “free”"),
        (1, "1,299", "Price is unclear: “1,299” could mean 1299 or 1.299"),
        (1, "#REF!", "Price is a spreadsheet error: “#REF!”"),
        (1, "=B2*2", "Price is a formula without a result: “=B2*2”"),
        (0, "N/A", "Title is only a placeholder: “N/A”"),
        (3, "2.5", "Quantity is not a whole number: “2.5”"),
    ],
)
def test_invalid_values_hold_the_product_and_stay_visible(position, value, message):
    row = list(GOOD)
    row[position] = value
    (product,) = prepare(tuple(row))
    assert product.is_held
    assert messages(product) == [message]
    assert value in product.values.values()


def test_zero_stock_and_optional_placeholders_are_warnings():
    (product,) = prepare(("Mug", "12", "A-1", "0", "N/A"))
    assert not product.is_held
    assert {issue.severity for issue in product.issues} == {Severity.WARNING}
    assert len(product.issues) == 2


def test_identical_rows_hold_the_later_copies_only():
    first, second, third = prepare(GOOD, GOOD, GOOD)
    assert not first.is_held
    assert messages(second) == messages(third) == ["Identical to row 2"]
    assert second.issues[0].code is IssueCode.DUPLICATE


def test_the_same_sku_is_a_duplicate_whatever_its_letter_case():
    _, second = prepare(GOOD, ("Bowl", "9", " a-1 ", "1", "Acme"))
    assert second.is_held and messages(second) == ["Same SKU as row 2"]


def test_equal_titles_are_normal_when_the_skus_differ():
    _, second = prepare(GOOD, ("Mug", "13", "A-2", "1", "Acme"))
    assert second.issues == []


def test_equal_titles_without_skus_are_a_warning():
    mapping = {key: MAPPING[key] for key in ("title", "price")}
    _, second = prepare(GOOD, ("MUG", "13", "A-2", "1", "Acme"), mapping=mapping)
    assert not second.is_held and messages(second) == ["Same title as row 2"]


def test_placeholder_and_empty_skus_are_not_duplicates_of_each_other():
    products = prepare(
        ("Mug", "1", "N/A", "1", "x"),
        ("Bowl", "2", "n/a", "1", "x"),
        ("Cup", "3", "", "1", "x"),
        ("Jug", "4", "", "1", "x"),
    )
    assert not any(product.is_held for product in products)


def test_a_sku_already_in_the_library_is_held():
    (product,) = prepare(GOOD, known={"a-1"})
    assert product.is_held and messages(product) == ["This SKU is already in your library"]


def test_a_fixed_value_applies_to_every_product():
    mapping = {**MAPPING, "condition": FieldSource(fixed=" New ")}
    assert [
        p.values["condition"] for p in prepare(GOOD, ("Bowl", "1", "B", "1", "x"), mapping=mapping)
    ] == ["New", "New"]


def test_several_image_columns_are_combined_and_each_image_is_checked():
    mapping = {
        "title": FieldSource(columns=("Title",)),
        "price": FieldSource(columns=("Price",)),
        "images": FieldSource(columns=("Image 1", "Image 2")),
    }
    columns = ("Title", "Price", "Image 1", "Image 2")
    row = ("Mug", "1", "https://a.com/1.jpg|https://a.com/2.jpg", "missing.jpg")
    (product,) = prepare(row, mapping=mapping, columns=columns)
    assert product.values["images"] == [
        "https://a.com/1.jpg",
        "https://a.com/2.jpg",
        "missing.jpg",
    ]
    assert messages(product) == ["Images number 3 was not found on this computer: “missing.jpg”"]


def test_an_unmatched_required_field_is_reported():
    (product,) = prepare(GOOD, mapping={"title": MAPPING["title"]})
    assert messages(product) == ["Price is not matched to a column"]
