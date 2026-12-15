"""Phase 1 regression tests: status rules, assignment, consent, provider data, startup safety."""
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import replace

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin import services
from admin.app import create_app
from admin.config import load_settings
from admin.models import ActivityChange, Assignment, Provider, StatusChange, Workflow
from website.app.models import Enquiry, EnquiryConsent
from website.app.services import consent as consent_rules, db as database
from website.config import ConfigError, PROJECT_ROOT

from .conftest import PASSWORD, Admin, provider_form, qualify
from .test_admin import assign, flashed


def move(admin, reference, status):
    admin.post(f"/enquiries/{reference}/status", {"status": status, "reason": "Test reason for the change"})


def status_of(rows, reference):
    [enquiry] = [e for e in rows(Enquiry) if e.reference_number == reference]
    workflow = {w.enquiry_id: w.status for w in rows(Workflow)}
    return workflow.get(enquiry.id, "New")


def active(rows):
    return [a for a in rows(Assignment) if a.status == "Active"]


# ---- status transitions -------------------------------------------------------------------

@pytest.mark.parametrize("blocked", ["Rejected", "Closed"])
def test_rejected_and_closed_enquiries_cannot_be_assigned(admin, submit, provider, rows, blocked):
    reference, ident = submit(), provider()
    move(admin, reference, blocked)
    assert status_of(rows, reference) == blocked
    assign(admin, reference, ident)
    assert rows(Assignment) == []
    assert f"The enquiry is {blocked}" in flashed(admin, reference)


def test_database_refuses_assignment_of_a_closed_enquiry_even_without_the_app(app, admin, submit, provider, rows):
    reference, ident = submit(), provider()
    move(admin, reference, "Rejected")
    [enquiry] = rows(Enquiry)
    [consent] = rows(EnquiryConsent)
    with Session(app.extensions["engine"]) as db, pytest.raises(IntegrityError):
        db.execute(text(
            "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by,"
            " assigned_at) VALUES (:e, :p, :c, 'Active', 1, '2026-01-01')"),
            {"e": enquiry.id, "p": ident, "c": consent.id})


def test_cancelling_an_assignment_returns_the_enquiry_to_qualified(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    qualify(admin, reference)
    assign(admin, reference, ident)
    assert status_of(rows, reference) == "Assigned"
    admin.post(f"/enquiries/{reference}/unassign", {"reason": "Provider did not answer"})
    assert status_of(rows, reference) == "Qualified" and active(rows) == []
    assert [(c.previous_status, c.new_status) for c in rows(StatusChange)][-2:] == [
        ("Qualified", "Assigned"), ("Assigned", "Qualified")]
    assign(admin, reference, ident)  # Can be assigned again.
    assert len(active(rows)) == 1


def test_cancel_after_work_started_keeps_status_consistent(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident)
    move(admin, reference, "In Progress")
    admin.post(f"/enquiries/{reference}/unassign", {"reason": "Customer changed provider"})
    assert status_of(rows, reference) == "Qualified"
    # Finished work is a record, not something to cancel.
    assign(admin, reference, ident)
    move(admin, reference, "In Progress")
    move(admin, reference, "Completed")
    admin.post(f"/enquiries/{reference}/unassign", {"reason": "Trying to undo it"})
    assert len(active(rows)) == 1 and status_of(rows, reference) == "Completed"


@pytest.mark.parametrize("setup,attempt", [
    ([], "Completed"), ([], "In Progress"), ([], "Assigned"), ([], "Qualified"),
    (["Contacted"], "New"), (["Contacted"], "Completed"), (["Contacted"], "Qualified"),
    (["Closed"], "Contacted"), (["Closed"], "New"), (["Closed"], "Rejected"),
    (["Rejected"], "Qualified"), (["Rejected"], "Closed"), (["Rejected"], "Contacted")])
def test_invalid_status_moves_are_refused(admin, submit, rows, setup, attempt):
    reference = submit()
    for step in setup:
        move(admin, reference, step)
    before = status_of(rows, reference)
    changes = len(rows(StatusChange))
    move(admin, reference, attempt)
    assert status_of(rows, reference) == before and len(rows(StatusChange)) == changes
    page = flashed(admin, reference)
    assert "cannot be moved" in page or "Use Assign" in page or "Qualify button" in page


def test_valid_status_path_and_reopen(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    move(admin, reference, "Contacted")
    qualify(admin, reference)
    assign(admin, reference, ident)
    for step in ("In Progress", "Completed", "Closed"):
        move(admin, reference, step)
    assert status_of(rows, reference) == "Closed"
    move(admin, reference, "New")  # Closed is final.
    assert status_of(rows, reference) == "Closed"
    other = submit()
    move(admin, other, "Rejected")
    move(admin, other, "New")  # A wrong rejection can be reopened.
    assert status_of(rows, other) == "New"


def test_cannot_reject_or_close_while_a_provider_is_assigned(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident)
    for step in ("Rejected", "Closed", "Qualified", "Completed", "Assigned"):
        move(admin, reference, step)
    assert status_of(rows, reference) == "Assigned" and len(active(rows)) == 1


def test_status_form_only_offers_valid_moves(admin, submit):
    reference = submit()
    body = admin.text(f"/enquiries/{reference}")
    assert '<option value="Contacted">Contacting Customer</option>' in body and "Completed</option>" not in body
    assert "Assigned</option>" not in body and "Qualified</option>" not in body


def test_status_with_no_provider_can_be_repaired(app, admin, submit, rows):
    reference = submit()
    [enquiry] = rows(Enquiry)
    with Session(app.extensions["engine"]) as db:  # An old inconsistent row.
        db.add(Workflow(enquiry_id=enquiry.id, status="Assigned"))
        db.commit()
    move(admin, reference, "Contacted")  # It cannot be Qualified by hand, only by qualifying.
    assert status_of(rows, reference) == "Contacted"


# ---- one active assignment ----------------------------------------------------------------

def test_only_one_active_assignment_per_enquiry(app, admin, submit, provider, rows):
    reference = submit()
    first, second = provider(), provider(mobile_number="9000000002", name="Second Painter")
    assign(admin, reference, first)
    assign(admin, reference, second)  # No reassignment confirmation: refused.
    assert [a.provider_id for a in active(rows)] == [first]
    assign(admin, reference, second, confirm_reassign="yes", reason="Closer to the customer")
    assert [a.provider_id for a in active(rows)] == [second]
    assert sorted(a.status for a in rows(Assignment)) == ["Active", "Replaced"]
    [enquiry] = rows(Enquiry)
    [consent] = rows(EnquiryConsent)
    with Session(app.extensions["engine"]) as db, pytest.raises(IntegrityError):  # Database rule.
        db.add(Assignment(enquiry_id=enquiry.id, provider_id=first, consent_id=consent.id,
                          assigned_by=1))
        db.commit()


def test_a_lost_race_is_reported_not_crashed(app, admin, submit, provider, rows, monkeypatch):
    reference, ident = submit(), provider()
    monkeypatch.setattr(services, "active_assignment", lambda db, enquiry: None)
    assign(admin, reference, ident)
    assign(admin, reference, ident)  # The check saw nothing; the unique index still holds.
    assert len(active(rows)) == 1
    assert "assigned by someone else" in flashed(admin, reference)


# ---- consent ------------------------------------------------------------------------------

def set_consent(app, **values):
    """Corrupt a stored consent the way bad data or tampering might (the database normally forbids it)."""
    with Session(app.extensions["engine"]) as db:
        db.execute(text("DROP TRIGGER IF EXISTS consent_no_update"))
        db.execute(update(EnquiryConsent).values(**values))
        db.commit()


@pytest.mark.parametrize("values,message", [
    ({"consent_text": consent_rules.WORDINGS["2026-12-v1"]["en"].format(brand="YOUR BRAND NAME")}, "placeholder"),
    ({"consent_text": consent_rules.WORDINGS["2026-12-v1"]["en"].format(brand="{brand}")}, "placeholder"),
    ({"consent_text": consent_rules.WORDINGS["2026-12-v1"]["en"].format(brand="X")}, "placeholder"),
    ({"consent_text": "I agree to anything."}, "does not match"),
    ({"consent_version": "2099-01-v9"}, "not known"),
    ({"language": "ta"}, "does not match"),
])
def test_bad_consent_blocks_assignment_and_is_left_untouched(app, admin, submit, provider, rows, values, message):
    reference, ident = submit(), provider()
    set_consent(app, **values)
    before = [(c.consent_text, c.consent_version, c.language) for c in rows(EnquiryConsent)]
    assign(admin, reference, ident)
    assert rows(Assignment) == []
    assert message in flashed(admin, reference) or message in admin.text(f"/enquiries/{reference}")
    assert [(c.consent_text, c.consent_version, c.language) for c in rows(EnquiryConsent)] == before


def test_placeholder_brand_consent_from_the_real_website_is_blocked(tmp_path, admin, provider):
    """The two consents in the live database were given while the brand was a placeholder."""
    from website.app import create_app as create_website
    from website.config import Settings
    from website.tests.conftest import Visitor
    placeholder = create_website(Settings(env="development", db_path=tmp_path / "enquiries.db",
                                          upload_dir=tmp_path / "uploads", secret_key="w" * 40,
                                          min_free_bytes=0))
    visitor = Visitor(placeholder)
    visitor.save()
    visitor.verify()
    assert visitor.consent().status_code == 303
    import re
    reference = re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]
    ident = provider()
    assign(admin, reference, ident)
    body = flashed(admin, reference)
    assert "placeholder" in body and "Provider assigned" not in body


@pytest.mark.parametrize("lang", ["en", "ta"])
def test_genuine_consent_wording_is_accepted(lang):
    text_ = consent_rules.WORDINGS["2026-12-v1"][lang].format(brand="Acme Home Services")
    assert consent_rules.problem(text_, "2026-12-v1", lang) is None


def test_consent_wording_matches_what_the_website_shows():
    """If the visible wording changes without a new version, old and new consents would differ."""
    from website.app.services import i18n
    tables = i18n.load()
    for lang in ("en", "ta"):
        assert tables[lang]["consent.text"] == consent_rules.WORDINGS[consent_rules.CURRENT_VERSION][lang]


# ---- provider data ------------------------------------------------------------------------

@pytest.mark.parametrize("changes", [
    {"name": "A"}, {"name": "  "}, {"name": "12345 6789"}, {"name": "-- ..."},
    {"mobile_number": "12345"}, {"mobile_number": "5876543210"}, {"mobile_number": ""},
    {"is_active": "maybe"}])
def test_invalid_provider_data_is_rejected(admin, rows, changes):
    response = admin.post("/providers/new", provider_form(**changes))
    assert response.status_code == 422 and rows(Provider) == []


def test_tamil_and_business_names_are_valid(admin, rows):
    assert admin.post("/providers/new", provider_form(name="முருகன் பெயிண்டிங்")).status_code == 303
    assert admin.post("/providers/new", provider_form(name="A1 Paints", mobile_number="9000000002")).status_code == 303


def test_database_refuses_bad_provider_rows_even_without_the_app(app):
    def insert(name, mobile):
        with Session(app.extensions["engine"]) as db:
            db.execute(text(
                "INSERT INTO providers (name, mobile_number, district, does_painting, contact_status,"
                " agreement_state, created_at, updated_at) VALUES (:n, :m, 'Coimbatore', 1, 'Not tried',"
                " 'Not Contacted', '2026-01-01', '2026-01-01')"), {"n": name, "m": mobile})
            db.commit()
    for name, mobile in (("", "+919876543210"), ("A", "+919876543210"), ("Ok Name", "9876543210"),
                         ("Ok Name", "+915876543210"), ("Ok Name", "+91987654321")):
        with pytest.raises(IntegrityError):
            insert(name, mobile)
    insert("Ok Name", "+919876543210")


def test_active_flag_is_separate_from_agreement_state(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    page = f"/providers/{ident}"
    response = admin.post(page, provider_form(is_active="no"))
    assert response.status_code == 422  # A reason is needed.
    assert admin.post(page, provider_form(is_active="no", active_reason="On leave until January")).status_code == 303
    [saved] = rows(Provider)
    assert saved.is_active is False and saved.agreement_state == "Approved"
    [change] = rows(ActivityChange)
    assert (change.previous_active, change.new_active, change.reason) == (True, False, "On leave until January")
    assign(admin, reference, ident)  # An inactive provider is not assignable.
    assert rows(Assignment) == [] and "inactive" in flashed(admin, reference)
    # Saving without the field leaves it unchanged; choosing Active restores it with history.
    assert admin.post(page, provider_form()).status_code == 303
    assert rows(Provider)[0].is_active is False
    assert admin.post(page, provider_form(is_active="yes")).status_code == 303
    assert rows(Provider)[0].is_active is True and len(rows(ActivityChange)) == 2
    assign(admin, reference, ident)
    assert len(active(rows)) == 1


def test_inactive_history_is_append_only(app, admin, provider, rows):
    ident = provider()
    admin.post(f"/providers/{ident}", provider_form(is_active="no", active_reason="Paused for a month"))
    with Session(app.extensions["engine"]) as db:
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE provider_activity_history SET reason = 'x'"))
        db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(text("DELETE FROM provider_activity_history"))


def test_migration_keeps_providers_and_derives_active_from_legacy_inactive(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for name in ("0001_initial.sql", "0002_admin.sql"):
        shutil.copy(database.MIGRATIONS / name, old)
    path = tmp_path / "e.db"
    assert database.migrate(path, old) == 2
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at)"
                     " VALUES ('a', 'x', '2026-01-01', '2026-01-01')")
        for number, state in (("+919000000001", "Approved"), ("+919000000002", "Inactive")):
            conn.execute(
                "INSERT INTO providers (name, mobile_number, district, does_painting, contact_status,"
                " agreement_state, notes, created_at, updated_at) VALUES ('Old Name', ?, 'Coimbatore', 1,"
                " 'Reached', ?, 'keep me', '2026-01-01', '2026-01-01')", (number, state))
    assert database.migrate(path) == 9
    assert len(list((tmp_path / "backups").iterdir())) == 1  # Backed up before upgrading.
    with sqlite3.connect(path) as conn:
        rows_ = conn.execute("SELECT agreement_state, is_active, notes, onboarding_status, "
                             "verification_status, terms_status FROM providers ORDER BY id").fetchall()
    # Nothing becomes verified or terms-accepted by migration; old "Approved" must be re-verified.
    assert rows_ == [("Approved", 1, "keep me", "Verification Pending", "Not Started", "Not Presented"),
                     ("Inactive", 0, "keep me", "Prospect", "Not Started", "Not Presented")]


def test_a_legacy_inactive_provider_can_still_be_edited(app, admin, rows):
    with Session(app.extensions["engine"]) as db:
        db.execute(text(
            "INSERT INTO providers (name, mobile_number, district, does_painting, contact_status,"
            " agreement_state, is_active, created_at, updated_at) VALUES ('Old Name', '+919000000009',"
            " 'Coimbatore', 1, 'Reached', 'Inactive', 0, '2026-01-01', '2026-01-01')"))
        db.commit()
    ident = rows(Provider)[0].id
    assert "Inactive" in admin.text(f"/providers/{ident}")
    response = admin.post(f"/providers/{ident}", provider_form(
        name="Old Name", mobile_number="9000000009"))
    assert response.status_code == 303
    [saved] = rows(Provider)
    assert saved.is_active is False and saved.agreement_state == "Inactive"  # Kept as it was.
    assert saved.onboarding_status == "Prospect"


# ---- startup safety -----------------------------------------------------------------------

def test_no_password_is_refused_outside_development(settings):
    assert settings.env == "production"
    with pytest.raises(ConfigError, match="development"):
        create_app(replace(settings, no_password=True))
    create_app(replace(settings, no_password=True, env="development"))


def test_the_launch_command_refuses_to_run_open_in_production():
    import os
    env = {**os.environ, "ADMIN_ENV": "production"}
    done = subprocess.run([sys.executable, "-m", "admin", "--no-password"], cwd=PROJECT_ROOT,
                          env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode != 0 and "Refusing to start" in done.stderr


def test_admin_env_must_be_valid(monkeypatch):
    monkeypatch.setenv("ADMIN_ENV", "staging")
    with pytest.raises(ConfigError):
        load_settings()
    monkeypatch.setenv("ADMIN_ENV", "development")
    assert load_settings().development
    monkeypatch.delenv("ADMIN_ENV")
    assert not load_settings().development  # Safe by default.


def test_open_mode_rejects_proxied_requests_and_keeps_csrf(settings, submit):
    reference = submit()
    open_app = create_app(replace(settings, no_password=True, env="development"))
    client = open_app.test_client()
    url = "https://127.0.0.1:8781/"
    assert client.get(url).status_code == 200
    for header in ("X-Forwarded-For", "X-Real-Ip", "Forwarded", "X-Forwarded-Host"):
        assert client.get(url, headers={header: "203.0.113.9"}).status_code == 403
    assert client.get(url, environ_base={"REMOTE_ADDR": "203.0.113.9"}).status_code == 403
    assert client.post(f"{url}enquiries/{reference}/notes", data={"body": "x"}).status_code == 400


def test_password_mode_still_protects_every_page_and_form(anonymous, admin, submit):
    reference = submit()
    assert anonymous.get(f"/enquiries/{reference}").headers["Location"] == "/login"
    assert anonymous.post("/login", {"username": "operator", "password": PASSWORD}, csrf=False).status_code == 400
    assert admin.post(f"/enquiries/{reference}/notes", {"body": "x"}, csrf=False).status_code == 400
    assert Admin(admin.client.application).get("/").status_code == 303
