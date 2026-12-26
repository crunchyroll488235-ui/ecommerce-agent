"""The steps of importing a spreadsheet: open, match columns, check, save.

The UI calls these methods, mostly from background threads. Nothing here keeps
state between calls, so that is safe.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from collections.abc import Mapping as ChosenOptions
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from app.data.column_mapper import (
    MAPPING_JSON,
    Mapping,
    Suggestion,
    suggest_mapping,
    usable_part,
)
from app.data.product_manager import (
    ISSUES_JSON,
    PARENT_JOIN,
    Issue,
    IssueCode,
    PreparedProduct,
    Severity,
)
from app.data.product_manager import prepare_products as prepare
from app.data.spreadsheet import Spreadsheet, open_spreadsheet
from app.data.table import Table, TableRow, build_table, detect_header_row
from app.database.models import ImportRecord, ProductRecord, ProductStatus, SavedMapping
from app.database.product_repository import MappingRepository, ProductRepository
from app.database.profile_repository import RememberedMatch
from app.schemas.dropdown_mapper import MatchKey, suggest_option
from app.schemas.listing_schema import ListingField, ListingProfile
from app.services.profile_service import ProfileError, ProfileService, StoredProfile

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpenedFile:
    spreadsheet: Spreadsheet
    table: Table


@dataclass(frozen=True)
class StartingPoint:
    """How to fill in the matching screen for a file."""

    profile: StoredProfile
    suggestions: dict[str, Suggestion]
    saved: SavedMapping | None = None  # set if a saved match fits this file


@dataclass(frozen=True, eq=False)  # compared by identity, so it can be a dictionary key
class OpenValue:
    """A spreadsheet value that is not one of a field's options."""

    field: ListingField
    value: str
    parent_value: str
    options: tuple[str, ...]
    products: int  # how many products have it
    suggestion: str | None

    @property
    def key(self) -> MatchKey:
        return MatchKey.of(self.field.id, self.parent_value, self.value)


class ImportService:
    def __init__(
        self, products: ProductRepository, mappings: MappingRepository, profiles: ProfileService
    ) -> None:
        self.products = products
        self.mappings = mappings
        self.profiles = profiles

    # --- 1. Open ----------------------------------------------------------

    def open_file(self, path: Path, sheet: str | None = None) -> OpenedFile:
        """Raises SpreadsheetError if the file cannot be read."""
        spreadsheet = open_spreadsheet(path, sheet)
        table = build_table(spreadsheet.rows, detect_header_row(spreadsheet.rows))
        log.info(
            "Opened a spreadsheet",
            extra={
                "context": {
                    "file": path.name,
                    "sheet": spreadsheet.sheet,
                    "header_row": table.header_row,
                    "columns": len(table.columns),
                    "products": len(table.rows),
                    "notes": [*spreadsheet.notes, *table.notes],
                }
            },
        )
        return OpenedFile(spreadsheet, table)

    # --- 2. Match columns -------------------------------------------------

    def starting_point(self, table: Table, profile_id: str | None = None) -> StartingPoint:
        """Use a saved match if this file has exactly its columns, else suggest one.

        Without a profile, one is chosen: from the saved match, or the one used last.
        """
        for saved in self.mappings.all():
            wanted = profile_id is None or saved.profile_id == profile_id
            profile = self.profiles.get(saved.profile_id) if wanted else None
            if profile and set(saved.columns) == set(table.columns):
                mapping, _ = self.fit_saved(saved, table)
                reason = f"From “{saved.name}”"
                suggestions = {
                    field_id: Suggestion(source, reason, certain=True)
                    for field_id, source in mapping.items()
                }
                return StartingPoint(profile, suggestions, saved)
        profile = self.profiles.get(profile_id) or self.profiles.for_next_import()
        return StartingPoint(profile, suggest_mapping(table, profile.profile))

    def fit_saved(self, saved: SavedMapping, table: Table) -> tuple[Mapping, list[str]]:
        """The part of a saved match this file can use, and the columns it lacks."""
        return usable_part(MAPPING_JSON.validate_json(saved.sources), table.columns)

    def save_mapping(self, name: str, table: Table, profile_id: str, mapping: Mapping) -> None:
        self.mappings.save(name, table.columns, _mapping_text(mapping), profile_id)
        log.info("Saved a column match", extra={"context": {"name": name}})

    # --- 3. Check ---------------------------------------------------------

    def check(
        self, opened: OpenedFile, profile: StoredProfile, mapping: Mapping
    ) -> list[PreparedProduct]:
        return prepare(
            opened.table,
            profile.profile,
            mapping,
            opened.spreadsheet.path.parent,
            self.products.known_skus(),
            self.profiles.matches(profile.id),
        )

    def choose_options(self, profile_id: str, choices: ChosenOptions[OpenValue, str]) -> None:
        """Remember which option each value stands for, for this file and later ones."""
        self.profiles.remember(
            profile_id,
            [RememberedMatch(item.key, item.value, option) for item, option in choices.items()],
        )
        log.info("Matched dropdown values", extra={"context": {"count": len(choices)}})

    # --- 4. Save ----------------------------------------------------------

    def save(
        self,
        opened: OpenedFile,
        profile: StoredProfile,
        mapping: Mapping,
        products: Sequence[PreparedProduct],
    ) -> ImportRecord:
        held = sum(product.is_held for product in products)
        record = ImportRecord(
            id=uuid.uuid4().hex,
            file_path=str(opened.spreadsheet.path),
            file_hash=opened.spreadsheet.file_hash,
            sheet=opened.spreadsheet.sheet,
            header_row=opened.table.header_row,
            columns=opened.table.columns,
            sources=_mapping_text(mapping),
            profile_id=profile.id,
            profile=profile.profile.model_dump_json(),
            imported_at=datetime.now(UTC),
            counts={
                ProductStatus.READY: len(products) - held,
                ProductStatus.HELD: held,
                ProductStatus.SKIPPED: 0,
            },
        )
        self.products.add_import(record, (_to_record(record.id, item) for item in products))
        log.info(
            "Imported a spreadsheet",
            extra={
                "context": {
                    "file": opened.spreadsheet.path.name,
                    "profile": profile.profile.name,
                    "products": record.total,
                    "held": held,
                }
            },
        )
        return record

    # --- Later: check an import again -------------------------------------

    def is_outdated(self, record: ImportRecord) -> bool:
        """Has the profile changed since these products were checked?"""
        current = self.profiles.get(record.profile_id)
        if current is None:
            return False
        return current.profile.fields != ListingProfile.model_validate_json(record.profile).fields

    def check_again(self, record: ImportRecord) -> None:
        """Apply the current profile to an earlier import, starting from its original cells."""
        current = self.profiles.get(record.profile_id)
        if current is None:
            raise ProfileError("The profile of this spreadsheet was deleted.")
        saved = self.products.products(record.id)
        table = Table(
            record.columns,
            tuple(TableRow(item.source_row, item.original) for item in saved),
            record.header_row,
            notes=(),
            empty_cells=(0,) * len(record.columns),
        )
        checked = prepare(
            table,
            current.profile,
            MAPPING_JSON.validate_json(record.sources),
            Path(record.file_path).parent,
            self.products.known_skus(before=record.imported_at),
            self.profiles.matches(current.id),
        )
        self.products.update_checked(
            replace(record, profile=current.profile.model_dump_json()),
            (_checked_again(old, new) for old, new in zip(saved, checked, strict=True)),
        )
        log.info(
            "Checked a spreadsheet again",
            extra={"context": {"file": Path(record.file_path).name, "products": len(saved)}},
        )


def open_values(products: Iterable[PreparedProduct], profile: ListingProfile) -> list[OpenValue]:
    """The values that the user still has to match to an option, most frequent first."""
    counts: Counter[tuple[str, str, str]] = Counter()
    shown: dict[tuple[str, str, str], Issue] = {}
    for product in products:
        for issue in product.issues:
            if issue.code is IssueCode.UNMATCHED and issue.field_id:
                key = MatchKey.of(issue.field_id, issue.parent_value, issue.value)
                group = (key.field_id, key.parent_value, key.value)
                counts[group] += 1
                shown.setdefault(group, issue)
    result = []
    for group, number in counts.most_common():
        issue = shown[group]
        field = profile.field(group[0])
        if field is None:
            continue
        options = field.options_for(
            issue.parent_value.split(PARENT_JOIN) if issue.parent_value else []
        )
        result.append(
            OpenValue(
                field=field,
                value=issue.value,
                parent_value=issue.parent_value,
                options=options,
                products=number,
                suggestion=suggest_option(issue.value, options),
            )
        )
    return result


def can_release(issues: Sequence[Issue]) -> bool:
    """Only a duplicate can be listed anyway. A missing price cannot be waved through."""
    errors = [issue for issue in issues if issue.severity is Severity.ERROR]
    return bool(errors) and all(issue.code is IssueCode.DUPLICATE for issue in errors)


def _mapping_text(mapping: Mapping) -> str:
    used = {field_id: source for field_id, source in mapping.items() if not source.is_empty}
    return MAPPING_JSON.dump_json(used).decode()


def _to_record(import_id: str, product: PreparedProduct) -> ProductRecord:
    return ProductRecord(
        id=uuid.uuid4().hex,
        import_id=import_id,
        source_row=product.row.number,
        original=product.row.values,
        fields=product.values,
        issues=ISSUES_JSON.dump_json(product.issues).decode(),
        status=ProductStatus.HELD if product.is_held else ProductStatus.READY,
    )


def _checked_again(old: ProductRecord, new: PreparedProduct) -> ProductRecord:
    released = old.is_released and can_release(new.issues)
    return replace(
        old,
        fields=new.values,
        issues=ISSUES_JSON.dump_json(new.issues).decode(),
        status=ProductStatus.HELD if new.is_held and not released else ProductStatus.READY,
    )
