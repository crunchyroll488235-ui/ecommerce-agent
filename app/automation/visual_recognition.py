"""Finds form elements in a picture of a page.

The steps, in the order that proved reliable in tests:
1. OpenCV finds closed shapes: fields, buttons, checkboxes and radio buttons.
2. They are painted over, so that only free-standing text is left, and OCR reads it.
3. Text and shapes are connected by their positions, the way people read a form.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from app.automation.frame import Frame, Pixels, Rect
from app.automation.ocr_engine import Layout, OcrEngine, Text

MOST_PIECES = 12  # that are read one by one


@dataclass(frozen=True)
class PageView:
    """What the agent sees at one moment."""

    frame: Frame
    texts: tuple[Text, ...]  # free-standing text, such as labels
    boxes: tuple[Rect, ...]  # fields and buttons
    marks: tuple[Rect, ...]  # checkboxes and radio buttons
    panels: tuple[Rect, ...] = ()  # cards and groups that have fields inside


@dataclass(frozen=True)
class Shape:
    """How to recognise the field of a label when it is not simply the next box.

    Real listing pages put hints, suggestions and buttons between a label and its field.
    """

    reach: float = 34  # how far below the label the field may begin
    full_width: bool = False  # a one-line field as wide as the form, below narrower things
    tall: bool = False  # a text editor
    number: int = 0  # the second control in the same row is 1
    not_past: tuple[str, ...] = ()  # other labels. A field below one of them is not ours


NEXT_BOX = Shape()


def look(frame: Frame, ocr: OcrEngine) -> PageView:
    shapes, marks = find_shapes(frame)
    panels = [shape for shape in shapes if _is_panel(shape, shapes, marks, frame)]
    boxes = [shape for shape in shapes if shape not in panels]
    covered = frame.pixels.copy()
    for shape in (*boxes, *marks):
        _paint_over(covered, frame, shape)
    for sign in _find_signs(Frame(covered, frame.scale)):
        _paint_over(covered, frame, sign)
    texts = ocr.read(Frame(covered, frame.scale), Layout.SCATTERED)
    return PageView(frame, tuple(texts), tuple(boxes), tuple(marks), tuple(panels))


def unread_texts(view: PageView, ocr: OcrEngine) -> list[Text]:
    """Reads what was skipped: ink that belongs to no text, piece by piece.

    Tesseract passes over about one of twenty short words that stand alone, such as "Pots"
    in a list, although they are perfectly readable.
    """
    frame = view.frame
    reach = max(1, round(7 * frame.scale))  # joins letters and words, but not two columns
    ink = cv2.dilate(cv2.Canny(frame.gray(), 60, 180), np.ones((3, reach), np.uint8))
    contours, _ = cv2.findContours(ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    known = [text.area for text in view.texts] + list(view.marks)
    pieces = [
        area
        for area in (frame.to_points(*cv2.boundingRect(contour)) for contour in contours)
        if 6 <= area.height <= 30 and area.width >= 6
        if not any(area.overlap(other) > 0.3 for other in known)
    ]
    found = []
    for area in sorted(pieces, key=lambda piece: piece.y)[:MOST_PIECES]:
        around = area.inset(-4)
        for text in ocr.read(frame.crop(around), Layout.LINE):
            found.append(Text(text.text, area))
    return found


def find_shapes(frame: Frame) -> tuple[list[Rect], list[Rect]]:
    """Fields and buttons, then checkboxes and radio buttons."""
    edges = cv2.Canny(frame.gray(), 15, 50)
    edges = cv2.dilate(edges, np.ones((2, 2), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[Rect] = []
    marks: list[Rect] = []
    for contour in contours:
        area = frame.to_points(*cv2.boundingRect(contour))
        # A closed outline fills its own rectangle. Letters and loose lines do not.
        filled = cv2.contourArea(contour) / max(area.width * area.height * frame.scale**2, 1)
        if area.width >= 44 and 20 <= area.height <= 440 and filled > 0.88:
            boxes.append(area)
        elif (
            10 <= area.width <= 28
            and 0.85 <= area.width / area.height <= 1.18
            and filled > 0.68
            and _is_smooth(contour)
            and _stands_alone(edges, frame, area, *[_free_space(area)] * 2)
        ):
            marks.append(area)
    boxes = _without_doubles(boxes)
    marks = _without_doubles(marks)
    marks = [mark for mark in marks if not _is_arrow_of(mark, boxes)]
    return boxes, marks


def _is_panel(shape: Rect, shapes: Sequence[Rect], marks: Sequence[Rect], frame: Frame) -> bool:
    """A card around several fields is not a field. Its labels have to stay readable."""
    others = [other for other in shapes if other != shape]
    if shape.height > 64:
        return any(shape.contains(other) for other in (*others, *marks))
    # The cell of a table that holds a field.
    if any(
        shape.contains(other)
        and other.width > 0.5 * shape.width
        and other.height > 0.4 * shape.height
        for other in others
    ):
        return True
    return _is_table_header(shape, others, frame)


def _is_table_header(shape: Rect, others: Sequence[Rect], frame: Frame) -> bool:
    """A tinted bar with a row of narrower fields right below it holds their labels."""
    below = [
        other
        for other in others
        if 0 <= other.y - shape.bottom <= 30 and other.width < 0.6 * shape.width
        if other.x >= shape.x - 4 and other.right <= shape.right + 4
    ]
    if len(below) < 2:
        return False
    beside = _usual_colour(frame, Rect(shape.x - 6, shape.y, 3, shape.height))
    return bool(np.abs(_usual_colour(frame, shape.inset(3)) - beside).max() >= 4)


def _find_signs(frame: Frame) -> list[Rect]:
    """The small round help signs behind labels. OCR reads them as random letters.

    They are smaller than radio buttons, and closer to the text. Two things tell them from
    round letters: the letter "O" nearly touches its neighbours, and the word "a" has
    another word right behind it. A help sign is the last thing in its line.
    """
    edges = cv2.Canny(frame.gray(), 15, 50)
    edges = cv2.dilate(edges, np.ones((2, 2), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    signs = []
    for contour in contours:
        area = frame.to_points(*cv2.boundingRect(contour))
        if not (8.5 <= area.width <= 22 and 0.88 <= area.width / max(area.height, 1) <= 1.14):
            continue
        filled = cv2.contourArea(contour) / (area.width * area.height * frame.scale**2)
        if filled > 0.68 and _is_smooth(contour) and _stands_alone(edges, frame, area, 2.6, 9):
            signs.append(area)
    return signs


def _is_smooth(contour: np.ndarray) -> bool:
    """Circles and squares bulge outwards everywhere. The letter "a" does not."""
    hull = cv2.contourArea(cv2.convexHull(contour))
    return bool(hull) and cv2.contourArea(contour) / hull > 0.94


def _free_space(mark: Rect) -> float:
    """On a page that is shown smaller, a button also stands closer to its text."""
    return min(5.0, 0.25 * mark.width)


def _stands_alone(
    edges: np.ndarray, frame: Frame, area: Rect, left: float = 5, right: float = 5
) -> bool:
    """Nothing within a few points left or right. The letter "O" in a word fails this."""
    gap = min(1.5, left / 3)
    for side in (
        Rect(area.x - left, area.y, left - gap, area.height),
        Rect(area.right + gap, area.y, right - gap, area.height),
    ):
        if side.x < 0:
            continue
        start, top = round(side.x * frame.scale), round(side.y * frame.scale)
        end, bottom = round(side.right * frame.scale), round(side.bottom * frame.scale)
        if edges[top:bottom, start:end].any():
            return False
    return True


def _without_doubles(shapes: list[Rect]) -> list[Rect]:
    """A border has an outer and an inner edge. Keep one shape for both."""
    kept: list[Rect] = []
    for shape in sorted(shapes, key=lambda item: item.width * item.height, reverse=True):
        double = any(
            other.contains(shape, 3)
            and other.width - shape.width <= 12
            and other.height - shape.height <= 12
            for other in kept
        )
        if not double:
            kept.append(shape)
    return sorted(kept, key=lambda item: (item.y, item.x))


def _is_arrow_of(mark: Rect, boxes: list[Rect]) -> bool:
    """The small arrow at the right end of a dropdown is not a checkbox."""
    return any(box.height <= 70 and box.contains(mark) for box in boxes)


def _paint_over(pixels: np.ndarray, frame: Frame, shape: Rect) -> None:
    left, top = (max(0, int((value - 2) * frame.scale)) for value in (shape.x, shape.y))
    right, bottom = (int((value + 2) * frame.scale) + 1 for value in (shape.right, shape.bottom))
    # The colour just outside the shape is the page's own background there.
    row = min(max(top - 1, 0), pixels.shape[0] - 1)
    column = min(max(left - 1, 0), pixels.shape[1] - 1)
    pixels[top:bottom, left:right] = pixels[row, column]


# --- Comparing text --------------------------------------------------------


def plain(text: str) -> str:
    """A label without its decoration: "Title *" and "* Title (required) ?" are "title".

    The round help sign behind a label is read as many things: ?, ®, ©, @) or (2).
    """
    text = re.sub(r"\((?:required|optional)\)", " ", text.casefold())
    text = re.sub(r"^[\s*•]+", "", text)
    text = re.sub(r"(?:\s*[*:|>\u203a»]|\s+\(?[?2®©@°]\)|\s*[?®©@°]\)?)+\s*$", "", text)
    return " ".join(text.split())


def similarity(one: str, two: str) -> float:
    """1.0 for the same text. OCR slips cost a little, a different number costs everything."""
    one, two = plain(one), plain(two)
    if re.findall(r"\d+", one) != re.findall(r"\d+", two):
        return 0.0
    return difflib.SequenceMatcher(None, one, two).ratio()


def best_text(wanted: str, texts: list[Text]) -> list[Text]:
    """Texts that say `wanted`, allowing for a misread letter. Several if it is unclear."""
    scored = [(similarity(wanted, text.text), text) for text in texts]
    best = max((score for score, _ in scored), default=0)
    # Short words leave no room for error: "Red" and "Rod" are both real words.
    needed = 1.0 if len(plain(wanted)) <= 3 else 0.84
    if best < needed:
        return []
    return [text for score, text in scored if score >= best - 0.04]


# --- Connecting labels and controls ----------------------------------------


def box_for(
    label: Rect, view: PageView, shape: Shape = NEXT_BOX, paper: Pixels | None = None
) -> Rect | None:
    """The field or button that belongs to a label: right below it, or beside it.

    `paper` is the colour around the label. It is measured if it is not given.
    """
    if shape != NEXT_BOX:
        return _shaped_box_for(label, view, shape, paper)
    candidates = [box for box in view.boxes if box.overlap(label) == 0]
    below = [
        box
        for box in candidates
        if -3 <= box.y - label.bottom <= 34 and -14 <= box.x - label.x <= 40
    ]
    if below:
        return min(below, key=lambda box: (box.y, abs(box.x - label.x)))
    beside = [
        box
        for box in candidates
        if 0 <= box.x - label.right <= 260 and box.y - 4 <= label.center[1] <= box.bottom + 4
    ]
    return min(beside, key=lambda box: box.x, default=None)


def _shaped_box_for(label: Rect, view: PageView, shape: Shape, paper: Pixels | None) -> Rect | None:
    shapes = view.boxes
    if shape.tall:  # an editor can have small buttons inside, but no fields
        editors = [
            panel for panel in view.panels if not any(panel.contains(box) for box in view.boxes)
        ]
        shapes = (*view.boxes, *editors)
    if shape.tall or shape.full_width:
        # A field is as white as the form around it. A tinted panel is a hint, not a field.
        paper = paper_around(label, view.frame) if paper is None else paper
        shapes = tuple(
            box
            for box in shapes
            if np.abs(paper - _usual_colour(view.frame, box.inset(4))).max() <= 5
        )
    below = [
        box
        for box in shapes
        if -3 <= box.y - label.bottom <= shape.reach and -20 <= box.x - label.x <= 40
        if (box.height >= 110) == shape.tall
    ]
    if shape.full_width and below:
        widest = max(box.width for box in below)
        below = [box for box in below if box.width >= 0.9 * widest]
    first = min(below, key=lambda box: box.y, default=None)
    if first is None or _is_past_another(label, first, view, shape.not_past):
        return None
    row = [box for box in view.boxes if abs(box.y - first.y) < 6 and box.x >= first.x]
    row = sorted({first, *row}, key=lambda box: box.x)
    return row[shape.number] if shape.number < len(row) else None


def paper_around(label: Rect, frame: Frame) -> Pixels:
    return _usual_colour(frame, Rect(label.x - 4, label.y - 5, label.width + 8, 3))


def _usual_colour(frame: Frame, area: Rect) -> Pixels:
    pixels = frame.crop(area).pixels.reshape(-1, 3).astype(np.int16)
    return np.asarray(np.median(pixels, axis=0))


def _is_past_another(label: Rect, box: Rect, view: PageView, others: Sequence[str]) -> bool:
    """Is there another label between this one and the box? Then the box belongs to that."""
    return any(
        label.bottom < text.area.center[1] < box.y and similarity(text.text, other) > 0.88
        for text in view.texts
        for other in others
    )


def mark_for(text: Rect, view: PageView) -> Rect | None:
    """The checkbox or radio button just left of a text."""
    near = [
        mark
        for mark in view.marks
        if 1 <= text.x - mark.right <= 26 and mark.y - 5 <= text.center[1] <= mark.bottom + 5
    ]
    return max(near, key=lambda mark: mark.x, default=None)


def option_mark(text: Rect, view: PageView) -> Rect | None:
    """Like `mark_for`, but looks closer if there is nothing. Thin circles are easy to miss."""
    if (mark := mark_for(text, view)) is not None:
        return mark
    area = Rect(text.x - 28, text.center[1] - 13, 26, 26)
    if area.x < 0 or area.y < 0:
        return None
    small = view.frame.crop(area)
    times = 3
    large = cv2.resize(small.pixels, None, fx=times, fy=times, interpolation=cv2.INTER_CUBIC)
    found = find_shapes(Frame(np.asarray(large, np.uint8), small.scale * times))[1]
    return found[0].moved(area.x, area.y) if len(found) == 1 else None


def is_marked(frame: Frame, mark: Rect) -> bool:
    """Is a checkbox ticked, or a radio button chosen? An empty one has a plain middle.

    Some chosen buttons are a thick ring around a white dot, so there are two ways to tell.
    """
    outside = frame.crop(Rect(mark.x - 5, mark.y, 2, mark.height)).pixels.reshape(-1, 3)
    paper = np.median(outside.astype(np.int16), axis=0)

    def coloured(inset: float) -> float:
        inner = frame.crop(mark.inset(mark.width * inset)).pixels.reshape(-1, 3)
        return float((np.abs(inner.astype(np.int16) - paper).max(axis=1) > 60).mean())

    return coloured(0.28) > 0.25 or coloured(0.17) > 0.4


def find_ink(frame: Frame) -> Rect | None:
    """The part of a field that has text in it. OCR gets lost in a lot of empty space.

    A small sign far to the right, like the arrow of a dropdown, is left out.
    """
    gray = frame.gray().astype(np.int16)
    marked = np.abs(gray - np.median(gray)) > 50
    columns, rows = np.flatnonzero(marked.any(axis=0)), np.flatnonzero(marked.any(axis=1))
    if columns.size == 0:
        return None
    gaps = np.flatnonzero(np.diff(columns) > 26 * frame.scale)
    end = columns[-1]
    if gaps.size:
        last_part = columns[gaps[-1] + 1 :]
        if last_part[-1] - last_part[0] < 16 * frame.scale:
            end = columns[gaps[-1]]
    margin = 3 * frame.scale
    left, top = columns[0] - margin, rows[0] - margin
    return frame.to_points(left, top, end + margin - left, rows[-1] + margin - top)


# --- Finding a picture ------------------------------------------------------


@dataclass(frozen=True)
class Found:
    area: Rect
    score: float  # 1.0 is a perfect match


SAME_PHOTO = 0.95  # another photo of the same product can reach 0.9


def find_images(frame: Frame, photos: Sequence[np.ndarray]) -> list[Rect | None]:
    """Where each photo is shown on the page, at any size, whole or cut to a square.

    Photos of one product look alike. So the size is measured exactly, and one place on
    the page can only stand for one photo: the one that fits it best.
    """
    page = frame.pixels
    if frame.scale > 1:  # one pixel per point is enough, and much faster
        size = (round(page.shape[1] / frame.scale), round(page.shape[0] / frame.scale))
        page = np.asarray(cv2.resize(page, size, interpolation=cv2.INTER_AREA), np.uint8)
    candidates = [
        (found, number) for number, photo in enumerate(photos) for found in _places(page, photo)
    ]
    places: list[Rect | None] = [None] * len(photos)
    for found, number in sorted(candidates, key=lambda pair: pair[0].score, reverse=True):
        if found.score < SAME_PHOTO:
            break
        taken = any(place is not None and place.overlap(found.area) > 0.3 for place in places)
        if places[number] is None and not taken:
            places[number] = found.area
    return places


def _places(page: Pixels, photo: np.ndarray) -> list[Found]:
    """The best few places for one photo: a quick search first, then an exact one."""
    if photo.shape[0] > 280:  # previews are small, so the full resolution only costs time
        shrink = 280 / photo.shape[0]
        photo = cv2.resize(photo, None, fx=shrink, fy=shrink, interpolation=cv2.INTER_AREA)
    height, width = photo.shape[:2]
    side = min(height, width)
    top, left = (height - side) // 2, (width - side) // 2
    square = photo[top : top + side, left : left + side]
    half = cv2.resize(page, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    rough: list[tuple[float, np.ndarray, Rect]] = []
    for version in (square, photo) if width != height else (square,):
        for rough_size in np.geomspace(40, 260, 26):
            for score, x, y, small in _match(half, version, rough_size / 2, best=3):
                area = Rect(x * 2, y * 2, small.shape[1] * 2, small.shape[0] * 2)
                rough.append((score, version, area))
    exact = []
    for _, version, area in sorted(rough, key=lambda item: item[0], reverse=True)[:6]:
        left_edge, top_edge = max(0, int(area.x) - 12), max(0, int(area.y) - 12)
        window = page[top_edge : int(area.bottom) + 24, left_edge : int(area.right) + 24]
        for size in range(int(area.height * 0.93), int(area.height * 1.07) + 2):
            for score, x, y, small in _match(window, version, size):
                place = Rect(left_edge + x, top_edge + y, small.shape[1], small.shape[0])
                exact.append(Found(place, score))
    return exact


def _match(
    page: np.ndarray, photo: np.ndarray, height: float, best: int = 1
) -> Iterator[tuple[float, int, int, np.ndarray]]:
    """The best matches of a photo at one size: score, position, and the resized photo."""
    size = (round(height * photo.shape[1] / photo.shape[0]), round(height))
    if min(size) < 16 or size[0] > page.shape[1] or size[1] > page.shape[0]:
        return
    small = cv2.resize(photo, size, interpolation=cv2.INTER_AREA)
    edge = max(2, round(min(size) * 0.05))  # often a border or rounded corners
    scores = cv2.matchTemplate(page, small[edge:-edge, edge:-edge], cv2.TM_CCOEFF_NORMED)
    for _ in range(best):
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < 0.5:
            return
        yield float(score), x - edge, y - edge, small
        reach_x, reach_y = size[0] // 2, size[1] // 2
        scores[max(0, y - reach_y) : y + reach_y, max(0, x - reach_x) : x + reach_x] = -1
