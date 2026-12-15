"""Phase 2 tests: provider onboarding, verification and commercial terms."""
import re
import shutil
import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin import onboarding
from admin.models import (ActivityChange, Assignment, Provider, ProviderAgreement, ProviderCheck,
                          ProviderEvent)
from website.app.models import Enquiry
from website.app.services import db as database
from website.app.services.validation import IST

from .conftest import CHECK_KEYS, advance, provider_form, terms_form, verification_form
from .test_admin import assign, flashed


def one(rows):
    [provider] = rows(Provider)
    return provider


def page(admin, ident, path=""):
    return admin.text(f"/providers/{ident}{path}")


def post(admin, ident, path, data):
    return admin.post(f"/providers/{ident}/{path}", data)


def events(rows):
    return [e.summary for e in rows(ProviderEvent)]


def create(admin, **changes):
    response = admin.post("/providers/new", provider_form(**changes))
    assert response.status_code == 303, re.findall(r'role="alert">([^<]+)', response.get_data(as_text=True))
    return int(response.headers["Location"].rsplit("/", 1)[1])


def error_of(response):
    assert response.status_code == 422
    return re.findall(r'role="alert">([^<]+)', response.get_data(as_text=True))[-1]


# ---- creation and editing -----------------------------------------------------------------

def test_no_providers_exist_until_an_admin_adds_them(admin, rows):
    assert rows(Provider) == []
    assert "No providers match" in admin.text("/providers")


def test_a_new_provider_starts_unverified_and_unapproved(admin, rows):
    ident = create(admin, name="Murugan Painting Works", website="murugan-paints.example.com",
                   maps_url="https://maps.app.goo.gl/abc123", alternate_number="98400 11223",
                   min_project_value="5,000", max_project_value="150000", team_type="Own team",
                   service_area_notes="Palladam and Tiruppur town", follow_up_on=datetime.now(IST).date().isoformat(),
                   localities=["CBE-peelamedu", "TPR-palladam", "TPR-kangeyam", "TPR-perumanallur"], availability_notes="Free from January")
    p = one(rows)
    assert (p.onboarding_status, p.verification_status, p.terms_status) == ("Prospect", "Not Started", "Not Presented")
    assert p.is_active and rows(ProviderCheck) == [] and rows(ProviderAgreement) == []
    assert (p.contact_person, p.alternate_number, p.website) == ("Ravi Kumar", "+919840011223", "https://murugan-paints.example.com")
    assert (p.min_project_value, p.max_project_value, p.team_type) == (5000, 150000, "Own team")
    assert p.accepting_projects is True
    assert (p.does_interior, p.does_exterior, p.does_new_house, p.does_repainting) == (True, True, False, False)
    assert sorted(p.locality_names) == ["Kangeyam", "Palladam", "Peelamedu", "Perumanallur"]
    assert events(rows) == ["Provider added."]
    assert "Cannot receive enquiries yet" in page(admin, ident)


def test_tamil_business_names_and_contact_people_work(admin, rows):
    create(admin, name="முருகன் பெயிண்டிங் வொர்க்ஸ்", contact_person="முருகன்")
    assert one(rows).name == "முருகன் பெயிண்டிங் வொர்க்ஸ்"
    assert "முருகன் பெயிண்டிங்" in admin.text("/providers")


@pytest.mark.parametrize("changes,message", [
    ({"mobile_number": "12345"}, "10-digit"), ({"mobile_number": "5876543210"}, "10-digit"),
    ({"alternate_number": "12345"}, "alternate"), ({"alternate_number": "9000000001"}, "differ"),
    ({"name": "12345"}, "business name"), ({"name": "X"}, "business name"),
    ({"contact_person": "9"}, "Contact person"), ({"business_address": ""}, "business address"),
    ({"business_address": "abc"}, "business address"),
    ({"website": "javascript:alert(1)"}, "Website"), ({"website": "ftp://x.example.com"}, "Website"),
    ({"website": "http://user:pw@example.com"}, "Website"), ({"website": "not a url"}, "Website"),
    ({"maps_url": "https://evil.example.com/maps"}, "Google Maps"), ({"maps_url": "http://maps.app.goo.gl/x"}, "Google Maps"),
    ({"maps_url": "javascript:1"}, "Google Maps"),
    ({"painting_types": ["interior", "bogus"]}, "painting types"),
    ({"services": "plumbing", "painting_types": ["interior"]}, "House painting"),
    ({"localities": ["Atlantis"]}, "from the list"), ({"localities": ["Peelamedu"]}, "from the list"),   # A name, not a code.
    ({"min_project_value": "9000", "max_project_value": "100"}, "minimum"),
    ({"min_project_value": "-5"}, "rupees"), ({"max_project_value": "lots"}, "rupees"),
    ({"follow_up_on": "tomorrow"}, "Follow-up"), ({"follow_up_on": "2099-01-01"}, "out of range"),
    ({"team_type": "Army"}, "team type"), ({"accepting_projects": "perhaps"}, "accepting"),
    ({"district": "Chennai"}, "district")])
def test_profile_validation(admin, rows, changes, message):
    assert message.lower() in error_of(admin.post("/providers/new", provider_form(**changes))).lower()
    assert rows(Provider) == []


def test_duplicate_numbers_are_refused(admin, rows):
    create(admin)
    assert "mobile" in error_of(admin.post("/providers/new", provider_form(name="Other"))).lower()
    assert "alternate" in error_of(admin.post("/providers/new", provider_form(
        name="Other", mobile_number="9000000002", alternate_number="9000000001"))).lower()
    assert len(rows(Provider)) == 1


def test_business_address_and_service_coverage_are_separate(admin, rows):
    create(admin, business_address="Coimbatore, Peelamedu", localities=["TPR-palladam"], district="Coimbatore")
    p = one(rows)
    assert p.business_address == "Coimbatore, Peelamedu" and p.locality_names == ["Palladam"]
    assert p.locality == "Peelamedu"


def test_editing_records_what_changed_without_changing_status(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    assert admin.post(f"/providers/{ident}", provider_form(
        name="Renamed Painters", availability_notes="Weekends", localities=["TPR-palladam", "TPR-kangeyam"])).status_code == 303
    p = one(rows)
    assert p.name == "Renamed Painters" and p.onboarding_status == "Interested"
    assert sorted(p.locality_names) == ["Kangeyam", "Palladam"]
    assert any(s.startswith("Profile updated:") and "name" in s and "service coverage" in s for s in events(rows))
    assert "Renamed Painters" in page(admin, ident)


def test_the_edit_form_shows_saved_values(admin):
    ident = create(admin, website="https://example.com", localities=["TPR-palladam", "TPR-kangeyam"])
    body = admin.text(f"/providers/{ident}/edit")
    assert 'value="Test Painter"' in body and 'value="https://example.com"' in body
    assert 'value="TPR-palladam" checked' in body and 'value="TPR-kangeyam" checked' in body and "Cancel" in body


# ---- verification checklist ---------------------------------------------------------------

def test_interest_does_not_verify_and_checks_start_empty(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    p = one(rows)
    assert (p.onboarding_status, p.verification_status, p.terms_status) == ("Interested", "Not Started", "Not Presented")
    assert rows(ProviderCheck) == []
    assert "7 checks" not in page(admin, ident) and "0 of 7 checked" in page(admin, ident)


def test_verification_needs_interest_first(admin, rows):
    ident = create(admin)
    post(admin, ident, "verification", verification_form())
    assert rows(ProviderCheck) == [] and "Interested before verifying" in page(admin, ident)


def test_every_ticked_item_needs_written_evidence(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "verification", verification_form(evidence_identity=""))
    assert rows(ProviderCheck) == [] and "Do not tick an item you have not actually checked" in page(admin, ident)
    post(admin, ident, "verification", {"check_phone": "yes", "evidence_phone": "ok"})
    assert rows(ProviderCheck) == []


def test_partial_then_full_verification_records_who_and_when(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "verification", {"check_identity": "yes", "evidence_identity": "Saw GST certificate",
                                        "check_phone": "yes", "evidence_phone": "Called back on this number"})
    p = one(rows)
    assert p.verification_status == "In Progress" and p.verified_at is None
    assert p.onboarding_status == "Verification Pending"       # Started automatically.
    post(admin, ident, "verification", verification_form(verification_notes="Visited the shop."))
    p = one(rows)
    assert p.verification_status == "Verified" and p.verified_by == 1 and p.verified_at
    assert p.verification_notes == "Visited the shop." and p.onboarding_status == "Verification Pending"
    assert {c.item for c in rows(ProviderCheck) if c.done} == set(CHECK_KEYS)
    assert any("Verification: In Progress → Verified" in s for s in events(rows))
    assert "operator" in page(admin, ident)


@pytest.mark.parametrize("item,changes,message", [
    ("house_painting", {"services": "plumbing", "painting_types": [], "localities": ["CBE-peelamedu", "TPR-palladam"]}, "House painting"),
    ("capabilities", {"painting_types": ["new_house", "repainting"]}, "interior"),
    ("coverage", {"localities": []}, "switched on"),
    ("coverage", {"localities": ["TPR-avinashi"]}, "switched on"),      # Only a place that is off.
    ("accepting", {"accepting_projects": "no"}, "accepting"),
    ("contact_person", {"contact_person": ""}, "contact person")])
def test_items_the_profile_does_not_support_cannot_be_ticked(admin, rows, item, changes, message):
    ident = create(admin, **changes)
    advance(admin, ident, "Interested")
    post(admin, ident, "verification", {f"check_{item}": "yes", f"evidence_{item}": "Confirmed by phone"})
    assert rows(ProviderCheck) == [] and message.lower() in page(admin, ident).lower()


def test_unticking_steps_verification_and_status_back(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Verified")
    assert one(rows).onboarding_status == "Verified"
    post(admin, ident, "verification", verification_form(check_accepting=None))
    p = one(rows)
    assert p.verification_status == "In Progress" and p.onboarding_status == "Verification Pending"
    assert p.verified_at is None and p.verified_by is None
    assert any("Moved back automatically" in s for s in events(rows))


@pytest.mark.parametrize("edit,item", [
    ({"mobile_number": "9000000077"}, "phone"), ({"name": "A Different Business"}, "identity"),
    ({"business_address": "99 New Road, Palladam"}, "identity"), ({"contact_person": "Somebody Else"}, "contact_person"),
    ({"localities": []}, "coverage"),
    ({"localities": ["TPR-avinashi"]}, "coverage"),
    ({"accepting_projects": "no"}, "accepting"), ({"painting_types": ["new_house"]}, "capabilities")])
def test_profile_edits_withdraw_the_checks_they_undermine(admin, rows, edit, item):
    ident = create(admin)
    advance(admin, ident, "Approved")
    assert admin.post(f"/providers/{ident}", provider_form(**edit)).status_code == 303
    p = one(rows)
    assert item not in {c.item for c in rows(ProviderCheck) if c.done}
    assert p.verification_status == "In Progress" and p.onboarding_status == "Verification Pending"
    assert any("withdrawn" in s for s in events(rows))
    assert onboarding.eligibility_problems(p)


def test_an_unrelated_edit_keeps_verification(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Approved")
    admin.post(f"/providers/{ident}", provider_form(notes="Prefers morning calls", website="https://example.com"))
    assert (one(rows).onboarding_status, one(rows).verification_status) == ("Approved", "Verified")


# ---- commercial terms ---------------------------------------------------------------------

def test_terms_are_never_accepted_automatically(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Verified")
    p = one(rows)
    assert p.terms_status == "Not Presented" and p.terms_accepted_at is None and rows(ProviderAgreement) == []
    post(admin, ident, "status", {"status": "Terms Agreed"})
    assert one(rows).onboarding_status == "Verified"
    assert "not been recorded as accepted" in page(admin, ident)


@pytest.mark.parametrize("changes,message", [
    ({"provider_agreed": None}, "personally agreed"), ({"evidence": "ok"}, "how the agreement"),
    ({"agreed_at": ""}, "date and time"), ({"agreed_at": "yesterday"}, "date and time"),
    ({"agreed_at": (datetime.now(IST) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")}, "future"),
    ({"agreed_at": "2020-01-01T10:00"}, "two years"),
    ({"free_leads": "two"}, "whole numbers"), ({"price_rupees": "-1"}, "whole numbers"),
    ({"dispute_policy": "short"}, "dispute policy"), ({"action": "Maybe"}, "Choose what to record")])
def test_accepting_terms_needs_explicit_confirmation_time_and_evidence(admin, rows, changes, message):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "terms", terms_form(**changes))
    assert rows(ProviderAgreement) == [] and message.lower() in page(admin, ident).lower()
    assert one(rows).terms_status == "Not Presented"


def test_recording_acceptance_stores_terms_time_evidence_and_admin(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "terms", terms_form(price_rupees="99", free_leads="2", notes="Happy with it"))
    [record] = rows(ProviderAgreement)
    assert (record.action, record.free_leads, record.price_rupees, record.recorded_by) == ("Accepted", 2, 99, 1)
    assert record.terms_version == onboarding.PILOT_TERMS["terms_version"]
    assert record.payment_method.startswith("UPI") and record.evidence == "Agreed on a phone call"
    assert record.agreed_at and record.recorded_at and record.notes == "Happy with it"
    p = one(rows)
    assert p.terms_status == "Accepted" and p.terms_accepted_at == record.agreed_at
    assert p.onboarding_status == "Interested" and p.verification_status == "Not Started"  # Terms alone approve nothing.
    assert "Accepted" in page(admin, ident) and "Agreed on a phone call" in page(admin, ident)


def test_terms_can_be_presented_declined_and_re_recorded_with_history(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "terms", terms_form("Presented"))
    assert one(rows).terms_status == "Presented"
    post(admin, ident, "terms", terms_form("Declined"))               # Needs a reason.
    assert one(rows).terms_status == "Presented"
    post(admin, ident, "terms", terms_form("Declined", notes="Wants a lower price"))
    assert one(rows).terms_status == "Declined"
    post(admin, ident, "terms", terms_form("Accepted", price_rupees="79"))
    assert [(a.action, a.price_rupees) for a in rows(ProviderAgreement)] == [
        ("Presented", 99), ("Declined", 99), ("Accepted", 79)]


def test_agreement_records_cannot_be_edited_or_deleted(app, admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "terms", terms_form())
    for sql in ("UPDATE provider_agreements SET price_rupees = 1", "DELETE FROM provider_agreements",
                "UPDATE provider_events SET summary = 'x'", "DELETE FROM provider_events"):
        with Session(app.extensions["engine"]) as db, pytest.raises(IntegrityError):
            db.execute(text(sql))


def test_the_database_refuses_acceptance_without_evidence(app, admin, rows):
    ident = create(admin)
    with Session(app.extensions["engine"]) as db, pytest.raises(IntegrityError):
        db.execute(text(
            "INSERT INTO provider_agreements (provider_id, action, terms_version, pricing_model, free_leads,"
            " price_rupees, payment_method, dispute_policy, agreed_at, recorded_by, recorded_at) VALUES"
            f" ({ident}, 'Accepted', 'v', 'p', 2, 99, 'UPI', 'policy', '2026-01-01', 1, '2026-01-01')"))


# ---- onboarding status rules --------------------------------------------------------------

LEGAL = {"Prospect": {"Contacted", "Interested", "Rejected"}, "Contacted": {"Interested", "Rejected"},
         "Interested": {"Contacted", "Verification Pending", "Rejected"}}


@pytest.mark.parametrize("start,target", [("Prospect", "Verified"), ("Prospect", "Approved"),
                                          ("Prospect", "Terms Agreed"), ("Prospect", "Verification Pending"),
                                          ("Contacted", "Verification Pending"), ("Interested", "Approved"),
                                          ("Interested", "Verified"), ("Interested", "Prospect")])
def test_status_moves_outside_the_rules_are_refused(admin, rows, start, target):
    ident = create(admin)
    if start != "Prospect":
        post(admin, ident, "status", {"status": start})
    post(admin, ident, "status", {"status": target, "confirm_approval": "yes"})
    assert one(rows).onboarding_status == start


def test_the_full_path_to_approved(admin, rows):
    ident = create(admin)
    for status in ("Contacted", "Interested"):
        post(admin, ident, "status", {"status": status})
    post(admin, ident, "status", {"status": "Verification Pending"})
    post(admin, ident, "verification", verification_form())
    post(admin, ident, "status", {"status": "Verified"})
    assert one(rows).onboarding_status == "Verified"
    post(admin, ident, "terms", terms_form())
    assert one(rows).onboarding_status == "Verified"                       # Terms do not move it.
    post(admin, ident, "status", {"status": "Terms Agreed"})
    post(admin, ident, "status", {"status": "Approved"})                   # No confirmation: refused.
    assert one(rows).onboarding_status == "Terms Agreed"
    post(admin, ident, "status", {"status": "Approved", "confirm_approval": "yes"})
    assert one(rows).onboarding_status == "Approved" and one(rows).agreement_state == "Approved"
    assert "Can receive enquiries" in page(admin, ident)
    assert [s for s in events(rows) if s.startswith("Onboarding:")][-1].startswith("Onboarding: Terms Agreed → Approved")


def test_verified_needs_the_checklist_and_terms_agreed_needs_terms(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "status", {"status": "Verification Pending"})
    post(admin, ident, "status", {"status": "Verified"})
    assert one(rows).onboarding_status == "Verification Pending"
    assert "Verification is not complete" in page(admin, ident)


def test_rejecting_needs_a_reason_and_can_be_reopened(admin, rows):
    ident = create(admin)
    post(admin, ident, "status", {"status": "Rejected"})
    assert one(rows).onboarding_status == "Prospect"
    post(admin, ident, "status", {"status": "Rejected", "reason": "Does not do house painting"})
    p = one(rows)
    assert p.onboarding_status == "Rejected" and p.rejection_reason == "Does not do house painting"
    post(admin, ident, "verification", verification_form())     # Nothing else can be recorded.
    post(admin, ident, "terms", terms_form())
    assert rows(ProviderCheck) == [] and rows(ProviderAgreement) == []
    post(admin, ident, "status", {"status": "Prospect"})        # Reopening needs a reason too.
    assert one(rows).onboarding_status == "Rejected"
    post(admin, ident, "status", {"status": "Prospect", "reason": "Changed their mind"})
    assert one(rows).onboarding_status == "Prospect" and one(rows).rejection_reason is None


def test_declining_terms_steps_an_approved_provider_back(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Approved")
    post(admin, ident, "terms", terms_form("Declined", notes="Withdrew from the pilot"))
    p = one(rows)
    assert p.terms_status == "Declined" and p.onboarding_status == "Verified"
    assert onboarding.eligibility_problems(p)


# ---- backend enforcement (the database, not the form) -------------------------------------

def sql(app, statement, **params):
    with Session(app.extensions["engine"]) as db:
        db.execute(text(statement), params)
        db.commit()


@pytest.mark.parametrize("status", ["Verified", "Terms Agreed", "Approved"])
def test_the_database_refuses_a_status_the_facts_do_not_support(app, admin, status):
    ident = create(admin)
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE providers SET onboarding_status = :s WHERE id = :i", s=status, i=ident)


def test_the_database_refuses_verified_without_all_seven_checks(app, admin, rows):
    ident = create(admin)
    advance(admin, ident, "Interested")
    post(admin, ident, "verification", {"check_identity": "yes", "evidence_identity": "Saw the licence"})
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE providers SET verification_status = 'Verified' WHERE id = :i", i=ident)
    with pytest.raises(IntegrityError):  # A tick without evidence.
        sql(app, "INSERT INTO provider_checks VALUES (:i, 'phone', 1, NULL, 1, '2026-01-01')", i=ident)


def test_the_database_refuses_assignments_to_anyone_not_approved(app, admin, submit, rows):
    submit()
    ident = create(admin)
    enquiry = rows(Enquiry)[0]
    for _ in range(1):
        with pytest.raises(IntegrityError):
            sql(app, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by,"
                     " assigned_at) VALUES (:e, :p, 1, 'Active', 1, '2026-01-01')", e=enquiry.id, p=ident)


def test_only_a_fully_approved_active_provider_can_be_assigned(admin, submit, provider, rows):
    reference = submit()
    stages = {name: provider(stage=name, name=f"P {name}", mobile_number=f"900000{i:04d}")
              for i, name in enumerate(("Interested", "Verification Pending", "Verified", "Terms Agreed", "Rejected"), 10)}
    for name, ident in stages.items():
        assign(admin, reference, ident)
        assert rows(Assignment) == [], name
    inactive = provider(name="Paused", mobile_number="9000000030", is_active="no", active_reason="On leave")
    assign(admin, reference, inactive)
    assert rows(Assignment) == [] and "inactive" in flashed(admin, reference)
    ready = provider(name="Ready", mobile_number="9000000031")
    assign(admin, reference, ready)
    assert [a.provider_id for a in rows(Assignment)] == [ready]


def test_rejecting_a_provider_who_holds_a_lead_flags_the_assignment(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident)
    post(admin, ident, "status", {"status": "Rejected", "reason": "Complaints from customers"})
    assert "no longer meets the rules" in flashed(admin, reference)


def test_a_legacy_approved_provider_must_be_verified_again(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for name in ("0001_initial.sql", "0002_admin.sql", "0003_phase1_stabilise.sql"):
        shutil.copy(database.MIGRATIONS / name, old)
    path = tmp_path / "e.db"
    database.migrate(path, old)
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO providers (name, mobile_number, district, does_painting, contact_status, agreement_state,"
                     " created_at, updated_at) VALUES ('Old Painter', '+919000000001', 'Tiruppur', 1, 'Reached', 'Approved',"
                     " '2026-01-01', '2026-01-01')")
        conn.execute("INSERT INTO provider_agreement_history (provider_id, previous_state, new_state, evidence, admin_id, changed_at)"
                     " VALUES (1, NULL, 'Approved', 'Told us on the phone', 1, '2026-01-02')")
    assert database.migrate(path) == 9
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT onboarding_status, verification_status, terms_status, is_active, name FROM providers").fetchone()
        assert row == ("Verification Pending", "Not Started", "Not Presented", 1, "Old Painter")
        assert conn.execute("SELECT evidence FROM provider_agreement_history").fetchone()[0] == "Told us on the phone"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert len(list((tmp_path / "backups").iterdir())) == 1


# ---- active / inactive stays separate -----------------------------------------------------

def test_active_flag_never_changes_onboarding_status(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Approved")
    post(admin, ident, "active", {"is_active": "no"})                     # Needs a reason.
    assert one(rows).is_active is True
    post(admin, ident, "active", {"is_active": "no", "active_reason": "Away until March"})
    p = one(rows)
    assert (p.is_active, p.onboarding_status, p.verification_status, p.terms_status) == (False, "Approved", "Verified", "Accepted")
    assert onboarding.eligibility_problems(p) == ["The provider is inactive."]
    post(admin, ident, "active", {"is_active": "no", "active_reason": "again"})   # Already inactive.
    post(admin, ident, "active", {"is_active": "yes"})
    p = one(rows)
    assert p.is_active and p.onboarding_status == "Approved" and onboarding.eligibility_problems(p) == []
    assert [(c.previous_active, c.new_active) for c in rows(ActivityChange)] == [(True, False), (False, True)]
    assert "Made inactive: Away until March" in events(rows) and "Made active." in events(rows)


def test_rejecting_does_not_touch_the_active_flag(admin, rows):
    ident = create(admin)
    post(admin, ident, "status", {"status": "Rejected", "reason": "Not a painter"})
    assert one(rows).is_active is True and one(rows).onboarding_status == "Rejected"


# ---- listing, search, filters, counts -----------------------------------------------------

@pytest.fixture
def roster(admin):
    """Providers at different stages, with different places."""
    def make(name, mobile, stage, **extra):
        ident = create(admin, name=name, mobile_number=mobile, contact_person=extra.pop("contact_person", "Some Person"), **extra)
        if stage == "Rejected":
            post(admin, ident, "status", {"status": "Rejected", "reason": "Not suitable"})
        elif stage != "Prospect":
            advance(admin, ident, stage)
        return ident
    ids = {
        "a": make("Alpha Painters", "9000000011", "Prospect", district="Tiruppur", localities=["TPR-palladam", "TPR-avinashi"]),
        "b": make("Bravo Colours", "9000000012", "Interested", contact_person="Suresh Babu"),
        "c": make("Charlie Coats", "9000000013", "Verification Pending", alternate_number="9444400001"),
        "d": make("முருகன் பெயிண்டிங்", "9000000014", "Verified", district="Tiruppur", localities=["TPR-palladam"]),
        "e": make("Echo Walls", "9000000015", "Terms Agreed"),
        "f": make("Foxtrot Paints", "9000000016", "Approved", district="Tiruppur", localities=["TPR-palladam", "TPR-udumalpet"]),
        "g": make("Golf Rejected", "9000000017", "Rejected"),
    }
    post(admin, ids["f"], "active", {"is_active": "no", "active_reason": "Away this month"})
    post(admin, ids["b"], "status", {"status": "Contacted"})
    return ids


def names(admin, **filters):
    body = admin.post("/providers", {"page": "1", **filters}).get_data(as_text=True)
    return sorted(re.findall(r'href="/providers/\d+">([^<]+)</a>', body))


def test_counts_are_exact_and_statuses_are_not_mixed(admin, roster, rows):
    body = admin.text("/providers")
    cards = dict(re.findall(r'<span class="muted">([^<]+)</span><strong>(\d+)</strong>', body))
    assert cards == {"Total providers": "7", "Prospects": "1", "Contacted": "1", "Interested": "0",
                     "Verification pending": "1", "Verified": "1", "Terms agreed": "1", "Approved": "1",
                     "Rejected": "1", "Inactive": "1"}
    counts = onboarding.summary(Session(admin.client.application.extensions["engine"]))
    assert sum(counts[s] for s in ("Prospect", "Contacted", "Interested", "Verification Pending", "Verified",
                                   "Terms Agreed", "Approved", "Rejected")) == counts["Total"] == 7


def test_search_by_name_contact_and_mobile(admin, roster):
    assert names(admin, q="alpha") == ["Alpha Painters"]
    assert names(admin, q="முருகன்") == ["முருகன் பெயிண்டிங்"]
    assert names(admin, q="suresh") == ["Bravo Colours"]
    for term in ("9000000013", "+91 90000 00013", "90000 00013", "00013"):
        assert names(admin, q=term) == ["Charlie Coats"], term
    assert names(admin, q="9444400001") == ["Charlie Coats"]              # Alternate number.
    assert names(admin, q="no such painter") == []
    assert names(admin, q="%") == [] and names(admin, q="_") == []        # Wildcards are literal.


def test_filters_by_district_locality_status_verification_terms_and_active(admin, roster):
    assert names(admin, district="Tiruppur") == ["Alpha Painters", "Foxtrot Paints", "முருகன் பெயிண்டிங்"]
    assert names(admin, locality="Udumalpet") == ["Foxtrot Paints"]
    assert names(admin, locality="udumalpet") == ["Foxtrot Paints"]
    assert names(admin, onboarding="Approved") == ["Foxtrot Paints"]
    assert names(admin, onboarding="Rejected") == ["Golf Rejected"]
    # Charlie's checklist is complete but nobody has moved them on to Verified yet: the two are separate.
    assert names(admin, verification="Verified") == ["Charlie Coats", "Echo Walls", "Foxtrot Paints", "முருகன் பெயிண்டிங்"]
    assert names(admin, verification="Not Started") == ["Alpha Painters", "Bravo Colours", "Golf Rejected"]
    assert names(admin, terms="Accepted") == ["Echo Walls", "Foxtrot Paints"]
    assert names(admin, active="no") == ["Foxtrot Paints"] and len(names(admin, active="yes")) == 6
    assert names(admin, district="Tiruppur", onboarding="Approved", terms="Accepted", locality="Palladam") == ["Foxtrot Paints"]
    assert names(admin, district="Tiruppur", onboarding="Rejected") == []
    assert len(names(admin, onboarding="Bogus", district="Atlantis")) == 7       # Unknown values are ignored.


def test_card_links_filter_the_list(admin, roster):
    body = admin.text("/providers?onboarding=Verified")
    assert "முருகன் பெயிண்டிங்" in body and "Alpha Painters" not in body
    assert "Foxtrot" in admin.text("/providers?active=no") and "Alpha" not in admin.text("/providers?active=no")


def test_follow_up_filter_and_overdue_marking(admin, rows):
    today = datetime.now(IST).date()
    due = create(admin, name="Due Painters", follow_up_on=today.isoformat())
    create(admin, name="Later Painters", mobile_number="9000000002", follow_up_on=(today + timedelta(days=30)).isoformat())
    create(admin, name="Never Painters", mobile_number="9000000003")
    assert names(admin, follow_up="due") == ["Due Painters"]
    assert "text-red-700" in admin.text("/providers")


def test_pagination(admin, roster, monkeypatch):
    monkeypatch.setattr(onboarding, "PAGE_SIZE", 3)
    first = admin.post("/providers", {"page": "1"}).get_data(as_text=True)
    third = admin.post("/providers", {"page": "3"}).get_data(as_text=True)
    assert "Page 1 of 3" in first and "Page 3 of 3" in third and "Next" in first and "Next" not in third
    assert len(re.findall(r'href="/providers/\d+">', first)) == 3 and len(re.findall(r'href="/providers/\d+">', third)) == 1
    assert "Page 3 of 3" in admin.post("/providers", {"page": "99"}).get_data(as_text=True)


# ---- security -----------------------------------------------------------------------------

def test_every_provider_page_and_action_requires_login(anonymous, admin):
    ident = create(admin)
    for path in ("/providers", "/providers/new", f"/providers/{ident}", f"/providers/{ident}/edit"):
        assert anonymous.get(path).headers["Location"] == "/login", path
    for action in ("verification", "terms", "status", "active"):
        response = anonymous.post(f"/providers/{ident}/{action}", {"status": "Approved"})
        assert response.status_code == 303 and response.headers["Location"] == "/login", action


def test_every_provider_action_checks_the_csrf_token(admin, rows):
    ident = create(admin)
    for action in ("verification", "terms", "status", "active"):
        assert admin.post(f"/providers/{ident}/{action}", {"status": "Rejected", "reason": "Not wanted"}, csrf=False).status_code == 400
    assert admin.post(f"/providers/{ident}", provider_form(name="Hacked"), csrf=False).status_code == 400
    assert admin.post("/providers", {"q": "x"}, csrf=False).status_code == 400
    p = one(rows)
    assert p.name == "Test Painter" and p.onboarding_status == "Prospect"


def test_unknown_provider_ids_are_404_not_errors(admin):
    for path in ("/providers/999", "/providers/999/edit"):
        assert admin.get(path).status_code == 404
    for action in ("verification", "terms", "status", "active"):
        assert admin.post(f"/providers/999/{action}", {}).status_code == 404


def test_provider_text_is_escaped_and_links_are_safe(admin):
    ident = create(admin, name='<script>alert(1)</script> Paints', notes="<img src=x onerror=alert(1)>",
                   website="https://example.com/?a=1&b=<2>", maps_url="https://www.google.com/maps/place/Palladam")
    body = page(admin, ident)
    assert "<script>alert" not in body and "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<img src=x" not in body
    assert 'href="https://www.google.com/maps/place/Palladam" target="_blank" rel="noopener noreferrer nofollow"' in body
    assert 'href="javascript' not in body


def test_provider_details_are_not_served_by_the_public_website(website, admin):
    ident = create(admin, name="Private Painters")
    client = website.test_client()
    for path in (f"/providers/{ident}", "/providers", "/admin", "/api/providers"):
        assert client.get(path, base_url="http://127.0.0.1:8780").status_code == 404
    home = client.get("/", base_url="http://127.0.0.1:8780").get_data(as_text=True)
    assert "Private Painters" not in home and "9000000001" not in home


def test_history_lists_every_important_change_with_who(admin, rows):
    ident = create(admin)
    advance(admin, ident, "Approved")
    post(admin, ident, "active", {"is_active": "no", "active_reason": "Away this month"})
    kinds = {e.kind for e in rows(ProviderEvent)}
    assert {"created", "onboarding", "check", "verification", "terms", "active"} <= kinds
    body = page(admin, ident)
    assert "Provider added." in body and "Onboarding: Terms Agreed → Approved" in body and "by operator" in body
    assert all(e.admin_id == 1 and e.created_at for e in rows(ProviderEvent))


def test_provider_detail_page_renders_for_every_stage(admin, provider):
    for i, stage in enumerate(("Prospect", "Contacted", "Interested", "Verification Pending", "Verified",
                               "Terms Agreed", "Approved", "Rejected")):
        ident = provider(stage=stage, name=f"Stage {stage}", mobile_number=f"900001{i:04d}")
        assert admin.get(f"/providers/{ident}").status_code == 200
        assert admin.get(f"/providers/{ident}/edit").status_code == 200


def test_empty_optional_fields_never_render_as_the_word_none(admin):
    ident = create(admin)
    for path in (f"/providers/{ident}", f"/providers/{ident}/edit", "/providers/new"):
        assert ">None<" not in admin.text(path) and 'value="None"' not in admin.text(path), path
        assert not re.search(r"<textarea[^>]*>\s*None\s*</textarea>", admin.text(path)), path
