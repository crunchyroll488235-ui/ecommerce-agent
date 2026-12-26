"""TikTok Shop without a browser: the profile, the rules, planning and the setup screen."""

from datetime import UTC, datetime

import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QMessageBox

from app.automation.session import Job, JobStatus, SessionState
from app.automation.visual_recognition import plain
from app.config import ASSETS_DIR
from app.data.file_manager import FileManager, FileProblem
from app.database.profile_repository import ProfileRepository
from app.database.repository import SettingsRepository
from app.marketplace.practice_adapter import PracticeShop
from app.marketplace.tiktok_adapter import LABELS, SIZES, TikTokCopy, TikTokShop
from app.schemas.starter_profiles import CLOTHING, TIKTOK
from app.services.profile_service import ProfileService
from app.services.session_service import (
    Target,
    adapter_for,
    form_address,
    missing_setup,
    options_from,
    targets_for,
)
from app.services.settings_service import AppSettings, SettingsService
from app.ui.history_page import HistoryPage
from app.ui.marketplace_page import MarketplacePage

SAMPLES = ASSETS_DIR.parent / "samples"
FORM = "https://seller-us.tiktok.com/product/create"
READY = AppSettings(tiktok_rules_read=True, tiktok_form_address=FORM)


@pytest.fixture
def import_sample(import_service):
    def _import(profile="tiktok"):
        opened = import_service.open_file(SAMPLES / "tiktok_home.xlsx")
        start = import_service.starting_point(opened.table, profile)
        mapping = {key: item.source for key, item in start.suggestions.items()}
        products = import_service.check(opened, start.profile, mapping)
        return import_service.save(opened, start.profile, mapping, products)

    return _import


# --- The profile ----------------------------------------------------------


def test_the_profile_has_the_fields_and_rules_of_the_guide():
    title, images = TIKTOK.field("title"), TIKTOK.field("images")
    assert (title.rules.min_length, title.rules.max_length) == (25, 200)
    assert images.rules.max_items == 9
    assert TIKTOK.field("brand").default == "No brand"
    assert set(LABELS) | set(SIZES) == {field.id for field in TIKTOK.fields}


def test_legal_statements_are_never_answered_for_the_user(import_sample, import_service):
    for field_id in ("carcinogens", "reproductive"):
        field = TIKTOK.field(field_id)
        assert field.required and not field.default
    record = import_sample()
    products = {item.source_row: item for item in import_service.products.products(record.id)}
    assert [row for row, item in products.items() if item.status.value == "held"] == [5]
    assert products[2].fields["brand"] == "No brand"  # the cell is empty


def test_a_new_version_adds_its_profile_once(database):
    """A profile that the user deleted must not come back at the next start."""
    repository = ProfileRepository(database)
    service = ProfileService(repository)
    assert "TikTok Shop US" in {item.profile.name for item in service.all()}
    repository.delete("tiktok")
    assert service.get("tiktok") is None
    assert ProfileService(repository).get("tiktok") is None
    with database.transaction() as conn:  # as if it came from Phase 5
        conn.execute("DELETE FROM added_starters WHERE id = 'tiktok'")
    names = [item.profile.name for item in ProfileService(repository).all()]
    assert names.count("TikTok Shop US") == 1 and len(names) == 5


# --- Where the agent must stop --------------------------------------------


@pytest.mark.parametrize(
    ("address", "text", "message"),
    [
        (FORM, "Log in to Seller Center", "sign in"),
        ("https://seller-us.tiktok.com/account/login?next=x", "", "sign in"),
        (FORM, "Drag the slider to fit the puzzle", "security check"),
        (FORM, "Verify to continue:", "security check"),
        (FORM, "Too many attempts. Please try again later.", "limits"),
        ("https://www.example.com/product/create", "", "not on the listing page"),
    ],
)
def test_pages_that_only_a_person_may_answer(address, text, message):
    assert message in TikTokShop(FORM).obstacle(address, ["Hello", text])


def test_the_form_itself_is_no_obstacle():
    texts = ["Add new product", "Submit for review", "Brand", "Is your brand one of these?"]
    assert TikTokShop(FORM).obstacle(f"{FORM}?id=1", texts) == ""


@pytest.mark.parametrize(
    "seen", ["* Brand", "* Brand ?", "Brand ®", "* Brand @)", "Brand (2)", "Brand ©", "Brand *"]
)
def test_decorations_of_a_label_do_not_matter(seen):
    assert plain(seen) == "brand"


def test_numbers_in_a_label_do_matter():
    assert plain("Address line 2") == "address line 2"


# --- Photos ---------------------------------------------------------------


def photo(path, width, height):
    noise = np.random.default_rng(1).integers(0, 255, (height, width, 3), np.uint8)
    cv2.imwrite(str(path), noise)
    return path.name


def test_photos_follow_the_rules_of_the_marketplace(tmp_path):
    files, rules = FileManager(tmp_path / "p"), TikTokShop.photo_rules
    good = photo(tmp_path / "good.png", 600, 700)
    assert files.prepare([good], tmp_path, pictures=True, rules=rules)[0].name == "good.png"
    bad = {
        photo(tmp_path / "small.jpg", 800, 599): "800 by 599 pixels. It needs at least 600",
        photo(tmp_path / "other.webp", 700, 700): "format .webp. Allowed: .jpg, .jpeg, .png",
        photo(tmp_path / "heavy.png", 2100, 2100): "larger than 10 MB",
    }
    for name, message in bad.items():
        with pytest.raises(FileProblem, match=message):
            files.prepare([name], tmp_path, pictures=True, rules=rules)
        assert files.prepare([name], tmp_path, pictures=True)  # fine elsewhere
    with pytest.raises(FileProblem, match="At most 9"):
        files.prepare([good] * 10, tmp_path, pictures=True, rules=rules)


# --- Planning -------------------------------------------------------------


def test_tiktok_is_only_offered_with_its_own_fields():
    assert targets_for(TIKTOK)[0] is Target.TIKTOK_COPY  # practising comes first
    assert Target.TIKTOK in targets_for(TIKTOK)
    assert targets_for(CLOTHING) == (Target.PRACTICE_SHOP,)


def test_the_real_shop_needs_every_setup_step():
    for settings in (
        AppSettings(),
        AppSettings(tiktok_rules_read=True),
        AppSettings(tiktok_form_address=FORM),
    ):
        assert missing_setup(Target.TIKTOK, settings)
        assert not missing_setup(Target.TIKTOK_COPY, settings)
    assert not missing_setup(Target.TIKTOK, READY)


def test_approval_cannot_be_switched_off_on_a_real_marketplace():
    settings = AppSettings(approve_each=False)
    assert options_from(settings, TikTokShop(FORM)).approve_each
    assert not options_from(settings, TikTokCopy()).approve_each


def test_the_agent_never_knows_the_submit_button():
    for adapter in (TikTokShop(FORM), TikTokCopy()):
        assert all("draft" in name for name in adapter.save_buttons)


def finish(session_service, plan, status):
    store = session_service.begin(plan)
    for job in plan.jobs:
        job.status = status
        store.save_job(job)
    store.finish(SessionState.FINISHED)


@pytest.mark.parametrize("status", [JobStatus.LISTED, JobStatus.UNCERTAIN])
def test_a_saved_product_is_not_offered_again(session_service, import_sample, status):
    record, shop = import_sample(), adapter_for(Target.TIKTOK, READY)
    first = session_service.plan(record, adapter=shop)
    assert [job.row for job in first.jobs] == [2]  # one product, to check the result
    assert "one product" in first.note
    finish(session_service, first, status)
    second = session_service.plan(record, adapter=shop)
    assert [job.row for job in second.jobs] == [3, 4] and not second.note
    assert "there" in second.held_back[2]
    # The practice copy is another place, and may be repeated as often as you like.
    copy = adapter_for(Target.TIKTOK_COPY, READY)
    finish(session_service, session_service.plan(record, adapter=copy), JobStatus.LISTED)
    assert len(session_service.plan(record, adapter=copy).jobs) == 3


def test_it_is_recognised_in_a_new_import_too(session_service, import_service, import_sample):
    record, shop = import_sample(), adapter_for(Target.TIKTOK, READY)
    finish(session_service, session_service.plan(record, adapter=shop), JobStatus.LISTED)
    import_service.products.delete_import(record.id)
    again = session_service.plan(import_sample(), adapter=shop)
    assert [job.row for job in again.jobs] == [3, 4]


def test_a_failed_product_may_be_tried_again(session_service, import_sample):
    record, shop = import_sample(), adapter_for(Target.TIKTOK, READY)
    finish(session_service, session_service.plan(record, adapter=shop), JobStatus.FAILED)
    assert [job.row for job in session_service.plan(record, adapter=shop).jobs] == [2]


def test_continuing_a_session_keeps_the_identity(session_service, import_sample):
    record = import_sample()
    plan = session_service.plan(record, adapter=PracticeShop())
    again = session_service.again(plan, plan.jobs)
    assert [job.identity for job in again.jobs] == [job.identity for job in plan.jobs]
    assert all(job.identity.startswith("sku:") for job in again.jobs)


def test_the_user_can_allow_a_product_again(
    qtbot, session_service, import_sample, monkeypatch, tmp_path
):
    record, shop = import_sample(), adapter_for(Target.TIKTOK, READY)
    finish(session_service, session_service.plan(record, adapter=shop), JobStatus.LISTED)
    page = HistoryPage(session_service, tmp_path)
    qtbot.addWidget(page)
    assert page.again_button.isEnabled()
    for answer, rows in (("Cancel", [3, 4]), ("Yes", [2])):
        button = getattr(QMessageBox.StandardButton, answer)
        monkeypatch.setattr(QMessageBox, "question", lambda *_, chosen=button: chosen)
        page.again_button.click()
        assert [job.row for job in session_service.plan(record, adapter=shop).jobs] == rows
    assert not page.again_button.isEnabled()
    assert session_service.sessions.sessions()[0].counts[JobStatus.LISTED] == 1  # still history


def test_sessions_from_before_this_version_do_not_block_anything(session_service, tmp_path):
    job = Job("j", None, 2, "Bowl", {}, tmp_path, JobStatus.LISTED, started=datetime.now(UTC))
    session_service.sessions.create(
        [job],
        import_id=None,
        source_name="x",
        profile_name="p",
        target_name=TikTokShop.name,
        is_practice=False,
    )
    assert session_service.sessions.already_there(TikTokShop.name) == {}


# --- The setup screen -----------------------------------------------------


@pytest.mark.parametrize(
    ("address", "message"),
    [
        ("", "not TikTok Seller Center"),
        ("file:///home/x/form.html", "not TikTok Seller Center"),
        ("http://seller-us.tiktok.com/product/create", "not TikTok Seller Center"),
        ("https://seller-us.tiktok.com.example.com/product/create", "not TikTok"),
        ("https://seller-us.tiktok.com/account/login?x=1", "not the listing form yet"),
        ("https://seller-us.tiktok.com/", "start page"),
    ],
)
def test_only_the_listing_form_is_accepted(address, message):
    with pytest.raises(ValueError, match=message):
        form_address(address)


def test_nothing_personal_is_stored_with_the_address():
    assert form_address(f"{FORM}?shop_id=123&token=secret#part") == FORM


def test_the_setup_screen(qtbot, database):
    settings = SettingsService(SettingsRepository(database))
    page = MarketplacePage(settings)
    qtbot.addWidget(page)
    assert "Still to do: read the rules (step 1) and choose" in page.state.text()
    page.rules_box.click()
    page.use_address("https://seller-us.tiktok.com/")
    assert "start page" in page.address.text() and not settings.current.tiktok_form_address
    page.use_address(f"{FORM}?token=secret")
    assert page.state.text() == "Ready to use."
    page.message.setText("  Draft saved ")
    page.message.editingFinished.emit()
    stored = SettingsService(SettingsRepository(database)).current
    assert (stored.tiktok_form_address, stored.tiktok_saved_message) == (FORM, "Draft saved")
    assert adapter_for(Target.TIKTOK, stored).success == "Draft saved"
    page.rules_box.click()
    assert "Still to do: read the rules" in page.state.text()
