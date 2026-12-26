import pytest

from app.data.values import (
    InvalidValue,
    UnclearValue,
    check_file,
    check_image,
    check_url,
    is_placeholder,
    parse_date,
    parse_decimal,
    parse_price,
    parse_whole_number,
    parse_yes_no,
    split_files,
    split_images,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12.5", "12.50"),
        ("12,50", "12.50"),
        (" £12.50 ", "12.50"),
        ("12.50 €", "12.50"),
        ("USD 12", "12.00"),
        ("12.50EUR", "12.50"),
        ("US $1,299.99", "1299.99"),
        ("1.299,99", "1299.99"),
        ("1 299,00", "1299.00"),
        ("1\u00a0299,00", "1299.00"),
        ("1'299.00", "1299.00"),
        ("1,234,567", "1234567.00"),
        ("1299", "1299.00"),
        ("0.5", "0.50"),
        ("12.", "12.00"),
    ],
)
def test_prices_are_understood(text, expected):
    assert str(parse_price(text)) == expected


@pytest.mark.parametrize("text", ["1,299", "1.299", "£12.500"])
def test_an_ambiguous_price_is_refused_not_guessed(text):
    with pytest.raises(UnclearValue, match="could mean"):
        parse_price(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "free",
        "0",
        "-5",
        "12.345,6.7",
        "10-20",
        "1,29,99",
        "12.5555",
        "1.2.3",
        "$",
        "12 34",
        "\u0663\u066b\u0665",
    ],
)
def test_bad_prices_are_refused(text):
    with pytest.raises(InvalidValue):
        parse_price(text)


@pytest.mark.parametrize(("text", "expected"), [("5", 5), ("5.0", 5), ("0", 0), ("1 200", 1200)])
def test_quantities_are_understood(text, expected):
    assert parse_whole_number(text) == expected


@pytest.mark.parametrize("text", ["2.5", "many", "£5", "1,000"])
def test_bad_quantities_are_refused(text):
    with pytest.raises(InvalidValue):
        parse_whole_number(text)


@pytest.mark.parametrize("text", ["https://example.com/a?b=1,2", "HTTP://shop.example.co.uk"])
def test_good_links(text):
    check_url(text)


@pytest.mark.parametrize(
    "text",
    [
        "www.example.com",
        "ftp://example.com",
        "https://",
        "https://localhost",
        "https://a b.com",
        "http://[x",
    ],
)
def test_bad_links(text):
    with pytest.raises(InvalidValue):
        check_url(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://a.com/1.jpg", ["https://a.com/1.jpg"]),
        (
            "https://a.com/1.jpg, https://a.com/2.jpg",
            ["https://a.com/1.jpg", "https://a.com/2.jpg"],
        ),
        ("https://a.com/x,w_200/1|https://a.com/2", ["https://a.com/x,w_200/1", "https://a.com/2"]),
        ("one.jpg;two.png\nthree.jpeg", ["one.jpg", "two.png", "three.jpeg"]),
        ("mug, blue.jpg", ["mug, blue.jpg"]),
        ("a.jpg,", ["a.jpg"]),
    ],
)
def test_image_lists_are_split_without_breaking_links(text, expected):
    assert split_images(text) == expected


def test_local_images_must_exist(tmp_path):
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "mug.jpg").touch()
    check_image("photos/mug.jpg", tmp_path)
    check_image("photos\\mug.jpg", tmp_path)
    check_image(str(tmp_path / "photos" / "mug.jpg"), tmp_path)
    check_image("https://example.com/no-extension", tmp_path)
    for bad in ("photos/bowl.jpg", "notes.txt", "www.example.com/a.jpg"):
        with pytest.raises(InvalidValue):
            check_image(bad, tmp_path)


def test_placeholders():
    assert all(map(is_placeholder, ["N/A", " none ", "-", "TBD"]))
    assert not any(map(is_placeholder, ["", "Nana", "0"]))


@pytest.mark.parametrize(
    ("text", "expected"),
    [("0.250", "0.25"), ("1,5", "1.5"), ("100", "100"), ("-2.5", "-2.5"), ("1.1250", "1.125")],
)
def test_decimals_are_understood(text, expected):
    assert str(parse_decimal(text)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-03-01", "2026-03-01"),
        ("2026-03-01 14:30:00", "2026-03-01"),
        ("2026/3/1", "2026-03-01"),
        ("31/12/2026", "2026-12-31"),
        ("12/31/2026", "2026-12-31"),
        ("31.12.2026", "2026-12-31"),
        ("05/05/2026", "2026-05-05"),
        ("1 March 2026", "2026-03-01"),
        ("Mar 1, 2026", "2026-03-01"),
    ],
)
def test_dates_are_understood(text, expected):
    assert parse_date(text) == expected


def test_a_date_with_two_meanings_is_refused():
    with pytest.raises(UnclearValue, match="2026-04-03 or 2026-03-04"):
        parse_date("03/04/2026")


@pytest.mark.parametrize("text", ["soon", "2026-02-30", "31/31/2026", "1/2/26", "2026"])
def test_bad_dates_are_refused(text):
    with pytest.raises(InvalidValue):
        parse_date(text)


def test_yes_and_no():
    assert [parse_yes_no(text) for text in ("TRUE", "y", "1", "x")] == ["Yes"] * 4
    assert [parse_yes_no(text) for text in ("False", "NO", "0")] == ["No"] * 3
    with pytest.raises(InvalidValue):
        parse_yes_no("maybe")


def test_files_have_the_right_type_and_exist(tmp_path):
    (tmp_path / "guide, part 1.pdf").touch()
    assert split_files("guide, part 1.pdf; b.pdf|c.pdf") == ["guide, part 1.pdf", "b.pdf", "c.pdf"]
    check_file("guide, part 1.pdf", tmp_path, (".pdf",))
    check_file("https://example.com/guide.PDF?download=1", tmp_path, (".pdf",))
    for bad in ("https://example.com/guide.exe", "missing.pdf"):
        with pytest.raises(InvalidValue):
            check_file(bad, tmp_path, (".pdf",))
