"""Starts the real app as its own program, the way a user would."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
PATIENCE = 30  # seconds; normally about one is enough


@pytest.fixture
def start(tmp_path):
    started = []

    def _start(data_dir=tmp_path):
        process = subprocess.Popen(
            [sys.executable, "-m", "app", "--data-dir", str(data_dir)],
            cwd=PROJECT,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            stderr=subprocess.PIPE,
            text=True,
        )
        started.append(process)
        return process

    yield _start
    for process in started:
        if process.poll() is None:
            process.kill()
        process.communicate()


def messages(data_dir):
    lines = []
    for file in sorted((data_dir / "logs").glob("run-*.jsonl"), key=lambda f: f.stat().st_mtime):
        lines += [json.loads(line)["message"] for line in file.read_text("utf-8").splitlines()]
    return lines


def wait_until_ready(data_dir, times=1):
    deadline = time.monotonic() + PATIENCE
    while time.monotonic() < deadline:
        if messages(data_dir).count("System checks finished") >= times:
            return
        time.sleep(0.05)
    raise AssertionError(f"The app did not become ready. Log: {messages(data_dir)}")


def refusal(process):
    """What the app prints when it will not start. Empty if it starts after all."""
    deadline = threading.Timer(10, process.kill)  # otherwise readline could wait forever
    deadline.start()
    try:
        return process.stderr.readline()
    finally:
        deadline.cancel()


def outcomes(data_dir):
    with closing(sqlite3.connect(data_dir / "listing-agent.db")) as conn:
        return [row[0] for row in conn.execute("SELECT outcome FROM app_runs ORDER BY started_at")]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send this signal politely")
@pytest.mark.parametrize("how", ["SIGINT", "SIGTERM"])
def test_ctrl_c_or_shutdown_closes_cleanly(start, tmp_path, how):
    process = start()
    wait_until_ready(tmp_path)
    process.send_signal(getattr(signal, how))
    assert process.wait(PATIENCE) == 0
    assert outcomes(tmp_path) == ["clean"]
    assert messages(tmp_path)[-1] == "App closed"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send this signal politely")
def test_ctrl_c_during_the_start_closes_cleanly_too(start, tmp_path):
    process = start()
    deadline = time.monotonic() + PATIENCE
    while "App started" not in messages(tmp_path) and time.monotonic() < deadline:
        time.sleep(0.005)
    process.send_signal(signal.SIGINT)
    assert process.wait(PATIENCE) == 0
    assert outcomes(tmp_path) == ["clean"]


def test_a_killed_app_starts_again_and_reports_it(start, tmp_path):
    first = start()
    wait_until_ready(tmp_path)
    first.kill()
    first.wait(PATIENCE)
    assert outcomes(tmp_path) == ["running"]

    start()
    wait_until_ready(tmp_path, times=2)
    assert outcomes(tmp_path) == ["interrupted", "running"]
    assert "The previous run did not close properly" in messages(tmp_path)


def test_a_second_copy_is_refused(start, tmp_path):
    first = start()
    wait_until_ready(tmp_path)
    second = start()
    assert "already open" in refusal(second)
    assert first.poll() is None
    assert outcomes(tmp_path) == ["running"]


def test_a_damaged_database_is_explained_and_left_alone(start, tmp_path):
    file = tmp_path / "listing-agent.db"
    file.write_bytes(b"not a database" * 100)
    before = file.read_bytes()
    assert "could not be read" in refusal(start())
    assert file.read_bytes() == before


def test_an_impossible_data_folder_is_explained(start, tmp_path):
    blocker = tmp_path / "a file, not a folder"
    blocker.touch()
    assert "could not be created" in refusal(start(blocker))
