"""Decides whether an action really worked.

There are two witnesses: what can be read on the screen, and what the page says
about the element. Nothing counts as done unless one of them confirms it, and a
page that says something different always wins over a hopeful reading.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass

from app.automation.frame import Rect
from app.automation.ocr_engine import Layout, OcrEngine
from app.automation.surface import BrowserSurface
from app.automation.visual_recognition import find_ink, similarity

CURSOR_BLINK = 0.55  # seconds; cursors are on for half a second, then off


@dataclass(frozen=True)
class Verdict:
    confirmed: bool
    how: str  # for the activity list: what was compared
    by_page: bool = False  # the page itself said so


def _same(one: str, two: str) -> bool:
    return " ".join(one.split()) == " ".join(two.split())


def verify_text(
    surface: BrowserSurface,
    ocr: OcrEngine,
    box: Rect,
    wanted: str,
    *,
    lines: bool = False,
    dropdown: bool = False,
) -> Verdict:
    """Does the field contain this text?"""
    seen = read_box(surface, ocr, box, lines=lines)
    state = surface.state_at(*box.center)
    if dropdown and state is not None and not state.value:
        state = None  # an empty search field says nothing about what was chosen
    if state is None and not _reads_like(seen, wanted):
        # The blinking cursor can touch the last letter. Look again when it is gone.
        time.sleep(CURSOR_BLINK)
        seen = read_box(surface, ocr, box, lines=lines)
    if state is not None:
        if _same(state.value, wanted):
            agrees = _reads_like(seen, wanted)
            how = "read on screen and in the page" if agrees else "read in the page"
            return Verdict(True, how, by_page=True)
        return Verdict(False, f"the field contains “{_short(state.value)}”")
    if _reads_like(seen, wanted):
        return Verdict(True, "read on screen")
    return Verdict(False, f"the screen shows “{_short(seen)}”")


def still_there(text: str, values: Iterable[str]) -> bool:
    """Is a text that was entered earlier still on the page? Its layout may have changed."""
    if isinstance(number := _number(text), float):
        return any(number == _number(value) for value in values)
    return any(_plain(text) == _plain(value) for value in values)


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def _number(text: str) -> float | str:
    """14.50 and $14.5 are the same number. A text that is no number stays a text."""
    found = re.fullmatch(r"[^\w.]{0,3}(\d[\d,]*(?:\.\d+)?)[^\w.]{0,3}", text.strip())
    return float(found[1].replace(",", "")) if found else text


def read_box(surface: BrowserSurface, ocr: OcrEngine, box: Rect, *, lines: bool = False) -> str:
    """The text inside a field, as it can be seen."""
    inside = surface.capture().crop(box.inset(5))
    ink = find_ink(inside)
    if ink is None:
        return ""
    texts = ocr.read(inside.crop(ink), Layout.BLOCK if lines else Layout.LINE)
    return " ".join(text.text for text in texts)


def _reads_like(seen: str, wanted: str) -> bool:
    """OCR may slip on a letter, and a long text is only partly visible."""
    seen, wanted = " ".join(seen.split()), " ".join(wanted.split())
    if not seen:
        return False
    if similarity(seen, wanted) >= 0.9:
        return True
    if len(wanted) <= 30 or len(seen) < 15:
        return False
    # The end is what stays visible in a one-line field after typing.
    parts = (wanted[: len(seen)], wanted[-len(seen) :])
    return any(similarity(seen, part) >= 0.85 for part in parts)


def _short(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return f"{text[:60]}…" if len(text) > 60 else text
