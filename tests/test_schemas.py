from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.data.column_mapper import FieldSource
from app.data.product_manager import prepare_products
from app.data.table import build_table
from app.schemas.dropdown_mapper import MatchKey, find_option, suggest_option
from app.schemas.field_types import TYPES, FieldType
from app.schemas.field_values import _CHECKS, Context, as_text, check_value
from app.schemas.listing_schema import (
    Condition,
    DependentOptions,
    ListingField,
    ListingProfile,
    Rules,
    find_problems,
    new_field_id,
    option_key,
)
from app.schemas.starter_profiles import STARTERS

T = FieldType
TITLE = ListingField(id="title", label="Title", required=True)


def field(kind, label="Thing", **settings):
    settings.setdefault("id", new_field_id(label, ()))
    return ListingField(label=label, type=kind, **settings)


def check(target, *texts, options=None, matches=None, folder=Path(), names=("a", "b", "c")):
    context = Context(folder, target.options if options is None else options, "", matches or {})
    return check_value(target, list(zip(names, texts, strict=False)), context)


# --- Every type -----------------------------------------------------------


def test_every_type_is_fully_defined():
    assert set(TYPES) == set(_CHECKS) == set(FieldType)
    assert len(FieldType) == 14
    for info in TYPES.values():
        assert set(info.rules) <= set(Rules.model_fields)


OPTIONS = {"options": ("New", "Used - Good", "HDMI, USB")}


@pytest.mark.parametrize(
    ("target", "text", "expected"),
    [
        (field(T.TEXT), "Blue\n  mug", "Blue mug"),
        (field(T.LONG_TEXT), "One\nTwo", "One\nTwo"),
        (field(T.NUMBER), "12.0", "12"),
        (field(T.DECIMAL), "0,250", "0.25"),
        (field(T.PRICE), "£1,299.5", "1299.50"),
        (field(T.URL), "https://example.com", "https://example.com"),
        (field(T.DATE), "31/12/2026", "2026-12-31"),
        (field(T.DROPDOWN, **OPTIONS), "used good", "Used - Good"),
        (field(T.RADIO, **OPTIONS), "NEW", "New"),
        (field(T.MULTI_SELECT, **OPTIONS), "new, used good, NEW", ["New", "Used - Good"]),
        (field(T.MULTI_SELECT, **OPTIONS), "hdmi, usb", ["HDMI, USB"]),
        (field(T.CHECKBOX), "TRUE", "Yes"),
        (field(T.IMAGES), "https://a.com/1.jpg", ["https://a.com/1.jpg"]),
        (field(T.FILES), "https://a.com/1.pdf", ["https://a.com/1.pdf"]),
        (field(T.ATTRIBUTES), "Navy", {"a": "Navy"}),
    ],
)
def test_each_type_cleans_its_value(target, text, expected):
    result = check(target, text)
    assert result.value == expected
    assert (result.errors, result.warnings, result.unmatched) == ([], [], [])


@pytest.mark.parametrize(
    ("target", "text", "message"),
    [
        (field(T.TEXT, rules=Rules(max_length=5)), "123456", "has 6 characters. The limit is 5"),
        (field(T.TEXT, rules=Rules(min_length=3)), "ab", "has 2 characters. At least 3 are needed"),
        (field(T.NUMBER, rules=Rules(minimum=Decimal(0))), "-1", "lowest allowed value is 0"),
        (
            field(T.DECIMAL, rules=Rules(maximum=Decimal("1.5"))),
            "2",
            "highest allowed value is 1.5",
        ),
        (field(T.PRICE), "0", "must be more than 0"),
        (field(T.URL), "example.com", "must start with http"),
        (field(T.DATE), "soon", "is not a date"),
        (field(T.CHECKBOX), "maybe", "must be yes or no"),
        (field(T.IMAGES), "missing.jpg", "number 1 was not found"),
        (
            field(T.IMAGES, rules=Rules(max_items=1)),
            "https://a.com/1.jpg|https://a.com/2.jpg",
            "has 2 values. The limit is 1",
        ),
        (
            field(T.FILES, rules=Rules(file_types=(".pdf",))),
            "https://a.com/x.doc",
            "must be of type .pdf",
        ),
        (field(T.DROPDOWN, options=("A",)), "#N/A", "is a spreadsheet error"),
        (field(T.ATTRIBUTES), "=A1", "is a formula without a result"),
    ],
)
def test_broken_rules_are_reported_and_the_value_stays_visible(target, text, message):
    result = check(target, text)
    assert message in result.errors[0]
    assert as_text(result.value).endswith(text.split("|")[-1])


def test_attributes_combine_columns_and_leave_out_placeholders():
    target = field(T.ATTRIBUTES)
    assert check(target, "Navy", "N/A", "Wool", names=("Colour", "Size", "Fabric")).value == {
        "Colour": "Navy",
        "Fabric": "Wool",
    }


def test_na_is_accepted_where_it_is_a_real_option():
    assert check(field(T.DROPDOWN, options=("N/A", "Yes")), "n/a").value == "N/A"
    assert check(field(T.DROPDOWN, options=("Yes",)), "n/a").warnings


CONDITIONS = ("New", "Used - Like New", "Used - Good", "Used - Acceptable")


# --- Dropdowns ------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "two", "same"),
    [
        ("T-Shirt", "t shirt", True),
        ("Used - Good", "used good", True),
        (" New ", "NEW", True),
        ("50+", "50", False),
        ("-2.5", "2.5", False),
        ("1/2", "12", False),
        ("8.5", "85", False),
        ("Tshirt", "T-shirt", False),
    ],
)
def test_when_two_options_count_as_the_same(one, two, same):
    assert (option_key(one) == option_key(two)) is same


def test_an_unknown_value_is_never_replaced_by_a_similar_one():
    target = field(T.DROPDOWN, options=("New", "Used"))
    result = check(target, "Brand New")
    assert result.value == "Brand New" and result.unmatched == ["Brand New"]


def test_a_confirmed_match_is_used_until_its_option_disappears():
    key = MatchKey.of("condition", "", " BRAND new ")
    matches = {MatchKey.of("condition", "", "Brand New"): "New"}
    assert find_option("Brand New", ("New", "Used"), key, matches) == "New"
    assert find_option("Brand New", ("Mint", "Used"), key, matches) is None


@pytest.mark.parametrize(
    ("value", "options", "expected"),
    [
        ("Like new", CONDITIONS, "Used - Like New"),
        ("Leather belt", ("Belt", "Scarf"), "Belt"),
        ("Womens", ("Women", "Men"), "Women"),
        ("Traners", ("Trainers", "Boots"), "Trainers"),
        # A wrong suggestion is worse than none.
        ("Nearly new", CONDITIONS, None),
        ("Footwear", ("Outerwear", "Shoes"), None),
        ("Not waterproof", ("Waterproof",), None),
        ("Shirt", ("Skirt",), None),
        ("Brown", ("Bronze",), None),
        ("Unwashable", ("Washable",), None),
        ("Faux leather", ("Leather", "Cotton"), None),
        ("Size 10", ("Size 12",), None),
        ("Male", ("Female",), None),
        ("New or Used", ("New", "Used"), None),
        ("Navy", ("Blue", "Red"), None),
        ("???", ("New",), None),
    ],
)
def test_suggestions(value, options, expected):
    assert suggest_option(value, options) == expected


def test_custom_values_are_used_but_mentioned():
    one = check(field(T.DROPDOWN, options=("S", "M"), allow_custom=True), "32")
    assert one.value == "32" and not one.unmatched and "custom value" in one.warnings[0]
    many = check(field(T.MULTI_SELECT, options=("HDMI",), allow_custom=True), "hdmi; Lightning")
    assert many.value == ["HDMI", "Lightning"] and len(many.warnings) == 1


def test_a_dropdown_without_known_options_accepts_the_value():
    result = check(field(T.DROPDOWN), "Anything")
    assert result.value == "Anything" and not result.unmatched


# --- Dependencies ---------------------------------------------------------

CATEGORY = field(T.DROPDOWN, "Category", options=("Shoes", "Tops"))
KIND = field(
    T.DROPDOWN,
    "Kind",
    options_by=DependentOptions(
        field="category", options={"Shoes": ("Boots",), "Tops": ("Shirt",)}
    ),
)
EU_SIZE = field(
    T.NUMBER, "EU size", show_when=Condition(field="kind", values=("Boots",)), required=True
)


def prepare(profile, *rows):
    columns = tuple(item.label for item in profile.fields)
    mapping = {item.id: FieldSource(columns=(item.label,)) for item in profile.fields}
    return prepare_products(build_table([columns, *rows], 1), profile, mapping, Path())


def messages(product):
    return [issue.message for issue in product.issues]


def test_parents_are_filled_first_even_if_they_come_later_in_the_form():
    profile = ListingProfile(name="P", fields=(EU_SIZE, KIND, TITLE, CATEGORY))
    assert [item.id for item in profile.fill_order()] == ["category", "kind", "eu_size", "title"]
    (product,) = prepare(profile, ("42", "boots", "Hiker", "SHOES"))
    assert messages(product) == []
    assert list(product.values.items()) == [  # shown in form order
        ("eu_size", "42"),
        ("kind", "Boots"),
        ("title", "Hiker"),
        ("category", "Shoes"),
    ]


def test_options_change_with_the_parent():
    profile = ListingProfile(name="P", fields=(TITLE, CATEGORY, KIND))
    good, bad = prepare(profile, ("A", "Tops", "Shirt"), ("B", "Shoes", "Shirt"))
    assert messages(good) == []
    assert messages(bad) == ["Kind has no option “Shirt”"]
    assert (bad.issues[0].value, bad.issues[0].parent_value) == ("Shirt", "Shoes")


def test_a_hidden_field_is_not_required_and_a_stray_value_is_mentioned():
    profile = ListingProfile(name="P", fields=(TITLE, CATEGORY, KIND, EU_SIZE))
    plain, stray, needed = prepare(
        profile,
        ("A", "Tops", "Shirt", ""),
        ("B", "Tops", "Shirt", "42"),
        ("C", "Shoes", "Boots", ""),
    )
    assert messages(plain) == []
    assert not stray.is_held and "eu_size" not in stray.values
    assert messages(stray) == ["EU size has a value, but is only used when Kind is Boots"]
    assert messages(needed) == ["EU size is empty"] and needed.is_held


def test_one_wrong_parent_gives_one_message_not_a_chain():
    profile = ListingProfile(name="P", fields=(TITLE, CATEGORY, KIND, EU_SIZE))
    (product,) = prepare(profile, ("A", "Hats", "Boots", "42"))
    assert messages(product) == ["Category has no option “Hats”"]


@pytest.mark.parametrize(
    ("category", "message"),
    [("Shoez", "Category has no option “Shoez”"), ("", "Category is empty")],
)
def test_nothing_is_said_about_a_field_until_its_parent_is_settled(category, message):
    parent = CATEGORY.model_copy(update={"required": True})
    child = field(T.NUMBER, "EU size", show_when=Condition(field="category", values=("Shoes",)))
    profile = ListingProfile(name="P", fields=(TITLE, parent, child))
    (product,) = prepare(profile, ("A", category, "42"))
    assert messages(product) == [message]
    assert "eu_size" not in product.values


def test_defaults_fill_gaps_and_never_replace_a_value():
    condition = field(
        T.DROPDOWN, "Condition", options=("New", "Used"), default="New", required=True
    )
    profile = ListingProfile(name="P", fields=(TITLE, condition))
    empty, given = prepare(profile, ("A", ""), ("B", "used"))
    assert (empty.values["condition"], given.values["condition"]) == ("New", "Used")
    assert messages(empty) == []


def test_a_condition_without_values_means_any_value():
    note = field(T.TEXT, "Note", show_when=Condition(field="category"), required=True)
    profile = ListingProfile(name="P", fields=(TITLE, CATEGORY, note))
    with_parent, without = prepare(profile, ("A", "Tops", ""), ("B", "", ""))
    assert messages(with_parent) == ["Note is empty"]
    assert messages(without) == ["Category is empty"]


# --- Checking a profile ---------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ([CATEGORY], "needs a Title"),
        ([TITLE, field(T.TEXT, "TITLE ", id="x")], "two fields called"),
        ([TITLE, field(T.TEXT, " ", id="x")], "needs a name"),
        ([TITLE, KIND], "does not exist"),
        (
            [
                TITLE,
                CATEGORY,
                field(T.TEXT, "X", show_when=Condition(field="category", values=("Hats",))),
            ],
            "not an option of “Category”",
        ),
        ([TITLE, field(T.DROPDOWN, "X", options=("T-shirt", "t shirt"))], "twice"),
        (
            [TITLE, field(T.NUMBER, "X", rules=Rules(minimum=Decimal(5), maximum=Decimal(1)))],
            "above the highest",
        ),
        (
            [
                TITLE,
                field(T.TEXT, "Y"),
                field(T.DROPDOWN, "X", options_by=DependentOptions(field="y", options={})),
            ],
            "which has none",
        ),
        ([field(T.NUMBER, "Title")], "must stay a text field"),
        (
            [
                TITLE,
                field(T.TEXT, "A", show_when=Condition(field="b")),
                field(T.TEXT, "B", show_when=Condition(field="a")),
            ],
            "in a circle: A, B",
        ),
        ([TITLE, field(T.TEXT, "A", show_when=Condition(field="a"))], "in a circle: A"),
    ],
)
def test_impossible_profiles_are_refused_with_a_reason(fields, message):
    assert message in " ".join(find_problems("P", fields))
    with pytest.raises(ValidationError):
        ListingProfile(name="P", fields=tuple(fields))


def test_starters_are_valid_and_survive_being_stored():
    for profile in STARTERS.values():
        assert find_problems(profile.name, profile.fields) == []
        assert ListingProfile.model_validate_json(profile.model_dump_json()) == profile
    used = {item.type for profile in STARTERS.values() for item in profile.fields}
    assert used >= set(FieldType) - {FieldType.DATE, FieldType.CHECKBOX}


def test_field_ids_are_stable_plain_and_unique():
    assert new_field_id("Größe (EU)", []) == "grosse_eu"
    assert new_field_id("Size", ["size", "size_2"]) == "size_3"
    assert new_field_id("尺寸", []) == "field"
