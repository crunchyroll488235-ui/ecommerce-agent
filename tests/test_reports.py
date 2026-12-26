"""Reports: nothing invented, nothing dangerous, and the rest can be imported again."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QMessageBox

from app.automation.session import JobStatus, SessionState, Step, StepStatus
from app.data import report_writer
from app.data.report_writer import Table, write
from app.ui import files, history_page
from app.ui.history_page import HistoryPage

S = JobStatus
ROWS = [
    ("Plate", "001", "5", "listed"),
    ("<b>Bowl</b> & plate", "002", "6", "failed"),
    ("Jar", "003", "7", "uncertain"),
    ("Cup", "004", "8", "pending"),
]


@pytest.fixture
def session(session_service, import_service, tmp_path):
    file = tmp_path / "home goods.csv"
    lines = [f"{title},{sku},{price},=1+{sku}" for title, sku, price, _ in ROWS]
    file.write_text("\n".join(["title,sku,price,Shelf", *lines]))
    opened = import_service.open_file(file)
    start = import_service.starting_point(opened.table, "general")
    mapping = {key: item.source for key, item in start.suggestions.items()}
    products = import_service.check(opened, start.profile, mapping)
    plan = session_service.plan(import_service.save(opened, start.profile, mapping, products))
    store = session_service.begin(plan)
    begun = datetime.now(UTC)
    for job, (*_, status) in zip(plan.jobs, ROWS, strict=True):
        job.status, job.attempts = S(status), 2
        job.started, job.ended = begun, begun + timedelta(seconds=40)
        job.detail = "The page crashed." if status == "failed" else ""
        store.save_job(job)
    store.save_step(plan.jobs[1], Step(1, "Open the form", StepStatus.COMPLETED, "loaded"))
    store.save_step(plan.jobs[1], Step(2, "Enter Title", StepStatus.FAILED, "crashed", attempt=2))
    store.finish(SessionState.FINISHED)
    return session_service.sessions.sessions()[0]


def sheet(book, name):
    return [list(row) for row in book[name].iter_rows(values_only=True)]


def test_the_workbook_says_what_happened(session_service, session, tmp_path):
    book = load_workbook(session_service.reports.save(session, tmp_path / "r.xlsx"))
    assert book.sheetnames == ["Summary", "Products", "Problems and your answers", "Not listed"]
    facts = {row[0]: row[1] for row in sheet(book, "Summary")[2:]}
    assert facts["Spreadsheet"] == "home goods.csv" and facts["Result"] == "Finished"
    assert (facts["Products"], facts["Listed"], facts["May be listed"]) == (4, 1, 1)
    assert facts["Seconds per listed product"] == 40
    header, first, *_ = sheet(book, "Products")
    assert header[:6] == ["Row", "Title", "SKU", "Result", "Detail", "Tries"]
    assert first[1:4] == ["Plate", "001", "Listed"]  # the zeros are still there
    assert isinstance(first[6], datetime)
    # Only what is worth telling. Steps that simply worked are left out.
    _, *problems = sheet(book, "Problems and your answers")
    assert [row[2:6] for row in problems] == [[2, "Enter Title", "Failed", "crashed"]]


def test_a_text_is_never_a_formula(session_service, session, tmp_path):
    """In Excel, "=…" could load something from the internet or start a program."""
    book = load_workbook(session_service.reports.save(session, tmp_path / "r.xlsx"))
    for page in book:
        assert all(cell.data_type != "f" for row in page.iter_rows() for cell in row)
    assert sheet(book, "Not listed")[1][3] == "=1+002"


def test_what_is_left_can_be_corrected_and_imported_again(
    session_service, session, import_service, tmp_path
):
    path = session_service.reports.save(session, tmp_path / "r.xlsx")
    opened = import_service.open_file(path, "Not listed")
    assert opened.table.columns[:4] == ("title", "sku", "price", "Shelf")
    # Not the listed one, and above all not the one that may be listed.
    assert [row.values[0] for row in opened.table.rows] == ["<b>Bowl</b> & plate", "Cup"]


def test_the_web_page_shows_titles_as_text(session_service, session, tmp_path):
    page = session_service.reports.save(session, tmp_path / "r.html").read_text(encoding="utf-8")
    assert "&lt;b&gt;Bowl&lt;/b&gt; &amp; plate" in page and "<b>Bowl" not in page
    assert "May be listed" in page and "Not listed</h2>" not in page
    assert "http" not in page  # it loads nothing from anywhere


def test_the_report_outlives_the_spreadsheet(session_service, session, import_service, tmp_path):
    import_service.products.delete_import(session.import_id)
    session = session_service.sessions.sessions()[0]
    book = load_workbook(session_service.reports.save(session, tmp_path / "r.xlsx"))
    assert "Not listed" not in book.sheetnames
    assert sheet(book, "Products")[2][1] == "<b>Bowl</b> & plate"


def test_strange_texts_do_not_break_a_report(tmp_path):
    table = Table("T", ("a", "b"), [["bell \x07", "x" * 40_000], [None, 1.5]])
    write(tmp_path / "r.xlsx", "R", [("Note", "a\nb")], [table])
    rows = sheet(load_workbook(tmp_path / "r.xlsx"), "T")
    assert rows[1][0] == "bell " and len(rows[1][1]) == 32_767 and rows[2] == [None, 1.5]
    write(tmp_path / "r.html", "R", [("Note", "a\nb")], [table])
    assert "a<br>b" in (tmp_path / "r.html").read_text(encoding="utf-8")


def test_a_failure_leaves_the_old_report_and_no_rubbish(tmp_path, monkeypatch):
    path = tmp_path / "r.html"
    path.write_text("the old one")

    def full(draft, *_):
        draft.write_text("half of")
        raise OSError("disk is full")

    monkeypatch.setattr(report_writer, "_write_page", full)
    with pytest.raises(OSError, match="full"):
        write(path, "R", [], [])
    assert [file.name for file in tmp_path.iterdir()] == ["r.html"]
    assert path.read_text() == "the old one"


# --- The button -----------------------------------------------------------


def choose(monkeypatch, path, kind="Excel workbook (*.xlsx)"):
    seen = []

    def dialog(parent, title, suggestion, filters):
        seen.append((Path(suggestion).name, filters))
        return str(path), kind

    monkeypatch.setattr(files.QFileDialog, "getSaveFileName", dialog)
    return seen


def test_the_history_saves_a_report(qtbot, session_service, session, tmp_path, monkeypatch):
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    offered = []
    monkeypatch.setattr(history_page, "offer_to_open", lambda *args: offered.append(args[-1]))
    seen = choose(monkeypatch, tmp_path / "mine", "Web page, for reading and printing (*.html)")
    page.report_button.click()
    qtbot.waitUntil(lambda: bool(offered))
    assert offered == [tmp_path / "mine.html"] and offered[0].is_file()
    assert seen[0][0].startswith("home goods 20") and seen[0][0].endswith(".xlsx")
    assert page.report_button.isEnabled()


def test_a_report_that_is_open_in_excel_is_explained(
    qtbot, session_service, session, tmp_path, monkeypatch
):
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    told = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: told.append(args[-1]))
    choose(monkeypatch, tmp_path / "r.xlsx")

    def locked(*_):
        raise PermissionError("in use")

    monkeypatch.setattr(page._reports, "save", locked)
    page.report_button.click()
    qtbot.waitUntil(lambda: bool(told))
    assert "open in another program" in told[0] and page.report_button.isEnabled()


def test_without_sessions_there_is_nothing_to_report(qtbot, session_service, tmp_path):
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    assert not page.report_button.isEnabled()
