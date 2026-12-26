"""SQL queries for listing profiles and remembered dropdown choices."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from app.database.connection import Database
from app.schemas.dropdown_mapper import MatchKey


@dataclass(frozen=True)
class ProfileRow:
    id: str
    definition: str  # JSON of a ListingProfile


@dataclass(frozen=True)
class RememberedMatch:
    key: MatchKey
    shown_value: str  # as the spreadsheet wrote it
    option: str


class ProfileRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[ProfileRow]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, definition FROM listing_profiles ORDER BY name"
            ).fetchall()
        return [ProfileRow(row["id"], row["definition"]) for row in rows]

    def save(self, profile_id: str, name: str, definition: str) -> None:
        """Raises sqlite3.IntegrityError if another profile has this name."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO listing_profiles (id, name, definition, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET name = excluded.name,
                    definition = excluded.definition, updated_at = excluded.updated_at
                """,
                (profile_id, name, definition, datetime.now(UTC).isoformat()),
            )

    def add_starters(
        self, starters: Mapping[str, tuple[str, str]], general_id: str
    ) -> tuple[str, ...]:
        """Add the starter profiles that this installation has not had yet.

        One that the user has deleted does not come back. Work saved before profiles
        existed gets the general one. Returns the ids of the new ones.
        """
        now = datetime.now(UTC).isoformat()
        with self._db.transaction() as conn:
            had = {row["id"] for row in conn.execute("SELECT id FROM added_starters")}
            new = tuple(key for key in starters if key not in had)
            conn.executemany(
                "INSERT OR IGNORE INTO listing_profiles (id, name, definition, updated_at) "
                "VALUES (?, ?, ?, ?)",
                [(key, *starters[key], now) for key in new],
            )
            conn.executemany("INSERT INTO added_starters (id) VALUES (?)", [(key,) for key in new])
            if general_id in new:
                conn.execute(
                    "UPDATE imports SET profile_id = ?, profile = ? WHERE profile IS NULL",
                    (general_id, starters[general_id][1]),
                )
                conn.execute(
                    "UPDATE saved_mappings SET profile_id = ? WHERE profile_id IS NULL",
                    (general_id,),
                )
        return new

    def delete(self, profile_id: str) -> None:
        """Also removes its remembered choices and saved column matches."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM listing_profiles WHERE id = ?", (profile_id,))

    def last_used(self) -> str | None:
        """The profile of the most recent import, if that profile still exists."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT profile_id FROM imports WHERE profile_id IS NOT NULL "
                "ORDER BY imported_at DESC LIMIT 1"
            ).fetchone()
        return None if row is None else str(row["profile_id"])

    # --- Remembered dropdown choices --------------------------------------

    def matches(self, profile_id: str) -> list[RememberedMatch]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM option_matches WHERE profile_id = ? "
                "ORDER BY field_id, parent_value, value",
                (profile_id,),
            ).fetchall()
        return [
            RememberedMatch(
                MatchKey(row["field_id"], row["parent_value"], row["value"]),
                row["shown_value"],
                row["option"],
            )
            for row in rows
        ]

    def remember(self, profile_id: str, matches: Iterable[RememberedMatch]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO option_matches
                    (profile_id, field_id, parent_value, value, shown_value, option)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT DO UPDATE SET shown_value = excluded.shown_value,
                    option = excluded.option
                """,
                [
                    (
                        profile_id,
                        match.key.field_id,
                        match.key.parent_value,
                        match.key.value,
                        match.shown_value,
                        match.option,
                    )
                    for match in matches
                ],
            )

    def forget(self, profile_id: str, key: MatchKey) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM option_matches WHERE profile_id = ? AND field_id = ? "
                "AND parent_value = ? AND value = ?",
                (profile_id, key.field_id, key.parent_value, key.value),
            )
