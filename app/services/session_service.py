"""Prepares listing sessions: which products, with which profile, to which place."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from app.automation.controller import SessionStore
from app.automation.field_filler import UPLOADS, file_names
from app.automation.session import Job, JobStatus, SessionOptions
from app.data.column_mapper import MAPPING_JSON
from app.data.product_manager import sku_key
from app.data.table import Table, TableRow
from app.database.models import ImportRecord, ProductStatus
from app.database.product_repository import ProductRepository
from app.database.session_repository import SessionRecord, SessionRepository, StoredSession
from app.marketplace.base_adapter import MarketplaceAdapter
from app.marketplace.practice_adapter import (
    FOLDER,
    PRACTICE_PRODUCT,
    PRACTICE_PROFILE,
    PracticeForm,
    PracticeShop,
    Trouble,
)
from app.marketplace.tiktok_adapter import TikTokCopy, TikTokShop
from app.schemas.field_values import Value, as_text
from app.schemas.listing_schema import ListingProfile
from app.services.report_service import ReportService
from app.services.settings_service import AppSettings

# These may be tried again. An UNCERTAIN one may not: it could be listed already.
REPEATABLE = (JobStatus.FAILED, JobStatus.ATTENTION, JobStatus.PENDING)


class Target(StrEnum):
    """Where the products of a spreadsheet can be listed."""

    PRACTICE_SHOP = "practice-shop"
    TIKTOK_COPY = "tiktok-copy"
    TIKTOK = "tiktok"


TARGET_NAMES = {
    Target.PRACTICE_SHOP: "Practice shop",
    Target.TIKTOK_COPY: "TikTok form, practice copy",
    Target.TIKTOK: "TikTok Shop, save drafts",
}


# Sessions remember the name of the place, which every adapter has.
TARGET_OF = {
    PracticeShop.name: Target.PRACTICE_SHOP,
    TikTokCopy.name: Target.TIKTOK_COPY,
    TikTokShop.name: Target.TIKTOK,
}


@dataclass(frozen=True)
class SessionPlan:
    source_name: str
    import_id: str | None
    profile: ListingProfile
    adapter: MarketplaceAdapter
    jobs: list[Job]
    table: Table  # everything in the spreadsheet, also what is not listed this time
    matched: dict[str, str]  # column -> the listing field it fills
    held_back: dict[int, str]  # row -> why it is not part of this session
    note: str = ""  # something the user should know before starting


class SessionService:
    def __init__(self, products: ProductRepository, sessions: SessionRepository) -> None:
        self._products = products
        self.sessions = sessions
        self.reports = ReportService(products, sessions)

    def plan(
        self,
        record: ImportRecord,
        limit: int = 0,
        adapter: MarketplaceAdapter | None = None,
        only: set[str] | None = None,
    ) -> SessionPlan:
        """The ready products of a spreadsheet, in its order. `limit` 0 means all of them.

        `only` leaves out every product whose id is not in it.

        On a real marketplace, products that are or may be there already are left out, and
        the very first session has only one product, so that the user can check the result.
        """
        adapter = adapter or PracticeShop()
        there, note = dict[str, tuple[JobStatus, datetime]](), ""
        if not adapter.is_practice:
            there = self.sessions.already_there(adapter.name)
            if not there:
                limit = 1
                note = "The first session has one product, so that you can check the result."
        profile = ListingProfile.model_validate_json(record.profile)
        folder = Path(record.file_path).parent
        products = self._products.products(record.id)
        jobs: list[Job] = []
        held_back: dict[int, str] = {}
        for product in products:
            if product.status is ProductStatus.HELD:
                held_back[product.source_row] = "Needs attention in the library"
            elif product.status is ProductStatus.SKIPPED:
                held_back[product.source_row] = "Skipped in the library"
            elif known := there.get(_identity(product.fields)):
                held_back[product.source_row] = _already(*known)
            elif (limit and len(jobs) >= limit) or (only is not None and product.id not in only):
                held_back[product.source_row] = "Not in this session"
            else:
                jobs.append(
                    Job(
                        id=uuid.uuid4().hex,
                        product_id=product.id,
                        row=product.source_row,
                        title=as_text(product.fields.get("title", "")),
                        values=product.fields,
                        folder=folder,
                        identity=_identity(product.fields),
                    )
                )
        labels = {field.id: field.label for field in profile.fields}
        matched = {
            column: labels[field_id]
            for field_id, source in MAPPING_JSON.validate_json(record.sources).items()
            if field_id in labels
            for column in source.columns
        }
        table = Table(
            columns=record.columns,
            rows=tuple(TableRow(item.source_row, item.original) for item in products),
            header_row=record.header_row,
            notes=(),
            empty_cells=(0,) * len(record.columns),
        )
        name = Path(record.file_path).name
        return SessionPlan(name, record.id, profile, adapter, jobs, table, matched, held_back, note)

    def practice_plan(self, trouble: Trouble) -> SessionPlan:
        """One invented product, for the form that can misbehave on purpose."""
        fields = [field for field in PRACTICE_PROFILE.fields if field.id in PRACTICE_PRODUCT]
        labels = tuple(field.label for field in fields)
        cells = []
        for field in fields:
            value = PRACTICE_PRODUCT[field.id]
            if field.type in UPLOADS:
                value = ", ".join(Path(name).name for name in file_names(value))
            cells.append(as_text(value))
        job = Job(
            id=uuid.uuid4().hex,
            product_id=None,
            row=1,
            title=as_text(PRACTICE_PRODUCT["title"]),
            values=PRACTICE_PRODUCT,
            folder=FOLDER,
        )
        return SessionPlan(
            source_name="Practice product",
            import_id=None,
            profile=PRACTICE_PROFILE,
            adapter=PracticeForm(trouble),
            jobs=[job],
            table=Table(labels, (TableRow(1, tuple(cells)),), 0, (), (0,) * len(labels)),
            matched={label: label for label in labels},
            held_back={},
        )

    def again(self, plan: SessionPlan, finished: Iterable[Job]) -> SessionPlan:
        """A new session with the products of an earlier one that were certainly not listed."""
        jobs = [
            replace(
                job,
                id=uuid.uuid4().hex,
                status=JobStatus.PENDING,
                detail="",
                attempts=0,
                started=None,
                ended=None,
                steps=[],
            )
            for job in finished
            if job.status in REPEATABLE
        ]
        rows = {job.row for job in jobs}
        others = {job.row: "Not in this session" for job in finished if job.row not in rows}
        return replace(plan, jobs=jobs, held_back={**plan.held_back, **others})

    def unfinished(self) -> tuple[SessionRecord, int] | None:
        """The last session and how many products it left, if it can be continued."""
        newest = next(iter(self.sessions.sessions()), None)
        left = self.left(newest) if newest else 0
        return (newest, left) if newest and left else None

    def left(self, session: SessionRecord) -> int:
        """How many products of a session can still be listed. The same ones as in `resume`."""
        if (
            session.state == "running"
            or session.import_id is None  # the spreadsheet was removed
            or session.target_name not in TARGET_OF
        ):
            return 0
        left = self.sessions.left_over(session) & self._products.ready(session.import_id)
        if session.is_practice or not left:
            return len(left)
        there = self.sessions.already_there(session.target_name)
        if not there:
            return 1  # the first session on a real marketplace has one product
        return sum(
            product.id in left and _identity(product.fields) not in there
            for product in self._products.products(session.import_id)
        )

    def resume(self, session: SessionRecord, settings: AppSettings) -> SessionPlan | None:
        """Exactly the products that an earlier session left, for the same place."""
        record = next(
            (item for item in self._products.imports() if item.id == session.import_id), None
        )
        if record is None or session.target_name not in TARGET_OF:
            return None
        adapter = adapter_for(TARGET_OF[session.target_name], settings)
        return self.plan(record, adapter=adapter, only=self.sessions.left_over(session))

    def begin(self, plan: SessionPlan) -> SessionStore:
        """Store the session before the agent does anything."""
        self.sessions.close_interrupted()  # one that broke off, for example on a full disk
        session_id = self.sessions.create(
            plan.jobs,
            import_id=plan.import_id,
            source_name=plan.source_name,
            profile_name=plan.profile.name,
            target_name=plan.adapter.name,
            is_practice=plan.adapter.is_practice,
        )
        return StoredSession(self.sessions, session_id)


def targets_for(profile: ListingProfile) -> tuple[Target, ...]:
    """The first one is the usual choice. TikTok needs the fields of its own form."""
    if TikTokShop.fits(profile):
        return (Target.TIKTOK_COPY, Target.TIKTOK, Target.PRACTICE_SHOP)
    return (Target.PRACTICE_SHOP,)


def adapter_for(target: Target, settings: AppSettings) -> MarketplaceAdapter:
    match target:
        case Target.PRACTICE_SHOP:
            return PracticeShop()
        case Target.TIKTOK_COPY:
            return TikTokCopy()
        case Target.TIKTOK:
            return TikTokShop(settings.tiktok_form_address, settings.tiktok_saved_message)


def missing_setup(target: Target, settings: AppSettings) -> bool:
    """A real marketplace is only used after the user has done the steps for it."""
    ready = settings.tiktok_rules_read and settings.tiktok_form_address
    return target == Target.TIKTOK and not ready


def form_address(address: str) -> str:
    """The address of a listing form, without anything personal behind the "?".

    Raises ValueError, explained for the user, if it cannot be one.
    """
    parts = urlsplit(address)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host.endswith((".tiktok.com", ".tiktokshop.com")):
        raise ValueError("The page that is open in the workspace is not TikTok Seller Center.")
    path = parts.path.lower()
    if any(word in path for word in ("login", "signin", "register", "university")):
        raise ValueError("This is not the listing form yet. Open “Add new product” first.")
    if path in ("", "/"):
        raise ValueError("This is the start page. Open “Add new product” first.")
    return f"https://{host}{parts.path}"


def _identity(values: Mapping[str, Value]) -> str:
    """The SKU if there is one, otherwise the title."""
    if sku := as_text(values.get("sku", "")):
        return f"sku:{sku_key(sku)}"
    return f"title:{' '.join(as_text(values.get('title', '')).casefold().split())}"


def _already(status: JobStatus, when: datetime) -> str:
    day = f"{when.astimezone():%d %b %Y}"
    return f"Saved there on {day}" if status is JobStatus.LISTED else f"May be there since {day}"


def options_from(settings: AppSettings, adapter: MarketplaceAdapter) -> SessionOptions:
    return SessionOptions(
        # On a real marketplace, nothing is ever saved without the user's approval.
        approve_each=settings.approve_each or not adapter.is_practice,
        when_stuck=settings.when_stuck,
        technical_retries=settings.technical_retries,
        seconds_between_products=settings.seconds_between_products,
        seconds_between_steps=settings.seconds_between_steps,
        pause_after=settings.pause_after,
    )
