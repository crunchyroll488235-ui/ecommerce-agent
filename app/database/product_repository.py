"""SQL queries for spreadsheets, products and saved column matches."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.database.connection import Database
from app.database.models import ImportRecord, ProductRecord, ProductStatus, SavedMapping

_STATUS = """CASE WHEN products.is_skipped THEN 'skipped'
                 WHEN products.is_held THEN 'held' ELSE 'ready' END"""


class ProductRepository:
    """Imported spreadsheets and their products, in spreadsheet order."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def add_import(self, record: ImportRecord, products: Iterable[ProductRecord]) -> None:
        """Save a spreadsheet with all its products, or nothing at all."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO imports (id, file_path, file_hash, sheet, header_row, columns,
                                     sources, profile_id, profile, imported_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.file_path,
                    record.file_hash,
                    record.sheet,
                    record.header_row,
                    _json(record.columns),
                    record.sources,
                    record.profile_id,
                    record.profile,
                    record.imported_at.isoformat(),
                ),
            )
            conn.executemany(
                """
                INSERT INTO products
                    (id, import_id, source_row, original, fields, issues, is_held)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        product.id,
                        record.id,
                        product.source_row,
                        _json(product.original),
                        _json(product.fields),
                        product.issues,
                        product.status is ProductStatus.HELD,
                    )
                    for product in products
                ),
            )

    def imports(self) -> list[ImportRecord]:
        """Newest first, each with its number of products per status."""
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM imports ORDER BY imported_at DESC").fetchall()
            counts: dict[str, dict[ProductStatus, int]] = {
                row["id"]: dict.fromkeys(ProductStatus, 0) for row in rows
            }
            for row in conn.execute(
                f"SELECT import_id, {_STATUS} AS status, count(*) AS number "
                "FROM products GROUP BY import_id, status"
            ):
                counts[row["import_id"]][ProductStatus(row["status"])] = row["number"]
        return [_to_import(row, counts[row["id"]]) for row in rows]

    def last_import_of(self, file_hash: str, sheet: str) -> datetime | None:
        """When this exact file and sheet was last imported, if it was."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT max(imported_at) FROM imports WHERE file_hash = ? AND sheet = ?",
                (file_hash, sheet),
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row[0] else None

    def delete_import(self, import_id: str) -> None:
        """Remove a spreadsheet and its products from the app. The file itself is not touched."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))

    def products(self, import_id: str | None = None) -> list[ProductRecord]:
        """Products in the order they will be listed: by import, then by spreadsheet row."""
        where = "WHERE import_id = ?" if import_id else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT products.*, {_STATUS} AS status FROM products "
                f"JOIN imports ON imports.id = import_id {where} "
                "ORDER BY imports.imported_at, imports.id, source_row",
                (import_id,) if import_id else (),
            ).fetchall()
        # Read as one long JSON list. For large files, this is much faster than one by one.
        original = _read_all(row["original"] for row in rows)
        fields = _read_all(row["fields"] for row in rows)
        return [_to_product(*parts) for parts in zip(rows, original, fields, strict=True)]

    def ready(self, import_id: str) -> set[str]:
        """The ids of the products that can be listed."""
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT id FROM products WHERE import_id = ? AND {_STATUS} = 'ready'",
                (import_id,),
            ).fetchall()
        return {row["id"] for row in rows}

    def known_skus(self, before: datetime | None = None) -> set[str]:
        """SKUs that may still be listed. With a time, only from imports before it."""
        moment = before.isoformat() if before else "9999"
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT sku FROM products JOIN imports ON imports.id = import_id "
                "WHERE sku IS NOT NULL AND NOT is_skipped AND imported_at < ?",
                (moment,),
            ).fetchall()
        return {row["sku"] for row in rows}

    def set_skipped(self, product_ids: Sequence[str], skipped: bool) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "UPDATE products SET is_skipped = ? WHERE id = ?",
                [(skipped, product_id) for product_id in product_ids],
            )

    def release(self, product_id: str) -> None:
        """The user decided that a held product may be listed after all."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE products SET is_held = 0, is_released = 1 WHERE id = ?", (product_id,)
            )

    def update_checked(self, record: ImportRecord, products: Iterable[ProductRecord]) -> None:
        """Save the result of checking an import again. Skipped products stay skipped."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE imports SET profile = ? WHERE id = ?", (record.profile, record.id))
            conn.executemany(
                "UPDATE products SET fields = ?, issues = ?, is_held = ? WHERE id = ?",
                (
                    (
                        _json(product.fields),
                        product.issues,
                        product.status is ProductStatus.HELD,
                        product.id,
                    )
                    for product in products
                ),
            )


class MappingRepository:
    """Column matches that the user saved for later files."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[SavedMapping]:
        """Most recently used first."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM saved_mappings ORDER BY last_used_at DESC, id DESC"
            ).fetchall()
        return [
            SavedMapping(
                row["id"],
                row["name"],
                tuple(json.loads(row["columns"])),
                row["sources"],
                row["profile_id"],
            )
            for row in rows
        ]

    def save(self, name: str, columns: Sequence[str], sources: str, profile_id: str) -> None:
        """Saving under a name that exists replaces the earlier version."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO saved_mappings (name, columns, sources, profile_id, last_used_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (name) DO UPDATE SET name = excluded.name, columns = excluded.columns,
                    sources = excluded.sources, profile_id = excluded.profile_id,
                    last_used_at = excluded.last_used_at
                """,
                (name, _json(columns), sources, profile_id, datetime.now(UTC).isoformat()),
            )

    def mark_used(self, mapping_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE saved_mappings SET last_used_at = ? WHERE id = ?",
                (datetime.now(UTC).isoformat(), mapping_id),
            )

    def delete(self, mapping_id: int) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM saved_mappings WHERE id = ?", (mapping_id,))


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _to_import(row: sqlite3.Row, counts: dict[ProductStatus, int]) -> ImportRecord:
    return ImportRecord(
        id=row["id"],
        file_path=row["file_path"],
        file_hash=row["file_hash"],
        sheet=row["sheet"],
        header_row=row["header_row"],
        columns=tuple(json.loads(row["columns"])),
        sources=row["sources"],
        profile_id=row["profile_id"],
        profile=row["profile"],
        imported_at=datetime.fromisoformat(row["imported_at"]),
        counts=counts,
    )


def _read_all(texts: Iterable[str]) -> list[Any]:
    result: list[Any] = json.loads(f"[{','.join(texts)}]")
    return result


def _to_product(row: sqlite3.Row, original: list[str], fields: dict[str, Any]) -> ProductRecord:
    return ProductRecord(
        id=row["id"],
        import_id=row["import_id"],
        source_row=row["source_row"],
        original=tuple(original),
        fields=fields,
        issues=row["issues"],
        status=ProductStatus(row["status"]),
        is_released=bool(row["is_released"]),
    )
