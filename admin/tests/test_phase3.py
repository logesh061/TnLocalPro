"""Phase 3 tests: customer enquiry verification and qualification."""
import re
import shutil
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin import qualification, services
from admin.models import (Assignment, ConsentEvent, DuplicateReview, EnquiryCheck, EnquiryContact,
                          EnquiryEvent, EnquiryProject, StatusChange, Workflow)
from website.app.models import Enquiry, EnquiryConsent
from website.app.services import db as database
from website.app.services.validation import IST
from website.tests.conftest import Visitor
from website.tests.test_enquiry import age

from .conftest import (ENQUIRY_CHECKS, checks_form, contact_form, now_ist, project_form, qualify)
from .test_admin import assign, flashed


def do(admin, reference, action, data):
    return admin.post(f"/enquiries/{reference}/{action}", data)


def status(rows, reference):
    [enquiry] = [e for e in rows(Enquiry) if e.reference_number == reference]
    return {w.enquiry_id: w.status for w in rows(Workflow)}.get(enquiry.id, "New")


def workflow(rows, reference):
    [enquiry] = [e for e in rows(Enquiry) if e.reference_number == reference]
    return next((w for w in rows(Workflow) if w.enquiry_id == enquiry.id), None)


def events(rows):
    return [e.summary for e in rows(EnquiryEvent)]


def page(admin, reference):
    return admin.text(f"/enquiries/{reference}")


def prepare(admin, reference, contact=True, project=True, checks=True):
    if contact:
        do(admin, reference, "contact", contact_form())
    if project:
        do(admin, reference, "project", project_form())
    if checks:
        do(admin, reference, "checks", checks_form())


def problems(app, rows, reference):
    [enquiry] = [e for e in rows(Enquiry) if e.reference_number == reference]
    with app.app_context(), Session(app.extensions["engine"]) as db:
        return qualification.qualification_problems(db, db.get(Enquiry, enquiry.id))


def sql(app, statement, **params):
    with Session(app.extensions["engine"]) as db:
        db.execute(text(statement), params)
        db.commit()


# ---- the workflow and what OTP does and does not do ---------------------------------------

def test_a_new_enquiry_is_verification_pending_and_already_otp_verified(admin, submit, rows):
    reference = submit()
    [enquiry] = rows(Enquiry)
    assert enquiry.otp_verified_at is not None and enquiry.status == "submitted"
    body = page(admin, reference)
    assert "Verification Pending" in body and "OTP verified by one-time code" not in body
    assert "Verified by one-time code on" in body and "does not qualify the enquiry on its own" in body
    assert status(rows, reference) == "New" and workflow(rows, reference) is None


def test_otp_verification_alone_never_qualifies(admin, submit, rows):
    reference = submit()
    assert "Customer genuinely requires" in page(admin, reference)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "New"
    do(admin, reference, "status", {"status": "Qualified", "reason": "Please just do it"})
    assert status(rows, reference) == "New" and "Qualify button" in page(admin, reference)


def test_the_full_path_qualifies_and_records_who_and_when(admin, submit, rows):
    reference = submit()
    prepare(admin, reference)
    assert status(rows, reference) == "Contacted"          # The first contact moved it on.
    assert problems(admin.client.application, rows, reference) == []
    assert "Everything is in place" in page(admin, reference)
    do(admin, reference, "qualify", {"confirm_qualify": "yes", "note": "Spoke to Mr Kumar"})
    w = workflow(rows, reference)
    assert w.status == "Qualified" and w.qualified_by == 1 and w.qualified_at and w.reason == "Spoke to Mr Kumar"
    assert "Qualified. Every rule holds" in page(admin, reference)
    assert any("Contacted → Qualified" in e or "Contacting Customer → Qualified" in e for e in events(rows))
    done = {c.item: c for c in rows(EnquiryCheck)}
    assert set(done) == set(ENQUIRY_CHECKS) and all(c.done and c.checked_by == 1 and c.checked_at for c in done.values())


def test_qualifying_needs_the_confirmation_tick(admin, submit, rows):
    reference = submit()
    prepare(admin, reference)
    do(admin, reference, "qualify", {})
    assert status(rows, reference) == "Contacted" and "spoken to the customer" in page(admin, reference)


@pytest.mark.parametrize("skip", ["contact", "project", "checks"])
def test_qualification_is_blocked_when_a_step_is_missing(admin, submit, rows, skip):
    reference = submit()
    prepare(admin, reference, **{skip: False})
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) != "Qualified"
    assert problems(admin.client.application, rows, reference)


@pytest.mark.parametrize("missing", ENQUIRY_CHECKS)
def test_each_checklist_item_is_mandatory(admin, submit, rows, missing):
    reference = submit()
    do(admin, reference, "contact", contact_form())
    do(admin, reference, "project", project_form())
    form = checks_form()
    form.pop(f"check_{missing}")
    do(admin, reference, "checks", form)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted"
    assert any("is not confirmed" in p for p in problems(admin.client.application, rows, reference))


def test_checklist_items_need_evidence_and_a_real_basis(admin, submit, rows):
    reference = submit()
    do(admin, reference, "checks", checks_form())                       # Nothing confirmed with the customer yet.
    assert rows(EnquiryCheck) == [] and "confirmed the requirement" in page(admin, reference)
    do(admin, reference, "contact", contact_form())
    do(admin, reference, "checks", {"check_service": "yes", "evidence_service": "ok"})
    assert rows(EnquiryCheck) == [] and "at least 5 characters" in page(admin, reference)
    do(admin, reference, "checks", {"check_project": "yes", "evidence_project": "Details noted"})
    assert rows(EnquiryCheck) == [] and "project details first" in page(admin, reference)
    do(admin, reference, "checks", {"check_service": "yes", "evidence_service": "Painting confirmed"})
    [check] = rows(EnquiryCheck)
    assert (check.item, check.done, check.evidence, check.checked_by) == ("service", True, "Painting confirmed", 1)


def test_only_supported_service_and_area_can_be_confirmed(admin, submit, rows, website, plumbing):
    away = submit()                                              # Coimbatore / Peelamedu (supported)
    other = submit(service_category="plumbing", work_type="leak")
    from website.tests.conftest import set_active
    set_active(website, "services", "code = 'plumbing'", False)   # Switched off after the enquiry arrived.
    do(admin, away, "contact", contact_form())
    do(admin, away, "project", project_form(confirmed_locality="Avinashi"))   # Customer is really elsewhere.
    do(admin, away, "checks", {"check_location": "yes", "evidence_location": "Customer confirmed"})
    assert "outside the supported area" in page(admin, away)
    do(admin, other, "contact", contact_form())
    do(admin, other, "checks", {"check_service": "yes", "evidence_service": "Customer confirmed"})
    assert "not a service TnLocalPro currently offers" in page(admin, other)
    assert rows(EnquiryCheck) == []


# ---- consent ------------------------------------------------------------------------------

def set_consent(app, **values):
    with Session(app.extensions["engine"]) as db:
        db.execute(text("DROP TRIGGER IF EXISTS consent_no_update"))
        for column, value in values.items():
            db.execute(text(f"UPDATE enquiry_consents SET {column} = :v"), {"v": value})
        db.commit()


@pytest.mark.parametrize("values,message", [
    ({"consent_text": "I agree to anything."}, "does not match"),
    ({"consent_version": "2099-01-v9"}, "not known"),
    ({"source": "admin_entered"}, "not given by the customer"),
    ({"consent_text": qualification.consent_rules.WORDINGS["2026-12-v1"]["en"].format(brand="YOUR BRAND NAME")}, "placeholder"),
])
def test_bad_consent_blocks_qualification(app, admin, submit, rows, values, message):
    reference = submit()
    prepare(admin, reference)
    set_consent(app, **values)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted" and message in page(admin, reference)


def test_missing_consent_blocks_qualification(app, admin, submit, rows):
    reference = submit()
    prepare(admin, reference)
    sql(app, "DELETE FROM enquiry_consents")
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted" and "No consent" in page(admin, reference)


def test_placeholder_brand_consent_from_the_real_website_cannot_qualify(tmp_path, admin, rows):
    from website.app import create_app as create_website
    from website.config import Settings
    placeholder = create_website(Settings(env="development", db_path=tmp_path / "enquiries.db",
                                          upload_dir=tmp_path / "uploads", secret_key="w" * 40, min_free_bytes=0))
    visitor = Visitor(placeholder)
    visitor.save()
    visitor.verify()
    assert visitor.consent().status_code == 303
    reference = re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]
    prepare(admin, reference)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted" and "placeholder" in page(admin, reference)
    with pytest.raises(IntegrityError):  # And the database agrees.
        sql(admin.client.application, "UPDATE enquiry_workflow SET status = 'Qualified'")


def test_a_live_website_refuses_to_record_placeholder_consent(tmp_path, rows):
    from website.app import create_app as create_website
    from website.config import Settings
    app = create_website(Settings(env="development", db_path=tmp_path / "e.db", upload_dir=tmp_path / "u",
                                  secret_key="w" * 40, min_free_bytes=0))
    visitor = Visitor(app)
    visitor.save()
    visitor.verify()
    app.config["SETTINGS"] = replace(app.config["SETTINGS"], env="production")   # Brand is still the placeholder.
    response = visitor.consent()
    assert response.status_code == 422
    with Session(app.extensions["engine"]) as db:
        assert db.query(EnquiryConsent).count() == 0


def test_consent_is_stored_with_wording_version_time_and_source(admin, submit, rows):
    submit()
    [consent] = rows(EnquiryConsent)
    assert consent.consent_version == "2026-12-v1" and consent.source == "website_form"
    assert consent.consent_text.startswith("I agree that Acme Home Services may share") and consent.consent_timestamp


def test_consent_cannot_be_edited_and_has_no_admin_route_to_create_it(app, admin, submit):
    submit()
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE enquiry_consents SET consent_text = 'forged'")
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    assert not any("consent" in r and r != "/enquiries/<reference>/consent-withdrawal" for r in routes)


def test_withdrawn_consent_blocks_and_withdraws_qualification(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    assert status(rows, reference) == "Qualified"
    do(admin, reference, "consent-withdrawal", {"reason": "Customer said so on call"})   # No tick.
    assert rows(ConsentEvent) == [] and status(rows, reference) == "Qualified"
    do(admin, reference, "consent-withdrawal", {"customer_withdrew": "yes", "reason": "short"})
    assert rows(ConsentEvent) == []
    do(admin, reference, "consent-withdrawal", {"customer_withdrew": "yes", "reason": "Customer phoned on 14 Dec to withdraw"})
    [event] = rows(ConsentEvent)
    assert event.event == "Withdrawn" and event.recorded_by == 1
    assert status(rows, reference) == "Contacted" and workflow(rows, reference).qualified_by is None
    assert any("withdrew consent" in e for e in events(rows)) and any("Qualification withdrawn" in (e.reason or "") for e in rows(EnquiryEvent))
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted" and "withdrawn their consent" in page(admin, reference)
    do(admin, reference, "consent-withdrawal", {"customer_withdrew": "yes", "reason": "Trying to withdraw twice"})
    assert len(rows(ConsentEvent)) == 1
    with pytest.raises(IntegrityError):
        sql(admin.client.application, "DELETE FROM enquiry_consent_events")


def test_withdrawn_consent_blocks_assignment_of_an_assigned_enquiry(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident)
    assert len([a for a in rows(Assignment) if a.status == "Active"]) == 1
    do(admin, reference, "consent-withdrawal", {"customer_withdrew": "yes", "reason": "Customer phoned to withdraw"})
    assert "no longer meets the rules" in page(admin, reference)
    do(admin, reference, "unassign", {"reason": "Consent withdrawn"})
    assert status(rows, reference) == "Contacted"        # Cannot go back to Qualified.


# ---- database enforcement -----------------------------------------------------------------

def test_the_database_refuses_qualified_unless_every_rule_holds(app, admin, submit, rows):
    reference = submit()
    [enquiry] = rows(Enquiry)
    insert = "INSERT INTO enquiry_workflow (enquiry_id, status, updated_at) VALUES (:e, 'Qualified', '2026-01-01')"
    with pytest.raises(IntegrityError):
        sql(app, insert, e=enquiry.id)
    sql(app, "INSERT INTO enquiry_workflow (enquiry_id, status, updated_at) VALUES (:e, 'New', '2026-01-01')", e=enquiry.id)
    update = "UPDATE enquiry_workflow SET status = 'Qualified' WHERE enquiry_id = :e"
    steps = [lambda: do(admin, reference, "contact", contact_form()), lambda: do(admin, reference, "project", project_form())]
    with pytest.raises(IntegrityError):
        sql(app, update, e=enquiry.id)
    steps[0]()
    steps[1]()
    with pytest.raises(IntegrityError):                       # Checklist still missing.
        sql(app, update, e=enquiry.id)
    do(admin, reference, "checks", checks_form())
    sql(app, "UPDATE enquiry_workflow SET status = 'New' WHERE enquiry_id = :e", e=enquiry.id)
    sql(app, update, e=enquiry.id)                            # Now every rule holds.
    assert status(rows, reference) == "Qualified"


@pytest.mark.parametrize("break_it", [
    "UPDATE customer_enquiries SET otp_verified_at = NULL",
    "UPDATE enquiry_checks SET done = 0, evidence = NULL WHERE item = 'willing'",
    "DELETE FROM enquiry_project",
    "UPDATE enquiry_project SET reviewed_at = NULL",
    "DELETE FROM enquiry_consents",
])
def test_the_database_catches_each_missing_fact(app, admin, submit, rows, break_it):
    reference = submit()
    prepare(admin, reference)
    sql(app, break_it)
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE enquiry_workflow SET status = 'Qualified'")


def test_the_database_refuses_a_checkmark_without_evidence_and_edits_to_history(app, admin, submit, rows):
    reference = submit()
    prepare(admin, reference)
    [enquiry] = rows(Enquiry)
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE enquiry_checks SET evidence = '' WHERE item = 'genuine'")
    for statement in ("UPDATE enquiry_contacts SET notes = 'x'", "DELETE FROM enquiry_contacts",
                      "UPDATE enquiry_events SET summary = 'x'", "DELETE FROM enquiry_events"):
        with pytest.raises(IntegrityError):
            sql(app, statement)


def test_only_a_qualified_enquiry_can_be_assigned(app, admin, submit, provider, rows):
    reference, ident = submit(), provider()
    [enquiry] = rows(Enquiry)
    [consent] = rows(EnquiryConsent)
    insert = ("INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by, assigned_at)"
              " VALUES (:e, :p, :c, 'Active', 1, '2026-01-01')")
    for state in (None, "On Hold", "Unable to Reach", "Contacted"):
        if state:
            sql(app, "DELETE FROM enquiry_workflow")
            sql(app, "INSERT INTO enquiry_workflow (enquiry_id, status, updated_at) VALUES (:e, :s, '2026-01-01')", e=enquiry.id, s=state)
        with pytest.raises(IntegrityError):
            sql(app, insert, e=enquiry.id, p=ident, c=consent.id)
    do(admin, reference, "status", {"status": "On Hold", "reason": "Customer travelling"})
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(ident)})   # Not via the qualifying helper.
    assert rows(Assignment) == []


# ---- duplicates ---------------------------------------------------------------------------

def duplicate_pair(website, submit, mobile="9811111111", confirm=True):
    first = submit(mobile_number=mobile)
    age(website, "created_at", timedelta(seconds=61))
    visitor = Visitor(website, ip="10.9.0.1")
    assert visitor.save(mobile_number=mobile).status_code == 303
    visitor.verify()
    held = visitor.consent()
    assert held.status_code == 422                                      # Held back by the Phase 1 rule.
    assert (visitor.consent(confirm_new="yes" if confirm else None).status_code == 303) is confirm
    second = re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0] if confirm else None
    return first, second


def test_a_confirmed_repeat_is_flagged_for_review_and_cannot_qualify_unreviewed(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    assert [e.confirmed_new_job for e in rows(Enquiry)] == [False, True]
    body = page(admin, second)
    assert "Possible duplicate" in body and first in body and "Not reviewed" in body and "ticked" in body
    assert "Possible duplicate" in page(admin, first) and second in page(admin, first)   # Seen from the earlier one too.
    prepare(admin, second)
    do(admin, second, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, second) == "Contacted" and f"Possible duplicate of {first}" in page(admin, second)
    qualify(admin, first)
    assert status(rows, first) != "Qualified"                            # Both sides of the pair are blocked.
    assert len(rows(Enquiry)) == 2 and all(e.status == "submitted" for e in rows(Enquiry))   # Nothing merged or deleted.


def test_a_different_job_override_needs_a_reason_and_is_kept_as_an_audit_trail(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    prepare(admin, second)
    do(admin, second, "duplicate", {"duplicate_of": first, "decision": "Different job", "reason": "short"})
    assert rows(DuplicateReview) == []
    do(admin, second, "duplicate", {"duplicate_of": "HS-NOSUCHXX", "decision": "Different job", "reason": "Customer has two flats"})
    assert rows(DuplicateReview) == []
    do(admin, second, "duplicate", {"duplicate_of": first, "decision": "Different job", "reason": "Customer has a second flat, confirmed by phone"})
    [review] = rows(DuplicateReview)
    assert (review.decision, review.reviewed_by) == ("Different job", 1) and review.reviewed_at
    do(admin, second, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, second) == "Qualified"
    assert any(f"Reviewed against {first}: Different job" in e for e in events(rows))
    assert "Reviewed as <strong>Different job</strong>" in page(admin, second)


def test_a_same_job_decision_blocks_and_withdraws_qualification(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    do(admin, second, "duplicate", {"duplicate_of": first, "decision": "Different job", "reason": "Customer has a second flat"})
    qualify(admin, second)
    assert status(rows, second) == "Qualified"
    do(admin, second, "duplicate", {"duplicate_of": first, "decision": "Same job", "reason": "Customer now says it is the same flat"})
    assert status(rows, second) == "Contacted" and len(rows(DuplicateReview)) == 2     # The latest decision counts.
    do(admin, second, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, second) == "Contacted"
    do(admin, second, "status", {"status": "Rejected", "reason": "Duplicate of the first enquiry"})
    assert status(rows, second) == "Rejected"


def test_the_database_blocks_an_unreviewed_duplicate(app, website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    prepare(admin, second)
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE enquiry_workflow SET status = 'Qualified'")


def test_a_rejected_earlier_enquiry_is_not_a_duplicate(website, admin, submit, rows):
    first = submit(mobile_number="9822222222")
    do(admin, first, "status", {"status": "Rejected", "reason": "Customer not serious"})
    age(website, "created_at", timedelta(seconds=61))
    visitor = Visitor(website, ip="10.9.0.2")
    visitor.save(mobile_number="9822222222")
    visitor.verify()
    assert visitor.consent().status_code == 303                          # Phase 1 does not hold it back.
    second = re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]
    assert "Possible duplicate" not in page(admin, second)


def test_different_services_or_places_are_not_duplicates(website, admin, submit, plumbing):
    one = submit(mobile_number="9833333333")
    age(website, "created_at", timedelta(seconds=61))
    two = submit(mobile_number="9833333333", service_category="plumbing", work_type="leak")
    assert "Possible duplicate" not in page(admin, one) and "Possible duplicate" not in page(admin, two)


# ---- contact attempts and follow-up -------------------------------------------------------

def test_contact_history_is_kept_in_order_with_every_detail(admin, submit, rows):
    reference = submit()
    do(admin, reference, "contact", contact_form(outcome="Customer unavailable", method="Phone call", notes="Rang twice", attempted_at=now_ist(120)))
    do(admin, reference, "contact", contact_form(outcome="Customer requested callback", method="WhatsApp message", notes="Busy now", next_follow_up_on=(datetime.now(IST).date() + timedelta(days=2)).isoformat(), attempted_at=now_ist(60)))
    do(admin, reference, "contact", contact_form(attempted_at=now_ist(5)))
    contacts = rows(EnquiryContact)
    assert [(c.outcome, c.method, c.recorded_by) for c in contacts] == [
        ("Customer unavailable", "Phone call", 1), ("Customer requested callback", "WhatsApp message", 1),
        ("Customer confirmed requirement", "Phone call", 1)]
    assert all(c.recorded_at and c.attempted_at for c in contacts) and contacts[1].next_follow_up_on
    body = page(admin, reference)
    assert body.index("Customer confirmed requirement") < body.index("Customer requested callback") < body.index("Rang twice")
    assert status(rows, reference) == "Contacted"


@pytest.mark.parametrize("changes,message", [
    ({"method": "Carrier pigeon"}, "method"), ({"outcome": "Customer loved it"}, "method"),
    ({"attempted_at": ""}, "date and time"), ({"attempted_at": "soon"}, "date and time"),
    ({"attempted_at": (datetime.now(IST) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")}, "future"),
    ({"attempted_at": "2020-01-01T10:00"}, "120 days"),
    ({"notes": "ok"}, "what the customer confirmed"),
    ({"outcome": "Customer requested callback", "notes": ""}, "follow-up date"),
    ({"next_follow_up_on": "2020-01-01"}, "follow-up date must be"),
    ({"next_follow_up_on": "2099-01-01"}, "follow-up date must be"),
    ({"next_follow_up_on": "tomorrow"}, "must be a date")])
def test_contact_attempt_validation(admin, submit, rows, changes, message):
    reference = submit()
    do(admin, reference, "contact", contact_form(**changes))
    assert rows(EnquiryContact) == [] and message.lower() in page(admin, reference).lower()
    assert status(rows, reference) == "New"


def test_a_later_negative_answer_withdraws_qualification_but_a_missed_call_does_not(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    do(admin, reference, "contact", contact_form(outcome="Customer unavailable", notes="No answer"))
    assert status(rows, reference) == "Qualified"
    for outcome in ("Customer cancelled requirement", "Customer not interested"):
        qualify(admin, reference) if status(rows, reference) != "Qualified" else None
        do(admin, reference, "contact", contact_form(outcome=outcome, notes="Changed their mind"))
        assert status(rows, reference) == "Contacted", outcome
        do(admin, reference, "qualify", {"confirm_qualify": "yes"})
        assert status(rows, reference) == "Contacted"
        do(admin, reference, "contact", contact_form(notes="Now confirmed again"))
        do(admin, reference, "qualify", {"confirm_qualify": "yes"})
        assert status(rows, reference) == "Qualified"


def test_unable_to_reach_and_on_hold_flow(admin, submit, rows):
    reference = submit()
    do(admin, reference, "contact", contact_form(outcome="Invalid number", notes="Number not in service"))
    do(admin, reference, "status", {"status": "Unable to Reach"})              # Reason needed.
    assert status(rows, reference) == "Contacted"
    do(admin, reference, "status", {"status": "Unable to Reach", "reason": "Three attempts, no answer"})
    assert status(rows, reference) == "Unable to Reach" and workflow(rows, reference).reason == "Three attempts, no answer"
    do(admin, reference, "contact", contact_form())                             # Reached them: back to Contacted.
    assert status(rows, reference) == "Contacted"
    do(admin, reference, "status", {"status": "On Hold", "reason": "Customer travelling till January"})
    assert status(rows, reference) == "On Hold"
    prepare(admin, reference, contact=False)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Qualified"                              # Qualifies straight from On Hold.


def test_follow_up_scheduling_clearing_and_history(admin, submit, rows):
    reference = submit()
    day = (datetime.now(IST).date() + timedelta(days=3)).isoformat()
    do(admin, reference, "follow-up", {"follow_up_on": "2020-01-01"})
    do(admin, reference, "follow-up", {"follow_up_on": "2099-01-01"})
    assert workflow(rows, reference) is None
    do(admin, reference, "follow-up", {"follow_up_on": day, "reason": "Customer asked for Friday"})
    assert workflow(rows, reference).follow_up_on.isoformat() == day and status(rows, reference) == "New"
    [event] = [e for e in rows(EnquiryEvent) if e.kind == "follow_up"]
    assert event.new_value == day and event.previous_value is None and event.reason == "Customer asked for Friday"
    do(admin, reference, "follow-up", {"follow_up_on": ""})
    assert workflow(rows, reference).follow_up_on is None
    assert [e.new_value for e in rows(EnquiryEvent) if e.kind == "follow_up"] == [day, None]
    assert "-</td>" in admin.text("/enquiries")


# ---- project details ----------------------------------------------------------------------

def test_project_details_are_prefilled_but_not_saved_until_the_admin_saves(admin, submit, rows):
    reference = submit(work_type="exterior")
    body = page(admin, reference)
    assert "customer said: " in body and rows(EnquiryProject) == []
    assert re.search(r'<option selected>Exterior</option>', body)


def test_optional_project_details_may_be_left_empty(admin, submit, rows):
    reference = submit()
    do(admin, reference, "project", {"painting_type": "Both", "work_kind": "New painting"})
    [project] = rows(EnquiryProject)
    assert (project.painting_type, project.work_kind, project.approx_size_sqft, project.rooms, project.floors) == ("Both", "New painting", None, None, None)
    assert project.reviewed_by == 1 and project.reviewed_at


def test_incomplete_project_details_are_saved_but_not_reviewed(admin, submit, rows):
    reference = submit()
    do(admin, reference, "project", {"painting_type": "Interior", "rooms": "3"})
    [project] = rows(EnquiryProject)
    assert project.rooms == 3 and project.reviewed_at is None and project.work_kind is None


@pytest.mark.parametrize("changes", [
    {"painting_type": "Roof"}, {"work_kind": "Demolition"}, {"property_type": "castle"},
    {"approx_size_sqft": "ten"}, {"approx_size_sqft": "5"}, {"rooms": "0"}, {"rooms": "999"}, {"floors": "-1"},
    {"expected_start": "someday"}, {"expected_start": "2099-01-01"}, {"confirmed_pincode": "12"},
    {"additional_requirements": "x" * 1001}])
def test_project_validation(admin, submit, rows, changes):
    reference = submit()
    do(admin, reference, "project", project_form(**changes))
    assert rows(EnquiryProject) == []


def test_changing_project_details_withdraws_what_depended_on_them(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    do(admin, reference, "project", project_form(painting_type="Exterior"))
    assert status(rows, reference) == "Contacted"
    assert not {c.item: c.done for c in rows(EnquiryCheck)}["project"]
    assert any("Unconfirmed: Project details have been collected" in e for e in events(rows))
    do(admin, reference, "checks", checks_form())
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Qualified"


def test_moving_the_location_out_of_the_area_withdraws_qualification(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    do(admin, reference, "project", project_form(confirmed_locality="Avinashi"))
    assert status(rows, reference) == "Contacted" and not {c.item: c.done for c in rows(EnquiryCheck)}["location"]
    assert "outside the supported area" in page(admin, reference)


# ---- statuses, rejection, history ---------------------------------------------------------

def test_rejection_needs_a_reason_and_reopening_needs_one_too(admin, submit, rows):
    reference = submit()
    do(admin, reference, "status", {"status": "Rejected"})
    assert status(rows, reference) == "New"
    do(admin, reference, "status", {"status": "Rejected", "reason": "Not a house-painting job"})
    assert status(rows, reference) == "Rejected" and workflow(rows, reference).reason == "Not a house-painting job"
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Rejected"
    do(admin, reference, "contact", contact_form())
    assert rows(EnquiryContact) == []                                          # Reopen first.
    do(admin, reference, "status", {"status": "New"})
    assert status(rows, reference) == "Rejected"
    do(admin, reference, "status", {"status": "New", "reason": "Customer called back"})
    assert status(rows, reference) == "New"
    qualify(admin, reference)
    assert status(rows, reference) == "Qualified"


def test_withdrawing_qualification_by_hand_needs_a_reason(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    do(admin, reference, "status", {"status": "Contacted"})
    assert status(rows, reference) == "Qualified"
    do(admin, reference, "status", {"status": "Contacted", "reason": "Customer wants to rethink"})
    assert status(rows, reference) == "Contacted" and workflow(rows, reference).qualified_by is None


def test_status_options_use_the_customer_workflow_names(admin, submit):
    reference = submit()
    body = page(admin, reference)
    assert '<option value="On Hold">On Hold</option>' in body and "Rejected</option>" in body
    assert '<option value="Contacted">Contacting Customer</option>' in body


def test_activity_history_records_actor_time_previous_new_and_reason(admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    do(admin, reference, "status", {"status": "On Hold", "reason": "Customer travelling"})
    kinds = {e.kind for e in rows(EnquiryEvent)}
    assert {"contact", "project", "check", "qualification", "status"} <= kinds
    [hold] = [e for e in rows(EnquiryEvent) if e.new_value == "On Hold"]
    assert (hold.previous_value, hold.reason, hold.admin_id) == ("Qualified", "Customer travelling", 1) and hold.created_at
    assert all(e.admin_id == 1 and e.created_at and e.summary for e in rows(EnquiryEvent))
    assert "Customer travelling" in page(admin, reference) and "by operator" in page(admin, reference)
    assert [(c.previous_status, c.new_status) for c in rows(StatusChange)][-1] == ("Qualified", "On Hold")


# ---- dashboard, search and filters --------------------------------------------------------

@pytest.fixture
def roster(admin, submit, rows):
    refs = {"new": submit(full_name="Anbu Selvan", mobile_number="9700000001"),
            "contacting": submit(full_name="Bala Krishnan", mobile_number="9700000002"),
            "qualified": submit(full_name="Chitra Devi", mobile_number="9700000003", location="Peelamedu"),
            "rejected": submit(full_name="Dinesh Kumar", mobile_number="9700000004"),
            "unable": submit(full_name="Eswari Amma", mobile_number="9700000005", district="Tiruppur", location="Palladam", pincode="641664"),
            "hold": submit(full_name="முருகன் குமார்", mobile_number="9700000006")}
    do(admin, refs["contacting"], "contact", contact_form(outcome="Customer unavailable", notes="No answer"))
    qualify(admin, refs["qualified"])
    do(admin, refs["rejected"], "status", {"status": "Rejected", "reason": "Not interested at all"})
    do(admin, refs["unable"], "contact", contact_form(outcome="Invalid number", notes="Not in service"))
    do(admin, refs["unable"], "status", {"status": "Unable to Reach", "reason": "No working number"})
    do(admin, refs["hold"], "status", {"status": "On Hold", "reason": "Customer travelling"})
    return refs


def listing(admin, **filters):
    body = admin.post("/enquiries", {"page": "1", **filters}).get_data(as_text=True)
    return sorted(set(re.findall(r"HS-[A-Z2-9]{8}", body)))


def test_dashboard_counts_are_exact(admin, roster):
    body = admin.text("/enquiries")
    cards = dict(re.findall(r'<span class="muted">([^<]+)</span><strong>(\d+)</strong>', body))
    assert cards == {"Total enquiries": "6", "OTP verified": "6", "Verification pending": "1", "Contacting customer": "1",
                     "Qualified": "1", "Rejected": "1", "Unable to reach": "1", "On hold": "1"}


def test_search_by_name_and_mobile_is_posted_not_put_in_the_url(admin, roster):
    assert listing(admin, q="Chitra") == [roster["qualified"]]
    assert listing(admin, q="முருகன்") == [roster["hold"]]
    for term in ("9700000002", "+91 97000 00002", "00002"):
        assert listing(admin, q=term) == [roster["contacting"]], term
    assert listing(admin, q="nobody") == [] and listing(admin, q="%") == []
    body = admin.text("/enquiries?q=Chitra")
    assert roster["new"] in body                                               # The URL query is ignored.


def test_filters_by_status_locality_date_verification_and_otp(admin, roster, app):
    assert listing(admin, status="Qualified") == [roster["qualified"]]
    assert listing(admin, status="Unable to Reach") == [roster["unable"]]
    assert listing(admin, status="New") == [roster["new"]]
    assert listing(admin, locality="Palladam") == [roster["unable"]] and listing(admin, locality="palladam") == [roster["unable"]]
    assert listing(admin, verification="complete") == [roster["qualified"]]
    assert len(listing(admin, verification="none")) == 5
    today = datetime.now(IST).date().isoformat()
    assert len(listing(admin, date_from=today, date_to=today)) == 6
    assert listing(admin, date_from="2099-01-01") == [] and listing(admin, date_to="2000-01-01") == []
    assert len(listing(admin, otp="yes")) == 6 and listing(admin, otp="no") == []
    sql(app, "UPDATE customer_enquiries SET otp_verified_at = NULL WHERE reference_number = :r", r=roster["new"])
    assert listing(admin, otp="no") == [roster["new"]] and "OTP verified</span><strong>5<" in admin.text("/enquiries")
    assert listing(admin, status="Qualified", locality="Palladam") == []
    assert len(listing(admin, status="bogus", verification="bogus")) == 6      # Unknown values are ignored.


def test_overview_uses_the_workflow_names(admin, roster):
    body = admin.text("/")
    assert "Verification pending</span><strong>1<" in body and "unable to reach" in body


def test_the_list_shows_checks_and_follow_up(admin, submit):
    reference = submit()
    do(admin, reference, "contact", contact_form())
    do(admin, reference, "project", project_form())
    do(admin, reference, "checks", {"check_service": "yes", "evidence_service": "Painting confirmed"})
    day = datetime.now(IST).date() + timedelta(days=4)
    do(admin, reference, "follow-up", {"follow_up_on": day.isoformat()})
    body = admin.text("/enquiries")
    assert "1 of 5" in body and day.strftime("%d %b %Y") in body


# ---- security and privacy -----------------------------------------------------------------

ACTIONS = ("checks", "project", "contact", "follow-up", "duplicate", "consent-withdrawal", "qualify", "status")


def test_every_new_action_requires_login_and_csrf(anonymous, admin, submit, rows):
    reference = submit()
    for action in ACTIONS:
        response = anonymous.post(f"/enquiries/{reference}/{action}", {"status": "Rejected"})
        assert response.status_code == 303 and response.headers["Location"] == "/login", action
        assert admin.post(f"/enquiries/{reference}/{action}", contact_form(status="Rejected", reason="Not wanted at all"), csrf=False).status_code == 400, action
    assert status(rows, reference) == "New" and rows(EnquiryContact) == []
    assert rows(EnquiryCheck) == [] and rows(EnquiryEvent) == []


def test_unknown_enquiries_are_404(admin):
    for action in ACTIONS:
        assert admin.post(f"/enquiries/HS-NOSUCHXX/{action}", {}).status_code == 404


def test_drafts_cannot_be_verified(admin, website):
    visitor = Visitor(website, ip="10.9.0.9")
    visitor.save()
    [draft] = [e for e in Session(website.extensions["engine"]).query(Enquiry)]
    assert draft.status == "draft" and draft.reference_number is None
    assert admin.post("/enquiries/None/contact", contact_form()).status_code == 404


def test_customer_text_and_admin_notes_are_escaped(admin, submit, rows):
    reference = submit(full_name="<script>alert(1)</script>", description="<img src=x onerror=alert(1)> needs paint")
    do(admin, reference, "contact", contact_form(notes="<b>called</b><script>alert(2)</script>"))
    do(admin, reference, "project", project_form(additional_requirements="<svg onload=alert(3)>"))
    do(admin, reference, "status", {"status": "On Hold", "reason": "<script>alert(4)</script> waiting"})
    body = page(admin, reference)
    assert "<script>alert" not in body and "<svg onload" not in body and "<img src=x" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "&lt;b&gt;called&lt;/b&gt;" in body


def test_customer_data_is_not_public_and_not_in_urls(website, admin, submit):
    reference = submit(full_name="Private Person", mobile_number="9855555555")
    do(admin, reference, "contact", contact_form(notes="Private call notes"))
    client = website.test_client()
    for path in (f"/enquiries/{reference}", "/enquiries", f"/enquiry/{reference}", "/api/enquiries"):
        body = client.get(path, base_url="http://127.0.0.1:8780").get_data(as_text=True)
        assert "Private Person" not in body and "9855555555" not in body and "Private call notes" not in body
    body = admin.text("/enquiries")
    assert not re.search(r'href="[^"]*(9855555555|Private)', body)               # No customer data in any link.
    assert admin.client.get(f"/enquiries/{reference}", base_url="https://evil.example").status_code == 403


def test_nothing_is_sent_to_providers_or_customers(admin, submit, provider, rows):
    import admin.qualification as q
    source = open(q.__file__).read().lower()
    for word in ("requests", "smtp", "twilio", "urllib.request", "whatsapp.com", "sendmail"):
        assert word not in source
    reference, ident = submit(), provider()
    qualify(admin, reference)
    assert rows(Assignment) == []                                              # Qualifying assigns nobody.
    assert "Nobody has been told" in page(admin, reference) or "Qualified" in page(admin, reference)


# ---- existing database compatibility ------------------------------------------------------

def test_migration_keeps_existing_enquiries_consents_assignments_and_history(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for name in ("0001_initial.sql", "0002_admin.sql", "0003_phase1_stabilise.sql", "0004_provider_onboarding.sql"):
        shutil.copy(database.MIGRATIONS / name, old)
    path = tmp_path / "e.db"
    assert database.migrate(path, old) == 4
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        for n, workflow_status in ((1, "Qualified"), (2, "Rejected"), (3, None)):
            c.execute("INSERT INTO customer_enquiries (id, reference_number, submission_token, status, full_name, mobile_number, district,"
                      " location, area, pincode, service_category, work_type, description, preferred_date, property_type, language,"
                      " submitted_at, created_at, updated_at) VALUES (?, ?, ?, 'submitted', 'Old Customer', '+919876543210', 'Coimbatore',"
                      " 'Peelamedu', 'Street', '641004', 'painting', 'interior', 'Old enquiry text', '2026-02-01', 'house', 'en',"
                      " '2026-01-01 10:00:00', '2026-01-01', '2026-01-01')", (n, f"HS-OLD0000{n}", f"tok{n}"))
            c.execute("INSERT INTO enquiry_consents (enquiry_id, consent_text, consent_version, language, consent_timestamp)"
                      " VALUES (?, 'old wording', '2026-12-v1', 'en', '2026-01-01')", (n,))
            if workflow_status:
                c.execute("INSERT INTO enquiry_workflow VALUES (?, ?, '2026-01-02')", (n, workflow_status))
        c.execute("INSERT INTO enquiry_otp_verifications (enquiry_id, mobile_number, ip_hash, hashed_code, expires_at, verified_at, created_at)"
                  " VALUES (1, '+919876543210', 'h', 'c', '2026-01-01', '2026-01-01 09:59:00', '2026-01-01')")
        c.execute("INSERT INTO enquiry_status_history (enquiry_id, previous_status, new_status, admin_id, changed_at) VALUES (1,'New','Qualified',1,'2026-01-02')")
        c.execute("INSERT INTO enquiry_notes (enquiry_id, admin_id, body, created_at) VALUES (1, 1, 'old note', '2026-01-02')")
    assert database.migrate(path) == 9
    assert len(list((tmp_path / "backups").iterdir())) == 1                    # Backed up first.
    with sqlite3.connect(path) as c:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("SELECT enquiry_id, status FROM enquiry_workflow ORDER BY enquiry_id").fetchall() == [(1, "Qualified"), (2, "Rejected")]
        assert c.execute("SELECT count(*) FROM customer_enquiries").fetchone()[0] == 3
        assert c.execute("SELECT consent_text, source FROM enquiry_consents WHERE enquiry_id = 1").fetchone() == ("old wording", "website_form")
        assert c.execute("SELECT id, otp_verified_at FROM customer_enquiries ORDER BY id").fetchall() == [
            (1, "2026-01-01 09:59:00"), (2, None), (3, None)]                   # Recorded where the record exists, never guessed.
        assert c.execute("SELECT count(*) FROM enquiry_status_history").fetchone()[0] == 1
        assert c.execute("SELECT body FROM enquiry_notes").fetchone()[0] == "old note"
        c.execute("UPDATE enquiry_workflow SET status = 'On Hold' WHERE enquiry_id = 1")   # New statuses now allowed.
        with pytest.raises(sqlite3.IntegrityError):                               # A legacy row cannot be re-qualified unchecked.
            c.execute("UPDATE enquiry_workflow SET status = 'Qualified' WHERE enquiry_id = 1")


def test_a_legacy_enquiry_without_an_otp_record_cannot_be_qualified(app, admin, submit, rows):
    reference = submit()
    sql(app, "UPDATE customer_enquiries SET otp_verified_at = NULL")
    prepare(admin, reference)
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted" and "not recorded as OTP verified" in page(admin, reference)
