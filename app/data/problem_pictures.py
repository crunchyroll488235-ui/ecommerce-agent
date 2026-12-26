"""Keeps a picture of the page whenever the agent had a problem.

The words "could not be found" say little without seeing the page. The pictures stay on
this computer, and are deleted together with old log files.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import cv2

from app.automation.frame import Frame

log = logging.getLogger(__name__)


class ProblemPictures:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def save(self, frame: Frame, name: str) -> str:
        """Returns the file name, or nothing if it could not be saved."""
        file = self.folder / f"{name}.png"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            worked, data = cv2.imencode(".png", frame.pixels)
            if not worked:
                return ""
            file.write_bytes(data.tobytes())
        except (OSError, cv2.error) as error:
            # A missing picture must never make a problem worse.
            log.warning("A picture was not saved", extra={"context": {"error": str(error)}})
            return ""
        return file.name

    def delete_older_than(self, days: int) -> None:
        oldest = time.time() - days * 24 * 60 * 60
        for file in self.folder.glob("*.png"):
            try:
                if file.stat().st_mtime < oldest:
                    file.unlink()
            except OSError:
                continue  # it is tried again at the next start
