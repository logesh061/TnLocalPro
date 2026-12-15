"""Phase 5 tests: pay-per-lead billing, free leads, manual UPI payments, disputes and restrictions."""
import io
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError, IntegrityError

from website.app.models import utcnow
from website.app.services import billing, distribution as dist
from website.app.services.validation import today
from website.tests.conftest import Visitor, image_bytes

from .conftest import qualify
from .test_phase4 import Lead, lead, sql  # noqa: F401 - the fixture is used by name

REFUSED = (IntegrityError, DatabaseError)
ITEM = "Test Person"


def deliver(lead, admin, submit, provider_id):
    """One more enquiry, qualified, claimed by this provider and approved by the customer."""
    reference = submit()
    qualify(admin, reference)
    other = Lead(lead.app, lead.website, reference, [provider_id])
    assert other.claim(provider_id) == "won"
    assert other.decide("approve") == "approved"
    return other


def records(lead, provider_id):
    return lead.q("SELECT * FROM lead_billing_records WHERE provider_id = :p ORDER BY sequence_no", p=provider_id)


def pay_form(ids, utr="UTR123456789", **extra):
    return {"record": [str(i) for i in ids], "utr": utr, **extra}


def three(lead, admin, submit):
    """Provider 0 gets three delivered leads: free, free, charged."""
    p = lead.providers[0]
    lead.claim(p)
    lead.decide("approve")
    deliver(lead, admin, submit, p)
    deliver(lead, admin, submit, p)
    return p, records(lead, p)


def submit_payment(lead, provider_id, ids, utr="UTR123456789", **extra):
    visitor = lead.portal(provider_id)
    response = visitor.post("/provider/billing/pay", pay_form(ids, utr, **extra))
    return visitor, response


def admin_verify(admin, sid, received="99", paid_on=None):
    return admin.post(f"/billing/payments/{sid}/verify", {"received": received, "paid_on": paid_on or today().isoformat()})


def submission(lead, **where):
    rows = lead.q("SELECT * FROM payment_submissions ORDER BY id DESC")
    return rows[0] if rows else None


# ---- money helpers -------------------------------------------------------------------------------

@pytest.mark.parametrize("value,paise", [("99", 9900), ("99.5", 9950), ("99.50", 9950), ("₹ 150", 15000), ("1", 100)])
def test_to_paise_accepts_rupee_amounts(value, paise):
    assert billing.to_paise(value, minimum=100) == paise


@pytest.mark.parametrize("value", ["", "abc", "99.999", "-5", "1e3", "99,50", "0.50"])
def test_to_paise_refuses_everything_else(value):
    with pytest.raises(billing.BillingError):
        billing.to_paise(value, minimum=100)


def test_rupees_formatting_never_uses_floats():
    assert billing.rupees(9900) == "₹99" and billing.rupees(9950) == "₹99.50" and billing.rupees(0) == "₹0"
    assert billing.rupees(123456700) == "₹1,234,567" and billing.rupees(-250) == "-₹2.50"


# ---- when a lead is billed ---------------------------------------------------------------------------

def test_nothing_is_billed_before_the_customer_agrees(lead):
    a, b, c = lead.providers
    assert not lead.q("SELECT id FROM lead_billing_records")          # Broadcast.
    lead.claim(b)
    assert not lead.q("SELECT id FROM lead_billing_records")          # Claimed and waiting for consent.
    lead.settle(utcnow() + timedelta(minutes=500))                     # Expired.
    assert not lead.q("SELECT id FROM lead_billing_records")


@pytest.mark.parametrize("answer", ["decline", "stop"])
def test_a_refusing_customer_costs_the_provider_nothing(lead, answer):
    lead.claim(lead.providers[0])
    lead.decide(answer)
    assert not lead.q("SELECT id FROM lead_billing_records")
    assert not lead.q("SELECT provider_id FROM provider_billing_accounts")


def test_a_provider_who_loses_the_claim_is_never_billed(lead):
    a, b, _ = lead.providers
    lead.claim(b)
    lead.claim(a)
    lead.decide("approve")
    assert records(lead, a) == [] and len(records(lead, b)) == 1


def test_delivery_creates_one_record_linked_to_the_assignment(lead):
    b = lead.providers[1]
    lead.claim(b)
    lead.decide("approve")
    [rec] = records(lead, b)
    [assignment] = lead.q("SELECT * FROM enquiry_assignments")
    assert rec["assignment_id"] == assignment["id"] and rec["enquiry_id"] == lead.enquiry["id"]
    assert rec["distribution_id"] == lead.dist["id"] and rec["reference"].startswith("BIL-") and rec["billed_at"]
    assert rec["charge_type"] == "Free" and rec["amount_paise"] == 0 and rec["payment_status"] == "Free" and rec["sequence_no"] == 1
    assert rec["price_paise"] == 9900                                          # The price in force is kept even on a free lead.
    assert [e["kind"] for e in lead.q("SELECT kind FROM billing_events")] == ["Billed"]


def test_first_two_leads_are_free_and_the_third_costs_the_price(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    assert [(r["sequence_no"], r["charge_type"], r["amount_paise"], r["payment_status"]) for r in recs] == [
        (1, "Free", 0, "Free"), (2, "Free", 0, "Free"), (3, "Charged", 9900, "Unpaid")]
    more = deliver(lead, admin, submit, p)
    assert [r["amount_paise"] for r in records(lead, p)] == [0, 0, 9900, 9900]
    assert more.q("SELECT count(*) AS n FROM provider_billing_accounts")[0]["n"] == 1


def test_free_leads_are_tracked_for_each_provider_separately(lead, admin, submit):
    a, b, _ = lead.providers
    deliver(lead, admin, submit, a)
    deliver(lead, admin, submit, a)
    deliver(lead, admin, submit, a)
    deliver(lead, admin, submit, b)
    assert [r["charge_type"] for r in records(lead, a)] == ["Free", "Free", "Charged"]
    assert [r["charge_type"] for r in records(lead, b)] == ["Free"]


def test_the_price_in_force_at_delivery_is_kept_when_the_price_changes(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    admin.post("/billing/settings", {"price": "149.50", "free_leads": "2", "upi_id": "", "upi_payee": "", "upi_note": "", "reminder_days": "7"})
    deliver(lead, admin, submit, p)
    assert [r["amount_paise"] for r in records(lead, p)] == [0, 0, 9900, 14950]
    assert [r["price_paise"] for r in records(lead, p)][-1] == 14950
    assert any("price ₹99 to ₹149.50" in e["summary"] for e in lead.q("SELECT summary FROM billing_events"))


def test_billing_the_same_assignment_twice_changes_nothing(lead):
    lead.claim(lead.providers[0])
    lead.decide("approve")
    [rec] = records(lead, lead.providers[0])
    again = lead.call(billing.record_delivery, rec["assignment_id"])
    assert again["id"] == rec["id"] and len(records(lead, lead.providers[0])) == 1


def test_the_database_allows_one_charge_per_assignment(lead):
    lead.claim(lead.providers[0])
    lead.decide("approve")
    [rec] = records(lead, lead.providers[0])
    with pytest.raises(REFUSED):
        sql(lead.app, "INSERT INTO lead_billing_records (reference, provider_id, enquiry_id, assignment_id, distribution_id, sequence_no, "
                      "charge_type, price_paise, amount_paise, payment_status, billed_at, updated_at) VALUES ('BIL-DUPLICATE', :p, :e, :a, :d, 2, "
                      "'Free', 9900, 0, 'Free', '2030-01-01', '2030-01-01')",
            p=rec["provider_id"], e=rec["enquiry_id"], a=rec["assignment_id"], d=rec["distribution_id"])


def test_the_database_refuses_a_charge_while_free_leads_remain_and_a_free_lead_beyond_the_allowance(lead, admin, submit):
    p = lead.providers[0]
    lead.claim(p)
    lead.decide("approve")
    [first] = records(lead, p)
    insert = ("INSERT INTO lead_billing_records (reference, provider_id, enquiry_id, assignment_id, distribution_id, sequence_no, charge_type, "
              "price_paise, amount_paise, payment_status, billed_at, updated_at) VALUES (:ref, :p, :e, :a, :d, 2, :t, 9900, :amt, :st, "
              "'2030-01-01', '2030-01-01')")
    with pytest.raises(REFUSED):                                            # Charged although one free lead is left.
        sql(lead.app, insert, ref="BIL-EARLY", p=p, e=first["enquiry_id"], a=first["assignment_id"], d=first["distribution_id"],
            t="Charged", amt=9900, st="Unpaid")
    sql(lead.app, "UPDATE provider_billing_accounts SET free_allowance = 1 WHERE provider_id = :p", p=p)
    with pytest.raises(REFUSED):                                            # Free beyond the allowance.
        sql(lead.app, insert, ref="BIL-LATE", p=p, e=first["enquiry_id"], a=first["assignment_id"], d=first["distribution_id"],
            t="Free", amt=0, st="Free")


def test_the_database_refuses_billing_without_a_delivery(app, lead):
    with pytest.raises(REFUSED):
        sql(app, "INSERT INTO provider_billing_accounts (provider_id, free_allowance, created_at, updated_at) VALUES (:p, 2, 'x', 'x')", p=lead.providers[0])
        sql(app, "INSERT INTO lead_billing_records (reference, provider_id, enquiry_id, assignment_id, distribution_id, sequence_no, charge_type, "
                 "price_paise, amount_paise, payment_status, billed_at, updated_at) VALUES ('BIL-NOPE', :p, :e, 999, :d, 1, 'Free', 9900, 0, "
                 "'Free', 'x', 'x')", p=lead.providers[0], e=lead.enquiry["id"], d=lead.dist["id"])


def test_a_manual_admin_assignment_is_not_billed(admin, lead):
    admin.post(f"/enquiries/{lead.reference}/assign", {"provider_id": str(lead.providers[0]), "notes": "by hand"})
    assert lead.q("SELECT id FROM enquiry_assignments")
    assert not lead.q("SELECT id FROM lead_billing_records")
    with pytest.raises(billing.BillingError):
        lead.call(billing.record_delivery, lead.q("SELECT id FROM enquiry_assignments")[0]["id"])


def test_a_billing_fault_does_not_undo_the_approval_and_the_worker_bills_it_later(lead, monkeypatch):
    p = lead.providers[0]
    lead.claim(p)

    def boom(*args, **kwargs):
        raise RuntimeError("billing is broken")
    monkeypatch.setattr(billing, "record_delivery", boom)
    assert lead.decide("approve") == "approved"
    assert lead.dist["state"] == "Delivered" and not records(lead, p)
    assert lead.events("BillingDeferred")
    monkeypatch.undo()
    lead.call(dist.tick)
    assert len(records(lead, p)) == 1
    lead.call(dist.tick)                                                      # Idempotent.
    assert len(records(lead, p)) == 1


def test_the_same_provider_given_the_same_enquiry_again_is_not_billed_twice(admin, lead):
    p = lead.providers[0]
    lead.claim(p)
    lead.decide("approve")
    admin.post(f"/enquiries/{lead.reference}/unassign", {"reason": "Provider unreachable, retry"})
    admin.post(f"/leads/{lead.reference}/start", {"reason": "Offer it again to everyone"})
    assert lead.claim(p) == "won"
    assert lead.decide("approve") == "approved"
    assert len(records(lead, p)) == 1
    assert len(lead.q("SELECT id FROM enquiry_assignments WHERE provider_id = :p", p=p)) == 2
    assert any(e["kind"] == "DuplicateSkipped" for e in lead.q("SELECT kind FROM billing_events"))


# ---- records cannot be altered ----------------------------------------------------------------------

@pytest.mark.parametrize("column,value", [("amount_paise", 1), ("price_paise", 1), ("charge_type", "'Free'"), ("sequence_no", 9),
                                          ("provider_id", 2), ("billed_at", "'2000-01-01'"), ("reference", "'BIL-OTHER'")])
def test_a_billing_record_cannot_be_rewritten(lead, admin, submit, column, value):
    three(lead, admin, submit)
    with pytest.raises(REFUSED):
        sql(lead.app, f"UPDATE lead_billing_records SET {column} = {value} WHERE sequence_no = 3")


def test_billing_records_and_history_cannot_be_deleted_or_edited(lead, admin, submit):
    three(lead, admin, submit)
    for statement in ("DELETE FROM lead_billing_records", "UPDATE billing_events SET summary = 'x'", "DELETE FROM billing_events"):
        with pytest.raises(REFUSED):
            sql(lead.app, statement)


def test_only_allowed_status_steps_exist(lead, admin, submit):
    three(lead, admin, submit)
    with pytest.raises(REFUSED):                                              # A free lead is never charged or paid.
        sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Unpaid' WHERE sequence_no = 1")
    sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Pending Verification' WHERE sequence_no = 3")
    with pytest.raises(REFUSED):                                              # Pending cannot be credited without being decided.
        sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Credited', credited_at = 'x' WHERE sequence_no = 3")
    sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Paid', paid_on = '2030-01-01', paid_at = '2030-01-01' WHERE sequence_no = 3")
    with pytest.raises(REFUSED):                                              # Paid never goes back to Unpaid.
        sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Unpaid' WHERE sequence_no = 3")
    sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Credited', credited_at = '2030-01-02' WHERE sequence_no = 3")
    for back in ("Unpaid", "Paid", "Pending Verification"):                    # Credited is final.
        with pytest.raises(REFUSED):
            sql(lead.app, f"UPDATE lead_billing_records SET payment_status = '{back}', credited_at = NULL WHERE sequence_no = 3")


# ---- provider billing dashboard ------------------------------------------------------------------------

def test_the_provider_dashboard_shows_the_right_numbers(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    page = lead.portal(p).get("/provider/billing").get_data(as_text=True)
    for expected in ("Lead #001", "Lead #002", "Lead #003", "₹99", "BIL-"):
        assert expected in page
    s = lead.call(billing.summary, p)
    assert (s["valid_leads"], s["free_used"], s["free_left"], s["billable"], s["billed"], s["paid"], s["outstanding"], s["pending"]) == (
        3, 2, 0, 1, 9900, 0, 9900, 0)


def test_a_provider_with_no_leads_has_all_free_leads_left(lead):
    page = lead.portal(lead.providers[2]).get("/provider/billing")
    assert page.status_code == 200
    s = lead.call(billing.summary, lead.providers[2])
    assert s["free_left"] == 2 and s["valid_leads"] == 0 and s["outstanding"] == 0


def test_a_provider_never_sees_anyone_elses_billing(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    other = lead.portal(lead.providers[1])
    body = other.get("/provider/billing").get_data(as_text=True)
    assert all(r["reference"] not in body for r in recs)
    for r in recs:
        assert other.get(f"/provider/billing/records/{r['id']}").status_code == 404
        assert other.post(f"/provider/billing/records/{r['id']}/dispute", {"reason": "other", "details": "Not my lead really"}).status_code == 404


def test_billing_pages_need_sign_in(lead, admin, submit):
    three(lead, admin, submit)
    anonymous = Visitor(lead.website, ip="10.5.0.1")
    for path in ("/provider/billing", "/provider/billing/records/1", "/provider/billing/proof/1"):
        response = anonymous.get(path)
        assert response.status_code == 303 and "/provider/login" in response.headers["Location"]
    assert anonymous.post("/provider/billing/pay", pay_form([1])).status_code in (303, 400)
    assert anonymous.post("/provider/billing/records/1/dispute", {"reason": "other", "details": "xxxxxxxxxxx"}).status_code in (303, 400)


def test_a_restricted_or_revoked_provider_still_sees_their_own_billing_but_not_when_signed_out(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    visitor = lead.portal(p)
    admin.post(f"/billing/providers/{p}/restrict", {"reason": "Two payments overdue"})
    assert visitor.get("/provider/billing").status_code == 200
    assert "paused" in visitor.get("/provider").get_data(as_text=True)


# ---- paying ---------------------------------------------------------------------------------------------

def test_a_provider_reports_a_payment_and_it_is_only_pending(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    visitor, response = submit_payment(lead, p, [recs[2]["id"]], paid_on=today().isoformat(), note="Paid from GPay")
    assert response.status_code == 303
    [rec] = [r for r in records(lead, p) if r["sequence_no"] == 3]
    assert rec["payment_status"] == "Pending Verification" and not rec["paid_at"]
    sub = submission(lead)
    assert sub["status"] == "Pending Verification" and sub["amount_paise"] == 9900 and sub["utr"] == "UTR123456789" and sub["source"] == "Provider"
    assert lead.q("SELECT billing_id, amount_paise FROM payment_submission_items") == [{"billing_id": recs[2]["id"], "amount_paise": 9900}]
    assert "Pending Verification" in visitor.get("/provider/billing").get_data(as_text=True)
    assert lead.call(billing.summary, p)["pending"] == 9900 and lead.call(billing.summary, p)["paid"] == 0


def test_the_provider_cannot_pay_the_wrong_things(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    for bad in ([recs[0]["id"]], [recs[1]["id"]], [], [999999]):             # Free, free, nothing, unknown.
        _, response = submit_payment(lead, p, bad, utr=f"UTR{abs(hash(str(bad)))}00")
        assert response.status_code in (303, 404)
    assert not lead.q("SELECT id FROM payment_submissions")
    assert records(lead, p)[2]["payment_status"] == "Unpaid"


def test_another_providers_record_cannot_be_paid_for_or_claimed(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    _, response = submit_payment(lead, lead.providers[1], [recs[2]["id"]])
    assert response.status_code == 404
    assert not lead.q("SELECT id FROM payment_submissions") and records(lead, p)[2]["payment_status"] == "Unpaid"


@pytest.mark.parametrize("utr", ["", "123", "has space inside!", "x" * 40, "ab-cd-ef-gh"])
def test_a_bad_transaction_reference_is_refused(lead, admin, submit, utr):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]], utr=utr)
    assert not lead.q("SELECT id FROM payment_submissions")


def test_a_transaction_reference_can_be_submitted_only_once(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    deliver(lead, admin, submit, p)
    recs = records(lead, p)
    submit_payment(lead, p, [recs[2]["id"]], utr="sameutr000111")
    _, response = submit_payment(lead, p, [recs[3]["id"]], utr=" SAMEUTR 000111 ")           # Case and spaces do not make it new.
    assert len(lead.q("SELECT id FROM payment_submissions")) == 1 and records(lead, p)[3]["payment_status"] == "Unpaid"
    with pytest.raises(REFUSED):
        sql(lead.app, "INSERT INTO payment_submissions (reference, provider_id, source, utr, utr_key, amount_paise, status, submitted_at) "
                      "VALUES ('PAY-X', :p, 'Provider', 'a', 'SAMEUTR000111', 100, 'Pending Verification', 'x')", p=p)


def test_double_submitting_the_same_lead_is_refused(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]], utr="FIRSTUTR0001")
    submit_payment(lead, p, [recs[2]["id"]], utr="SECONDUTR002")
    assert len(lead.q("SELECT id FROM payment_submissions")) == 1


def test_one_payment_can_cover_several_leads(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    deliver(lead, admin, submit, p)
    recs = records(lead, p)
    submit_payment(lead, p, [recs[2]["id"], recs[3]["id"]], utr="BOTHLEADS0001")
    assert submission(lead)["amount_paise"] == 19800
    assert len(lead.q("SELECT 1 FROM payment_submission_items")) == 2
    sid = submission(lead)["id"]
    assert admin_verify(admin, sid, "198").status_code == 303
    assert {r["payment_status"] for r in records(lead, p)[2:]} == {"Paid"}


def test_a_screenshot_is_stored_re_encoded_and_only_its_owner_and_admins_can_see_it(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    visitor = lead.portal(p)
    response = visitor.post("/provider/billing/pay", {**pay_form([recs[2]["id"]]), "proof": (io.BytesIO(image_bytes("PNG")), "shot.png")})
    assert response.status_code == 303
    sub = submission(lead)
    assert sub["proof_mime"] == "image/png" and sub["proof_image"].startswith(b"\x89PNG")
    mine = visitor.get(f"/provider/billing/proof/{sub['id']}")
    assert mine.status_code == 200 and mine.mimetype == "image/png" and mine.headers["X-Content-Type-Options"] == "nosniff"
    assert lead.portal(lead.providers[1]).get(f"/provider/billing/proof/{sub['id']}").status_code == 404
    assert Visitor(lead.website, ip="10.5.0.9").get(f"/provider/billing/proof/{sub['id']}").status_code == 303
    seen = admin.get(f"/billing/payments/{sub['id']}/proof")
    assert seen.status_code == 200 and seen.mimetype == "image/png"


def test_a_file_that_is_not_a_picture_is_refused(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    lead.portal(p).post("/provider/billing/pay", {**pay_form([recs[2]["id"]]), "proof": (io.BytesIO(b"<html><script>alert(1)</script>"), "x.png")})
    assert not lead.q("SELECT id FROM payment_submissions") and records(lead, p)[2]["payment_status"] == "Unpaid"


def test_a_future_payment_date_is_refused(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]], paid_on=(today() + timedelta(days=3)).isoformat())
    assert not lead.q("SELECT id FROM payment_submissions")


def test_a_provider_cannot_choose_the_amount_or_the_status(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]], amount="1", status="Paid", payment_status="Paid", amount_paise="100")
    sub = submission(lead)
    assert sub["amount_paise"] == 9900 and sub["status"] == "Pending Verification"
    assert records(lead, p)[2]["payment_status"] == "Pending Verification"


def test_too_many_waiting_payments_are_refused(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    for _ in range(billing.MAX_PENDING_SUBMISSIONS + 1):
        deliver(lead, admin, submit, p)
    for n, rec in enumerate(r for r in records(lead, p) if r["payment_status"] == "Unpaid"):
        submit_payment(lead, p, [rec["id"]], utr=f"BULKUTR{n:08d}")
    assert len(lead.q("SELECT id FROM payment_submissions")) == billing.MAX_PENDING_SUBMISSIONS


# ---- admin verification --------------------------------------------------------------------------------

def test_the_admin_verifies_and_only_then_it_is_paid(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    assert records(lead, p)[2]["payment_status"] == "Pending Verification"
    assert admin_verify(admin, sid, "99", "2026-01-05").status_code == 303
    rec = records(lead, p)[2]
    assert rec["payment_status"] == "Paid" and rec["paid_on"] == "2026-01-05" and rec["paid_at"]
    sub = submission(lead)
    assert sub["status"] == "Verified" and sub["reviewed_by"] and sub["verified_paid_on"] == "2026-01-05" and sub["received_paise"] == 9900
    s = lead.call(billing.summary, p)
    assert (s["paid"], s["outstanding"], s["pending"]) == (9900, 0, 0)


def test_a_wrong_amount_cannot_be_verified(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    for amount in ("98", "100", "99.01", "abc", ""):
        admin_verify(admin, sid, amount)
    assert submission(lead)["status"] == "Pending Verification" and records(lead, p)[2]["payment_status"] == "Pending Verification"


def test_verification_needs_a_valid_date(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    for day in ("", "not-a-date", (today() + timedelta(days=2)).isoformat(), "1999-01-01"):
        admin.post(f"/billing/payments/{sid}/verify", {"received": "99", "paid_on": day})
    assert submission(lead)["status"] == "Pending Verification"


def test_a_payment_is_decided_once(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    admin_verify(admin, sid)
    admin.post(f"/billing/payments/{sid}/reject", {"reason": "Changed my mind"})
    admin_verify(admin, sid, paid_on="2026-02-02")
    assert submission(lead)["status"] == "Verified" and submission(lead)["verified_paid_on"] != "2026-02-02"
    with pytest.raises(REFUSED):
        sql(lead.app, "UPDATE payment_submissions SET status = 'Rejected', reviewed_by = 1, reviewed_at = 'x', reject_reason = 'later changed' WHERE id = :s", s=sid)


def test_rejecting_needs_a_reason_and_frees_the_leads_and_the_reference(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]], utr="MISTYPED00001")
    sid = submission(lead)["id"]
    admin.post(f"/billing/payments/{sid}/reject", {"reason": "no"})
    assert submission(lead)["status"] == "Pending Verification"
    admin.post(f"/billing/payments/{sid}/reject", {"reason": "Not found in the UPI statement"})
    assert submission(lead)["status"] == "Rejected" and submission(lead)["reject_reason"] == "Not found in the UPI statement"
    assert records(lead, p)[2]["payment_status"] == "Unpaid"
    page = lead.portal(p).get("/provider/billing").get_data(as_text=True)
    assert "Not found in the UPI statement" in page
    submit_payment(lead, p, [recs[2]["id"]], utr="MISTYPED00001")                 # A rejected reference can be corrected and resent.
    assert len(lead.q("SELECT id FROM payment_submissions WHERE status = 'Pending Verification'")) == 1


def test_an_admin_can_record_a_payment_that_was_never_submitted(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    admin.post(f"/billing/providers/{p}/record-payment", {"record": str(recs[2]["id"]), "utr": "OFFLINE0000001", "paid_on": today().isoformat()})
    assert records(lead, p)[2]["payment_status"] == "Paid"
    sub = submission(lead)
    assert sub["source"] == "Admin" and sub["status"] == "Verified" and sub["submitted_by_admin"]


def test_only_a_signed_in_admin_can_touch_billing(app, lead, admin, submit, anonymous):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    for path, data in ((f"/billing/payments/{sid}/verify", {"received": "99", "paid_on": today().isoformat()}),
                       (f"/billing/payments/{sid}/reject", {"reason": "something"}), ("/billing/settings", {"price": "1"}),
                       (f"/billing/providers/{p}/restrict", {"reason": "something"})):
        assert anonymous.post(path, data).status_code in (303, 400, 401, 403)
    assert anonymous.get("/billing").status_code in (303, 401, 403)
    assert submission(lead)["status"] == "Pending Verification"


def test_a_provider_session_does_nothing_on_the_admin_side(lead, admin, submit):
    """Different application and different cookie: a provider has no way to call an admin route."""
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    sid = submission(lead)["id"]
    visitor = lead.portal(p)
    for path in (f"/billing/payments/{sid}/verify", f"/provider/billing/payments/{sid}/verify", f"/provider/billing/verify/{sid}"):
        assert visitor.post(path, {"received": "99", "paid_on": today().isoformat()}).status_code in (404, 405, 400, 303)
    assert submission(lead)["status"] == "Pending Verification"


# ---- revenue --------------------------------------------------------------------------------------------

def test_revenue_counts_verified_payments_only(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    deliver(lead, admin, submit, p)
    recs = records(lead, p)
    r = lead.call(billing.revenue)
    assert (r["verified"], r["net"], r["billed"], r["outstanding"]) == (0, 0, 19800, 19800)     # Billed is not revenue.
    submit_payment(lead, p, [recs[2]["id"]], utr="REVENUE00000001")
    r = lead.call(billing.revenue)
    assert r["verified"] == 0 and r["pending"] == 9900                                        # A submission is not revenue.
    admin_verify(admin, submission(lead)["id"])
    r = lead.call(billing.revenue)
    assert (r["verified"], r["net"], r["unpaid"], r["pending"], r["free_leads"], r["charged_leads"]) == (9900, 9900, 9900, 0, 2, 2)


def test_revenue_can_be_limited_by_payment_date(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    admin_verify(admin, submission(lead)["id"], paid_on="2026-03-10")
    assert lead.call(billing.revenue, "2026-03-01", "2026-03-31")["verified"] == 9900
    assert lead.call(billing.revenue, "2026-04-01", "2026-04-30")["verified"] == 0


# ---- disputes ----------------------------------------------------------------------------------------------

def dispute(lead, provider_id, record_id, reason="not_submitted", details="The customer says they never asked for this."):
    return lead.portal(provider_id).post(f"/provider/billing/records/{record_id}/dispute", {"reason": reason, "details": details})


def test_a_provider_can_raise_one_dispute_per_lead(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    assert dispute(lead, p, recs[2]["id"]).status_code == 303
    dispute(lead, p, recs[2]["id"], "duplicate", "Another try at the same thing")
    [row] = lead.q("SELECT * FROM billing_disputes")
    assert row["status"] == "Open" and row["reason"] == "not_submitted" and row["billing_id"] == recs[2]["id"]
    assert records(lead, p)[2]["payment_status"] == "Unpaid"                 # Nothing changes until an admin decides.


@pytest.mark.parametrize("reason,details", [("bogus", "A perfectly long enough text"), ("other", "short"), ("other", "x" * 1001), ("", "A perfectly long enough text")])
def test_a_dispute_needs_a_known_reason_and_real_details(lead, admin, submit, reason, details):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"], reason, details)
    assert not lead.q("SELECT id FROM billing_disputes")


def test_a_disputed_lead_cannot_be_paid_until_decided(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    submit_payment(lead, p, [recs[2]["id"]])
    assert not lead.q("SELECT id FROM payment_submissions")


def test_a_lead_with_a_payment_waiting_cannot_be_disputed(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    dispute(lead, p, recs[2]["id"])
    assert not lead.q("SELECT id FROM billing_disputes")


def decide(admin, lead, decision, note="Checked with the customer: not genuine"):
    [row] = lead.q("SELECT id FROM billing_disputes")
    return admin.post(f"/billing/disputes/{row['id']}/decide", {"decision": decision, "note": note})


def test_an_approved_dispute_credits_the_lead_and_keeps_the_record(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    decide(admin, lead, "approve")
    rec = records(lead, p)[2]
    assert rec["payment_status"] == "Credited" and rec["credited_at"] and rec["amount_paise"] == 9900 and rec["reference"] == recs[2]["reference"]
    [adj] = lead.q("SELECT * FROM payment_adjustments")
    assert adj["amount_paise"] == 9900 and adj["refund_due_paise"] == 0 and adj["admin_id"] and adj["reason"].startswith("Checked")
    d = lead.q("SELECT * FROM billing_disputes")[0]
    assert d["status"] == "Approved" and d["decided_by"] and d["decided_at"]
    s = lead.call(billing.summary, p)
    assert (s["billable"], s["billed"], s["outstanding"], s["credited"], s["valid_leads"]) == (0, 0, 0, 9900, 2)
    assert any(e["kind"] == "DisputeApproved" for e in lead.q("SELECT kind FROM billing_events"))


def test_a_credited_lead_is_never_billed_again(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    decide(admin, lead, "approve")
    again = lead.call(billing.record_delivery, recs[2]["assignment_id"])
    assert again["payment_status"] == "Credited" and len(records(lead, p)) == 3
    lead.call(dist.tick)
    assert len(records(lead, p)) == 3
    with pytest.raises(REFUSED):
        sql(lead.app, "UPDATE lead_billing_records SET payment_status = 'Unpaid' WHERE id = :b", b=recs[2]["id"])


def test_a_rejected_dispute_changes_nothing_and_cannot_be_repeated(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"], "incorrect", "The customer changed their mind about the work")
    decide(admin, lead, "reject", "A customer cancelling is not a reason to credit")
    assert records(lead, p)[2]["payment_status"] == "Unpaid" and not lead.q("SELECT id FROM payment_adjustments")
    dispute(lead, p, recs[2]["id"], "duplicate", "Trying again with a different reason")
    assert len(lead.q("SELECT id FROM billing_disputes")) == 1
    body = lead.portal(p).get(f"/provider/billing/records/{recs[2]['id']}").get_data(as_text=True)
    assert "A customer cancelling is not a reason to credit" in body


def test_a_dispute_decision_needs_a_reason_and_is_final(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    decide(admin, lead, "approve", "ok")
    assert lead.q("SELECT status FROM billing_disputes")[0]["status"] == "Open"
    decide(admin, lead, "maybe")
    assert lead.q("SELECT status FROM billing_disputes")[0]["status"] == "Open"
    decide(admin, lead, "reject")
    decide(admin, lead, "approve", "Changed my mind later on")
    assert lead.q("SELECT status FROM billing_disputes")[0]["status"] == "Rejected" and not lead.q("SELECT id FROM payment_adjustments")


def test_crediting_a_free_lead_gives_the_free_lead_back(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[0]["id"], "invalid_contact", "The number given does not exist at all")
    decide(admin, lead, "approve")
    assert lead.q("SELECT free_lead_restored FROM payment_adjustments")[0]["free_lead_restored"] == 1
    s = lead.call(billing.summary, p)
    assert (s["free_used"], s["free_left"], s["valid_leads"]) == (1, 1, 2)
    deliver(lead, admin, submit, p)
    last = records(lead, p)[-1]
    assert last["charge_type"] == "Free" and last["sequence_no"] == 4                 # The returned place is used first.
    assert [r["charge_type"] for r in records(lead, p)] == ["Free", "Free", "Charged", "Free"]


def test_a_paid_lead_that_is_credited_shows_a_refund_to_return(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    admin_verify(admin, submission(lead)["id"])
    dispute(lead, p, recs[2]["id"], "duplicate", "It was a duplicate of an earlier lead")
    decide(admin, lead, "approve")
    [adj] = lead.q("SELECT * FROM payment_adjustments")
    assert adj["refund_due_paise"] == 9900 and not adj["refunded_at"]
    assert lead.call(billing.revenue)["refunds_owed"] == 9900 and lead.call(billing.revenue)["net"] == 9900
    admin.post(f"/billing/adjustments/{adj['id']}/refund", {"reference": "RETURNED0000001"})
    adj = lead.q("SELECT * FROM payment_adjustments")[0]
    assert adj["refunded_at"] and adj["refunded_by"] and adj["refund_reference"] == "RETURNED0000001"
    r = lead.call(billing.revenue)
    assert (r["refunds_owed"], r["refunded"], r["net"]) == (0, 9900, 0)
    admin.post(f"/billing/adjustments/{adj['id']}/refund", {"reference": "RETURNED0000002"})   # Only once.
    assert lead.q("SELECT refund_reference FROM payment_adjustments")[0]["refund_reference"] == "RETURNED0000001"


def test_nothing_can_be_refunded_when_nothing_was_paid(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    decide(admin, lead, "approve")
    adj = lead.q("SELECT id FROM payment_adjustments")[0]
    admin.post(f"/billing/adjustments/{adj['id']}/refund", {"reference": "NOTHINGDUE0001"})
    assert lead.q("SELECT refunded_at FROM payment_adjustments")[0]["refunded_at"] is None


def test_adjustments_and_decided_disputes_cannot_be_changed_or_deleted(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    dispute(lead, p, recs[2]["id"])
    decide(admin, lead, "approve")
    for statement in ("UPDATE payment_adjustments SET amount_paise = 1", "DELETE FROM payment_adjustments", "DELETE FROM billing_disputes",
                      "UPDATE billing_disputes SET details = 'rewritten for the record'", "UPDATE billing_disputes SET status = 'Open'"):
        with pytest.raises(REFUSED):
            sql(lead.app, statement)


# ---- allowance and restrictions -----------------------------------------------------------------------

def test_the_admin_can_change_a_free_lead_allowance_with_a_recorded_reason(lead, admin, submit):
    p = lead.providers[0]
    admin.post(f"/billing/providers/{p}/allowance", {"allowance": "5", "reason": "Pilot partner: five free leads"})
    assert lead.q("SELECT free_allowance FROM provider_billing_accounts WHERE provider_id = :p", p=p)[0]["free_allowance"] == 5
    event = lead.q("SELECT * FROM billing_events WHERE kind = 'AllowanceAdjusted'")[0]
    assert "from 2 to 5" in event["summary"] and "Pilot partner" in event["summary"] and event["admin_id"] and event["provider_id"] == p
    for _ in range(4):
        deliver(lead, admin, submit, p)
    assert [r["charge_type"] for r in records(lead, p)] == ["Free"] * 4


@pytest.mark.parametrize("allowance,reason", [("-1", "A good reason here"), ("101", "A good reason here"), ("abc", "A good reason here"), ("3", ""), ("3", "no")])
def test_a_bad_allowance_change_is_refused(lead, admin, allowance, reason):
    admin.post(f"/billing/providers/{lead.providers[0]}/allowance", {"allowance": allowance, "reason": reason})
    assert not lead.q("SELECT id FROM billing_events WHERE kind = 'AllowanceAdjusted'")


def test_lowering_the_allowance_does_not_change_leads_already_billed(lead, admin, submit):
    p = lead.providers[0]
    deliver(lead, admin, submit, p)
    deliver(lead, admin, submit, p)
    admin.post(f"/billing/providers/{p}/allowance", {"allowance": "0", "reason": "Agreement was withdrawn earlier"})
    deliver(lead, admin, submit, p)
    assert [r["charge_type"] for r in records(lead, p)] == ["Free", "Free", "Charged"]


def test_a_restricted_provider_cannot_claim_but_keeps_what_they_hold(lead, admin):
    a, b, c = lead.providers
    admin.post(f"/billing/providers/{a}/restrict", {"reason": "Several payments overdue"})
    assert lead.claim(a) == "restricted"
    assert lead.dist["state"] == "Open"
    assert any(e["summary"].startswith("Claim refused") for e in lead.events("ClaimAttempt"))
    page = lead.portal(a).get(f"/provider/leads/{lead.recipient(a)['id']}").get_data(as_text=True)
    assert "Claiming is paused" in page and "Claim this lead" not in page
    assert lead.claim(b) == "won"                                                # Others are unaffected.


def test_restricting_after_a_claim_does_not_take_the_reservation_away(lead, admin):
    a = lead.providers[0]
    lead.claim(a)
    admin.post(f"/billing/providers/{a}/restrict", {"reason": "Payment overdue by a month"})
    assert lead.decide("approve") == "approved" and lead.status(a) == "Assigned"


def test_a_restricted_provider_is_not_counted_when_deciding_nobody_can_claim(app, website, admin, submit, provider):
    only = provider(name="Only one", mobile_number="9000000601")
    admin.post(f"/billing/providers/{only}/restrict", {"reason": "Payment overdue by a month"})
    reference = submit()
    qualify(admin, reference)
    assert Lead(app, website, reference, []).dist["state"] == "Awaiting Provider"
    admin.post(f"/billing/providers/{only}/restore", {"reason": "Paid in full today"})
    lead = Lead(app, website, reference, [only])
    lead.call(dist.tick)
    assert lead.dist["state"] == "Open" and lead.status(only) == "Notified"


def test_restoring_lets_the_provider_claim_again_and_everything_is_recorded(lead, admin):
    a = lead.providers[0]
    admin.post(f"/billing/providers/{a}/restrict", {"reason": "Several payments overdue"})
    admin.post(f"/billing/providers/{a}/restrict", {"reason": "Pressing the button twice"})
    admin.post(f"/billing/providers/{a}/restore", {"reason": "Paid and verified on Monday"})
    assert lead.claim(a) == "won"
    kinds = [e["kind"] for e in lead.q("SELECT kind FROM billing_events ORDER BY id")]
    assert kinds.count("Restricted") == 1 and kinds.count("Restored") == 1
    row = lead.q("SELECT * FROM provider_billing_accounts WHERE provider_id = :p", p=a)[0]
    assert row["claim_restricted"] == 0 and row["restricted_reason"] is None


def test_a_restriction_needs_a_reason(lead, admin):
    admin.post(f"/billing/providers/{lead.providers[0]}/restrict", {"reason": ""})
    assert not lead.q("SELECT provider_id FROM provider_billing_accounts WHERE claim_restricted = 1")


def test_the_database_refuses_a_reservation_for_a_restricted_provider(lead, admin):
    a = lead.providers[0]
    admin.post(f"/billing/providers/{a}/restrict", {"reason": "Several payments overdue"})
    with pytest.raises(REFUSED):
        sql(lead.app, "UPDATE lead_distributions SET state = 'Reserved', reserved_provider_id = :p, claimed_at = '2030-01-01', current_consent_id = 1 "
                      "WHERE id = :d", p=a, d=lead.dist["id"])


def test_an_unpaid_balance_alone_never_blocks_anyone(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    deliver(lead, admin, submit, p)
    deliver(lead, admin, submit, p)
    assert lead.call(billing.summary, p)["outstanding"] == 29700 and not lead.call(billing.summary, p)["restricted"]
    last = deliver(lead, admin, submit, p)
    assert last.dist["state"] == "Delivered"


# ---- reminders -------------------------------------------------------------------------------------------

def test_a_reminder_appears_after_the_configured_days(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    soon = lead.call(billing.reminder, p, utcnow() + timedelta(days=3))
    late = lead.call(billing.reminder, p, utcnow() + timedelta(days=8))
    assert soon["outstanding"] == 9900 and not soon["overdue"] and late["overdue"] and late["days"] == 7
    page = lead.portal(p).get("/provider").get_data(as_text=True)
    assert "₹99 outstanding" in page


def test_no_reminder_when_nothing_is_owed(lead):
    assert lead.call(billing.reminder, lead.providers[0])["outstanding"] == 0
    assert "outstanding" not in lead.portal(lead.providers[0]).get("/provider").get_data(as_text=True)


# ---- settings -------------------------------------------------------------------------------------------

def test_the_admin_sets_price_and_upi_details_and_the_provider_sees_them(lead, admin, submit):
    p, _ = three(lead, admin, submit)
    admin.post("/billing/settings", {"price": "120", "free_leads": "3", "upi_id": "pay.me@okbank", "upi_payee": "Acme Services",
                                     "upi_note": "Put your mobile number in the remark", "reminder_days": "10"})
    cfg = lead.call(billing.get_settings)
    assert (cfg["price_paise"], cfg["free_leads"], cfg["upi_id"], cfg["reminder_days"]) == (12000, 3, "pay.me@okbank", 10)
    page = lead.portal(p).get("/provider/billing").get_data(as_text=True)
    assert "pay.me@okbank" in page and "Acme Services" in page and "Put your mobile number" in page and "upi://pay?pa=pay.me%40okbank" in page
    assert "am=99.00" in page                                          # The old lead keeps its old price.
    assert any(e["kind"] == "SettingsChanged" for e in lead.q("SELECT kind FROM billing_events"))


@pytest.mark.parametrize("changes", [{"price": "0"}, {"price": "abc"}, {"price": "99.999"}, {"free_leads": "-1"}, {"free_leads": "101"},
                                     {"upi_id": "not a upi id"}, {"reminder_days": "0"}, {"reminder_days": "400"}, {"upi_note": "x" * 301}])
def test_bad_settings_are_refused(lead, admin, changes):
    form = {"price": "99", "free_leads": "2", "upi_id": "", "upi_payee": "", "upi_note": "", "reminder_days": "7", **changes}
    before = lead.call(billing.get_settings)
    admin.post("/billing/settings", form)
    assert lead.call(billing.get_settings) == before


def test_new_accounts_get_the_current_default_allowance(lead, admin, submit):
    admin.post("/billing/settings", {"price": "99", "free_leads": "4", "upi_id": "", "upi_payee": "", "upi_note": "", "reminder_days": "7"})
    deliver(lead, admin, submit, lead.providers[2])
    assert lead.q("SELECT free_allowance FROM provider_billing_accounts WHERE provider_id = :p", p=lead.providers[2])[0]["free_allowance"] == 4


# ---- admin screens ----------------------------------------------------------------------------------------------

def test_every_admin_billing_page_works_and_shows_no_customer_contact(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    submit_payment(lead, p, [recs[2]["id"]])
    dispute(lead, lead.providers[0], recs[0]["id"], "other", "A real issue with this lead")
    sub = submission(lead)
    for path in ("/billing", "/billing?q=Painter&from=2026-01-01&to=2030-01-01", "/billing/records", "/billing/records?status=Unpaid",
                 f"/billing/records?provider={p}&from=2020-01-01&to=2099-01-01", f"/billing/records/{recs[2]['reference']}", "/billing/payments",
                 "/billing/payments?status=all", "/billing/payments?status=Verified", "/billing/disputes", "/billing/disputes?status=all",
                 f"/billing/providers/{p}", "/billing/settings"):
        response = admin.get(path)
        assert response.status_code == 200, path
        body = response.get_data(as_text=True)
        assert lead.mobile not in body and CUSTOMER not in body, path
    assert "UTR123456789" in admin.text("/billing/payments")
    assert recs[2]["reference"] in admin.text("/billing/records?status=Unpaid") or recs[2]["reference"] in admin.text("/billing/records?status=Pending+Verification")


CUSTOMER = "Test Person"


def test_admin_filters_narrow_the_records(lead, admin, submit):
    p, recs = three(lead, admin, submit)
    deliver(lead, admin, submit, lead.providers[1])
    only = admin.text(f"/billing/records?provider={p}")
    assert recs[0]["reference"] in only and records(lead, lead.providers[1])[0]["reference"] not in only
    assert recs[2]["reference"] in admin.text("/billing/records?status=Unpaid") and recs[0]["reference"] not in admin.text("/billing/records?status=Unpaid")
    assert recs[0]["reference"] not in admin.text("/billing/records?from=2099-01-01")
    assert recs[0]["reference"] in admin.text("/billing/records?from=2000-01-01&to=2099-01-01")
    assert admin.get("/billing/records?provider=abc&status=Nope&from=bad").status_code == 200


def test_the_admin_provider_page_warns_when_the_agreement_differs(lead, admin):
    sql(lead.app, "INSERT INTO provider_agreements (provider_id, action, terms_version, pricing_model, free_leads, price_rupees, payment_method, "
                  "dispute_policy, agreed_at, evidence, recorded_by, recorded_at) VALUES (:p, 'Accepted', 'v1', 'Pay per lead', 5, 199, 'UPI', "
                  "'x', '2026-01-01', 'Agreed on a phone call', 1, '2026-01-01')", p=lead.providers[0])
    assert "accepted terms say 5 free leads then ₹199" in admin.text(f"/billing/providers/{lead.providers[0]}")


def test_the_admin_provider_list_links_to_billing(admin, lead):
    assert f"/billing/providers/{lead.providers[0]}" in admin.text(f"/providers/{lead.providers[0]}")
    assert "Billing" in admin.text("/")


def test_an_unknown_billing_page_is_a_404(admin):
    for path in ("/billing/records/BIL-NOPE0000", "/billing/providers/9999", "/billing/payments/9999/proof"):
        assert admin.get(path).status_code == 404


# ---- backup -----------------------------------------------------------------------------------------------------

def test_billing_data_survives_a_backup_and_nothing_secret_is_added(lead, admin, submit, tmp_path, settings):
    import zipfile
    from admin import transfer
    p, recs = three(lead, admin, submit)
    lead.portal(p).post("/provider/billing/pay", {**pay_form([recs[2]["id"]]), "proof": (io.BytesIO(image_bytes("PNG")), "shot.png")})
    target = tmp_path / "backup.zip"
    manifest = transfer.export_zip(settings.db_path, settings.upload_dir, target)
    with zipfile.ZipFile(target) as z:
        (tmp_path / "x").mkdir()
        (tmp_path / "x" / "e.db").write_bytes(z.read(f"{transfer.ROOT}/database/enquiries.db"))
    c = sqlite3.connect(tmp_path / "x" / "e.db")
    assert c.execute("SELECT count(*) FROM lead_billing_records").fetchone()[0] == 3
    assert c.execute("SELECT count(*) FROM payment_submissions WHERE proof_image IS NOT NULL").fetchone()[0] == 1
    assert c.execute("SELECT upi_id FROM billing_settings").fetchone() is not None
    assert manifest["schema_version"] == 9
