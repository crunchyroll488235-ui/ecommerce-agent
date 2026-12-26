"""The support file, and checks that really try something."""

import json
import zipfile
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox
from test_ui import old_run

from app.automation.ocr_engine import OcrEngine, Text, find_tesseract
from app.automation.session import Job, JobStatus
from app.services import diagnostics_service as diagnostics
from app.services import support_service
from app.services.diagnostics_service import CheckResult, CheckStatus
from app.services.settings_service import AppSettings
from app.services.support_service import SupportService
from app.ui import files, logs_page

needs_tesseract = pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is missing")


@pytest.fixture
def packed(database, paths, session_service, tmp_path, monkeypatch):
    """The names and texts in a support file of a computer that has seen some use."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "Users" / "Kim Example")
    for number in range(1, 8):
        line = {"message": "Opened", "context": {"file": str(Path.home() / f"{number}.xlsx")}}
        (paths.logs / f"run-2026122{number}.jsonl").write_text(json.dumps(line) + "\n")
    job = Job("j", None, 2, "Secret new product", {}, tmp_path, JobStatus.PENDING)
    session_service.sessions.create(
        [job],
        import_id=None,
        source_name="Secret plans.xlsx",
        profile_name="P",
        target_name="Practice shop",
        is_practice=True,
    )
    settings = AppSettings(tiktok_form_address="https://seller-us.tiktok.com/x?shop=77")
    checks = [CheckResult("Disk space", CheckStatus.OK, "9 GB free")]
    file = SupportService(database, paths.logs).save(
        tmp_path / "s.zip", settings, checks, {"Screen 1": "1920 x 1080 at 125%"}
    )
    with zipfile.ZipFile(file) as archive:
        assert archive.testzip() is None
        return {name: archive.read(name).decode() for name in archive.namelist()}


def test_a_support_file_has_what_helps(packed):
    assert list(packed)[:3] == ["computer.txt", "settings.json", "sessions.json"]
    assert "Screen 1: 1920 x 1080 at 125%" in packed["computer.txt"]
    assert "Disk space: ok, 9 GB free" in packed["computer.txt"]
    (session,) = json.loads(packed["sessions.json"])
    assert session["products"] == {"pending": 1} and session["place"] == "Practice shop"
    # The last five runs, not everything since the beginning.
    assert [name for name in packed if name.startswith("logs/")] == [
        f"logs/run-2026122{number}.jsonl" for number in range(3, 8)
    ]


def test_a_support_file_leaves_out_what_is_private(packed):
    everything = "\n".join(packed.values())
    assert "Kim Example" not in everything and "~" in packed["logs/run-20261227.jsonl"]
    assert "Secret" not in everything
    assert "shop=77" not in everything


def test_windows_paths_are_recognised_inside_logs(monkeypatch):
    monkeypatch.setattr(support_service.Path, "home", lambda: r"C:\Users\Kim")
    text = json.dumps({"file": r"C:\Users\Kim\a.xlsx"}) + r" C:\Users\Kim\b.xlsx"
    assert "Kim" not in support_service._without_home(text)


def test_the_logs_screen_saves_it_and_says_what_is_in_it(build, tmp_path, monkeypatch, qtbot):
    window, file, told = build(runs=[old_run()]).window, tmp_path / "s.zip", []
    monkeypatch.setattr(files.QFileDialog, "getSaveFileName", lambda *_: (str(file), ""))
    monkeypatch.setattr(logs_page, "offer_to_open", lambda *args: told.append(args[1:]))
    window.logs.support_button.click()
    qtbot.waitUntil(lambda: bool(told))
    assert told[0][1] == file and "Nothing was sent" in told[0][2]
    with zipfile.ZipFile(file) as archive:
        text = archive.read("computer.txt").decode()
    assert "Browser: Chromium" in text and "Screen 1:" in text
    assert window.logs.support_button.isEnabled()


def test_a_support_file_that_cannot_be_saved_is_explained(build, tmp_path, monkeypatch, qtbot):
    window, told = build().window, []
    place = tmp_path / "missing folder" / "s.zip"
    monkeypatch.setattr(files.QFileDialog, "getSaveFileName", lambda *_: (str(place), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: told.append(args[-1]))
    window.logs.support_button.click()
    qtbot.waitUntil(lambda: bool(told))
    assert "could not be written" in told[0]


# --- Reading a test picture -----------------------------------------------


@needs_tesseract
def test_the_check_really_reads_a_picture():
    result = diagnostics.check_tesseract()
    assert result.status is CheckStatus.OK and "reads correctly" in result.detail


@needs_tesseract
def test_reading_wrongly_is_a_problem(monkeypatch):
    def misread(self, frame, layout):
        return [Text("Pnce", None)]

    monkeypatch.setattr(OcrEngine, "read", misread)
    result = diagnostics.check_tesseract()
    assert result.status is CheckStatus.PROBLEM and "“Pnce”" in result.detail


@needs_tesseract
def test_missing_language_files_are_a_problem(monkeypatch):
    """The program starts and tells its version, but cannot read a word."""
    monkeypatch.setenv("TESSDATA_PREFIX", "/nowhere")
    result = diagnostics.check_tesseract()
    assert result.status is CheckStatus.PROBLEM and "cannot read" in result.detail
