"""Turns table rows into products, following a listing profile, and checks them."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from pydantic import TypeAdapter

from app.data.column_mapper import FieldSource, Mapping
from app.data.table import Table, TableRow
from app.data.values import is_placeholder
from app.schemas.dropdown_mapper import OptionMatches
from app.schemas.field_values import Cell, Context, Value, as_choices, as_text, check_value
from app.schemas.listing_schema import Condition, ListingField, ListingProfile, option_key
from app.utils.text import any_of


class Severity(StrEnum):
    ERROR = "error"  # the product is held back until this is solved
    WARNING = "warning"  # worth a look, but the product can be listed


WARN = Severity.WARNING
PARENT_JOIN = " + "  # between several parent values, if the parent is a multi-select


class IssueCode(StrEnum):
    MISSING = "missing"
    INVALID = "invalid"
    UNMATCHED = "unmatched"  # not one of the options; the user can say which one it is
    DUPLICATE = "duplicate"
    CHECK = "check"


@dataclass(frozen=True)
class Issue:
    code: IssueCode
    severity: Severity
    message: str
    field_id: str | None = None
    value: str = ""  # for UNMATCHED: what the spreadsheet says
    parent_value: str = ""  # for UNMATCHED: set if the options depend on another field


ISSUES_JSON: TypeAdapter[list[Issue]] = TypeAdapter(list[Issue])


@dataclass
class PreparedProduct:
    row: TableRow
    values: dict[str, Value] = field(default_factory=dict)  # listing field id -> cleaned value
    issues: list[Issue] = field(default_factory=list)

    @property
    def is_held(self) -> bool:
        return any(issue.severity is Severity.ERROR for issue in self.issues)


def prepare_products(
    table: Table,
    profile: ListingProfile,
    mapping: Mapping,
    folder: Path,
    known_skus: Collection[str] = (),
    matches: OptionMatches | None = None,
) -> list[PreparedProduct]:
    """`folder` is where the spreadsheet is. `known_skus` are already in the library."""
    positions = {name: position for position, name in enumerate(table.columns)}
    labels = {listing_field.id: listing_field.label for listing_field in profile.fields}
    order = profile.fill_order()
    products = []
    for row in table.rows:
        filler = _Filler(PreparedProduct(row), positions, labels, folder, matches or {})
        for listing_field in order:
            filler.fill(listing_field, mapping.get(listing_field.id))
        # Work follows the dependencies, but people read a form from top to bottom.
        values = filler.product.values
        filler.product.values = {key: values[key] for key in labels if key in values}
        products.append(filler.product)
    _find_duplicates(products, {sku_key(sku) for sku in known_skus})
    return products


def sku_key(sku: str) -> str:
    """SKUs that differ only in letter case or outer spaces count as the same."""
    return sku.strip().casefold()


class _Filler:
    """Fills in one product, field by field, parents first."""

    def __init__(
        self,
        product: PreparedProduct,
        positions: dict[str, int],
        labels: dict[str, str],
        folder: Path,
        matches: OptionMatches,
    ) -> None:
        self.product = product
        self._positions = positions
        self._labels = labels
        self._folder = folder
        self._matches = matches
        # Fields whose value is not settled. Anything that depends on them has to wait.
        self._open: set[str] = set()

    def fill(self, target: ListingField, source: FieldSource | None) -> None:
        cells = self._cells(source)
        shown = self._holds(target.show_when)
        if shown is None or (target.options_by and target.options_by.field in self._open):
            self._open.add(target.id)  # solve the other field first; it has its own message
            return
        if not shown:
            if cells and target.show_when:
                reason = self._describe(target.show_when)
                self._add(target, IssueCode.CHECK, f"has a value, but is only used {reason}", WARN)
            return
        cells = cells or ([("", target.default)] if target.default else [])
        if not cells:
            self._report_missing(target, source)
            return
        context = self._context(target)
        checked = check_value(target, cells, context)
        self.product.values[target.id] = checked.value  # kept even when wrong, to show it
        for message in checked.errors:
            self._add(target, IssueCode.INVALID, message, Severity.ERROR)
        for message in checked.warnings:
            self._add(target, IssueCode.CHECK, message, WARN)
        for value in checked.unmatched:
            self.product.issues.append(
                Issue(
                    IssueCode.UNMATCHED,
                    Severity.ERROR,
                    f"{target.label} has no option “{value}”",
                    target.id,
                    value,
                    context.parent_value,
                )
            )
        if target.options_by and not context.parent_value:
            label = self._labels[target.options_by.field]
            self._add(target, IssueCode.CHECK, f"cannot be checked, because {label} is empty", WARN)
        if checked.errors or checked.unmatched:
            self._open.add(target.id)

    def _cells(self, source: FieldSource | None) -> list[Cell]:
        if source is None:
            return []
        if source.columns:
            row = self.product.row.values
            cells = ((name, row[self._positions[name]].strip()) for name in source.columns)
        else:
            cells = (("", text) for text in [(source.fixed or "").strip()])
        return [(name, text) for name, text in cells if text]

    def _context(self, target: ListingField) -> Context:
        parents: list[str] = []
        if target.options_by:
            parents = as_choices(self.product.values.get(target.options_by.field, []))
        options = target.options_for(parents)
        return Context(self._folder, options, PARENT_JOIN.join(parents), self._matches)

    def _report_missing(self, target: ListingField, source: FieldSource | None) -> None:
        is_matched = source is not None and not source.is_empty
        what = "is empty" if is_matched else "is not matched to a column"
        needed = self._holds(target.required_when) if target.required_when else False
        if target.required:
            self._add(target, IssueCode.MISSING, what, Severity.ERROR)
            self._open.add(target.id)
        elif needed and target.required_when:
            reason = self._describe(target.required_when)
            self._add(target, IssueCode.MISSING, f"{what}, but needed {reason}", Severity.ERROR)
        elif is_matched and target.required_when is None:
            # With a condition, the profile already says when an empty value matters.
            self._add(target, IssueCode.MISSING, what, WARN)

    def _holds(self, condition: Condition | None) -> bool | None:
        """None means "not known yet", because the other field is not settled."""
        if condition is None:
            return True
        if condition.field in self._open:
            return None
        choices = as_choices(self.product.values.get(condition.field, []))
        if not condition.values:
            return any(choices)
        wanted = {option_key(value) for value in condition.values}
        return any(option_key(choice) in wanted for choice in choices)

    def _describe(self, condition: Condition) -> str:
        label = self._labels[condition.field]
        if not condition.values:
            return f"when {label} has a value"
        return f"when {label} is {any_of(condition.values)}"

    def _add(self, target: ListingField, code: IssueCode, message: str, severity: Severity) -> None:
        self.product.issues.append(Issue(code, severity, f"{target.label} {message}", target.id))


def _find_duplicates(products: list[PreparedProduct], known_skus: set[str]) -> None:
    """Hold back later copies. The first one can still be listed."""
    first_row: dict[tuple[str, ...], int] = {}
    first_sku: dict[str, int] = {}
    first_title: dict[str, PreparedProduct] = {}
    for product in products:
        number = product.row.number
        cells = tuple(value.strip() for value in product.row.values)
        sku = sku_key(as_text(product.values.get("sku", "")))
        if is_placeholder(sku):
            sku = ""
        title = " ".join(as_text(product.values.get("title", "")).casefold().split())

        def duplicate(message: str, severity: Severity, field_id: str | None = None) -> None:
            product.issues.append(Issue(IssueCode.DUPLICATE, severity, message, field_id))  # noqa: B023

        if cells in first_row:
            duplicate(f"Identical to row {first_row[cells]}", Severity.ERROR)
        elif sku and sku in first_sku:
            duplicate(f"Same SKU as row {first_sku[sku]}", Severity.ERROR, "sku")
        elif title in first_title and not (sku and first_title[title].values.get("sku")):
            # With two different SKUs, equal titles are normal: sizes or colours.
            other = first_title[title].row.number
            duplicate(f"Same title as row {other}", Severity.WARNING, "title")
        if sku and sku in known_skus:
            duplicate("This SKU is already in your library", Severity.ERROR, "sku")

        first_row.setdefault(cells, number)
        if sku:
            first_sku.setdefault(sku, number)
        if title:
            first_title.setdefault(title, product)
