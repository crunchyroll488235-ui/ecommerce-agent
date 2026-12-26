"""Checks that this computer has what the app needs.

These run real tests (write a file, query the database, start Tesseract). They
can take a moment, so the UI calls them from a background thread.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import cv2
import numpy as np

from app.automation.frame import Frame
from app.automation.ocr_engine import Layout, OcrEngine, OcrError, find_tesseract
from app.config import AppPaths
from app.database.connection import Database

log = logging.getLogger(__name__)

MINIMUM_FREE_BYTES = 500 * 1024 * 1024
TEST_TEXT = "Price 14.50 new"


class CheckStatus(StrEnum):
    OK = "ok"
    PROBLEM = "problem"


@dataclass(frozen=True)
class CheckResult:
    title: str
    status: CheckStatus
    detail: str


def run_checks(paths: AppPaths, database: Database) -> list[CheckResult]:
    results = [
        check_folder(paths.root),
        check_disk_space(paths.root),
        check_database(database),
        check_tesseract(),
    ]
    for result in results:
        level = logging.WARNING if result.status is CheckStatus.PROBLEM else logging.DEBUG
        log.log(
            level,
            "System check: %s",
            result.title,
            extra={"context": {"status": result.status, "detail": result.detail}},
        )
    problems = sum(result.status is CheckStatus.PROBLEM for result in results)
    log.info("System checks finished", extra={"context": {"problems": problems}})
    return results


def check_folder(folder: Path) -> CheckResult:
    title = "Data folder"
    try:
        with tempfile.TemporaryFile(dir=folder) as probe:
            probe.write(b"ok")
    except OSError as error:
        return CheckResult(title, CheckStatus.PROBLEM, f"Cannot save files here: {error}")
    return CheckResult(title, CheckStatus.OK, "Files can be saved")


def check_disk_space(folder: Path) -> CheckResult:
    title = "Disk space"
    try:
        free = shutil.disk_usage(folder).free
    except OSError as error:
        return CheckResult(title, CheckStatus.PROBLEM, f"Could not be measured: {error}")
    detail = f"{free / 1024**3:.1f} GB free"
    if free < MINIMUM_FREE_BYTES:
        return CheckResult(title, CheckStatus.PROBLEM, f"{detail}. Free up at least 0.5 GB")
    return CheckResult(title, CheckStatus.OK, detail)


def check_database(database: Database) -> CheckResult:
    title = "Database"
    try:
        with database.connect() as conn:
            answer = conn.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.Error as error:
        return CheckResult(title, CheckStatus.PROBLEM, f"Could not be read: {error}")
    if answer != "ok":
        return CheckResult(title, CheckStatus.PROBLEM, f"Damaged: {answer}")
    return CheckResult(title, CheckStatus.OK, "Healthy")


def check_tesseract() -> CheckResult:
    title = "Tesseract OCR"
    program = find_tesseract()
    if program is None:
        return CheckResult(
            title,
            CheckStatus.PROBLEM,
            "Not installed. The agent needs it to read the screen. "
            "The README explains how to install it",
        )
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW  # stops a console window from flashing up
    try:
        done = subprocess.run(
            [program, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return CheckResult(title, CheckStatus.PROBLEM, f"Installed, but did not start: {error}")
    # Older versions print this to stderr instead of stdout.
    first_line = (done.stdout or done.stderr).strip().partition("\n")[0]
    version = first_line.replace("tesseract", "Version").strip()
    try:
        seen = _read_test_picture(program)
    except OcrError as error:
        return CheckResult(title, CheckStatus.PROBLEM, f"{version}, but it cannot read: {error}")
    if seen != TEST_TEXT:
        detail = f"{version}, but it read “{seen}” instead of “{TEST_TEXT}” in a test picture"
        return CheckResult(title, CheckStatus.PROBLEM, detail)
    return CheckResult(title, CheckStatus.OK, f"{version}, reads correctly")


def _read_test_picture(program: str) -> str:
    """A version number does not prove that the files for English are there and work."""
    picture = np.full((60, 360, 3), 255, np.uint8)
    font, dark, smooth = cv2.FONT_HERSHEY_SIMPLEX, (30, 30, 30), cv2.LINE_AA
    cv2.putText(picture, TEST_TEXT, (14, 40), font, 1.0, dark, 2, smooth)
    found = OcrEngine(program).read(Frame(picture, 2.0), Layout.LINE)
    return " ".join(text.text for text in found)
