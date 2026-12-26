"""Gets the photos and files of a product ready for uploading.

Local files are checked, links are downloaded once and kept. The agent never uploads
anything that is missing, broken, or not what it claims to be.
"""

from __future__ import annotations

import hashlib
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

import cv2
import numpy as np

LARGEST = 30 * 1024 * 1024  # bytes
SECONDS = 20

_ENDINGS = {
    b"\xff\xd8\xff": ".jpg",
    b"\x89PNG": ".png",
    b"GIF8": ".gif",
    b"BM": ".bmp",
    b"%PDF": ".pdf",
}


class FileProblem(Exception):
    """A photo or file cannot be used, explained for the user."""


@dataclass(frozen=True)
class PhotoRules:
    """What a marketplace accepts."""

    most: int
    smallest_side: int  # pixels
    largest_mb: int
    endings: tuple[str, ...]


class FileManager:
    def __init__(self, folder: Path) -> None:
        """`folder` keeps downloads, so that each link is fetched only once."""
        self._folder = folder

    def prepare(
        self,
        items: Sequence[str],
        beside: Path,
        *,
        pictures: bool,
        rules: PhotoRules | None = None,
        checkpoint: Callable[[], None] = lambda: None,
    ) -> list[Path]:
        """`beside` is the folder of the spreadsheet. `pictures` have to be readable images."""
        ready: list[Path] = []
        if pictures and rules and len(items) > rules.most:
            raise FileProblem(f"There are {len(items)} photos. At most {rules.most} are allowed.")
        for number, item in enumerate(items, start=1):
            checkpoint()
            file = self._download(item, number) if "://" in item else _local(item, beside, number)
            if pictures and not is_picture(file):
                raise FileProblem(f"Photo {number} is damaged or not a picture: “{item}”.")
            if pictures and rules:
                _check_photo(file, item, number, rules)
            ready.append(file)
        return ready

    def _download(self, address: str, number: int) -> Path:
        key = hashlib.sha256(address.encode()).hexdigest()[:24]
        for known in self._folder.glob(f"{key}.*"):
            return known
        if urlsplit(address).scheme.lower() not in ("http", "https"):
            raise FileProblem(f"File {number} has a link that cannot be downloaded: “{address}”.")
        request = urllib.request.Request(address, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=SECONDS) as answer:
                content = answer.read(LARGEST + 1)
        except urllib.error.HTTPError as error:
            raise FileProblem(
                f"File {number} could not be downloaded. The website answered “{error.code} "
                f"{error.reason}”: “{address}”."
            ) from error
        except (OSError, ValueError) as error:
            raise FileProblem(f"File {number} could not be downloaded: “{address}”.") from error
        if not content:
            raise FileProblem(f"File {number} is empty: “{address}”.")
        if len(content) > LARGEST:
            raise FileProblem(f"File {number} is larger than 30 MB: “{address}”.")
        # Save under a new name first. A half-written file must never look finished.
        self._folder.mkdir(parents=True, exist_ok=True)
        unfinished = self._folder / f"{key}-part"
        unfinished.write_bytes(content)
        return unfinished.replace(self._folder / f"{key}{_ending(content, address)}")


def _check_photo(file: Path, item: str, number: int, rules: PhotoRules) -> None:
    problem = ""
    if file.suffix.lower() not in rules.endings:
        problem = f"has the format {file.suffix or 'unknown'}. Allowed: {', '.join(rules.endings)}"
    elif file.stat().st_size > rules.largest_mb * 1024 * 1024:
        problem = f"is larger than {rules.largest_mb} MB"
    else:
        picture = cv2.imdecode(np.frombuffer(file.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        height, width = picture.shape[:2] if picture is not None else (0, 0)
        if min(height, width) < rules.smallest_side:
            side = rules.smallest_side
            problem = f"is {width} by {height} pixels. It needs at least {side} by {side}"
    if problem:
        raise FileProblem(f"Photo {number} {problem}: “{item}”.")


def _local(item: str, beside: Path, number: int) -> Path:
    for candidate in (beside / item, beside / PureWindowsPath(item).as_posix()):
        try:
            if candidate.is_file():
                return candidate.resolve()
        except (OSError, ValueError):
            continue
    raise FileProblem(f"File {number} was not found on this computer: “{item}”.")


def _ending(content: bytes, address: str) -> str:
    """Trust the content more than the address: many links end in nothing useful."""
    for start, ending in _ENDINGS.items():
        if content.startswith(start):
            return ending
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    ending = Path(urlsplit(address).path).suffix.lower()
    return ending if 2 <= len(ending) <= 5 else ".bin"


def is_picture(file: Path) -> bool:
    try:
        data = np.frombuffer(file.read_bytes(), np.uint8)
    except OSError:
        return False
    return data.size > 0 and cv2.imdecode(data, cv2.IMREAD_REDUCED_GRAYSCALE_4) is not None
