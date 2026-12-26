"""Opens SQLite connections.

Each operation opens its own short-lived connection. SQLite connections must not
be shared between threads, and opening one takes well under a millisecond, so
this makes the database safe to use from the UI and from background workers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class DatabaseError(Exception):
    """A database problem, described in words the user can act on."""


class DiskFull(sqlite3.OperationalError):
    """Nothing can be stored any more. SQLite's own words for it are hard to understand."""

    def __init__(self) -> None:
        super().__init__("The disk is full. Make some space, then continue.")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A connection for reading. Use `transaction()` to change data."""
        # isolation_level=None: Python never starts transactions behind our back.
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            # Wait for the disk on every commit. Later phases rely on "about to
            # publish" surviving a power cut, to avoid listing something twice.
            conn.execute("PRAGMA synchronous = FULL")
            yield conn
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                raise DiskFull from error
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A connection for writing. Saves everything, or nothing if an error occurs."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:  # when the disk is full, SQLite has undone it already
                    conn.execute("ROLLBACK")
                raise

    def version(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
