"""Creates and upgrades the database tables.

A migration is one numbered step that changes the table layout. SQLite stores the
number of the last step it has seen (`user_version`), so at startup we only run
the steps that are missing. To change the layout, add a new step at the end.
Never edit an old one: it has already run on people's computers.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.database.connection import Database, DatabaseError

log = logging.getLogger(__name__)

# One tuple of SQL statements per step. The first tuple is version 1.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """
        CREATE TABLE app_settings (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,          -- stored as JSON
            updated_at TEXT NOT NULL
        ) STRICT
        """,
        """
        CREATE TABLE app_runs (
            id          TEXT PRIMARY KEY,
            app_version TEXT NOT NULL,
            started_at  TEXT NOT NULL,
            ended_at    TEXT,
            outcome     TEXT NOT NULL CHECK (outcome IN ('running', 'clean', 'interrupted')),
            log_file    TEXT NOT NULL
        ) STRICT
        """,
        "CREATE INDEX app_runs_started_at ON app_runs (started_at)",
    ),
    (
        """
        CREATE TABLE saved_mappings (
            id           INTEGER PRIMARY KEY,
            name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
            columns      TEXT NOT NULL,        -- JSON list: the file's column names
            sources      TEXT NOT NULL,        -- JSON: listing field -> where its value comes from
            last_used_at TEXT NOT NULL
        ) STRICT
        """,
        """
        CREATE TABLE imports (
            id          TEXT PRIMARY KEY,
            file_path   TEXT NOT NULL,
            file_hash   TEXT NOT NULL,
            sheet       TEXT NOT NULL,         -- empty for CSV files
            header_row  INTEGER NOT NULL,      -- 0 if the file has no column names
            columns     TEXT NOT NULL,         -- JSON list
            sources     TEXT NOT NULL,         -- JSON, as in saved_mappings
            imported_at TEXT NOT NULL
        ) STRICT
        """,
        "CREATE INDEX imports_file_hash ON imports (file_hash)",
        """
        CREATE TABLE products (
            id         TEXT PRIMARY KEY,       -- never reused, so a listing can always be traced
            import_id  TEXT NOT NULL REFERENCES imports (id) ON DELETE CASCADE,
            source_row INTEGER NOT NULL,       -- the row number in the spreadsheet
            original   TEXT NOT NULL,          -- JSON list: the untouched cells, as in columns
            fields     TEXT NOT NULL,          -- JSON: listing field -> cleaned value
            issues     TEXT NOT NULL,          -- JSON list
            is_held    INTEGER NOT NULL CHECK (is_held IN (0, 1)),
            is_skipped INTEGER NOT NULL DEFAULT 0 CHECK (is_skipped IN (0, 1)),
            title      TEXT GENERATED ALWAYS AS (json_extract(fields, '$.title')) VIRTUAL,
            sku        TEXT GENERATED ALWAYS AS (json_extract(fields, '$.sku')) VIRTUAL,
            UNIQUE (import_id, source_row)
        ) STRICT
        """,
    ),
    (
        """
        CREATE TABLE listing_profiles (
            id         TEXT PRIMARY KEY,
            name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
            definition TEXT NOT NULL,          -- JSON, see app/schemas/listing_schema.py
            updated_at TEXT NOT NULL
        ) STRICT
        """,
        """
        CREATE TABLE option_matches (          -- "Brand New" in a file means the option "New"
            profile_id   TEXT NOT NULL REFERENCES listing_profiles (id) ON DELETE CASCADE,
            field_id     TEXT NOT NULL,
            parent_value TEXT NOT NULL,        -- empty unless the options depend on another field
            value        TEXT NOT NULL,        -- simplified, for comparing
            shown_value  TEXT NOT NULL,        -- as written in the spreadsheet
            option       TEXT NOT NULL,
            PRIMARY KEY (profile_id, field_id, parent_value, value)
        ) STRICT
        """,
        """
        ALTER TABLE saved_mappings ADD COLUMN
            profile_id TEXT REFERENCES listing_profiles (id) ON DELETE CASCADE
        """,
        """
        ALTER TABLE imports ADD COLUMN
            profile_id TEXT REFERENCES listing_profiles (id) ON DELETE SET NULL
        """,
        # A copy of the profile as it was when the products were checked.
        "ALTER TABLE imports ADD COLUMN profile TEXT",
        # Remember "List it anyway" separately, so that checking again respects it.
        """
        ALTER TABLE products ADD COLUMN
            is_released INTEGER NOT NULL DEFAULT 0 CHECK (is_released IN (0, 1))
        """,
        """
        UPDATE products SET is_released = 1
        WHERE NOT is_held AND issues LIKE '%"severity":"error"%'
        """,
    ),
    (
        """
        CREATE TABLE automation_sessions (
            id           TEXT PRIMARY KEY,
            import_id    TEXT REFERENCES imports (id) ON DELETE SET NULL,
            source_name  TEXT NOT NULL,        -- copied, so that history outlives the import
            profile_name TEXT NOT NULL,
            target_name  TEXT NOT NULL,        -- where the products were listed
            is_practice  INTEGER NOT NULL CHECK (is_practice IN (0, 1)),
            state        TEXT NOT NULL
                CHECK (state IN ('running', 'finished', 'stopped', 'interrupted')),
            started_at   TEXT NOT NULL,
            ended_at     TEXT
        ) STRICT
        """,
        """
        CREATE TABLE listing_jobs (
            id         TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES automation_sessions (id) ON DELETE CASCADE,
            product_id TEXT REFERENCES products (id) ON DELETE SET NULL,
            position   INTEGER NOT NULL,
            source_row INTEGER NOT NULL,
            title      TEXT NOT NULL,
            status     TEXT NOT NULL CHECK (status IN (
                'pending', 'working', 'submitting', 'listed', 'attention', 'failed', 'skipped',
                'uncertain')),
            detail     TEXT NOT NULL DEFAULT '',
            attempts   INTEGER NOT NULL DEFAULT 0,
            started_at TEXT,
            ended_at   TEXT
        ) STRICT
        """,
        "CREATE INDEX listing_jobs_session ON listing_jobs (session_id, position)",
        "CREATE INDEX listing_jobs_product ON listing_jobs (product_id)",
        """
        CREATE TABLE action_logs (
            id      INTEGER PRIMARY KEY,
            job_id  TEXT NOT NULL REFERENCES listing_jobs (id) ON DELETE CASCADE,
            number  INTEGER NOT NULL,
            action  TEXT NOT NULL,
            status  TEXT NOT NULL,
            detail  TEXT NOT NULL,
            at      TEXT NOT NULL
        ) STRICT
        """,
        "CREATE INDEX action_logs_job ON action_logs (job_id, number)",
    ),
    (
        # What a product is recognised by when it comes back in another import or session.
        # Empty for sessions before this version, and after "Allow listing again".
        "ALTER TABLE listing_jobs ADD COLUMN identity TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX listing_jobs_identity ON listing_jobs (identity)",
        # Which starter profiles were handed out, so that a new version can add new ones
        # without bringing back those that the user has deleted.
        "CREATE TABLE added_starters (id TEXT PRIMARY KEY) STRICT",
        """
        INSERT INTO added_starters (id)
        SELECT value FROM json_each('["general", "clothing", "electronics", "home"]')
        WHERE EXISTS (SELECT 1 FROM listing_profiles)
        """,
    ),
    (
        # Steps are now stored while they happen, so that a crash cannot erase them.
        "ALTER TABLE action_logs ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE action_logs ADD COLUMN picture TEXT NOT NULL DEFAULT ''",
        "DROP INDEX action_logs_job",
        "CREATE UNIQUE INDEX action_logs_job ON action_logs (job_id, number)",
    ),
)


def migrate(
    database: Database,
    backups_dir: Path,
    migrations: Sequence[Sequence[str]] = MIGRATIONS,
) -> None:
    """Bring the database up to date, taking a backup before changing existing data."""
    try:
        current = database.version()
    except sqlite3.Error as error:
        raise DatabaseError(
            f"The database file could not be read ({error}).\n\n{database.path}\n\n"
            f"Nothing was changed. If you have a backup, it is in:\n{backups_dir}"
        ) from error

    latest = len(migrations)
    if current > latest:
        raise DatabaseError(
            "This database was created by a newer version of the app "
            f"(layout {current}, this version understands up to {latest}).\n\n"
            "Nothing was changed. Update the app to open it."
        )
    if current == latest:
        return

    if current > 0:
        try:
            backup = back_up(database, backups_dir, f"layout-{current}")
        except (sqlite3.Error, OSError) as error:
            raise DatabaseError(
                f"The database needs an upgrade, but the backup copy failed ({error}).\n\n"
                "The upgrade was not started and nothing was changed."
            ) from error
        log.info("Backed up the database before upgrading it", extra={"context": {"file": backup}})

    for version, statements in enumerate(migrations[current:], start=current + 1):
        try:
            with database.transaction() as conn:
                for statement in statements:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version}")
        except sqlite3.Error as error:
            raise DatabaseError(
                f"The database could not be upgraded to layout {version} ({error}).\n\n"
                "That step was undone. Your data is unchanged by it."
            ) from error
        level = logging.INFO if current else logging.DEBUG  # a new one is worth one line only
        log.log(level, "Database layout updated", extra={"context": {"version": version}})
    if current == 0:
        log.info("Database created", extra={"context": {"version": latest}})


def back_up(database: Database, folder: Path, label: str) -> str:
    """A complete copy, also while the app is running. Raises sqlite3.Error."""
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    target = folder / f"{label}-{stamp}.db"
    with database.connect() as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    return target.name
