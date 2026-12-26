import io
import zipfile
from datetime import date, datetime

import openpyxl
import pytest

from app.data.errors import SpreadsheetError
from app.data.excel_reader import to_text
from app.data.spreadsheet import open_spreadsheet
from app.data.table import NO_HEADER, build_table, column_letter, detect_header_row


@pytest.fixture
def write_csv(tmp_path):
    def _write(content, name="products.csv"):
        file = tmp_path / name
        file.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return file

    return _write


@pytest.fixture
def write_xlsx(tmp_path):
    def _write(rows, name="products.xlsx", change=None):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        if change:
            change(book)
        book.save(tmp_path / name)
        return tmp_path / name

    return _write


# --- CSV ------------------------------------------------------------------


def test_csv_values_stay_exactly_as_written(write_csv):
    file = write_csv("sku,brand,qty,note\n00123,NA,5,None\n1e5,null,,TRUE\n")
    assert open_spreadsheet(file).rows == (
        ("sku", "brand", "qty", "note"),
        ("00123", "NA", "5", "None"),
        ("1e5", "null", "", "TRUE"),
    )


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
def test_the_separator_is_detected(write_csv, separator):
    lines = [["title", "price"], ["Mug", "12.50"], ["Plate", "8.00"]]
    file = write_csv("\n".join(separator.join(line) for line in lines))
    assert open_spreadsheet(file).rows[1] == ("Mug", "12.50")


def test_semicolons_are_found_despite_decimal_commas(write_csv):
    file = write_csv("title;price\nMug, blue;12,50\nPlate;8,00\nBowl;9,95\n")
    assert open_spreadsheet(file).rows[1] == ("Mug, blue", "12,50")


def test_the_excel_separator_line_keeps_row_numbers_right(write_csv):
    file = write_csv("sep=;\ntitle;price\nMug;12\n")
    rows = open_spreadsheet(file).rows
    assert rows == ((), ("title", "price"), ("Mug", "12"))


def test_quotes_line_breaks_and_long_text_survive(write_csv):
    long_text = "x" * 200_000
    file = write_csv(f'title,description\n"Mug, 3""","Line one\nLine two"\nBowl,{long_text}\n')
    rows = open_spreadsheet(file).rows
    assert rows[1] == ('Mug, 3"', "Line one\nLine two")
    assert rows[2][1] == long_text


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_modern_encodings_are_read_without_a_warning(write_csv, encoding):
    sheet = open_spreadsheet(write_csv("title,price\nCafé £,1\n".encode(encoding)))
    assert sheet.rows[0][0] == "title"
    assert sheet.rows[1][0] == "Café £"
    assert sheet.notes == ()


@pytest.mark.parametrize("extra", [b"", b"\x81"])  # 0x81 does not exist in cp1252
def test_old_encodings_are_read_with_a_note(write_csv, extra):
    sheet = open_spreadsheet(write_csv("title,price\nCafé £,1\n".encode("cp1252") + extra))
    assert sheet.rows[1][0] == "Café £"
    assert "older text format" in sheet.notes[0]


# --- Excel ----------------------------------------------------------------


def test_excel_values_read_like_excel_shows_them(write_xlsx):
    def change(book):
        book.active["A2"].number_format = "00000"

    file = write_xlsx(
        [
            ["sku", "price", "barcode", "sum", "added", "active"],
            [123, 12.5, 5901234123457, 0.1 + 0.2, date(2026, 3, 1), True],
        ],
        change=change,
    )
    assert open_spreadsheet(file).rows[1] == (
        "00123",
        "12.5",
        "5901234123457",
        "0.3",
        "2026-03-01",
        "TRUE",
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5.0, "5"),
        (1e21, "1000000000000000000000"),
        (0.00001, "0.00001"),
        (-3.10, "-3.1"),
        (100, "100"),
        (100.0, "100"),
        (1.125, "1.1250"),  # not "1.125", which could be read as a European 1125
        (0.125, "0.125"),
        (datetime(2026, 3, 1, 14, 30), "2026-03-01 14:30:00"),
    ],
)
def test_numbers_and_dates_as_text(value, expected):
    assert to_text(value) == expected


def test_an_uncalculated_formula_is_shown_and_reported_not_lost(write_xlsx):
    sheet = open_spreadsheet(write_xlsx([["title", "price"], ["Mug", "=2*3"], ["Bowl", 4]]))
    assert sheet.rows[1] == ("Mug", "=2*3")
    assert sheet.notes[0].startswith("1 cell with a formula but no saved result.")


def test_a_calculated_formula_gives_its_result(write_xlsx, tmp_path):
    source = write_xlsx([["title", "price"], ["Mug", "=2*3"]])
    # Add the saved result that Excel would have written.
    target = tmp_path / "calculated.xlsx"
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for item in old.namelist():
            data = old.read(item)
            if item == "xl/worksheets/sheet1.xml":
                assert b"<f>2*3</f><v" in data
                data = data.replace(b"<v />", b"<v>6</v>").replace(b"<v></v>", b"<v>6</v>")
                data = data.replace(b"<v/>", b"<v>6</v>")
            new.writestr(item, data)
    sheet = open_spreadsheet(target)
    assert sheet.rows[1] == ("Mug", "6")
    assert sheet.notes == ()


def test_an_array_formula_is_readable(write_xlsx):
    from openpyxl.worksheet.formula import ArrayFormula

    def change(book):
        book.active["B2"] = ArrayFormula("B2", "=SUM(A1:A2*2)")

    sheet = open_spreadsheet(write_xlsx([["title", "price"], ["Mug", 1]], change=change))
    assert sheet.rows[1] == ("Mug", "=SUM(A1:A2*2)")


def test_sheets_can_be_chosen_and_hidden_ones_are_mentioned(write_xlsx):
    def change(book):
        book.create_sheet("Empty", 0)
        book.create_sheet("More").append(["other"])
        book.create_sheet("Old").sheet_state = "hidden"

    file = write_xlsx([["title"], ["Mug"]], change=change)
    first = open_spreadsheet(file)
    assert first.sheets == ("Empty", "Sheet", "More")
    assert first.sheet == "Sheet"  # the first one that has data
    assert "Old" in first.notes[0]
    assert open_spreadsheet(file, "More").rows == (("other",),)
    assert open_spreadsheet(file, "Empty").rows == ()


def test_a_wrong_stored_size_does_not_hide_data(write_xlsx, tmp_path):
    source = write_xlsx([["title", "price"], ["Mug", 1]])
    target = tmp_path / "wrong size.xlsx"
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for item in old.namelist():
            data = old.read(item).replace(b'<dimension ref="A1:B2"', b'<dimension ref="A1"')
            new.writestr(item, data)
    assert open_spreadsheet(target).rows == (("title", "price"), ("Mug", "1"))


def test_the_old_xls_format(request):
    sheet = open_spreadsheet(request.path.parent / "files" / "old_format.xls")
    assert sheet.sheets == ("Stock",)
    assert sheet.rows == (
        ("SKU", "Name", "Price", "Added", "Active"),
        ("00123", "Café mug", "12.5", "2026-03-01", "TRUE"),
        (),
        ("A-1", "Plate", "0.3"),
    )
    assert "Secret" in sheet.notes[0]


# --- Files that are not what they seem ------------------------------------


def test_a_csv_with_an_excel_name_is_still_read(write_csv):
    file = write_csv("title,price\nMug,1\n", "export.xls")
    assert open_spreadsheet(file).rows[1] == ("Mug", "1")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "is empty"),
        (b"  \n ", "is empty"),
        (b"<html><table><tr><td>Mug</td></tr></table></html>", "web page"),
        (b"PK\x03\x04 broken", "damaged"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600, "password"),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00", "not a spreadsheet"),
    ],
)
def test_unreadable_files_are_explained(write_csv, content, message):
    with pytest.raises(SpreadsheetError, match=message):
        open_spreadsheet(write_csv(content, "file.xlsx"))


def test_a_word_document_is_not_an_excel_file(write_csv):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<x/>")
    with pytest.raises(SpreadsheetError, match="not an Excel file"):
        open_spreadsheet(write_csv(buffer.getvalue(), "file.xlsx"))


def test_a_missing_file_is_explained(tmp_path):
    with pytest.raises(SpreadsheetError, match="could not be opened"):
        open_spreadsheet(tmp_path / "gone.xlsx")


def test_reading_never_changes_the_file(write_xlsx):
    file = write_xlsx([["title"], ["Mug"], ["=1+1"]])
    before = (file.read_bytes(), file.stat().st_mtime_ns)
    open_spreadsheet(file)
    assert (file.read_bytes(), file.stat().st_mtime_ns) == before


# --- Headers and rows -----------------------------------------------------

HEADER = ("title", "price", "qty")
ROW = ("Mug", "12.50", "3")


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([HEADER, ROW, ROW], 1),
        ([(), HEADER, ROW], 2),
        ([("Spring catalogue 2026",), (), HEADER, ROW, ROW, ROW], 3),
        ([("#INFO", "Version=1.0"), ("a", "b", "c", "d", "e", "f"), *[("x",) * 6] * 5], 2),
        ([ROW, ROW], NO_HEADER),
        ([("title",), ("Mug",), ("Bowl",)], 1),
        ([], NO_HEADER),
    ],
)
def test_the_header_row_is_found(rows, expected):
    assert detect_header_row(rows) == expected


def test_no_value_is_lost_when_building_a_table():
    rows = [
        ("Catalogue",),
        ("Image", "", "Image", "Price\n(USD)"),
        ("a", "b"),
        (),
        ("c", "", "", "4", "x"),
    ]
    table = build_table(rows, 2)
    assert table.columns == ("Image", "Column B", "Image (2)", "Price (USD)", "Column E")
    assert [(row.number, row.values) for row in table.rows] == [
        (3, ("a", "b", "", "", "")),
        (5, ("c", "", "", "4", "x")),
    ]
    assert table.notes == (
        "1 row above the column names will not be imported.",
        "1 blank row skipped.",
    )
    assert table.empty_cells == (0, 1, 2, 1, 1)


def test_a_file_without_a_header_keeps_its_first_product():
    table = build_table([ROW, ROW], NO_HEADER)
    assert table.columns == ("Column A", "Column B", "Column C")
    assert [row.number for row in table.rows] == [1, 2]


def test_generated_names_never_collide():
    assert build_table([("A", "A (2)", "A")], 1).columns == ("A", "A (2)", "A (3)")


def test_column_letters_match_excel():
    assert [column_letter(n) for n in (0, 25, 26, 701, 702)] == ["A", "Z", "AA", "ZZ", "AAA"]
