import sqlite3
import threading

import pytest

from app.database.connection import Database, DatabaseError
from app.database.migrations import MIGRATIONS, migrate
from app.database.models import RunOutcome
from app.database.repository import RunRepository, SettingsRepository


def tables(database):
    with database.connect() as conn:
        return {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }


def test_a_new_database_gets_every_table(database):
    assert database.version() == len(MIGRATIONS)
    assert {"app_settings", "app_runs"} <= tables(database)


def test_migrating_twice_changes_nothing_and_makes_no_backup(database, paths):
    SettingsRepository(database).save({"a": "1"})
    migrate(database, paths.backups)
    assert SettingsRepository(database).get("a") == "1"
    assert list(paths.backups.iterdir()) == []


def test_an_upgrade_keeps_data_and_backs_it_up_first(database, paths):
    SettingsRepository(database).save({"a": "1"})
    migrate(database, paths.backups, [*MIGRATIONS, ("CREATE TABLE extra (id INTEGER)",)])

    assert "extra" in tables(database)
    assert SettingsRepository(database).get("a") == "1"
    (backup,) = paths.backups.iterdir()
    assert "extra" not in tables(Database(backup))
    assert SettingsRepository(Database(backup)).get("a") == "1"


def test_a_failing_upgrade_step_is_undone_completely(database, paths):
    broken = ("CREATE TABLE half_done (id INTEGER)", "THIS IS NOT SQL")
    with pytest.raises(DatabaseError, match="could not be upgraded"):
        migrate(database, paths.backups, [*MIGRATIONS, broken])
    assert "half_done" not in tables(database)
    assert database.version() == len(MIGRATIONS)


def test_a_failed_backup_stops_the_upgrade(database, paths):
    paths.backups.rmdir()
    with pytest.raises(DatabaseError, match="backup copy failed"):
        migrate(database, paths.backups, [*MIGRATIONS, ("CREATE TABLE extra (id INTEGER)",)])
    assert "extra" not in tables(database)


def test_a_database_from_a_newer_version_is_refused_and_untouched(database, paths):
    with database.transaction() as conn:
        conn.execute("PRAGMA user_version = 999")
    with pytest.raises(DatabaseError, match="newer version"):
        migrate(database, paths.backups)
    assert database.version() == 999


def test_a_damaged_file_gives_a_clear_error_and_is_untouched(paths):
    paths.database.write_bytes(b"this is not a database" * 100)
    before = paths.database.read_bytes()
    with pytest.raises(DatabaseError, match="could not be read"):
        migrate(Database(paths.database), paths.backups)
    assert paths.database.read_bytes() == before


def test_a_transaction_saves_everything_or_nothing(database):
    with pytest.raises(RuntimeError), database.transaction() as conn:
        conn.execute("INSERT INTO app_settings VALUES ('a', '1', 'now')")
        raise RuntimeError("something failed half way")
    assert SettingsRepository(database).get("a") is None


def test_foreign_keys_are_enforced(database):
    with database.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_many_threads_can_write_at_once(database):
    repository = SettingsRepository(database)
    errors = []

    def write(name):
        try:
            for number in range(10):
                repository.save({f"{name}-{number}": "1"})
        except sqlite3.Error as error:
            errors.append(error)

    threads = [threading.Thread(target=write, args=(name,)) for name in "abcd"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(repository.get_all()) == 40


def test_a_run_that_closed_properly_is_not_reported(database):
    runs = RunRepository(database)
    assert runs.start("one", "0.1", "one.jsonl") is None
    runs.finish("one")
    assert runs.start("two", "0.1", "two.jsonl") is None
    assert [(r.id, r.outcome) for r in runs.recent()] == [
        ("two", RunOutcome.RUNNING),
        ("one", RunOutcome.CLEAN),
    ]


def test_a_run_that_never_finished_is_reported_exactly_once(database):
    runs = RunRepository(database)
    runs.start("one", "0.1", "one.jsonl")
    interrupted = runs.start("two", "0.1", "two.jsonl")
    assert interrupted is not None
    assert (interrupted.id, interrupted.log_file) == ("one", "one.jsonl")
    assert interrupted.outcome is RunOutcome.INTERRUPTED
    runs.finish("two")
    assert runs.start("three", "0.1", "three.jsonl") is None
