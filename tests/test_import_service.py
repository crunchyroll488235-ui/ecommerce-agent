import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.data.column_mapper import FieldSource
from app.data.product_manager import ISSUES_JSON
from app.database.migrations import MIGRATIONS, migrate
from app.database.models import ProductStatus
from app.database.product_repository import MappingRepository, ProductRepository
from app.database.repository import SettingsRepository
from app.schemas.listing_schema import ListingProfile
from app.services.import_service import can_release, open_values
from app.services.profile_service import ProfileError

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
READY, HELD, SKIPPED = ProductStatus.READY, ProductStatus.HELD, ProductStatus.SKIPPED


@pytest.fixture
def service(import_service):
    return import_service


def run_import(service, path, sheet=None, profile=None):
    opened = service.open_file(path, sheet)
    start = service.starting_point(opened.table, profile)
    mapping = {field: s.source for field, s in start.suggestions.items()}
    products = service.check(opened, start.profile, mapping)
    return service.save(opened, start.profile, mapping, products)


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("name", "sheet", "ready", "held"),
    [
        ("kitchen_clean.xlsx", None, 12, 0),
        ("clothing_messy.xlsx", None, 4, 7),
        ("clothing_messy.xlsx", "Shoes", 2, 0),
        ("electronics_europe.csv", None, 5, 0),
        ("clothing_dropdowns.xlsx", None, 8, 0),
    ],
)
def test_the_samples_give_the_results_the_readme_promises(service, name, sheet, ready, held):
    record = run_import(service, SAMPLES / name, sheet)
    assert (record.counts[READY], record.counts[HELD]) == (ready, held)


def test_everything_survives_being_saved(service):
    opened = service.open_file(SAMPLES / "clothing_messy.xlsx")
    record = run_import(service, SAMPLES / "clothing_messy.xlsx")
    (saved,) = service.products.imports()
    assert saved == record
    products = service.products.products(record.id)
    assert [p.source_row for p in products] == [row.number for row in opened.table.rows]
    assert [p.original for p in products] == [row.values for row in opened.table.rows]
    jacket = products[2]
    assert jacket.status is HELD
    assert ISSUES_JSON.validate_json(jacket.issues)[0].message.startswith("Price is unclear")


def test_the_queue_keeps_spreadsheet_order_across_files(service, tmp_path):
    run_import(service, write(tmp_path / "a.csv", "title,price\nA1,1\nA2,2\n"))
    run_import(service, write(tmp_path / "b.csv", "title,price\nB1,1\nB2,2\n"))
    assert [p.fields["title"] for p in service.products.products()] == ["A1", "A2", "B1", "B2"]


def test_skipping_and_putting_back_restores_the_earlier_status(service):
    record = run_import(service, SAMPLES / "clothing_messy.xlsx")
    products = service.products.products(record.id)
    ids = [products[0].id, products[2].id]
    service.products.set_skipped(ids, True)
    assert service.products.imports()[0].counts == {READY: 3, HELD: 6, SKIPPED: 2}
    service.products.set_skipped(ids, False)
    after = service.products.products(record.id)
    assert (after[0].status, after[2].status) == (READY, HELD)


def test_only_duplicates_can_be_listed_anyway(service):
    record = run_import(service, SAMPLES / "clothing_messy.xlsx")
    can = {
        p.source_row: can_release(ISSUES_JSON.validate_json(p.issues))
        for p in service.products.products(record.id)
    }
    assert [row for row, allowed in can.items() if allowed] == [12, 14]


def test_a_released_product_is_ready(service):
    record = run_import(service, SAMPLES / "clothing_messy.xlsx")
    product = next(p for p in service.products.products(record.id) if p.source_row == 12)
    service.products.release(product.id)
    assert service.products.imports()[0].counts[READY] == 5


def test_skus_from_an_earlier_file_are_held_unless_those_were_skipped(service, tmp_path):
    first = run_import(service, write(tmp_path / "a.csv", "title,price,sku\nMug,1,X-1\n"))
    second = write(tmp_path / "b.csv", "title,price,sku\nCup,2,x-1\n")
    assert run_import(service, second).counts[HELD] == 1
    for product in service.products.products():
        service.products.set_skipped([product.id], True)
    assert run_import(service, second).counts[READY] == 1
    assert first.counts[READY] == 1


def test_the_same_file_is_recognised_even_under_another_name(service, tmp_path):
    file = write(tmp_path / "a.csv", "title,price\nMug,1\n")
    opened = service.open_file(file).spreadsheet
    assert service.products.last_import_of(opened.file_hash, opened.sheet) is None
    record = run_import(service, file)
    copy = service.open_file(write(tmp_path / "copy.csv", "title,price\nMug,1\n")).spreadsheet
    assert service.products.last_import_of(copy.file_hash, copy.sheet) == record.imported_at
    changed = service.open_file(write(file, "title,price\nMug,2\n")).spreadsheet
    assert service.products.last_import_of(changed.file_hash, changed.sheet) is None


def test_removing_an_import_removes_its_products_only(service, tmp_path):
    first = run_import(service, write(tmp_path / "a.csv", "title,price\nA1,1\n"))
    run_import(service, write(tmp_path / "b.csv", "title,price\nB1,1\n"))
    service.products.delete_import(first.id)
    assert [p.fields["title"] for p in service.products.products()] == ["B1"]
    assert (tmp_path / "a.csv").exists()


def test_a_failed_import_saves_nothing(service, database, tmp_path):
    opened = service.open_file(write(tmp_path / "a.csv", "title,price\nA1,1\nA2,2\n"))
    mapping = {"title": FieldSource(columns=("title",)), "price": FieldSource(columns=("price",))}
    profile = service.profiles.for_next_import()
    products = service.check(opened, profile, mapping)
    with pytest.raises(Exception, match="UNIQUE"):
        service.save(opened, profile, mapping, [products[0], products[0]])
    assert service.products.imports() == []
    assert service.products.products() == []


def test_a_saved_match_is_used_for_files_with_the_same_columns(service, tmp_path):
    table = service.open_file(write(tmp_path / "a.csv", "a,b\nMug,1\n")).table
    mapping = {
        "title": FieldSource(columns=("a",)),
        "price": FieldSource(columns=("b",)),
        "condition": FieldSource(fixed="New"),
    }
    service.save_mapping("My supplier", table, "general", mapping)

    same = service.open_file(write(tmp_path / "b.csv", "b,a\n2,Cup\n")).table
    start = service.starting_point(same)
    assert start.saved is not None and start.saved.name == "My supplier"
    assert {key: s.source for key, s in start.suggestions.items()} == mapping

    other = service.open_file(write(tmp_path / "c.csv", "a,b,c\nCup,2,3\n")).table
    assert service.starting_point(other).saved is None


def test_saving_under_the_same_name_replaces_the_match(service, tmp_path):
    table = service.open_file(write(tmp_path / "a.csv", "a,b\nMug,1\n")).table
    service.save_mapping("Mine", table, "general", {"title": FieldSource(columns=("a",))})
    service.save_mapping("mine", table, "general", {"title": FieldSource(columns=("b",))})
    (saved,) = service.mappings.all()
    assert saved.name == "mine"
    assert json.loads(saved.sources)["title"]["columns"] == ["b"]


def test_a_phase_1_database_is_upgraded_with_its_settings(paths):
    from app.database.connection import Database

    database = Database(paths.database)
    migrate(database, paths.backups, MIGRATIONS[:1])
    SettingsRepository(database).save({"theme": '"dark"'})
    migrate(database, paths.backups)
    assert SettingsRepository(database).get("theme") == '"dark"'
    assert ProductRepository(database).imports() == []
    assert len(list(paths.backups.iterdir())) == 1


def test_a_phase_2_database_gets_profiles_without_losing_anything(paths):
    """Builds the old tables with real rows, then upgrades them."""
    from app.database.connection import Database
    from app.database.profile_repository import ProfileRepository
    from app.services.profile_service import ProfileService

    database = Database(paths.database)
    migrate(database, paths.backups, MIGRATIONS[:2])
    error = (
        '[{"code":"duplicate","severity":"error","message":"Same SKU as row 2","field_id":"sku"}]'
    )
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO imports VALUES ('i', '/a/stock.csv', 'h', '', 1, '[\"T\",\"P\"]', "
            """'{"title":{"columns":["T"],"fixed":null}}', '2026-01-01T00:00:00+00:00')"""
        )
        conn.executemany(
            "INSERT INTO products (id, import_id, source_row, original, fields, issues, is_held) "
            "VALUES (?, 'i', ?, ?, ?, ?, ?)",
            [
                ("held", 2, '["Mug","1"]', '{"title":"Mug","images":"a.jpg\\nb.jpg"}', error, 1),
                ("released", 3, '["Cup","2"]', '{"title":"Cup"}', error, 0),
                ("fine", 4, '["Jug","3"]', '{"title":"Jug"}', "[]", 0),
            ],
        )
        conn.execute("INSERT INTO saved_mappings VALUES (1, 'Old', '[\"T\"]', '{}', 'now')")

    migrate(database, paths.backups)
    profiles = ProfileService(ProfileRepository(database))
    (record,) = ProductRepository(database).imports()
    assert record.profile_id == "general"
    assert ListingProfile.model_validate_json(record.profile).name == "General"
    products = {p.id: (p.status, p.is_released) for p in ProductRepository(database).products()}
    assert products == {"held": (HELD, False), "released": (READY, True), "fine": (READY, False)}
    assert MappingRepository(database).all()[0].profile_id == "general"
    assert profiles.for_next_import().id == "general"


# --- Profiles in the import -----------------------------------------------

FILE = """title,price,category,type,size,shoe size,condition
Tee,9,Tops,t shirt,M,,Mint
Shirt,19,Tops,Shirt,,,mint
Boots,80,Shoes,Boots,,43,New
Odd,5,Hats,Cap,,,New
"""


def test_dropdown_values_are_matched_once_and_remembered(service, tmp_path):
    opened = service.open_file(write(tmp_path / "a.csv", FILE))
    start = service.starting_point(opened.table, "clothing")
    mapping = {field: s.source for field, s in start.suggestions.items()}
    products = service.check(opened, start.profile, mapping)
    values = open_values(products, start.profile.profile)
    assert [(v.field.label, v.value, v.products, v.suggestion) for v in values] == [
        ("Condition", "Mint", 2, None),
        ("Category", "Hats", 1, None),
    ]

    service.choose_options(start.profile.id, {values[0]: "New"})
    again = service.check(opened, start.profile, mapping)
    assert [product.values["condition"] for product in again] == ["New"] * 4
    assert [v.value for v in open_values(again, start.profile.profile)] == ["Hats"]
    assert [[issue.message for issue in p.issues if issue.severity == "error"] for p in again] == [
        [],
        ["Size is empty, but needed when Category is Tops, Trousers or Outerwear"],
        [],
        ["Category has no option “Hats”"],  # and nothing about the fields that depend on it
    ]
    electronics = service.profiles.remembered("electronics", "condition")
    assert [match.shown_value for match in electronics] == ["Brand New"]  # not "Mint"


def test_a_changed_profile_can_be_applied_to_an_earlier_import(service, tmp_path):
    record = run_import(service, write(tmp_path / "a.csv", FILE), profile="clothing")
    assert not service.is_outdated(record)
    assert record.counts[READY] == 1
    products = service.products.products(record.id)
    service.products.set_skipped([products[2].id], True)

    stored = service.profiles.get("clothing")
    fields = tuple(
        field.model_copy(update={"options": (*field.options, "Mint", "Hats")})
        if field.id in ("condition", "category")
        else field.model_copy(update={"required_when": None})
        for field in stored.profile.fields
    )
    service.profiles.save(replace(stored, profile=ListingProfile(name="Clothing", fields=fields)))
    assert service.is_outdated(record)
    service.check_again(record)
    (after,) = service.products.imports()
    assert not service.is_outdated(after)
    assert after.counts == {READY: 3, HELD: 0, SKIPPED: 1}
    assert [p.id for p in service.products.products(record.id)] == [p.id for p in products]


def test_checking_again_respects_list_it_anyway(service):
    record = run_import(service, SAMPLES / "clothing_messy.xlsx")
    product = next(p for p in service.products.products(record.id) if p.source_row == 12)
    service.products.release(product.id)
    service.check_again(service.products.imports()[0])
    assert service.products.imports()[0].counts[READY] == 5


def test_checking_again_does_not_call_a_file_a_duplicate_of_itself(service, tmp_path):
    record = run_import(service, write(tmp_path / "a.csv", "title,price,sku\nMug,1,X\n"))
    run_import(service, write(tmp_path / "b.csv", "title,price,sku\nCup,2,X\n"))
    service.check_again(record)
    counts = {Path(r.file_path).name: r.counts[READY] for r in service.products.imports()}
    assert counts == {"a.csv": 1, "b.csv": 0}


def test_imports_survive_the_deletion_of_their_profile(service, tmp_path):
    record = run_import(service, write(tmp_path / "a.csv", FILE), profile="clothing")
    service.profiles.delete("clothing")
    (after,) = service.products.imports()
    assert after.profile_id is None and after.profile == record.profile
    assert not service.is_outdated(after)
    with pytest.raises(ProfileError):
        service.check_again(after)
    assert service.profiles.for_next_import().id == "general"


def test_brand_new_means_new_from_the_start_until_the_user_removes_it(service, tmp_path):
    file = write(tmp_path / "a.csv", "title,price,condition\nMug,1,BRAND NEW\n")
    assert run_import(service, file, profile="clothing").counts[READY] == 1
    (match,) = service.profiles.remembered("clothing", "condition")
    assert (match.shown_value, match.option) == ("Brand New", "New")
    copy = service.profiles.copy(service.profiles.get("clothing"), "My clothes")
    service.profiles.forget("clothing", match.key)
    assert run_import(service, file, profile="clothing").counts[HELD] == 1
    assert service.profiles.remembered(copy.id, "condition") == [match]


def test_profile_changes_that_cannot_work_are_explained(service):
    clothing = service.profiles.get("clothing")
    with pytest.raises(ProfileError, match="already a profile called"):
        service.profiles.copy(clothing, "general")
    wrong = tuple(
        f.model_copy(update={"default": "Mint"}) if f.id == "condition" else f
        for f in clothing.profile.fields
    )
    with pytest.raises(ProfileError, match="not one of its options"):
        service.profiles.save(
            replace(clothing, profile=ListingProfile(name="Clothing", fields=wrong))
        )
    for stored in service.profiles.all()[1:]:
        service.profiles.delete(stored.id)
    with pytest.raises(ProfileError, match="only profile"):
        service.profiles.delete(service.profiles.all()[0].id)
