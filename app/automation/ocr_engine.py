"""Reads text from pictures with Tesseract, a free program that runs locally."""

from __future__ import annotations

import csv
import hashlib
import io
import os
import shutil
import subprocess
import sys
from collections import OrderedDict
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import IntEnum
from itertools import pairwise
from pathlib import Path

import cv2
import numpy as np

from app.automation.frame import Frame, Pixels, Rect


class OcrError(Exception):
    """Tesseract is missing or did not work, explained for the user."""


class Layout(IntEnum):
    """What the picture contains. The numbers are Tesseract's own."""

    BLOCK = 6
    LINE = 7
    SCATTERED = 11


@dataclass(frozen=True)
class Text:
    text: str
    area: Rect


class OcrEngine:
    # Tesseract reads best when capital letters are about 30 pixels high.
    PARTS = 3  # read at the same time
    ENLARGE_TO = 2.6  # pixels per point
    REMEMBER = 200  # pictures

    def __init__(self, program: str | None = None) -> None:
        found = program or find_tesseract()
        if found is None:
            raise OcrError(
                "Tesseract is not installed, so the agent cannot read the screen. "
                "The README explains how to install it."
            )
        self._program = found
        self._memory: OrderedDict[tuple[bytes, Layout], list[Text]] = OrderedDict()
        self.calls = 0

    def read(self, frame: Frame, layout: Layout) -> list[Text]:
        """The lines of text in a picture, from top to bottom."""
        # Pages often look exactly the same as a moment ago. Never read them twice.
        key = (hashlib.sha1(frame.pixels.tobytes()).digest(), layout)
        if key in self._memory:
            self._memory.move_to_end(key)
            return self._memory[key]
        lines = self._read(frame, layout)
        self._memory[key] = lines
        if len(self._memory) > self.REMEMBER:
            self._memory.popitem(last=False)
        return lines

    def _read(self, frame: Frame, layout: Layout) -> list[Text]:
        if layout is Layout.SCATTERED and len(parts := _cut(frame, self.PARTS)) > 1:
            # Tesseract uses one processor core per picture, so several parts take less time.
            with ThreadPoolExecutor(len(parts)) as pool:
                read = pool.map(lambda part: self._words(part[1], layout), parts)
                words = [
                    Text(word.text, word.area.moved(0, top))
                    for (top, _), found in zip(parts, read, strict=True)
                    for word in found
                ]
        else:
            words = self._words(frame, layout)
        return _join_words(words)

    def _words(self, frame: Frame, layout: Layout) -> list[Text]:
        image, enlarged, border = _prepare(frame, self.ENLARGE_TO)
        ok, png = cv2.imencode(".png", image)
        if not ok:
            raise OcrError("A picture of the screen could not be prepared for reading.")
        table = self._run(png.tobytes(), layout)
        words = []
        for row in csv.DictReader(io.StringIO(table), delimiter="\t", quoting=csv.QUOTE_NONE):
            word = (row.get("text") or "").strip()
            if not word or float(row["conf"]) < 0:
                continue
            left, top, width, height = (
                float(row[name]) for name in ("left", "top", "width", "height")
            )
            area = frame.to_points(
                (left - border) / enlarged,
                (top - border) / enlarged,
                width / enlarged,
                height / enlarged,
            )
            words.append(Text(word, area))
        return words

    def _run(self, png: bytes, layout: Layout) -> str:
        self.calls += 1
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW  # stops a console window from flashing up
        try:
            done = subprocess.run(
                [self._program, "stdin", "stdout", "--psm", str(int(layout)), "tsv"],
                input=png,
                capture_output=True,
                timeout=20,
                check=True,
                creationflags=flags,
                # Several threads per call slow each other down on small pictures.
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise OcrError(f"Tesseract did not work: {error}") from error
        return done.stdout.decode("utf-8", errors="replace")


def _cut(frame: Frame, number: int) -> list[tuple[float, Frame]]:
    """Cut a page into parts of similar height, but never through a line of text.

    Text changes from one row of pixels to the next. Rows that stay the same for a while
    hold nothing, or only the vertical line of a border. Returns each part with its top.
    """
    gray = frame.gray().astype(np.int16)
    height = gray.shape[0]
    if height < 240 * frame.scale:
        return [(0, frame)]
    still = np.abs(np.diff(gray, axis=0)).max(axis=1) < 12
    needed = max(3, round(4 * frame.scale))
    calm = np.convolve(still, np.ones(needed), "same") >= needed
    cuts = [0]
    for part in range(1, number):
        wanted = part * height // number
        near = np.flatnonzero(calm[max(0, wanted - height // 9) : wanted + height // 9])
        if near.size:
            rows = near + max(0, wanted - height // 9)
            cuts.append(int(rows[np.abs(rows - wanted).argmin()]))
    cuts.append(height)
    width = frame.size.width
    return [
        (
            top / frame.scale,
            frame.crop(Rect(0, top / frame.scale, width, (end - top) / frame.scale)),
        )
        for top, end in pairwise(cuts)
        if end > top
    ]


def _prepare(frame: Frame, target: float) -> tuple[Pixels, float, int]:
    """Gray, enlarged, dark text on a light background, with a border around it."""
    gray = frame.gray()
    enlarged = max(1.0, target / frame.scale)
    if enlarged > 1:
        gray = np.asarray(
            cv2.resize(gray, None, fx=enlarged, fy=enlarged, interpolation=cv2.INTER_CUBIC),
            np.uint8,
        )
    if np.median(gray) < 128:  # light text on a dark button
        gray = np.asarray(255 - gray, np.uint8)
    border = 24
    paper = int(np.median(gray))
    framed = cv2.copyMakeBorder(
        gray, border, border, border, border, cv2.BORDER_CONSTANT, value=[paper]
    )
    return np.asarray(framed, np.uint8), enlarged, border


def _join_words(words: Sequence[Text]) -> list[Text]:
    """Put words together into lines, from top to bottom.

    This goes by position. Tesseract's own lines sometimes split "Used - Good" in two,
    or join the labels of two columns.
    """
    lines: list[list[Text]] = []
    for word in sorted(words, key=lambda item: item.area.x):
        for line in lines:
            last = line[-1].area
            height = max(last.height, word.area.height, 9)
            same_row = abs(last.center[1] - word.area.center[1]) < height * 0.5
            if same_row and word.area.x - last.right < height * 1.4:
                line.append(word)
                break
        else:
            lines.append([word])
    return sorted(map(_joined, lines), key=lambda text: (text.area.center[1], text.area.x))


def _joined(words: Sequence[Text]) -> Text:
    left = min(word.area.x for word in words)
    top = min(word.area.y for word in words)
    right = max(word.area.right for word in words)
    bottom = max(word.area.bottom for word in words)
    text = " ".join(word.text for word in words)
    return Text(text, Rect(left, top, right - left, bottom - top))


def find_tesseract() -> str | None:
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    # The Windows installer does not add itself to PATH.
    for variable in ("ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        for subfolder in ("Tesseract-OCR", "Programs/Tesseract-OCR"):
            if base and (Path(base) / subfolder / "tesseract.exe").is_file():
                return str(Path(base) / subfolder / "tesseract.exe")
    return None
