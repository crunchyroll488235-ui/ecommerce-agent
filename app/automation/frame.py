"""Pictures of the screen, and places in them.

Screens have different densities: at 150 %, one "point" is 1.5 pixels. Everything
in the agent uses points, the same unit that mouse clicks use. `Frame` is the only
place that converts, so a click can never land in the wrong unit.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from numpy.typing import NDArray

Pixels = NDArray[np.uint8]


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.width / 2, self.y + self.height / 2

    def contains(self, other: Rect, slack: float = 1) -> bool:
        return (
            other.x >= self.x - slack
            and other.y >= self.y - slack
            and other.right <= self.right + slack
            and other.bottom <= self.bottom + slack
        )

    def overlap(self, other: Rect) -> float:
        """The shared area, as a part of the smaller of the two."""
        width = min(self.right, other.right) - max(self.x, other.x)
        height = min(self.bottom, other.bottom) - max(self.y, other.y)
        smaller = min(self.width * self.height, other.width * other.height)
        return max(width, 0) * max(height, 0) / smaller if smaller else 0

    def inset(self, by: float) -> Rect:
        return Rect(self.x + by, self.y + by, self.width - 2 * by, self.height - 2 * by)

    def moved(self, dx: float, dy: float) -> Rect:
        return Rect(self.x + dx, self.y + dy, self.width, self.height)


@dataclass(frozen=True, eq=False)
class Frame:
    pixels: Pixels  # height x width x 3, in OpenCV's blue-green-red order
    scale: float  # pixels per point

    @property
    def size(self) -> Rect:
        height, width = self.pixels.shape[:2]
        return Rect(0, 0, width / self.scale, height / self.scale)

    def crop(self, area: Rect) -> Frame:
        height, width = self.pixels.shape[:2]
        left, top = (max(0, round(value * self.scale)) for value in (area.x, area.y))
        right = min(width, max(left + 1, round(area.right * self.scale)))
        bottom = min(height, max(top + 1, round(area.bottom * self.scale)))
        return Frame(self.pixels[top:bottom, left:right], self.scale)

    def to_points(self, x: float, y: float, width: float, height: float) -> Rect:
        return Rect(x / self.scale, y / self.scale, width / self.scale, height / self.scale)

    def gray(self) -> Pixels:
        return np.asarray(cv2.cvtColor(self.pixels, cv2.COLOR_BGR2GRAY), np.uint8)


def changed_areas(before: Frame, after: Frame) -> list[Rect]:
    """Where two pictures of the same view differ, largest first.

    A blinking text cursor is ignored: it is not a change that means anything.
    """
    if before.pixels.shape != after.pixels.shape:
        return [after.size]
    if np.array_equal(before.pixels, after.pixels):  # the usual case, and much faster
        return []
    difference = cv2.absdiff(before.pixels, after.pixels).max(axis=2)
    mask = np.asarray(difference > 12, np.uint8)
    if not mask.any():
        return []
    # Join parts that are close together, so that a changed word is one area.
    reach = max(3, round(6 * after.scale))
    mask = np.asarray(cv2.dilate(mask, np.ones((reach, reach), np.uint8)), np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    areas = []
    for left, top, width, height, _ in stats[1:count]:
        area = after.to_points(left, top, width, height)
        margin = reach / after.scale
        is_cursor = area.width - margin <= 3 and area.height - margin <= 32
        if not is_cursor:
            areas.append(area)
    return sorted(areas, key=lambda area: area.width * area.height, reverse=True)
