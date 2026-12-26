import pytest

from app.data.column_mapper import MAPPING_JSON, FieldSource, suggest_mapping, usable_part
from app.data.table import build_table
from app.schemas.field_types import FieldType
from app.schemas.listing_schema import ListingField, ListingProfile
from app.schemas.starter_profiles import CLOTHING, GENERAL


def suggest(header, *rows, profile=GENERAL):
    result = suggest_mapping(build_table([tuple(header), *map(tuple, rows)], 1), profile)
    return {field: (s.source.columns, s.certain) for field, s in result.items()}


def test_the_two_example_spreadsheets_from_the_plan():
    first = suggest(
        ["Product Name", "Product URL", "Selling Price", "Description", "Quantity", "Image URL"],
        ["Blue mug", "https://a.com/1", "12.50", "Nice", "3", "https://a.com/1.jpg"],
    )
    assert first == {
        "title": (("Product Name",), True),
        "product_url": (("Product URL",), True),
        "price": (("Selling Price",), True),
        "description": (("Description",), True),
        "quantity": (("Quantity",), True),
        "images": (("Image URL",), True),
    }
    second = suggest(
        ["Title", "SKU", "Brand", "Color", "Size", "Material", "Weight", "Category", "Condition"],
        ["Shirt", "S-1", "Acme", "Red", "M", "Cotton", "0.2", "Clothing", "New"],
    )
    assert set(second) == {"title", "sku", "brand", "category", "condition"}


@pytest.mark.parametrize(
    "name", ["product_name", "ProductName", "*Product Name", "PRODUCT-NAME (EN)"]
)
def test_spelling_of_the_column_name_does_not_matter(name):
    assert suggest([name], ["Mug"]) == {"title": ((name,), True)}


def test_a_column_called_name_is_only_a_guess():
    assert suggest(["Name", "Price"], ["Mug", "1"])["title"] == (("Name",), False)


def test_a_clear_name_beats_a_vague_one():
    result = suggest(["Name", "Title"], ["Sam", "Mug"])
    assert result["title"] == (("Title",), True)


def test_two_equally_good_columns_need_a_look():
    result = suggest(["Price", "Sale Price"], ["10", "8"])
    assert result["price"] == (("Price",), False)


def test_cost_is_never_suggested_as_the_price():
    assert "price" not in suggest(["Title", "Cost", "Cost Price"], ["Mug", "3", "3"])


def test_values_that_do_not_fit_need_a_look():
    assert suggest(["Price"], ["see website"], ["ask us"])["price"] == (("Price",), False)


def test_a_vague_name_with_unfitting_values_is_not_suggested():
    assert "quantity" not in suggest(["Title", "Available"], ["Mug", "yes"])


def test_every_image_column_is_collected_in_order():
    result = suggest(
        ["Main Image", "Image 2", "Photo URL 3", "Image Alt Text"],
        ["a.jpg", "b.jpg", "c.jpg", "A mug"],
    )
    assert result["images"] == (("Main Image", "Image 2", "Photo URL 3"), True)


def test_image_links_are_noticed_without_a_helpful_name():
    result = suggest(["Title", "Column X"], ["Mug", "https://a.com/1.jpg"])
    assert result["images"] == (("Column X",), False)


def test_no_column_is_suggested_twice():
    result = suggest(["Name", "Type", "ID", "URL"], ["Mug", "Kitchen", "7", "https://a.com/1"])
    used = [column for columns, _ in result.values() for column in columns]
    assert len(used) == len(set(used)) == 4


def test_a_saved_match_reports_columns_the_new_file_lacks():
    saved = {
        "title": FieldSource(columns=("Title",)),
        "images": FieldSource(columns=("Image 1", "Image 2")),
        "sku": FieldSource(columns=("SKU",)),
        "condition": FieldSource(fixed="New"),
    }
    assert MAPPING_JSON.validate_json(MAPPING_JSON.dump_json(saved)) == saved
    fitted, missing = usable_part(saved, ["Title", "Image 1"])
    assert fitted == {
        "title": FieldSource(columns=("Title",)),
        "images": FieldSource(columns=("Image 1",)),
        "condition": FieldSource(fixed="New"),
    }
    assert missing == ["Image 2", "SKU"]


def test_the_profile_decides_what_is_looked_for():
    header = ["Title", "Colour", "Type", "Size"]
    row = ["Mug", "Blue", "Kitchen", "M"]
    assert set(suggest(header, row)) == {"title", "category"}
    assert suggest(header, row, profile=CLOTHING) == {
        "title": (("Title",), True),
        "colour": (("Colour",), True),
        "garment_type": (("Type",), False),
        "size": (("Size",), True),
    }


def test_a_field_made_by_the_user_is_matched_by_its_own_name_and_extra_names():
    title = GENERAL.field("title")
    dates = ListingField(
        id="release", label="Release date", type=FieldType.DATE, names=("Erscheinungsdatum",)
    )
    chart = ListingField(id="chart", label="Size chart", type=FieldType.IMAGES)
    profile = ListingProfile(name="Mine", fields=(title, dates, chart))
    assert suggest(["Release Date"], ["2026-01-31"], profile=profile)["release"][1]
    assert suggest(["Erscheinungsdatum"], ["2026-01-31"], profile=profile)["release"][1]
    assert suggest(["Release Date"], ["soon"], profile=profile)["release"] == (
        ("Release Date",),
        False,
    )
    # Product photos are not a size chart.
    assert "chart" not in suggest(["Image 1"], ["a.jpg"], profile=profile)
