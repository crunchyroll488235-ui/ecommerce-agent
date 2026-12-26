"""The agent's eyes, tested on pictures that are drawn here, at several screen densities."""

import time

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from app.automation.action_verifier import still_there, verify_text
from app.automation.frame import Frame, Rect, changed_areas
from app.automation.interaction_engine import InteractionEngine, NeedsUser, letters_only
from app.automation.ocr_engine import Layout, OcrEngine, OcrError, Text, find_tesseract
from app.automation.surface import PageState
from app.automation.visual_recognition import (
    PageView,
    Shape,
    _is_panel,
    best_text,
    box_for,
    find_images,
    find_ink,
    find_shapes,
    is_marked,
    look,
    mark_for,
    similarity,
)
from app.marketplace.practice_adapter import FOLDER
from app.ui import theme

needs_tesseract = pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is not installed")


@pytest.fixture(scope="module")
def ocr():
    return OcrEngine()


@pytest.fixture
def draw(qapp):
    """Paints a small page. Positions are in points; the picture has `scale` times more pixels."""
    theme._load_fonts()

    def _draw(paint, scale=1.0, width=500, height=400):
        image = QImage(round(width * scale), round(height * scale), QImage.Format.Format_RGB888)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(scale, scale)
        paint(Brush(painter))
        painter.end()
        rows = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), -1)
        pixels = rows[:, : image.width() * 3].reshape(image.height(), image.width(), 3)
        return Frame(pixels[:, :, ::-1].copy(), scale)

    return _draw


class Brush:
    def __init__(self, painter):
        self.painter = painter

    def text(self, x, y, text, size=15, colour="#1d2529"):
        font = QFont("IBM Plex Sans")
        font.setPixelSize(size)
        self.painter.setFont(font)
        self.painter.setPen(QColor(colour))
        self.painter.drawText(QRectF(x, y, 480, size * 1.5), text)

    def box(self, x, y, width, height, fill=None, line="#aab4b8"):
        self.painter.setPen(QPen(QColor(line), 1))
        self.painter.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
        self.painter.drawRoundedRect(QRectF(x, y, width, height), 5, 5)

    def circle(self, x, y, size, chosen=False):
        self.painter.setPen(QPen(QColor("#6b777c"), 1.2))
        self.painter.setBrush(Qt.BrushStyle.NoBrush)
        self.painter.drawEllipse(QRectF(x, y, size, size))
        if chosen:
            self.painter.setBrush(QColor("#1f5fae"))
            self.painter.drawEllipse(QRectF(x + 3.5, y + 3.5, size - 7, size - 7))


def form(brush):
    brush.text(20, 8, "Create a listing", 24)
    brush.text(20, 56, "Title *")
    brush.box(20, 80, 440, 38)
    brush.text(32, 88, "Blue mug")
    brush.text(20, 134, "Price")
    brush.box(20, 158, 200, 38)
    brush.text(250, 134, "Quantity")
    brush.box(250, 158, 200, 38)
    brush.text(20, 214, "Condition")
    brush.circle(20, 244, 17, chosen=True)
    brush.text(48, 241, "New")
    brush.circle(20, 274, 17)
    brush.text(48, 271, "Used - Good")
    brush.box(20, 320, 130, 38, fill="#1f5fae", line="#1f5fae")
    brush.text(40, 328, "Save draft", colour="#ffffff")


def close_to(area, x, y, width, height, slack=4):
    wanted = (x, y, width, height)
    return all(
        abs(a - b) <= slack
        for a, b in zip((area.x, area.y, area.width, area.height), wanted, strict=True)
    )


# --- Finding things -------------------------------------------------------


@needs_tesseract
@pytest.mark.parametrize("scale", [1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5])
def test_labels_are_connected_to_their_fields_at_every_density(draw, ocr, scale):
    view = look(draw(form, scale), ocr)

    def place(label):
        (text,) = best_text(label, list(view.texts))
        return text.area

    assert close_to(box_for(place("Title"), view), 20, 80, 440, 38)
    assert close_to(box_for(place("Price"), view), 20, 158, 200, 38)
    assert close_to(box_for(place("Quantity"), view), 250, 158, 200, 38)
    new, used = mark_for(place("New"), view), mark_for(place("Used - Good"), view)
    assert close_to(new, 20, 244, 17, 17) and close_to(used, 20, 274, 17, 17)
    assert is_marked(view.frame, new) and not is_marked(view.frame, used)
    assert len(view.marks) == 2  # the "a" in "Create a listing" is not a radio button


@needs_tesseract
def test_text_on_a_dark_button_can_be_read(draw, ocr):
    frame = draw(form)
    button = next(box for box in find_shapes(frame)[0] if box.y > 300)
    assert [text.text for text in ocr.read(frame.crop(button.inset(4)), Layout.BLOCK)] == [
        "Save draft"
    ]


@needs_tesseract
def test_the_same_picture_is_never_read_twice(draw):
    engine, frame = OcrEngine(), draw(form)
    first = engine.read(frame, Layout.SCATTERED)
    calls = engine.calls  # one for each part of the page
    assert engine.read(Frame(frame.pixels.copy(), 1.0), Layout.SCATTERED) == first
    assert engine.calls == calls


def test_a_page_is_never_cut_through_a_line_of_text(draw):
    """Reading in parts must give the same result as reading in one piece."""
    frame, whole = draw(form), OcrEngine()
    whole.PARTS = 1
    parts = OcrEngine()
    for number in (2, 3, 5):
        parts.PARTS, parts._memory = number, type(parts._memory)()
        found = {letters_only(text.text) for text in parts.read(frame, Layout.SCATTERED)}
        expected = {letters_only(text.text) for text in whole.read(frame, Layout.SCATTERED)}
        assert found == expected


def test_a_broken_ocr_program_is_explained(tmp_path, draw):
    with pytest.raises(OcrError, match="did not work"):
        OcrEngine(str(tmp_path / "missing")).read(draw(form), Layout.LINE)


@pytest.mark.parametrize(
    ("one", "two", "same"),
    [
        ("Title *", "title", True),
        ("Description (optional)", "Description:", True),
        ("Capacity in ml", "Capacity in mI", True),  # a typical OCR slip
        ("Size 10", "Size 12", False),
        ("14.50", "14.60", False),
        ("Material", "Manual", False),
    ],
)
def test_when_two_labels_count_as_the_same(one, two, same):
    assert (similarity(one, two) >= 0.84) is same


# --- Changes --------------------------------------------------------------


def test_a_blinking_cursor_is_not_a_change(draw):
    before = draw(form)
    cursor = draw(lambda b: (form(b), b.painter.fillRect(QRectF(120, 88, 1.5, 20), Qt.black)))
    word = draw(lambda b: (form(b), b.text(130, 88, "350 ml")))
    assert changed_areas(before, before) == []
    assert changed_areas(before, cursor) == []
    (area,) = changed_areas(before, word)
    assert Rect(110, 78, 100, 40).contains(area)


# --- Photos ---------------------------------------------------------------


def photo(name):
    return cv2.imread(str(FOLDER / name))


def show_photo(frame, name, x, y, size):
    """Draw a square preview, the way a web page does."""
    image = photo(name)
    height, width = image.shape[:2]
    square = image[:, (width - height) // 2 : (width + height) // 2]
    pixels, left, top = (round(value * frame.scale) for value in (size, x, y))
    small = cv2.resize(square, (pixels, pixels), interpolation=cv2.INTER_AREA)
    frame.pixels[top : top + pixels, left : left + pixels] = small


@pytest.mark.parametrize("scale", [1.0, 2.0])
@pytest.mark.parametrize("size", [56, 84, 150])
def test_uploaded_photos_are_recognised_and_not_confused(draw, size, scale):
    front, side = photo("mug-front.jpg"), photo("mug-side.jpg")
    frame = draw(form, scale)
    show_photo(frame, "mug-front.jpg", 180, 230, size)
    found = find_images(frame, [front, side])
    assert close_to(found[0], 180, 230, size, size)
    assert found[1] is None  # it looks much the same, but it is not there

    show_photo(frame, "mug-side.jpg", 340, 230, size)
    found = find_images(frame, [front, side])
    assert close_to(found[0], 180, 230, size, size)
    assert close_to(found[1], 340, 230, size, size)


def test_a_similar_photo_that_was_there_before_does_not_count(draw):
    frame = draw(form)
    show_photo(frame, "mug-side.jpg", 180, 230, 84)
    assert find_images(frame, [photo("mug-front.jpg")]) == [None]


def test_one_preview_does_not_count_for_two_identical_photos(draw):
    front = photo("mug-front.jpg")
    frame = draw(form)
    show_photo(frame, "mug-front.jpg", 180, 230, 84)
    assert find_images(frame, [front, front]).count(None) == 1
    show_photo(frame, "mug-front.jpg", 300, 230, 84)
    assert find_images(frame, [front, front]).count(None) == 0


# --- Checking -------------------------------------------------------------


class StillSurface:
    """Shows a list of pictures, one after another, and remembers clicks."""

    def redraw(self):
        pass

    def can_scroll(self, distance, x, y):
        return False

    def __init__(self, *frames, state=None):
        self.frames = list(frames)
        self.state = state
        self.clicks = []

    def is_visible(self):
        return True

    def capture(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    def click(self, x, y):
        self.clicks.append((x, y))

    def state_at(self, x, y):
        return self.state

    def page_message(self):
        return None


TITLE_BOX = Rect(20, 80, 440, 38)


@needs_tesseract
def test_a_value_counts_only_if_a_witness_confirms_it(draw, ocr):
    frame = draw(form)

    def verdict(wanted, state=None):
        return verify_text(StillSurface(frame, state=state), ocr, TITLE_BOX, wanted)

    assert verdict("Blue mug").how == "read on screen"
    assert verdict("Blue mug", PageState("Blue mug")).how == "read on screen and in the page"
    assert not verdict("Red mug").confirmed
    # The page knows better than a hopeful reading of the screen.
    wrong = verdict("Blue mug", PageState("Blue mu"))
    assert not wrong.confirmed and "“Blue mu”" in wrong.how


@needs_tesseract
def test_a_similar_number_is_never_accepted_from_the_screen(draw, ocr):
    frame = draw(lambda b: (b.box(20, 80, 440, 38), b.text(32, 88, "14.60")))
    assert not verify_text(StillSurface(frame), ocr, TITLE_BOX, "14.50").confirmed
    assert verify_text(StillSurface(frame), ocr, TITLE_BOX, "14.60").confirmed


def test_the_agent_does_not_click_where_something_used_to_be(draw):
    seen = draw(form)
    moved = draw(lambda b: (b.painter.translate(0, 40), form(b)))
    surface = StillSurface(moved)
    engine = InteractionEngine(surface, ocr=None)
    with pytest.raises(Exception, match=r"^$") as problem:
        engine._click(TITLE_BOX, seen)
    assert type(problem.value).__name__ == "_Moved"
    assert surface.clicks == []
    engine._click(TITLE_BOX, moved)
    assert surface.clicks == [(240, 99)]


@needs_tesseract
def test_two_fields_with_the_same_name_are_not_guessed_between(draw, ocr):
    twice = draw(
        lambda b: [(b.text(20, y, "Price"), b.box(20, y + 24, 200, 38)) for y in (40, 140)]
    )
    engine = InteractionEngine(StillSurface(twice), ocr, patience=1)
    with pytest.raises(NeedsUser, match="2 fields called “Price”"):
        engine._find_box("Price")


def test_a_page_that_never_stops_moving_is_reported(draw):
    class Restless(StillSurface):
        def capture(self):
            self.shift = getattr(self, "shift", 0) + 20
            return draw(lambda b: b.box(20 + self.shift % 200, 80, 100, 60, fill="#333333"))

    with pytest.raises(NeedsUser, match="keeps changing"):
        InteractionEngine(Restless(draw(form)), ocr=None, patience=0.6)._settle()


@needs_tesseract
@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_round_help_signs_are_not_read_as_letters(draw, ocr, scale):
    def labels(brush):
        brush.text(40, 250, "Save as a draft", size=14)  # the "a" is no sign
        for number, text in enumerate(("Category", "Retail price", "Oak board OK")):
            brush.text(40, 40 + 60 * number, text, size=14)
            width = len(text) * 7 + 12
            brush.circle(40 + width, 44 + 60 * number, 13)
            brush.text(44 + width, 42 + 60 * number, "?", size=10, colour="#6b6f73")

    texts = [text.text for text in look(draw(labels, scale), ocr).texts]
    assert texts == ["Category", "Retail price", "Oak board OK", "Save as a draft"]


# --- Listing pages with hints between a label and its field ---------------


def picture(*rectangles, height=420):
    """White paper with (x, y, width, height, fill, border) on it."""
    pixels = np.full((height, 700, 3), 255, np.uint8)
    for x, y, wide, high, fill, border in rectangles:
        cv2.rectangle(pixels, (x, y), (x + wide, y + high), (fill,) * 3, -1)
        if border:
            cv2.rectangle(pixels, (x, y), (x + wide, y + high), (border,) * 3, 1)
    return Frame(pixels, 1.0)


def view_of(frame, *texts):
    """What `look` returns, with the texts given instead of read."""
    boxes, marks = find_shapes(frame)
    panels = tuple(box for box in boxes if _is_panel(box, boxes, marks, frame))
    fields = tuple(box for box in boxes if box not in panels)
    return PageView(frame, tuple(texts), fields, tuple(marks), panels)


LABEL = Rect(40, 20, 60, 14)
LINE = Shape(reach=250, full_width=True, not_past=("Brand",))


def test_a_field_is_found_below_a_tinted_panel_of_suggestions():
    frame = picture(
        (40, 44, 600, 52, 240, None),  # the panel
        (50, 64, 90, 24, 225, 200),  # a suggestion in it
        (40, 104, 600, 32, 255, 190),  # the field
    )
    box = box_for(LABEL, view_of(frame), LINE)
    assert box and abs(box.y - 104) <= 2 and box.width > 590


def test_a_field_below_the_next_label_belongs_to_that_label():
    frame = picture((40, 150, 600, 32, 255, 190))
    assert box_for(LABEL, view_of(frame), LINE)
    other = Text("* Brand ?", Rect(40, 120, 50, 14))
    assert box_for(LABEL, view_of(frame, other), LINE) is None


def test_a_gray_notice_is_not_the_text_editor():
    notice, editor = (40, 44, 600, 120, 233, None), (40, 180, 600, 200, 255, 190)
    shape = Shape(reach=300, tall=True)
    box = box_for(LABEL, view_of(picture(notice, editor)), shape)
    assert box and abs(box.y - 180) <= 2
    assert box_for(LABEL, view_of(picture(notice)), shape) is None


def test_labels_in_a_tinted_table_header_stay_readable():
    header = (40, 40, 600, 40, 240, None)
    cells = [(50 + 200 * n, 94, 160, 32, 255, 190) for n in range(3)]
    view = view_of(picture(header, *cells))
    assert [round(panel.height, -1) for panel in view.panels] == [40]
    assert len(view.boxes) == 3
    assert view_of(picture((40, 40, 600, 40, 255, 190), *cells)).panels == ()  # just a field


def test_a_card_around_fields_is_not_a_field():
    view = view_of(picture((20, 20, 640, 300, 245, 200), (40, 80, 200, 32, 255, 180)))
    assert len(view.panels) == 1 and len(view.boxes) == 1


@pytest.mark.parametrize(
    ("text", "values", "there"),
    [
        ("14.50", ["14.50"], True),
        ("14.50", ["", "$14.5"], True),  # the page may tidy up a number
        ("1299.00", ["1,299"], True),
        ("14.50", ["145.0"], False),
        ("Hand-glazed.\nHolds 350 ml", ["Hand-glazed. Holds 350 ml"], True),
        ("KP-03", ["KP-04", "3"], False),
        ("Stoneware mug", ["Stoneware"], False),
        ("Stoneware mug", [], False),
    ],
)
def test_what_was_entered_is_recognised_later(text, values, there):
    assert still_there(text, values) is there


# --- A browser that forgets to draw ----------------------------------------


class SleepyBrowser:
    """Accepts a scroll, but shows it only after it was asked to draw once more."""

    def __init__(self, *, room=True, sleeps=True):
        self.room, self.sleeps = room, sleeps
        self.position = self.shown = self.redraws = 0

    def is_visible(self):
        return True

    def can_scroll(self, distance, x, y):
        return self.room

    def scroll(self, distance, x, y):
        self.position += distance if self.room else 0

    def redraw(self):
        self.redraws += 1
        self.shown = self.position

    def capture(self):
        if not self.sleeps:
            self.shown = self.position
        pixels = np.full((300, 200, 3), 255, np.uint8)
        pixels[20 + int(self.shown) : 60 + int(self.shown), 20:180] = 0
        return Frame(pixels, 1.0)


def test_a_scroll_that_was_not_drawn_is_not_the_end_of_the_page():
    browser = SleepyBrowser()
    InteractionEngine(browser, ocr=None, patience=4)._scroll(100, 50, 50)
    assert browser.redraws >= 1 and browser.shown == 100


def test_the_end_of_the_page_does_not_take_long():
    browser, started = SleepyBrowser(room=False), time.monotonic()
    InteractionEngine(browser, ocr=None, patience=4)._scroll(100, 50, 50)
    assert browser.shown == 0 and time.monotonic() - started < 1.5


def test_after_every_action_the_agent_looks_at_a_fresh_picture():
    """Not only after scrolling. A click or a key can be affected too."""
    browser = SleepyBrowser()
    engine = InteractionEngine(browser, ocr=None, patience=4)
    engine._check_message = lambda: None
    engine._settle()
    before = browser.redraws
    engine._hands.scroll(50, 0, 0)
    assert abs(find_ink(engine._settle()).y - 70) < 5  # where it is now, not where it was
    assert browser.redraws == before + 1
    engine._settle()  # nothing was touched since, so nothing is asked
    assert browser.redraws == before + 1
