import json
import logging
import os
import time

import pytest

from app.services.logging_service import HIDDEN, LoggingService, hide_secrets, read_log_file

log = logging.getLogger("app.test")


@pytest.fixture
def logs(paths):
    service = LoggingService(paths.logs, "abcdef1234567890")
    service.start()
    yield service
    service.stop()


def test_entries_are_written_as_json_and_read_back_the_same(logs):
    heard = []
    logs.add_listener(heard.append)
    log.info("Uploaded %s", "café.jpg", extra={"context": {"product": "SKU-1", "retry": 2}})

    line = json.loads(logs.file.read_text(encoding="utf-8"))
    assert line["message"] == "Uploaded café.jpg"
    assert line["context"] == {"product": "SKU-1", "retry": 2}
    assert line["level"] == "INFO"
    assert read_log_file(logs.file) == heard


def test_errors_include_the_traceback(logs):
    try:
        raise ValueError("broken")
    except ValueError:
        log.exception("It failed")
    (entry,) = read_log_file(logs.file)
    assert "ValueError: broken" in entry.traceback


def test_detail_level_can_change_while_running(logs):
    log.debug("not written")
    logs.set_detailed(True)
    log.debug("written")
    logs.set_detailed(False)
    log.debug("not written either")
    assert [entry.message for entry in read_log_file(logs.file)] == ["written"]


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2",
        "Password: hunter2",
        'login with "password": "hunter2"',
        "passwd='hunter2 hunter2'",
        "Authorization: Bearer hunter2",
        "https://example.com/?access_token=hunter2",
        "API_KEY = hunter2",
        "Set-Cookie: hunter2",
    ],
)
def test_secrets_in_text_are_hidden(text):
    result = hide_secrets(text)
    assert "hunter2" not in result
    assert HIDDEN in result


def test_secrets_in_nested_context_are_hidden():
    result = hide_secrets(
        {"user": "sam", "login": {"Password": "hunter2"}, "items": [{"session_token": 5}]}
    )
    assert result == {
        "user": "sam",
        "login": {"Password": HIDDEN},
        "items": [{"session_token": HIDDEN}],
    }


def test_secrets_never_reach_the_file_even_through_an_error(logs):
    try:
        raise ValueError("password=hunter2")
    except ValueError:
        log.exception("Sign-in failed, token=hunter2", extra={"context": {"cookie": "hunter2"}})
    assert "hunter2" not in logs.file.read_text(encoding="utf-8")


def test_ordinary_text_is_left_alone():
    text = "Title: Blue mug, price: 12.50"
    assert hide_secrets(text) == text


def test_a_line_cut_short_by_a_crash_is_shown_as_damaged(logs):
    log.info("fine")
    with logs.file.open("a", encoding="utf-8") as stream:
        stream.write('{"time": "2026-01-01T00:0')
    entries = read_log_file(logs.file)
    assert entries[0].message == "fine"
    assert entries[1].message.startswith("Damaged log line: {")


def test_only_the_newest_entries_of_a_huge_file_are_read(logs):
    for number in range(50):
        log.info("entry %s", number)
    assert [e.message for e in read_log_file(logs.file, limit=2)] == ["entry 48", "entry 49"]


def test_old_logs_are_deleted_but_nothing_else(logs):
    def make(name, days_old):
        file = logs.folder / name
        file.write_text("x")
        stamp = time.time() - days_old * 86400
        os.utime(file, (stamp, stamp))
        return file

    old = make("run-old.jsonl", 31)
    recent = make("run-recent.jsonl", 29)
    unrelated = make("my notes.txt", 400)
    os.utime(logs.file, (0, 0))

    assert logs.delete_older_than(30) == 1
    assert not old.exists()
    assert recent.exists() and unrelated.exists() and logs.file.exists()


def test_stop_releases_the_file(paths):
    service = LoggingService(paths.logs, "abcdef1234567890")
    service.start()
    service.stop()
    log.warning("nobody is listening")
    assert service.file.read_text(encoding="utf-8") == ""
