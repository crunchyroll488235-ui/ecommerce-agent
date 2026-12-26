import subprocess
from types import SimpleNamespace

from app.automation import ocr_engine
from app.database.connection import Database
from app.services import diagnostics_service as diagnostics
from app.services.diagnostics_service import CheckStatus


def test_a_healthy_setup_has_no_problems(paths, database):
    results = diagnostics.run_checks(paths, database)
    assert [r.title for r in results] == ["Data folder", "Disk space", "Database", "Tesseract OCR"]
    assert [r for r in results[:3] if r.status is not CheckStatus.OK] == []
    assert list(paths.root.glob("tmp*")) == []  # the write test cleans up


def test_a_missing_folder_is_a_problem(paths):
    result = diagnostics.check_folder(paths.root / "missing")
    assert result.status is CheckStatus.PROBLEM


def test_low_disk_space_is_a_problem(paths, monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "disk_usage", lambda _: SimpleNamespace(free=10**6))
    assert diagnostics.check_disk_space(paths.root).status is CheckStatus.PROBLEM


def test_a_damaged_database_is_a_problem(paths):
    paths.database.write_bytes(b"not a database" * 100)
    assert diagnostics.check_database(Database(paths.database)).status is CheckStatus.PROBLEM


def test_missing_tesseract_is_a_problem(monkeypatch):
    monkeypatch.setattr(diagnostics, "find_tesseract", lambda: None)
    result = diagnostics.check_tesseract()
    assert result.status is CheckStatus.PROBLEM
    assert "Not installed" in result.detail


def test_tesseract_that_will_not_start_is_a_problem(monkeypatch):
    def fail(*_, **__):
        raise subprocess.TimeoutExpired("tesseract", 10)

    monkeypatch.setattr(diagnostics, "find_tesseract", lambda: "/somewhere/tesseract")
    monkeypatch.setattr(diagnostics.subprocess, "run", fail)
    assert diagnostics.check_tesseract().status is CheckStatus.PROBLEM


def test_tesseract_is_found_in_the_windows_install_folder(monkeypatch, tmp_path):
    program = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    program.parent.mkdir()
    program.touch()
    monkeypatch.setattr(ocr_engine.shutil, "which", lambda _: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert ocr_engine.find_tesseract() == str(program)
