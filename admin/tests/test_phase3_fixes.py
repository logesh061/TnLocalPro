"""Phase 3 corrections: duplicate pairs block both sides; legacy statuses cannot bypass eligibility."""
import re
import shutil
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin.models import Assignment, DuplicateReview, EnquiryEvent
from website.app.models import Enquiry
from website.app.services import db as database
from website.tests.conftest import Visitor
from website.tests.test_enquiry import age

from .conftest import checks_form, contact_form, project_form, qualify
from .test_admin import assign
from .test_phase3 import do, duplicate_pair, page, prepare, sql, status, workflow


def review(admin, reference, other, decision, reason="Customer confirmed this on the phone"):
    do(admin, reference, "duplicate", {"duplicate_of": other, "decision": decision, "reason": reason})


# ---- duplicates: both sides --------------------------------------------------------------

def test_neither_side_of_an_unreviewed_pair_can_qualify(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    for reference in (first, second):
        prepare(admin, reference)
        do(admin, reference, "qualify", {"confirm_qualify": "yes"})
        assert status(rows, reference) == "Contacted"
        assert "Possible duplicate" in page(admin, reference)
    assert "review the pair" in page(admin, first)


def test_a_different_job_review_from_either_side_lets_both_qualify(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    review(admin, first, second, "Different job", "Two flats, the customer confirmed on the phone")   # From the EARLIER one.
    qualify(admin, first)
    qualify(admin, second)
    assert status(rows, first) == "Qualified" and status(rows, second) == "Qualified"
    assert "Reviewed as <strong>Different job</strong>" in page(admin, second)       # Visible from both pages.
    assert "Reviewed as <strong>Different job</strong>" in page(admin, first)


def test_a_same_job_review_blocks_both_until_one_is_rejected(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    review(admin, second, first, "Different job", "Customer says two flats")
    qualify(admin, first)
    qualify(admin, second)
    assert status(rows, first) == status(rows, second) == "Qualified"
    review(admin, first, second, "Same job", "On re-checking it is the same flat")
    assert status(rows, first) == "Contacted" and status(rows, second) == "Contacted"     # Both withdrawn.
    for reference in (first, second):
        do(admin, reference, "qualify", {"confirm_qualify": "yes"})
        assert status(rows, reference) == "Contacted"
        assert "cannot both be qualified" in page(admin, reference)
    do(admin, second, "status", {"status": "Rejected", "reason": "Duplicate of the first enquiry"})
    qualify(admin, first)
    assert status(rows, first) == "Qualified" and status(rows, second) == "Rejected"
    assert len(rows(Enquiry)) == 2                                                    # Nothing merged or deleted.


def test_the_latest_decision_on_a_pair_wins_whoever_recorded_it(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    review(admin, second, first, "Same job", "First impression: same flat")
    review(admin, first, second, "Different job", "Customer later explained two flats")
    qualify(admin, first)
    qualify(admin, second)
    assert status(rows, first) == status(rows, second) == "Qualified"
    assert [r.decision for r in rows(DuplicateReview)] == ["Same job", "Different job"]


def test_review_needs_a_real_reason_and_a_real_pair(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    unrelated = submit(mobile_number="9000011111")
    for ref, other, decision, reason in ((first, second, "Different job", "short"), (first, second, "Maybe", "A long enough reason"),
                                         (first, unrelated, "Different job", "A long enough reason"),
                                         (unrelated, first, "Different job", "A long enough reason"),
                                         (first, second, "Different job", " " * 20)):
        review(admin, ref, other, decision, reason)
    assert rows(DuplicateReview) == []


def test_every_decision_is_kept_in_append_only_history(app, website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    review(admin, second, first, "Same job", "It is the same job as the first")
    review(admin, first, second, "Different job", "Customer explained it is another flat")
    assert len(rows(DuplicateReview)) == 2
    kinds = [e.summary for e in rows(EnquiryEvent) if e.kind == "duplicate"]
    assert len(kinds) == 2 and any("Same job" in k for k in kinds) and any("Different job" in k for k in kinds)
    for statement in ("UPDATE enquiry_duplicate_reviews SET decision = 'Different job'", "DELETE FROM enquiry_duplicate_reviews"):
        with pytest.raises(IntegrityError):
            sql(app, statement)


def test_the_database_blocks_both_sides_of_an_unresolved_pair(app, website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    for reference in (first, second):
        prepare(admin, reference)
        with pytest.raises(IntegrityError):
            sql(app, "UPDATE enquiry_workflow SET status = 'Qualified' WHERE enquiry_id = "
                     "(SELECT id FROM customer_enquiries WHERE reference_number = :r)", r=reference)
    review(admin, first, second, "Different job", "Customer explained it is another flat")
    sql(app, "UPDATE enquiry_workflow SET status = 'Qualified' WHERE enquiry_id = "
             "(SELECT id FROM customer_enquiries WHERE reference_number = :r)", r=first)
    assert status(rows, first) == "Qualified"


def test_a_duplicate_that_arrives_after_qualification_is_caught_at_assignment(website, admin, submit, provider, rows):
    first = submit(mobile_number="9811111111")
    qualify(admin, first)
    age(website, "created_at", timedelta(seconds=61))
    visitor = Visitor(website, ip="10.9.0.1")
    visitor.save(mobile_number="9811111111")
    visitor.verify()
    visitor.consent(confirm_new="yes")
    ident = provider()
    assert status(rows, first) == "Qualified"                                       # Still Qualified, but...
    admin.post(f"/enquiries/{first}/assign", {"provider_id": str(ident)})
    assert rows(Assignment) == [] and "review the pair" in page(admin, first)       # ...it cannot be given out unreviewed.
    with pytest.raises(IntegrityError):
        sql(admin.client.application, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by, assigned_at)"
                                      " SELECT e.id, :p, c.id, 'Active', 1, '2026-01-01' FROM customer_enquiries e "
                                      "JOIN enquiry_consents c ON c.enquiry_id = e.id WHERE e.reference_number = :r", p=ident, r=first)


def test_a_rejected_member_dissolves_the_pair(website, admin, submit, rows):
    first, second = duplicate_pair(website, submit)
    do(admin, second, "status", {"status": "Rejected", "reason": "Customer sent it twice"})
    qualify(admin, first)
    assert status(rows, first) == "Qualified" and "Possible duplicate" not in page(admin, first)


# ---- legacy statuses cannot bypass eligibility --------------------------------------------

def legacy(app, reference, status_name="Qualified"):
    """A row as an old version could leave it: a status with none of the evidence behind it."""
    with Session(app.extensions["engine"]) as db:
        for trigger in ("workflow_qualified_insert", "workflow_qualified_update"):
            db.execute(text(f"DROP TRIGGER {trigger}"))
        db.execute(text("INSERT INTO enquiry_workflow (enquiry_id, status, updated_at) SELECT id, :s, '2025-01-01' "
                        "FROM customer_enquiries WHERE reference_number = :r"), {"s": status_name, "r": reference})
        db.commit()


def test_a_legacy_qualified_status_alone_cannot_be_assigned(app, admin, submit, provider, rows):
    reference, ident = submit(), provider()
    legacy(app, reference)
    assert status(rows, reference) == "Qualified"
    body = page(admin, reference)
    assert "does not currently meet the qualification rules" in body or "No longer meets the rules" in body
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(ident)})
    assert rows(Assignment) == []
    with pytest.raises(IntegrityError):   # The database refuses it too, whatever code writes the row.
        sql(app, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by, assigned_at)"
                 " SELECT e.id, :p, c.id, 'Active', 1, '2026-01-01' FROM customer_enquiries e JOIN enquiry_consents c "
                 "ON c.enquiry_id = e.id", p=ident)


def test_a_legacy_assigned_status_cannot_be_reassigned_unverified(app, admin, submit, provider, rows):
    reference, ident = submit(), provider()
    legacy(app, reference, "Assigned")
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(ident)})
    assert rows(Assignment) == []


def test_a_legacy_qualified_enquiry_can_be_made_eligible_properly(app, admin, submit, provider, rows):
    reference, ident = submit(), provider()
    legacy(app, reference)
    do(admin, reference, "status", {"status": "Contacted", "reason": "Re-verifying a legacy qualification"})
    qualify(admin, reference)
    assign(admin, reference, ident)
    assert status(rows, reference) == "Assigned" and len(rows(Assignment)) == 1


@pytest.mark.parametrize("fault", [
    "UPDATE customer_enquiries SET otp_verified_at = NULL",
    "DELETE FROM enquiry_consents",
    "INSERT INTO enquiry_consent_events (enquiry_id, consent_id, event, reason, recorded_by, recorded_at) "
    "SELECT enquiry_id, id, 'Withdrawn', 'Customer withdrew by phone', 1, '2026-01-01' FROM enquiry_consents",
    "UPDATE enquiry_checks SET done = 0, evidence = NULL WHERE item = 'location'",
    "DELETE FROM enquiry_project",
    "UPDATE enquiry_project SET reviewed_at = NULL"])
def test_each_missing_fact_blocks_assignment_in_the_database(app, admin, submit, provider, rows, fault):
    reference, ident = submit(), provider()
    qualify(admin, reference)                                                     # Genuinely qualified...
    with Session(app.extensions["engine"]) as db:
        if "consent_events" not in fault and "DELETE FROM enquiry_consents" not in fault:
            pass
        if "DELETE FROM enquiry_consents" in fault:
            db.execute(text("DROP TRIGGER IF EXISTS consent_no_update"))
        db.execute(text(fault))                                                   # ...then something breaks.
        db.commit()
    with pytest.raises(IntegrityError):
        sql(app, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by, assigned_at)"
                 " VALUES ((SELECT id FROM customer_enquiries), :p, 1, 'Active', 1, '2026-01-01')", p=ident)
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(ident)})
    assert rows(Assignment) == []


def test_an_eligible_enquiry_is_still_assignable_and_reassignable(admin, submit, provider, rows):
    reference, first, second = submit(), provider(), provider(mobile_number="9000000002", name="Second Painter")
    assign(admin, reference, first)
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(second), "reason": "Better area match"})
    assert status(rows, reference) == "Assigned"


def test_a_legacy_database_upgrades_without_changing_statuses_but_blocks_assignment(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for number in range(1, 5):
        shutil.copy(next(database.MIGRATIONS.glob(f"000{number}_*.sql")), old)
    path = tmp_path / "e.db"
    assert database.migrate(path, old) == 4
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        c.execute("INSERT INTO customer_enquiries (id, reference_number, submission_token, status, full_name, mobile_number, district,"
                  " location, area, pincode, service_category, work_type, description, preferred_date, property_type, language,"
                  " submitted_at, created_at, updated_at) VALUES (1, 'HS-OLD00001', 't1', 'submitted', 'Old', '+919876543210', 'Coimbatore',"
                  " 'Peelamedu', 'Street', '641004', 'painting', 'interior', 'Old enquiry text', '2026-02-01', 'house', 'en',"
                  " '2026-01-01 10:00:00', '2026-01-01', '2026-01-01')")
        c.execute("INSERT INTO enquiry_consents (enquiry_id, consent_text, consent_version, language, consent_timestamp)"
                  " VALUES (1, 'old wording', '2026-12-v1', 'en', '2026-01-01')")
        c.execute("INSERT INTO enquiry_workflow VALUES (1, 'Qualified', '2026-01-02')")
    assert database.migrate(path) == 9
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT status FROM enquiry_workflow").fetchone()[0] == "Qualified"        # Preserved...
        assert c.execute("SELECT eligible FROM enquiry_eligibility WHERE enquiry_id = 1").fetchone()[0] == 0  # ...but not enough.
