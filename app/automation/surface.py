"""What the agent needs from a browser.

The agent only knows this interface. The embedded browser in `app/ui/browser`
provides it, and tests can provide a simpler one. If a marketplace refuses
embedded browsers, another implementation can take its place.

All positions are in points, measured from the top left of the visible page.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from app.automation.frame import Frame


class Key(Enum):
    ENTER = "enter"
    ESCAPE = "escape"
    BACKSPACE = "backspace"


@dataclass(frozen=True)
class PageState:
    """What the page itself says about one element. Read only, and only for checking.

    The agent finds and operates everything by looking. This second source exists
    because OCR can confuse "0" and "O", which would be a costly mistake in a price.
    """

    value: str
    checked: bool | None = None
    files: tuple[str, ...] = ()
    has_cursor: bool = False  # a text field that receives what is typed right now


class SurfaceClosed(Exception):
    """The browser is gone: the app is closing, or the page has crashed."""


class BrowserSurface(Protocol):
    def is_visible(self) -> bool:
        """Can the user see the browser right now?"""

    def open(self, address: str) -> str:
        """Go to an address and wait until it has loaded. Returns why it did not, or nothing."""

    def address(self) -> str:
        """Where the browser is now."""

    def fit(self, width: int) -> bool:
        """Make a page of this width fit into view, by zooming out a little if needed.

        False if it would become too small to read. 0 means the page adapts by itself.
        """

    def redraw(self) -> None:
        """Ask the page to draw itself once more. It changes nothing on the page."""

    def capture(self) -> Frame:
        """A picture of the visible part of the page."""

    def capture_list(self) -> Frame | None:
        """A picture of an open native dropdown list, which is a window of its own."""

    def click(self, x: float, y: float) -> None: ...

    def click_list(self, x: float, y: float) -> None: ...

    def scroll(self, distance: float, x: float, y: float) -> None:
        """Turn the mouse wheel over a point. A positive distance moves down the page."""

    def can_scroll(self, distance: float, x: float, y: float) -> bool:
        """Does the page say that something at this place can still move that way?"""

    def scroll_list(self, distance: float) -> None: ...

    def type_text(self, text: str) -> None:
        """Type into whatever has the keyboard focus."""

    def press(self, key: Key) -> None: ...

    def select_all(self) -> None:
        """Select the text of the focused field, so that typing replaces it."""

    def offer_files(self, files: Sequence[Path]) -> None:
        """Choose these files the next time the page asks for some."""

    def files_were_taken(self) -> bool:
        """Has the page asked for files since `offer_files`?"""

    def state_at(self, x: float, y: float) -> PageState | None:
        """What the page says about the element at a point, or None if it cannot tell."""

    def values(self) -> list[str]:
        """What all text fields of the page contain, except passwords. Read only."""

    def loads(self) -> int:
        """How many times a page was loaded so far. If it grows, a form is empty again."""

    def asks_for_password(self) -> bool:
        """Is there a password field on the page? Then no picture of it may be kept."""

    def page_message(self) -> str | None:
        """An alert that the page opened since the last call. It is already closed."""
