"""Fills in form fields by looking at the page, acting on it, and checking the result.

Each public action either succeeds and is verified, or raises `NeedsUser` with an
explanation. There is no third outcome.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import wraps
from pathlib import Path
from typing import ParamSpec, TypeVar

import cv2
import numpy as np

from app.automation.action_verifier import CURSOR_BLINK, Verdict, read_box, still_there, verify_text
from app.automation.frame import Frame, Rect, changed_areas
from app.automation.ocr_engine import Layout, OcrEngine, Text
from app.automation.surface import BrowserSurface, Key
from app.automation.visual_recognition import (
    NEXT_BOX,
    PageView,
    Shape,
    best_text,
    box_for,
    find_images,
    find_shapes,
    is_marked,
    look,
    mark_for,
    option_mark,
    paper_around,
    similarity,
    unread_texts,
)
from app.schemas.listing_schema import option_key
from app.utils.text import counted

ONE_ROW = 20  # points; a list with a single result is hardly higher than its text


class NeedsUser(Exception):
    """The agent cannot go on safely. The text says what it saw and what is needed."""


class Blocked(NeedsUser):
    """The page wants a person: a sign-in, a security check, a limit. Never work around it."""


class PageRefused(NeedsUser):
    """The page itself said that it did not accept the form. So nothing was saved."""


class _Moved(Exception):
    """The page changed between looking and clicking. Look again."""


P = ParamSpec("P")
R = TypeVar("R")


def _steady(action: Callable[P, R]) -> Callable[P, R]:
    """Start an action over if the page moved under it. Nothing was clicked by then."""

    @wraps(action)
    def with_retries(*args: P.args, **kwargs: P.kwargs) -> R:
        for _ in range(4):
            try:
                return action(*args, **kwargs)
            except _Moved:
                continue
        raise NeedsUser("The page keeps moving, so the agent cannot click safely.")

    return with_retries


class _Hands:
    """Everything that can change the page. It remembers whether it did something."""

    def __init__(self, surface: BrowserSurface) -> None:
        self._surface = surface
        self.touched = True

    def click(self, x: float, y: float) -> None:
        self.touched = True
        self._surface.click(x, y)

    def click_list(self, x: float, y: float) -> None:
        self.touched = True
        self._surface.click_list(x, y)

    def scroll(self, distance: float, x: float, y: float) -> None:
        self.touched = True
        self._surface.scroll(distance, x, y)

    def scroll_list(self, distance: float) -> None:
        self.touched = True
        self._surface.scroll_list(distance)

    def type_text(self, text: str) -> None:
        self.touched = True
        self._surface.type_text(text)

    def press(self, key: Key) -> None:
        self.touched = True
        self._surface.press(key)

    def select_all(self) -> None:
        self.touched = True
        self._surface.select_all()

    def offer_files(self, files: Sequence[Path]) -> None:
        self.touched = True
        self._surface.offer_files(files)


class InteractionEngine:
    TRIES = 2  # for actions that are safe to repeat

    def __init__(
        self,
        surface: BrowserSurface,
        ocr: OcrEngine,
        *,
        point_at: Callable[[Rect], None] = lambda area: None,
        on_waiting: Callable[[bool], None] = lambda waiting: None,
        checkpoint: Callable[[], None] = lambda: None,
        patience: float = 8,
        obstacle: Callable[[str, Sequence[str]], str] = lambda address, texts: "",
    ) -> None:
        """`point_at` shows the user where the agent acts. `on_waiting` tells whether it is
        waiting for the browser to be visible again. `checkpoint` is called before every
        action. It can hold the agent up, for a pause, or raise an exception to end the
        action. `patience` is in seconds. `obstacle` gets the address and the texts of a
        page where something was not found. It returns why only a person can go on there.
        """
        self._obstacle = obstacle
        self._before_save: list[str] = []  # what the page said before the button was pressed
        self._surface = surface
        self._hands = _Hands(surface)
        self._calm: Frame | None = None  # how the page looked when it was quiet last
        self._entered: dict[str, str] = {}  # label -> text, as confirmed by the page
        self._ocr = ocr
        self._point_at = point_at
        self._outside = checkpoint
        self._patience = patience
        self._on_waiting = on_waiting
        self._waited = 0.0  # does not count towards any time limit

    # --- Text fields ------------------------------------------------------

    @_steady
    def fill_text(
        self,
        label: str,
        text: str,
        *,
        lines: bool = False,
        shape: Shape = NEXT_BOX,
        unit: str = "",
    ) -> str:
        """Returns how the result was verified, like all the actions below.

        `unit` is what the left part of the field must say, such as "Pound (lb)".
        """
        verdict = Verdict(False, "")
        for _ in range(self.TRIES):
            box, seen = self._find_box(label, shape)
            if unit:
                self._check_unit(label, unit, seen.crop(box.inset(4)))
                box = Rect(box.x + box.width / 2, box.y, box.width / 2, box.height)
            self._click(box, seen)
            self._hands.select_all()
            self._hands.press(Key.BACKSPACE)
            self._hands.type_text(text)
            self._settle()
            verdict = verify_text(self._surface, self._ocr, box, text, lines=lines)
            if verdict.confirmed:
                if verdict.by_page:
                    self._entered[label] = text
                return verdict.how
        raise NeedsUser(f"“{label}” did not accept the text “{_short(text)}”: {verdict.how}.")

    def _name_in_box(self, box: Rect, names: Mapping[str, str], unit: str, label: str) -> str:
        """Which of the names an empty box says, in pale letters."""
        words: list[str] = []
        for _ in range(3):
            words = _every_word(self._settle().crop(box.inset(4)), self._ocr)
            for name in names:
                if _says(words, name) and _says(words, unit):
                    return name
            # The blinking cursor stands on the first letter. Look again when it is gone.
            self._pause(CURSOR_BLINK)
        if not _says(words, unit):
            raise NeedsUser(f"The boxes of “{label}” are not in {unit}. Please change that.")
        raise NeedsUser(
            f"The boxes of “{label}” do not say which is which. Please enter {_pairs(names, unit)}."
        )

    def begin_form(self) -> None:
        """An empty form is open. Forget what was entered into the last one."""
        self._entered.clear()

    def check_entries(self) -> str:
        """Nothing may be saved half empty. Some pages clear a form without loading again."""
        values = self._surface.values()
        gone = [label for label, text in self._entered.items() if not still_there(text, values)]
        if gone:
            names = " and ".join(f"“{label}”" for label in gone[:3])
            more = f" and {len(gone) - 3} more fields" if len(gone) > 3 else ""
            raise NeedsUser(
                f"What the agent entered in {names}{more} is no longer there. Please look at the "
                "form. If it is right as it is, choose “Leave it as it is”. Otherwise, "
                "“Try again” starts this product over."
            )
        return f"{counted(len(self._entered), 'text')} still there"

    def _check_unit(self, label: str, unit: str, field: Frame) -> None:
        shown = " ".join(text.text for text in _rows(field, self._ocr))
        if not plain_start(shown, unit):
            raise NeedsUser(
                f"“{label}” should be in {unit}, but the field shows “{_short(shown)}”. "
                "Please choose the unit, then try again."
            )

    @_steady
    def fill_row(self, label: str, values: Mapping[str, str], unit: str) -> str:
        """Several boxes side by side, which say what they are for only while empty.

        So each one is emptied first and then read. The agent never guesses their order.
        """
        first, seen = self._find_box(label)
        row = sorted(
            (
                box
                for box in find_shapes(seen)[0]
                if abs(box.y - first.y) < 6 and abs(box.height - first.height) < 6
                if box.x >= first.x
            ),
            key=lambda box: box.x,
        )
        if len(row) != len(values):
            raise NeedsUser(
                f"“{label}” should have {len(values)} boxes, but shows {len(row)}. "
                f"Please enter {_pairs(values, unit)}."
            )
        left = dict(values)
        for box in row:
            self._click(box, self._surface.capture())
            self._hands.select_all()
            self._hands.press(Key.BACKSPACE)
            name = self._name_in_box(box, left, unit, label)
            self._hands.type_text(left[name])
            self._settle()
            text = left.pop(name)
            verdict = verify_text(self._surface, self._ocr, box, text)
            if verdict.by_page:
                self._entered[name] = text
            if not verdict.confirmed and "contains" in verdict.how:
                raise NeedsUser(f"“{name}” was not accepted: {verdict.how}.")
        return f"{len(values)} boxes read and filled in"

    # --- Dropdowns --------------------------------------------------------

    @_steady
    def choose(
        self,
        label: str,
        option: str,
        *,
        own_words: bool = False,
        shape: Shape = NEXT_BOX,
        again: bool = False,
    ) -> str:
        """Choose one option from a dropdown, whether native, custom or searchable.

        With `own_words`, a value that is not in the list is typed in and confirmed with
        Enter, for fields that accept that. With `again`, an earlier try was cut short.
        """
        offered: list[str] = []
        for number in range(self.TRIES + 1):
            if offered and number == self.TRIES:
                break  # the list was read twice, and the option is not in it
            self._close_open_list()  # from an earlier try, or one that opened very late
            box, before = self._find_box(label, shape)
            if number == 0 and not again:
                # Later, the same text could be what the agent itself typed as a search.
                verdict = verify_text(self._surface, self._ocr, box, option, dropdown=True)
                if verdict.confirmed:
                    return f"already chosen, {verdict.how}"
            self._click(box, before)
            after = self._wait_for_list(before, box, 1.2 * (number + 1))
            if self._surface.capture_list() is not None:
                chosen, read = self._choose_in_native_list(option)
            else:
                chosen, read = self._choose_in_page_list(box, before, after, option)
            offered = read or offered
            if not chosen:
                # Never decide after one look: the click may have closed a list instead of
                # opening it, or the page may have moved.
                self._hands.press(Key.ESCAPE)
                self._settle()
                continue
            box, _ = self._find_box(label, shape)  # again, the page may have scrolled
            verdict = verify_text(self._surface, self._ocr, box, option, dropdown=True)
            if verdict.confirmed:
                return verdict.how
        if own_words:
            return self._type_own_words(label, option, shape)
        if offered:
            raise NeedsUser(
                f"“{label}” has no option “{option}” on the page. It offers: {', '.join(offered)}."
            )
        raise NeedsUser(f"“{option}” could not be chosen for “{label}”.")

    def _close_open_list(self) -> None:
        """The user can take control at any moment, also while a list is open."""
        if self._surface.capture_list() is not None:
            self._hands.press(Key.ESCAPE)
            self._settle()

    def _type_own_words(self, label: str, text: str, shape: Shape) -> str:
        box, seen = self._find_box(label, shape)
        self._click(box, seen)
        self._hands.select_all()
        self._hands.press(Key.BACKSPACE)
        self._hands.type_text(text)
        self._hands.press(Key.ENTER)
        self._settle()
        verdict = verify_text(self._surface, self._ocr, box, text)
        if verdict.confirmed:
            return f"own text, {verdict.how}"
        raise NeedsUser(
            f"“{label}” has no option “{text}”, and does not accept it as own text: {verdict.how}."
        )

    @_steady
    def choose_path(self, label: str, path: Sequence[str], *, shape: Shape = NEXT_BOX) -> str:
        """Choose from menus inside menus: each choice opens the next column beside it."""
        problem = ""
        for _ in range(self.TRIES):  # leaving another field can move the page under a click
            box, before = self._find_box(label, shape)
            if self._shows_path(box, path):
                return "read on screen"
            self._click(box, before)
            problem = self._follow_path(label, path, box, before)
            self._hands.press(Key.ESCAPE)  # some lists stay open after the last choice
            self._settle()
            box, _ = self._find_box(label, shape)
            if self._shows_path(box, path):
                return "read on screen"
        raise NeedsUser(problem or f"“{label}” should show “{' > '.join(path)}”, but does not.")

    def _follow_path(self, label: str, path: Sequence[str], box: Rect, before: Frame) -> str:
        """Returns what went wrong, if anything."""
        menu = column = self._opened_area(before, self._wait_for_list(before, box), box)
        for number, name in enumerate(path, start=1):
            if menu is None or column is None:
                return f"The list of “{label}” did not open."
            found, offered = self._search_list(column, name)
            if found is None:
                inside = f" in “{path[number - 2]}”" if number > 1 else ""
                return f"“{label}” has no “{name}”{inside}. It offers: {', '.join(offered)}."
            row, _, seen = found
            self._click(row, seen)
            now = self._settle()
            if number < len(path):
                column = _next_column(changed_areas(seen, now), menu, column, row)
                if column is None:
                    return f"Choosing “{name}” in “{label}” did not open another list."
        return ""

    def _shows_path(self, box: Rect, path: Sequence[str]) -> bool:
        """Pages write the same path as "A > B", "A - B" or "A / B"."""
        shown = letters_only(read_box(self._surface, self._ocr, box))
        wanted = letters_only(" ".join(path))
        return bool(shown) and similarity(shown, wanted) > 0.94

    @_steady
    def choose_several(self, label: str, options: Sequence[str]) -> str:
        """Tick several options in a dropdown that stays open."""
        box, before = self._find_box(label)
        self._click(box, before)
        after = self._settle()
        area = self._opened_area(before, after, box)
        if area is None:
            raise NeedsUser(f"The list of “{label}” did not open.")
        for option in options:
            found, offered = self._search_list(area, option)
            if found is None:
                self._hands.press(Key.ESCAPE)
                raise NeedsUser(
                    f"“{label}” has no option “{option}” on the page. "
                    f"It offers: {', '.join(offered)}."
                )
            row, mark, seen = found
            if mark is None or not is_marked(seen, mark):
                self._click(mark or row, seen)
                view = self._settle()
                if mark is not None and not is_marked(view, mark):
                    self._hands.press(Key.ESCAPE)
                    raise NeedsUser(f"“{option}” could not be ticked in “{label}”.")
        self._hands.press(Key.ESCAPE)
        self._settle()
        return self._verify_several(label, options)

    def _verify_several(self, label: str, options: Sequence[str]) -> str:
        box, _ = self._find_box(label)  # again, because the page may have scrolled
        state = self._surface.state_at(*box.center)
        shown = state.value if state else read_box(self._surface, self._ocr, box)
        chosen = {option_key(part) for part in shown.replace("\n", ",").split(",") if part.strip()}
        if chosen == {option_key(option) for option in options}:
            return "read in the page" if state else "read on screen"
        raise NeedsUser(f"“{label}” should be {', '.join(options)}, but shows “{_short(shown)}”.")

    def _choose_in_native_list(self, option: str) -> tuple[bool, list[str]]:
        """Returns whether it was chosen, and the options that were read."""
        offered: list[str] = []
        previous: Frame | None = None
        while (frame := self._surface.capture_list()) is not None:
            self._checkpoint()
            if previous is not None and not changed_areas(previous, frame):
                break  # the end of the list
            rows = _rows(frame, self._ocr)
            if (row := _pick(option, rows)) is None:
                rows += unread_texts(PageView(frame, tuple(rows), (), ()), self._ocr)
                row = _pick(option, rows)
            offered += [text.text for text in rows if text.text not in offered]
            if row is not None:
                # Click in the middle of the row, whatever the length of its text.
                self._hands.click_list(frame.size.width / 2, row.area.center[1])
                return True, offered
            previous = frame
            self._hands.scroll_list(frame.size.height * 0.7)
            started = self._now()
            while self._now() - started < 0.6 and not self._list_moved(frame):
                self._pause(0.05)
        return False, offered

    def _list_moved(self, before: Frame) -> bool:
        now = self._surface.capture_list()
        return now is None or bool(changed_areas(before, now))

    def _choose_in_page_list(
        self, box: Rect, before: Frame, after: Frame, option: str
    ) -> tuple[bool, list[str]]:
        area = self._opened_area(before, after, box)
        if area is None:
            return False, []
        found, offered = self._search_list(area, option)
        if found is None:
            # It may be a search box that only shows some of its options.
            self._hands.type_text(option)
            now = self._settle()
            area = self._opened_area(before, now, box)
            if area is None:
                return False, offered
            found, narrowed = self._search_list(area, option)
            offered = offered or narrowed
            if found is None:
                self._clear_search(box)
        if found is None:
            return False, offered
        self._click(found[0], found[2])
        return True, offered

    def _clear_search(self, box: Rect) -> None:
        """Text that was only searched for must not look like a choice.

        Only with the cursor in that field. Otherwise "select all" would mark the whole
        page, and nothing on it could be read any more.
        """
        state = self._surface.state_at(*box.center)
        if state is not None and state.has_cursor:
            self._hands.select_all()
            self._hands.press(Key.BACKSPACE)

    def _wait_for_list(self, before: Frame, box: Rect, seconds: float = 1.2) -> Frame:
        """The page after a click that should open a list. Some appear with a delay."""
        after = self._settle()
        until = self._now() + seconds
        while self._now() < until and self._surface.capture_list() is None:
            if self._opened_area(before, after, box) is not None:
                break
            self._pause(0.1)
            after = self._settle()
        return after

    def _opened_area(self, before: Frame, after: Frame, box: Rect) -> Rect | None:
        """The list that appeared: the largest change outside the field itself."""
        fields = find_shapes(before)[0]
        for area in changed_areas(before, after):
            if any(_same_size(area, field) for field in fields):
                continue  # another field lost its focus ring
            if area.height > ONE_ROW and area.width > 60 and not box.contains(area, 8):
                # Prefer the exact outline of the list to the blurry area of change.
                outlines = [
                    shape
                    for shape in find_shapes(after)[0]
                    if shape.overlap(area) > 0.8 and shape.height > ONE_ROW and shape != box
                    if not shape.contains(box) and shape.overlap(box) < 0.3
                ]
                return max(outlines, key=lambda s: s.width * s.height, default=area)
        return None

    def _search_list(
        self, area: Rect, option: str
    ) -> tuple[tuple[Rect, Rect | None, Frame] | None, list[str]]:
        """Look through a list in the page, scrolling it.

        Returns the row, its checkbox, and the picture they were found in.
        """
        offered: list[str] = []
        for direction in (1, -1):  # down to the end, then back up past where we started
            previous: Frame | None = None
            while True:
                self._checkpoint()
                page = self._surface.capture()
                frame = page.crop(area.inset(3))
                if previous is not None and not changed_areas(previous, frame):
                    break
                view = look(frame, self._ocr)
                if (row := _pick(option, view.texts)) is None:
                    view = self._read_rest(view)
                    row = _pick(option, view.texts)
                offered += [text.text for text in view.texts if text.text not in offered]
                if row is not None:
                    mark = mark_for(row.area, view)
                    dx, dy = area.x + 3, area.y + 3
                    box = mark.moved(dx, dy) if mark else None
                    return (row.area.moved(dx, dy), box, page), offered
                previous = frame
                distance = direction * area.height * 0.7
                self._scroll(distance, *area.center)
                if any(
                    not area.contains(change, 8) for change in changed_areas(page, self._settle())
                ):
                    # The list was at its end, so the page itself moved. Put it back.
                    self._scroll_page(-distance)
                    self._settle()
                    break
        return None, offered

    # --- Radio buttons and checkboxes -------------------------------------

    @_steady
    def choose_radio(self, label: str, option: str) -> str:
        """`label` is the heading of the group, `option` the text beside the button."""
        for _ in range(self.TRIES):
            heading, view = self._find_label(label, lambda text, seen: True)
            mark = self._option_below(heading, option, view)
            if mark is None:
                mark = self._option_below(heading, option, self._read_rest(view))
            if mark is None:
                continue
            if not is_marked(view.frame, mark):
                self._click(mark, view.frame)
                view = look(self._settle(), self._ocr)
            if verdict := self._mark_verdict(view.frame, mark, True):
                return verdict
        raise NeedsUser(f"“{option}” could not be chosen for “{label}”.")

    def _option_below(self, heading: Rect, option: str, view: PageView) -> Rect | None:
        """The button of an option in this group, ending where the next field begins."""
        below = [text for text in view.texts if text.area.center[1] > heading.bottom]
        ends = [box.y for box in view.boxes if box.y > heading.bottom]
        ends += [
            text.area.y  # a text without a button is the heading of the next group
            for text in below
            if option_mark(text.area, view) is None and abs(text.area.x - heading.x) < 20
        ]
        end = min(ends, default=10**6)
        group = [
            text for text in below if text.area.center[1] < end and option_mark(text.area, view)
        ]
        row = _pick(option, group)
        return option_mark(row.area, view) if row else None

    @_steady
    def set_checkbox(self, label: str, ticked: bool) -> str:
        for _ in range(self.TRIES):
            text, view = self._find_label(
                label, lambda area, seen: mark_for(area, seen) is not None
            )
            mark = mark_for(text, view)
            if mark is None:
                continue
            if is_marked(view.frame, mark) != ticked:
                self._click(mark, view.frame)
            if verdict := self._mark_verdict(self._settle(), mark, ticked):
                return verdict
        raise NeedsUser(f"The checkbox “{label}” could not be {'ticked' if ticked else 'cleared'}.")

    def _mark_verdict(self, frame: Frame, mark: Rect, wanted: bool) -> str:
        """How it was confirmed, or nothing."""
        state = self._surface.state_at(*mark.center)
        looks_right = is_marked(frame, mark) == wanted
        if state is not None and state.checked is not None:
            if state.checked != wanted:
                return ""
            return "seen on screen and in the page" if looks_right else "read in the page"
        return "seen on screen" if looks_right else ""

    # --- Files ------------------------------------------------------------

    @_steady
    def upload(self, label: str, files: Sequence[Path], *, again: bool = False) -> str:
        """Hand files to the button that belongs to a label, and see them arrive.

        With `again`, look first whether an earlier try has already put them there.
        """
        box, before = self._find_box(label)
        if again and (there := self._already_uploaded(label, before, files)):
            return there
        self._hands.offer_files(files)
        self._click(box, before)
        if not self._wait_for(self._surface.files_were_taken):
            raise NeedsUser(f"The button for “{label}” did not ask for a file.")
        pictures = [_read_image(file) for file in files]
        if any(picture is not None for picture in pictures):
            return self._see_previews(label, pictures)
        after = self._settle()
        shown = [
            text.text
            for area in changed_areas(before, after)
            for text in look(after.crop(area), self._ocr).texts
        ]
        hidden = [
            file.name
            for file in files
            if not any(similarity(file.name, text) > 0.85 for text in shown)
        ]
        if not hidden:
            return "the file name appeared on screen"
        raise NeedsUser(f"“{label}” took {', '.join(hidden)}, but the page does not show it.")

    @_steady
    def upload_to_tiles(
        self, first: str, more: str, menu: str, files: Sequence[Path], *, again: bool = False
    ) -> str:
        """Photos that go into tiles: one for the main photo, then one for all others.

        With `again`, photos that are on the page already are not added a second time.
        Some pages ask where the photo is. Then `menu` is the answer.
        """
        pictures = {file: picture for file in files if (picture := _read_image(file)) is not None}
        self._search_page(first, self._tile_named(first, more))
        there = self._which_are_there(pictures) if again else []
        for _ in files:
            missing = [file for file in files if file not in there]
            if not missing:
                break
            tile, seen = self._find_tile(more if there else first)
            # The first photo is the main one, so it goes alone.
            offered = missing if there else missing[:1]
            self._offer_to_tile(tile, seen, offered, menu)
            self._wait_until_different(seen)
            there = self._wait_for_previews(pictures, there, offered)
        if missing := [file for file in files if file not in there]:
            raise NeedsUser(f"{_count(len(missing), 'photo')} did not appear on the page.")
        return f"{_count(len(files), 'photo')} recognised on screen"

    def _which_are_there(self, pictures: Mapping[Path, np.ndarray]) -> list[Path]:
        places = find_images(self._settle(), list(pictures.values()))
        return [file for file, place in zip(pictures, places, strict=True) if place is not None]

    def _offer_to_tile(self, tile: Rect, seen: Frame, files: Sequence[Path], menu: str) -> None:
        self._hands.offer_files(files)
        self._click(tile, seen)
        started = self._now()
        while not self._surface.files_were_taken():
            if self._now() - started > 1.5:
                break
            self._pause(0.05)
        if not self._surface.files_were_taken():
            area = self._opened_area(seen, self._settle(), tile)
            found = self._search_list(area, menu)[0] if area else None
            if found is not None:
                self._click(found[0], found[2])
        if not self._wait_for(self._surface.files_were_taken):
            self._hands.press(Key.ESCAPE)
            raise NeedsUser("The page did not ask for a photo.")

    def _wait_for_previews(
        self, pictures: Mapping[Path, np.ndarray], there: Sequence[Path], offered: Sequence[Path]
    ) -> list[Path]:
        """Uploads take a moment. Wait as long as new photos keep appearing."""
        expected = {file: pictures[file] for file in (*there, *offered)}
        until = self._now() + self._patience
        seen = list(there)
        while self._now() < until:
            now = self._which_are_there(expected)
            if len(now) == len(expected):
                return now
            if len(now) > len(seen):
                seen, until = now, self._now() + self._patience
            self._pause(0.2)
        return seen

    def _tile_named(self, *names: str) -> Callable[[PageView], list[Rect]]:
        def matching(view: PageView) -> list[Rect]:
            texts = list(view.texts)
            for box in view.boxes:
                if 64 < box.height <= 280 and box.width <= 300:
                    inside = view.frame.crop(box.inset(4))
                    texts += [
                        Text(text.text, text.area.moved(box.x + 4, box.y + 4))
                        for text in _rows(inside, self._ocr)
                    ]
            for name in names:
                if found := best_text(name, texts):
                    return [text.area for text in found[:1]]
            return []

        return matching

    def _find_tile(self, name: str) -> tuple[Rect, Frame]:
        view, area = self._search_page(name, self._tile_named(name))
        return area, view.frame

    def _already_uploaded(self, label: str, frame: Frame, files: Sequence[Path]) -> str:
        pictures = [picture for file in files if (picture := _read_image(file)) is not None]
        missing = find_images(frame, pictures).count(None) if pictures else len(files)
        if not missing:
            return "already there, recognised on screen"
        if pictures and missing < len(pictures):
            raise NeedsUser(
                f"Some photos for “{label}” are already on the page, and some are not. Remove "
                "them or add the missing ones yourself, so that none appears twice."
            )
        return ""

    def _see_previews(self, label: str, pictures: Sequence[np.ndarray | None]) -> str:
        """Every photo has to be recognised in the page. A click alone proves nothing."""
        wanted = [picture for picture in pictures if picture is not None]
        missing = len(wanted)
        deadline = self._now() + self._patience
        while self._now() < deadline:
            frame = self._settle()
            missing = find_images(frame, wanted).count(None)
            if missing == 0:
                return f"{_count(len(wanted), 'preview')} recognised on screen"
            self._scroll_page(frame.size.height * 0.3)
        raise NeedsUser(
            f"{_count(missing, 'photo')} for “{label}” did not appear on the page after uploading."
        )

    # --- Pairs ------------------------------------------------------------

    def fill_pairs(self, label: str, pairs: Mapping[str, str], *, again: bool = False) -> str:
        """For "Add attribute" buttons that open a row with a name and a value."""
        if again:
            raise NeedsUser(f"Some rows of “{label}” may already be there. Please check them.")
        for name, value in pairs.items():
            left, right = self._open_row(label)
            for box, text in ((left, name), (right, value)):
                self._click(box, self._surface.capture())
                self._hands.type_text(text)
                self._settle()
                verdict = verify_text(self._surface, self._ocr, box, text)
                if not verdict.confirmed:
                    raise NeedsUser(f"“{label}” did not accept “{_short(text)}”: {verdict.how}.")
        return f"{_count(len(pairs), 'row')} checked"

    @_steady
    def _open_row(self, label: str) -> tuple[Rect, Rect]:
        """Press the button of a label. A new row with two fields opens right below it."""
        button, seen = self._find_box(label)
        self._click(button, seen)
        shapes = find_shapes(self._settle())[0]
        row = [
            box
            for box in shapes
            if 0 < box.y - button.bottom < 40 and box.height <= 64 and box.overlap(button) == 0
        ]
        if len(row) != 2:
            raise NeedsUser(f"The button for “{label}” did not open a row with two fields.")
        left, right = sorted(row, key=lambda box: box.x)
        return left, right

    # --- Buttons ----------------------------------------------------------

    @_steady
    def click_button(
        self,
        *names: str,
        before_click: Callable[[], None] = lambda: None,
        at_top: bool = False,
    ) -> str:
        """Click a button exactly once. Several names are different wordings of the same one.

        `before_click` runs at the last moment, when the button is found and unchanged.
        After the click there is no checkpoint on purpose: nothing may interrupt between
        the click and the caller's knowledge of it, or it could be clicked a second time.
        """
        if at_top:
            self._scroll_page(-100_000)
        box, seen = self._find_button(*names)
        self._before_save = [text.text for text in self._all_texts(look(seen, self._ocr))]
        self._click(box, seen, before_click)
        return "clicked once; the next step checks the result"

    def wait_for_text(self, wanted: str, unwanted: Sequence[str] = ()) -> str:
        """Wait until the page shows a text. Stop early if it shows an unwanted one.

        A message can stand far down a long page. So the whole page is looked through at
        least once, however long that takes.
        """
        deadline = self._now() + self._patience
        frame, seen_all = self._settle(), False
        view = look(frame, self._ocr)
        news = self._news(view)
        while self._now() < deadline or not seen_all:
            view = look(frame, self._ocr)
            shown = [text.text for text in view.texts]
            for box in view.boxes:
                shown += [text.text for text in _rows(frame.crop(box.inset(4)), self._ocr)]
            for text in shown:
                if any(plain_start(text, bad) for bad in unwanted):
                    raise PageRefused(f"The page says: “{text}”.")
            if any(similarity(wanted, text) > 0.88 for text in shown):
                return "read on screen"
            self._scroll_page(frame.size.height * 0.6)
            before, frame = frame, self._settle()
            seen_all = seen_all or not changed_areas(before, frame)
        raise NeedsUser(f"The page did not show “{wanted}”.{news or self._describe(view)}")

    def news_after_saving(self) -> str:
        """What the page shows since the button was pressed, as a sentence. Can be empty."""
        return self._news(look(self._settle(), self._ocr))

    def _news(self, view: PageView) -> str:
        new = [
            text.text
            for text in self._all_texts(view)
            if len(text.text) >= 4
            and not any(similarity(text.text, old) > 0.85 for old in self._before_save)
        ][:3]
        return f" New on the page: “{' / '.join(map(_short, new))}”." if new else ""

    # --- Only looking -----------------------------------------------------

    def see_field(self, label: str, shape: Shape = NEXT_BOX) -> str:
        """Is the field there? Scrolls, but clicks and types nothing."""
        box, _ = self._find_box(label, shape)
        return f"found, {round(box.width)} by {round(box.height)}"

    def see_options(self, label: str) -> str:
        heading, view = self._find_label(label, lambda area, seen: True)
        if all(self._option_below(heading, name, view) is None for name in ("Yes", "No")):
            raise NeedsUser(f"“{label}” was found, but not its buttons.")
        return "found, with its options"

    def see_tile(self, *names: str) -> str:
        self._search_page(names[0], self._tile_named(*names))
        return "found"

    def see_button(self, *names: str) -> str:
        self._find_button(*names)
        return "found"

    # --- Finding things ---------------------------------------------------

    def _find_box(self, label: str, shape: Shape = NEXT_BOX) -> tuple[Rect, Frame]:
        """The field of a label, and the picture it was found in."""
        if shape.tall:
            return self._find_editor(label, shape)
        text, view = self._find_label(
            label, lambda area, seen: box_for(area, seen, shape) is not None
        )
        box = box_for(text, view, shape)
        height = view.frame.size.height
        if shape.full_width and box is not None and box.bottom > 0.62 * height:
            # Suggestions pushed the field down. Lists need room below it to open.
            up = min(box.y - 0.4 * height, text.y - 0.12 * height)
            if up > 0.05 * height:
                self._scroll_page(up)
                view = look(self._settle(), self._ocr)
                moved = best_text(label, list(view.texts))
                places = [place for text in moved if (place := box_for(text.area, view, shape))]
                box = places[0] if len(places) == 1 else None
        if box is None:
            raise NeedsUser(f"“{label}” was found, but not its field.")
        return box, view.frame

    def _find_editor(self, label: str, shape: Shape) -> tuple[Rect, Frame]:
        """An editor can begin so far below its label that both are not in view at once."""
        text, view = self._find_label(label, lambda area, seen: True)
        paper = paper_around(text, view.frame)
        for _ in range(4):
            box = box_for(text, view, shape, paper)
            if box is not None and box.bottom < view.frame.size.height - 4:
                return box, view.frame
            step = view.frame.size.height * (0.25 if box else 0.45)
            before = view.frame
            self._scroll_page(step)
            view = look(self._settle(), self._ocr)
            if not changed_areas(before, view.frame):
                if box is not None:
                    return box, view.frame  # the end of the page, so this is all there is
                break
            text = text.moved(0, -step)  # where the label is now, above the visible part
        raise NeedsUser(f"The editor of “{label}” could not be found.")

    def _find_label(
        self, label: str, fits: Callable[[Rect, PageView], bool]
    ) -> tuple[Rect, PageView]:
        """Look for a label, scrolling if needed, and bring it well into view."""

        def matching(view: PageView) -> list[Rect]:
            texts = best_text(label, [text for text in view.texts if fits(text.area, view)])
            return [text.area for text in texts]

        view, found = self._search_page(label, matching)
        height = view.frame.size.height
        if not 0.08 * height < found.y < 0.55 * height:
            self._scroll_page(found.y - 0.3 * height)
            again: list[Rect] = []
            for _ in range(4):  # a busy computer can draw the page a little later
                view = look(self._settle(), self._ocr)
                again = matching(view)
                if len(again) == 1:
                    break
                self._pause(0.3)
            if len(again) != 1:
                raise NeedsUser(f"“{label}” was found, but not again after scrolling to it.")
            found = again[0]
        return found, view

    def _find_button(self, *names: str) -> tuple[Rect, Frame]:
        def matching(view: PageView) -> list[Rect]:
            small = [box for box in view.boxes if box.height <= 64 and box.width <= 320]
            named = [
                Text(" ".join(t.text for t in _rows(view.frame.crop(box.inset(4)), self._ocr)), box)
                for box in small
            ]
            # A light gray button on a gray page has no outline to see. Then it is only text.
            named += view.texts
            for name in names:
                if found := best_text(name, named):
                    return _without_nested([button.area for button in found])
            return []

        view, box = self._search_page(names[0], matching)
        return box, view.frame

    def _search_page(
        self, name: str, matching: Callable[[PageView], list[Rect]]
    ) -> tuple[PageView, Rect]:
        """Look here, then down to the end, then from the top. New fields may still load."""
        deadline, thorough = self._now() + self._patience, False
        while True:
            view = look(self._settle(), self._ocr)
            for step in (0.0, 0.65, -0.65):
                while True:
                    found = matching(self._read_rest(view) if thorough else view)
                    if len(found) == 1:
                        return view, found[0]
                    if len(found) > 1:
                        raise NeedsUser(f"There are {len(found)} fields called “{name}” in view.")
                    if step == 0:
                        break
                    before = view.frame
                    self._scroll_page(step * before.size.height)
                    view = look(self._settle(), self._ocr)
                    if not changed_areas(before, view.frame):
                        break  # the end of the page
            self._check_obstacle(view)
            if self._now() > deadline and thorough:
                raise NeedsUser(f"“{name}” could not be found on the page.{self._describe(view)}")
            thorough = True  # it takes longer, so only for a name that was not found quickly

    def _read_rest(self, view: PageView) -> PageView:
        """The same view, with the words that were passed over at first."""
        return replace(view, texts=(*view.texts, *unread_texts(view, self._ocr)))

    def _check_obstacle(self, view: PageView) -> None:
        texts = [text.text for text in self._all_texts(view)]
        if reason := self._obstacle(self._surface.address(), texts):
            raise Blocked(reason)

    def _describe(self, view: PageView) -> str:
        """What is on the page instead, such as a notice or a sign-in form."""
        readable = [text.text for text in self._all_texts(view) if len(text.text) >= 8][:3]
        return f" The page shows: {' / '.join(map(_short, readable))}." if readable else ""

    def _all_texts(self, view: PageView) -> list[Text]:
        """Also what stands inside cards and dialogs."""
        texts = list(view.texts)
        for box in view.boxes:
            if box.height > 64:  # not a one-line field
                texts += _rows(view.frame.crop(box.inset(4)), self._ocr)
        return texts

    # --- Acting and waiting -----------------------------------------------

    def _click(
        self, area: Rect, seen: Frame, before_click: Callable[[], None] = lambda: None
    ) -> None:
        """Click a place that was found in the picture `seen`, if it still looks the same."""
        self._checkpoint()
        now = self._surface.capture()
        if any(change.overlap(area.inset(-3)) > 0 for change in changed_areas(seen, now)):
            raise _Moved
        self._point_at(area)
        before_click()
        self._hands.click(*area.center)

    def _scroll_page(self, distance: float) -> None:
        """With the mouse at the edge, so that a list in the page does not scroll instead."""
        self._scroll(distance, 6, self._surface.capture().size.height / 2)

    def _scroll(self, distance: float, x: float, y: float) -> None:
        """Scroll, and wait until it can be seen. At the end of a page, nothing changes.

        On a busy computer the picture can be late. If the page says that there is room, then
        a page that looks the same is not the end of it.
        """
        before = self._surface.capture()
        longest = self._patience if self._surface.can_scroll(distance, x, y) else 0.6
        self._hands.scroll(distance, x, y)
        started = asked = self._now()
        while self._now() - started < longest and not changed_areas(
            before, self._surface.capture()
        ):
            self._pause(0.04)
            if self._now() - asked > 0.3:
                self._surface.redraw()
                asked = self._now()

    def _settle(self) -> Frame:
        """Wait until the page stops changing, and return what it looks like then."""
        deadline = self._now() + self._patience
        if self._hands.touched:
            self._surface.redraw()
        previous = self._surface.capture()
        calm, self._calm = self._calm, None
        if calm and not self._hands.touched and not changed_areas(calm, previous):
            self._check_message()
            return previous  # it was quiet before, and nobody has touched it since
        quiet_since = self._now()
        while self._now() < deadline:
            self._pause(0.07)
            current = self._surface.capture()
            if changed_areas(previous, current):
                quiet_since = self._now()
            elif self._now() - quiet_since >= 0.2:
                self._check_message()
                self._calm, self._hands.touched = current, False
                return current
            previous = current
        raise NeedsUser("The page keeps changing, so the agent cannot read it reliably.")

    def _wait_until_different(self, seen: Frame) -> None:
        self._wait_for(lambda: bool(changed_areas(seen, self._surface.capture())))

    def _wait_for(self, condition: Callable[[], bool]) -> bool:
        deadline = self._now() + self._patience
        while not condition():
            if self._now() > deadline:
                return False
            self._pause(0.05)
        return True

    def _pause(self, seconds: float) -> None:
        self._checkpoint()
        time.sleep(seconds)

    def _now(self) -> float:
        return time.monotonic() - self._waited

    def _checkpoint(self) -> None:
        """Give the outside world a say, and never act while nobody can watch."""
        started = time.monotonic()
        self._outside()
        if not self._surface.is_visible():
            self._on_waiting(True)
            while not self._surface.is_visible():
                self._outside()
                time.sleep(0.2)
            self._on_waiting(False)
        elapsed = time.monotonic() - started
        if elapsed > 0.01:
            self._hands.touched = True  # someone else may have used the page meanwhile
        if elapsed > 0.1:
            self._waited += elapsed

    def _check_message(self) -> None:
        if message := self._surface.page_message():
            raise NeedsUser(f"The page opened a message: “{_short(message)}”.")


def _next_column(changes: Sequence[Rect], menu: Rect, column: Rect, row: Rect) -> Rect | None:
    """Where a choice opened the next list: to the right of the one it was made in."""
    beside = [
        change
        for change in changes
        if change.right > row.right + 60 and change.y < menu.bottom and change.bottom > menu.y
    ]
    new = [change for change in beside if change.right > column.right + 60]
    if not beside:
        return None
    left = column.right if new else max(row.right + 8, min(change.x for change in beside))
    right = max(change.right for change in new or beside)
    bottom = max(menu.bottom, *(change.bottom for change in new or beside))
    return Rect(left, menu.y, right - left, bottom - menu.y)


def _same_size(area: Rect, field: Rect) -> bool:
    """Does a change cover exactly one field, give or take its border?"""
    return (
        abs(area.x - field.x) < 9
        and abs(area.y - field.y) < 9
        and abs(area.width - field.width) < 14
        and abs(area.height - field.height) < 14
    )


def _without_nested(areas: list[Rect]) -> list[Rect]:
    """A button inside a slightly larger outline is still one button."""
    return [
        area
        for area in areas
        if not any(other != area and area.contains(other, 2) for other in areas)
    ]


def _rows(frame: Frame, ocr: OcrEngine) -> list[Text]:
    """The lines of a list or a button, read as one block of text."""
    return ocr.read(frame, Layout.BLOCK)


def _says(words: Sequence[str], wanted: str) -> bool:
    return any(similarity(word, wanted) > 0.8 for word in words)


def _every_word(frame: Frame, ocr: OcrEngine) -> list[str]:
    """What a small box says. A single word is read in every way there is."""
    rows = _rows(frame, ocr)
    rows += unread_texts(PageView(frame, tuple(rows), (), ()), ocr)
    rows += ocr.read(frame, Layout.LINE)
    return " ".join(text.text for text in rows).split()


def _pick(option: str, rows: Sequence[Text]) -> Text | None:
    """The one row that says this option. None if there is no such row, or several."""
    exact = [row for row in rows if option_key(row.text) == option_key(option)]
    found = exact or best_text(option, list(rows))
    return found[0] if len(found) == 1 else None


def _read_image(file: Path) -> np.ndarray | None:
    try:
        data = np.frombuffer(file.read_bytes(), np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def plain_start(text: str, beginning: str) -> bool:
    return similarity(text[: len(beginning)], beginning) > 0.88


def letters_only(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _pairs(values: Mapping[str, str], unit: str) -> str:
    return ", ".join(f"{name.lower()} {value} {unit}" for name, value in values.items())


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _short(text: str) -> str:
    text = " ".join(text.split())
    return f"{text[:60]}…" if len(text) > 60 else text
