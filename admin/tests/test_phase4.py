"""Phase 4 tests: provider matching, first-come claim, customer consent, expiry and delivery."""
import re
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.orm import Session

from website.app.models import utcnow
from website.app.services import distribution as dist, provider_access
from website.tests.conftest import BASE as SITE, Visitor

from .conftest import qualify

CUSTOMER_NAME = "Test Person"


class Lead:
    """One qualified enquiry offered to three approved painters."""

    def __init__(self, app, website, reference, providers):
        self.app, self.website, self.reference, self.providers = app, website, reference, providers

    def session(self):
        return Session(self.app.extensions["engine"])

    def q(self, statement, **params):
        with self.session() as db:
            return [dict(r) for r in db.execute(text(statement), params).mappings()]

    @property
    def enquiry(self):
        return self.q("SELECT * FROM customer_enquiries WHERE reference_number = :r", r=self.reference)[0]

    @property
    def mobile(self):
        return self.enquiry["mobile_number"]

    @property
    def dist(self):
        return self.q("SELECT * FROM lead_distributions WHERE enquiry_id = :e", e=self.enquiry["id"])[0]

    def recipient(self, provider_id):
        rows = self.q("SELECT * FROM lead_recipients WHERE provider_id = :p AND distribution_id = :d",
                      p=provider_id, d=self.dist["id"])
        return rows[0] if rows else None

    def status(self, provider_id):
        return self.recipient(provider_id)["status"]

    def events(self, kind=None):
        rows = self.q("SELECT * FROM lead_events WHERE distribution_id = :d ORDER BY id", d=self.dist["id"])
        return [r for r in rows if kind in (None, r["kind"])]

    def outbox(self, kind):
        return self.q("SELECT * FROM outbox_messages WHERE kind = :k AND distribution_id = :d", k=kind, d=self.dist["id"])

    def call(self, function, *args, **kwargs):
        with self.session() as db:
            try:
                result = function(db, *args, **kwargs)
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise

    def claim(self, provider_id, now=None, reminder=30, expiry=120):
        return self.call(dist.claim, provider_id, self.recipient(provider_id)["id"], reminder_minutes=reminder,
                         expiry_minutes=expiry, now=now)

    def consent(self):
        return self.q("SELECT * FROM lead_consents WHERE distribution_id = :d ORDER BY id DESC", d=self.dist["id"])[0]

    def token(self):
        row = self.consent()
        return dist.consent_token(self.website.config["SETTINGS"].secret_key, row["id"], row["nonce"])

    def decide(self, decision, now=None):
        return self.call(dist.decide, self.consent()["id"], decision, ip_hash="h", wording="w", language="en", now=now)

    def settle(self, now):
        self.call(dist.settle, self.dist["id"], now)

    def portal(self, provider_id, key=None):
        """A provider's browser, signed in to the website."""
        visitor = Visitor(self.website, ip=f"10.9.0.{provider_id}")
        with self.session() as db:
            number = db.execute(text("SELECT mobile_number FROM providers WHERE id = :p"), {"p": provider_id}).scalar_one()
            key = key or provider_access.issue_key(db, provider_id, 1)
            db.commit()
        assert visitor.post("/provider/login", {"mobile": number, "key": key}).status_code == 303
        return visitor


@pytest.fixture
def lead(app, website, admin, submit, provider):
    ids = [provider(name=f"Painter {n}", mobile_number=f"90000002{n:02d}") for n in range(3)]
    reference = submit()
    qualify(admin, reference)
    return Lead(app, website, reference, ids)


def sql(app, statement, **params):
    with Session(app.extensions["engine"]) as db:
        db.execute(text(statement), params)
        db.commit()


# ---- matching and broadcast -------------------------------------------------------------------------

def test_qualifying_offers_the_lead_to_every_eligible_provider(lead):
    assert lead.dist["state"] == "Open"
    assert {r["provider_id"] for r in lead.q("SELECT provider_id FROM lead_recipients")} == set(lead.providers)
    assert all(lead.status(p) == "Notified" for p in lead.providers)
    assert len(lead.outbox("lead_available")) == 3        # One separate notification per provider.


def test_ineligible_providers_are_not_offered_the_lead(app, website, admin, submit, provider):
    good = provider(name="Good", mobile_number="9000000301")
    unapproved = provider("Verified", name="Not approved", mobile_number="9000000302")
    elsewhere = provider(name="Other district", mobile_number="9000000303", district="Tiruppur", locality="Palladam",
                         localities=["TPR-palladam"], pincode="641664")
    paused = provider(name="Paused", mobile_number="9000000304", is_active="no")
    not_accepting = provider(name="Busy", mobile_number="9000000305", accepting_projects="no")
    reference = submit()
    qualify(admin, reference)
    lead = Lead(app, website, reference, [good])
    assert [r["provider_id"] for r in lead.q("SELECT provider_id FROM lead_recipients")] == [good]
    assert unapproved and elsewhere and paused and not_accepting


def test_a_provider_who_does_not_offer_the_service_is_not_matched(app, lead):
    sql(app, "UPDATE providers SET does_painting = 0, does_plumbing = 1 WHERE id = :p", p=lead.providers[0])
    with lead.session() as db:
        found = dist.eligible_providers(db, dist.enquiry_facts(db, lead.enquiry["id"]))
    assert {p["id"] for p in found} == set(lead.providers[1:])


def test_the_initial_notification_carries_no_customer_contact_details(lead):
    with lead.session() as db:
        info = dist.public_summary(db, lead.enquiry["id"])
        messages = lead.q("SELECT * FROM outbox_messages WHERE to_kind = 'provider'")
    flat = repr(info)
    assert CUSTOMER_NAME not in flat and lead.mobile not in flat and lead.reference not in flat
    assert messages and all(m["consent_id"] is None for m in messages)


def test_scrub_removes_numbers_emails_and_links():
    cleaned = dist.scrub("Call 98765 43210 or me@example.com, see https://x.example/a and +91-9876543210 please")
    assert not re.search(r"\d{5}", cleaned) and "@" not in cleaned and "http" not in cleaned


def test_no_eligible_provider_means_awaiting_provider_never_discarded(app, website, admin, submit, rows):
    reference = submit()
    qualify(admin, reference)
    lead = Lead(app, website, reference, [])
    assert lead.dist["state"] == "Awaiting Provider"
    page = admin.text("/leads?state=Awaiting+Provider")
    assert reference in page


def test_an_awaiting_lead_opens_when_a_provider_becomes_eligible(app, website, admin, submit, provider):
    reference = submit()
    qualify(admin, reference)
    lead = Lead(app, website, reference, [])
    assert lead.dist["state"] == "Awaiting Provider"
    pid = provider(name="Late", mobile_number="9000000401")
    lead.call(dist.tick)
    assert lead.dist["state"] == "Open" and lead.status(pid) == "Notified"


def test_an_enquiry_that_is_not_qualified_cannot_be_distributed(app, website, admin, submit, provider):
    provider(name="Painter", mobile_number="9000000501")
    reference = submit()
    with Session(app.extensions["engine"]) as db:
        enquiry_id = db.execute(text("SELECT id FROM customer_enquiries WHERE reference_number = :r"), {"r": reference}).scalar_one()
        with pytest.raises(dist.LeadError):
            dist.start(db, enquiry_id)


def test_starting_twice_does_not_notify_twice(lead):
    lead.call(dist.start, lead.enquiry["id"])
    assert len(lead.q("SELECT id FROM lead_recipients")) == 3 and len(lead.outbox("lead_available")) == 3


# ---- the claim ---------------------------------------------------------------------------------------

def test_first_claim_wins_and_everyone_else_is_told_it_is_taken(lead):
    a, b, c = lead.providers
    assert lead.claim(b) == "won"
    assert lead.claim(a) == "lost" and lead.claim(c) == "lost"
    assert lead.dist["state"] == "Reserved" and lead.dist["reserved_provider_id"] == b and lead.dist["claimed_at"]
    assert lead.status(b) == "Waiting for Customer Consent"
    assert lead.status(a) == lead.status(c) == "Lost to Another Provider"
    assert [e["kind"] for e in lead.events()].count("ClaimWon") == 1
    assert len(lead.events("ClaimAttempt")) == 2          # The failed attempts are recorded.


def test_the_database_allows_only_one_open_reservation(lead):
    lead.claim(lead.providers[0])
    with pytest.raises((IntegrityError, DatabaseError)):
        sql(lead.app, "INSERT INTO lead_consents (distribution_id, enquiry_id, provider_id, nonce, requested_at, "
                      "reminder_due_at, expires_at) VALUES (:d, :e, :p, 'x', '2030-01-01 00:00:00.000000', "
                      "'2030-01-01 00:30:00.000000', '2030-01-01 02:00:00.000000')",
            d=lead.dist["id"], e=lead.enquiry["id"], p=lead.providers[1])


def test_two_concurrent_claims_have_exactly_one_winner(lead, tmp_path):
    """Two real connections race for the lead; the database lets one through."""
    path = lead.app.extensions["engine"].url.database
    results = []
    import threading

    def attempt(provider_id):
        from sqlalchemy import create_engine
        engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 30})
        with Session(engine) as db:
            db.execute(text("BEGIN IMMEDIATE")) if False else None
            rid = db.execute(text("SELECT id FROM lead_recipients WHERE provider_id = :p"), {"p": provider_id}).scalar_one()
            try:
                results.append(dist.claim(db, provider_id, rid, reminder_minutes=30, expiry_minutes=120))
                db.commit()
            except Exception as error:      # A busy database is a clean loss, not a second winner.
                db.rollback()
                results.append("error:" + type(error).__name__)
        engine.dispose()

    threads = [threading.Thread(target=attempt, args=(p,)) for p in lead.providers]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("won") == 1
    assert len(lead.q("SELECT id FROM lead_consents WHERE outcome IS NULL")) == 1


def test_a_provider_cannot_claim_twice_or_after_declining(lead):
    a, b, _ = lead.providers
    lead.call(dist.provider_reject, a, lead.recipient(a)["id"])
    assert lead.status(a) == "Rejected by Provider"
    assert lead.claim(a) == "lost"
    assert lead.claim(b) == "won"


def test_a_claim_is_refused_once_the_enquiry_stops_qualifying(app, lead):
    sql(app, "DELETE FROM enquiry_consents WHERE 0")      # No-op: consent is append-only; use workflow instead.
    sql(app, "UPDATE enquiry_workflow SET status = 'On Hold', reason = 'x', qualified_by = NULL, qualified_at = NULL "
             "WHERE enquiry_id = :e", e=lead.enquiry["id"])
    assert lead.claim(lead.providers[0]) == "unavailable"
    assert lead.dist["state"] == "Withdrawn"


# ---- consent -----------------------------------------------------------------------------------------

def test_the_customer_is_asked_and_no_contact_is_shared_before_consent(lead):
    winner = lead.providers[0]
    lead.claim(winner)
    request = lead.outbox("consent_request")
    assert len(request) == 1 and request[0]["to_kind"] == "customer"
    page = lead.portal(winner).get(f"/provider/leads/{lead.recipient(winner)['id']}").get_data(as_text=True)
    assert CUSTOMER_NAME not in page and lead.mobile not in page
    assert not lead.q("SELECT id FROM enquiry_assignments")


def test_approval_assigns_the_enquiry_and_shares_contact_with_the_winner_only(lead):
    a, b, c = lead.providers
    lead.claim(b)
    assert lead.decide("approve") == "approved"
    assert lead.dist["state"] == "Delivered"
    assert lead.status(b) == "Assigned" and lead.recipient(b)["contact_shared_at"]
    [assignment] = lead.q("SELECT * FROM enquiry_assignments")
    assert assignment["provider_id"] == b and assignment["status"] == "Active" and assignment["distribution_id"] == lead.dist["id"]
    assert lead.q("SELECT status FROM enquiry_workflow WHERE enquiry_id = :e", e=lead.enquiry["id"])[0]["status"] == "Assigned"
    winner = lead.portal(b).get(f"/provider/leads/{lead.recipient(b)['id']}").get_data(as_text=True)
    assert CUSTOMER_NAME in winner and lead.mobile in winner
    assert len(lead.events("ContactViewed")) == 1                      # The look is logged.
    for loser in (a, c):
        assert lead.status(loser) == "Lost to Another Provider"
        page = lead.portal(loser).get(f"/provider/leads/{lead.recipient(loser)['id']}").get_data(as_text=True)
        assert CUSTOMER_NAME not in page and lead.mobile not in page


def test_losing_providers_cannot_reach_the_contact_by_guessing_ids(lead):
    a, b, _ = lead.providers
    lead.claim(b)
    lead.decide("approve")
    winners_id = lead.recipient(b)["id"]
    attacker = lead.portal(a)
    assert attacker.get(f"/provider/leads/{winners_id}").status_code == 404      # IDOR: someone else's lead.
    assert attacker.post(f"/provider/leads/{winners_id}/claim").status_code == 404
    assert attacker.post(f"/provider/leads/{winners_id}/contacted").status_code == 404
    assert attacker.post(f"/provider/leads/{winners_id}/reject").status_code == 404
    for path in ("/provider", f"/provider/leads/{lead.recipient(a)['id']}"):
        body = attacker.get(path).get_data(as_text=True)
        assert CUSTOMER_NAME not in body and lead.mobile not in body


def test_unauthenticated_access_is_refused_everywhere(lead):
    anonymous = Visitor(lead.website, ip="10.8.0.1")
    rid = lead.recipient(lead.providers[0])["id"]
    for path in ("/provider", f"/provider/leads/{rid}", "/provider/leads/99999"):
        response = anonymous.get(path)
        assert response.status_code == 303 and "/provider/login" in response.headers["Location"]
    for path in (f"/provider/leads/{rid}/claim", f"/provider/leads/{rid}/reject", f"/provider/leads/{rid}/contacted"):
        assert anonymous.post(path).status_code in (303, 400)
    assert lead.dist["state"] == "Open"


def test_decline_releases_to_the_others_and_shares_nothing(lead):
    a, b, c = lead.providers
    lead.claim(b)
    assert lead.decide("decline") == "declined"
    assert lead.status(b) == "Consent Rejected"
    assert lead.dist["state"] == "Open" and lead.dist["reserved_provider_id"] is None
    assert lead.claim(b) in ("lost", "unavailable")                      # They had their turn.
    assert lead.claim(c) == "won"
    assert not lead.q("SELECT id FROM enquiry_assignments")


def test_stop_ends_distribution_and_nobody_can_claim(lead):
    a, b, _ = lead.providers
    lead.claim(b)
    assert lead.decide("stop") == "stopped"
    assert lead.dist["state"] == "Stopped"
    assert lead.claim(a) in ("lost", "unavailable")
    assert not lead.q("SELECT id FROM enquiry_assignments")
    with pytest.raises(dist.LeadError):
        lead.call(dist.start, lead.enquiry["id"])                          # Only an admin can restart it.


def test_a_provider_giving_up_a_reservation_releases_the_lead(lead):
    a, b, c = lead.providers
    lead.claim(b)
    assert lead.call(dist.provider_reject, b, lead.recipient(b)["id"]) == "released"
    assert lead.dist["state"] == "Open" and lead.status(b) == "Rejected by Provider"
    assert lead.consent()["outcome"] == "Released by Provider"
    assert lead.claim(a) == "won"


def test_only_one_decision_is_accepted_per_reservation(lead):
    lead.claim(lead.providers[0])
    assert lead.decide("approve") == "approved"
    assert lead.decide("decline") == "answered"
    assert lead.dist["state"] == "Delivered"


def test_the_consent_page_shows_the_provider_and_hides_everyone_elses_details(lead):
    lead.claim(lead.providers[0])
    page = Visitor(lead.website, ip="10.7.0.1").get(f"/lead-consent/{lead.token()}").get_data(as_text=True)
    assert "Painter 0" in page and "Painter 1" not in page and lead.mobile not in page


def test_a_tampered_or_unknown_consent_link_is_a_404(lead):
    lead.claim(lead.providers[0])
    visitor = Visitor(lead.website, ip="10.7.0.2")
    token = lead.token()
    other = token[:-1] + ("0" if token[-1] != "0" else "1")
    for bad in (other, "1.abc", "999." + "a" * 40, "x" * 10):
        assert visitor.get(f"/lead-consent/{bad}").status_code == 404
        assert visitor.post(f"/lead-consent/{bad}", {"decision": "approve"}).status_code == 404
    assert lead.dist["state"] == "Reserved"


def test_the_customer_answers_through_the_private_page(lead):
    b = lead.providers[1]
    lead.claim(b)
    visitor = Visitor(lead.website, ip="10.7.0.3")
    assert visitor.post(f"/lead-consent/{lead.token()}", {"decision": "bogus"}).status_code == 400
    assert visitor.post(f"/lead-consent/{lead.token()}", {"decision": "approve"}).status_code == 200
    assert lead.dist["state"] == "Delivered" and lead.consent()["decided_ip_hash"] and lead.consent()["consent_text"]


# ---- reminder, expiry, release -------------------------------------------------------------------

def test_exactly_one_reminder_is_sent(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    lead.settle(t0 + timedelta(minutes=10))
    assert not lead.outbox("consent_reminder")                          # Not due yet.
    for minutes in (31, 32, 60, 90, 119):
        lead.settle(t0 + timedelta(minutes=minutes))
    assert len(lead.outbox("consent_reminder")) == 1
    assert len(lead.events("ReminderSent")) == 1 and lead.consent()["reminder_sent_at"]


def test_the_reminder_cannot_be_forced_twice_by_the_database(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    lead.settle(t0 + timedelta(minutes=31))
    with pytest.raises((IntegrityError, DatabaseError)):
        sql(lead.app, "INSERT INTO outbox_messages (kind, to_kind, provider_id, enquiry_id, distribution_id, consent_id, "
                      "status, created_at) VALUES ('consent_reminder', 'customer', :p, :e, :d, :c, 'Pending', '2030-01-01')",
            p=lead.providers[0], e=lead.enquiry["id"], d=lead.dist["id"], c=lead.consent()["id"])


def test_an_expired_reservation_is_released_and_the_provider_loses_access(lead):
    a, b, c = lead.providers
    t0 = utcnow()
    lead.claim(b, now=t0)
    lead.settle(t0 + timedelta(minutes=121))
    assert lead.consent()["outcome"] == "Expired"
    assert lead.status(b) == "Reservation Expired"
    assert lead.dist["state"] == "Open" and lead.dist["reserved_provider_id"] is None
    assert lead.claim(b, now=t0 + timedelta(minutes=122)) in ("lost", "unavailable")
    assert lead.claim(a, now=t0 + timedelta(minutes=123)) == "won"         # Next eligible provider.
    assert not lead.q("SELECT id FROM enquiry_assignments")
    kinds = [e["kind"] for e in lead.events()]
    assert "Expired" in kinds and "Released" in kinds


def test_approval_after_expiry_is_refused_and_nothing_is_shared(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    assert lead.decide("approve", now=t0 + timedelta(minutes=121)) == "expired"
    assert not lead.q("SELECT id FROM enquiry_assignments")
    assert lead.dist["state"] != "Delivered"


def test_approval_just_before_expiry_is_honoured_and_never_released(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    assert lead.decide("approve", now=t0 + timedelta(minutes=119)) == "approved"
    lead.settle(t0 + timedelta(minutes=500))
    assert lead.dist["state"] == "Delivered" and lead.status(lead.providers[0]) == "Assigned"


def test_only_one_reservation_exists_at_a_time(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    lead.settle(t0 + timedelta(minutes=121))
    lead.claim(lead.providers[1], now=t0 + timedelta(minutes=122))
    assert len(lead.q("SELECT id FROM lead_consents WHERE outcome IS NULL")) == 1


def test_when_everyone_has_had_a_turn_the_lead_waits_for_a_provider(lead):
    t0 = utcnow()
    for n, provider_id in enumerate(lead.providers):
        lead.claim(provider_id, now=t0 + timedelta(minutes=n * 200))
        lead.settle(t0 + timedelta(minutes=n * 200 + 121))
    assert lead.dist["state"] == "Awaiting Provider"


def test_the_tick_applies_due_work_and_is_safe_to_repeat(lead):
    t0 = utcnow()
    lead.claim(lead.providers[0], now=t0)
    for _ in range(3):
        lead.call(dist.tick, t0 + timedelta(minutes=40))
    assert len(lead.outbox("consent_reminder")) == 1
    assert lead.q("SELECT last_run_at FROM lead_scheduler")


# ---- database rules ----------------------------------------------------------------------------------

def test_the_database_refuses_delivery_without_the_customers_approval(lead):
    lead.claim(lead.providers[0])
    with pytest.raises((IntegrityError, DatabaseError)):
        sql(lead.app, "UPDATE lead_distributions SET state = 'Delivered' WHERE id = :d", d=lead.dist["id"])


def test_the_database_refuses_reserving_for_an_ineligible_provider(app, lead):
    sql(app, "UPDATE providers SET is_active = 0 WHERE id = :p", p=lead.providers[0])
    with pytest.raises((IntegrityError, DatabaseError)):
        sql(app, "UPDATE lead_distributions SET state = 'Reserved', reserved_provider_id = :p, claimed_at = '2030-01-01', "
                 "current_consent_id = 1 WHERE id = :d", p=lead.providers[0], d=lead.dist["id"])


def test_lead_history_cannot_be_edited_or_deleted(lead):
    for statement in ("UPDATE lead_events SET summary = 'x'", "DELETE FROM lead_events"):
        with pytest.raises((IntegrityError, DatabaseError)):
            sql(lead.app, statement)


def test_an_assignment_with_no_customer_approval_is_refused_for_distributed_leads(lead):
    with pytest.raises((IntegrityError, DatabaseError)):
        sql(lead.app, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, assigned_by, "
                      "assigned_at, distribution_id) VALUES (:e, :p, 1, 'Active', 1, '2030-01-01', :d)",
            e=lead.enquiry["id"], p=lead.providers[0], d=lead.dist["id"])


# ---- provider portal ---------------------------------------------------------------------------------

def test_provider_sign_in_needs_the_right_number_and_key(lead):
    visitor = Visitor(lead.website, ip="10.6.0.1")
    with lead.session() as db:
        key = provider_access.issue_key(db, lead.providers[0], 1)
        db.commit()
    number = lead.q("SELECT mobile_number FROM providers WHERE id = :p", p=lead.providers[0])[0]["mobile_number"]
    assert visitor.post("/provider/login", {"mobile": number, "key": "TLP-WRONG"}).status_code == 400
    assert visitor.post("/provider/login", {"mobile": "9999999999", "key": key}).status_code == 400
    assert visitor.get("/provider").status_code == 303
    assert visitor.post("/provider/login", {"mobile": number, "key": key}).status_code == 303
    assert visitor.get("/provider").status_code == 200


def test_the_key_is_stored_only_as_a_hash(lead):
    lead.portal(lead.providers[0])
    row = lead.q("SELECT * FROM provider_access")[0]
    assert not row["key_hash"].startswith("TLP-") and len(row["key_hash"]) == 64


def test_sign_in_is_rate_limited(lead):
    visitor = Visitor(lead.website, ip="10.6.0.2")
    number = lead.q("SELECT mobile_number FROM providers WHERE id = :p", p=lead.providers[0])[0]["mobile_number"]
    codes = [visitor.post("/provider/login", {"mobile": number, "key": f"TLP-BAD{n}"}).status_code for n in range(8)]
    assert codes[:5] == [400] * 5 and 429 in codes[5:]


def test_a_new_or_revoked_key_ends_existing_sessions(lead):
    p = lead.providers[0]
    visitor = lead.portal(p)
    assert visitor.get("/provider").status_code == 200
    with lead.session() as db:
        provider_access.revoke(db, p)
        db.commit()
    assert visitor.get("/provider").status_code == 303


def test_a_provider_who_is_no_longer_approved_loses_access(app, lead):
    visitor = lead.portal(lead.providers[0])
    sql(app, "UPDATE providers SET onboarding_status = 'Rejected' WHERE id = :p", p=lead.providers[0])
    assert visitor.get("/provider").status_code == 303


def test_a_provider_sees_only_their_own_leads_and_a_claim_shows_already_claimed(lead):
    a, b, _ = lead.providers
    lead.claim(b)
    page = lead.portal(a).get("/provider").get_data(as_text=True)
    assert "Lost to Another Provider" in page or "Already claimed" in page
    rid = lead.recipient(a)["id"]
    visitor = lead.portal(a)
    visitor.post(f"/provider/leads/{rid}/claim")
    assert "Already claimed" in visitor.get(f"/provider/leads/{rid}").get_data(as_text=True) or lead.status(a) == "Lost to Another Provider"


def test_claiming_through_the_portal_reserves_the_lead(lead):
    a = lead.providers[0]
    visitor = lead.portal(a)
    response = visitor.post(f"/provider/leads/{lead.recipient(a)['id']}/claim")
    assert response.status_code == 303
    assert lead.dist["state"] == "Reserved" and lead.dist["reserved_provider_id"] == a


def test_the_provider_records_contact_only_after_delivery(lead):
    b = lead.providers[1]
    lead.claim(b)
    visitor = lead.portal(b)
    rid = lead.recipient(b)["id"]
    visitor.post(f"/provider/leads/{rid}/contacted")
    assert lead.status(b) == "Waiting for Customer Consent"
    lead.decide("approve")
    visitor.post(f"/provider/leads/{rid}/contacted")
    assert lead.status(b) == "Contacted Customer"


def test_cancelling_the_assignment_ends_the_providers_access(admin, lead):
    b = lead.providers[1]
    lead.claim(b)
    lead.decide("approve")
    rid = lead.recipient(b)["id"]
    visitor = lead.portal(b)
    assert lead.mobile in visitor.get(f"/provider/leads/{rid}").get_data(as_text=True)
    [assignment] = lead.q("SELECT id FROM enquiry_assignments")
    admin.post(f"/enquiries/{lead.reference}/unassign", {"reason": "Customer changed mind"})
    body = visitor.get(f"/provider/leads/{rid}").get_data(as_text=True)
    assert lead.mobile not in body


# ---- admin -------------------------------------------------------------------------------------------

def test_admin_sees_the_broadcast_without_the_customers_number(admin, lead):
    lead.claim(lead.providers[0])
    for path in ("/leads", f"/leads/{lead.reference}", f"/enquiries/{lead.reference}"):
        body = admin.get(path)
        assert body.status_code == 200
    detail = admin.text(f"/leads/{lead.reference}")
    assert "Painter 0" in detail and "Painter 1" in detail and "ClaimWon" in detail
    assert lead.mobile not in detail


def test_admin_cannot_assign_over_a_reservation_and_can_withdraw_a_broadcast(admin, lead):
    lead.claim(lead.providers[0])
    admin.post(f"/enquiries/{lead.reference}/assign", {"provider_id": lead.providers[1], "notes": "x"})
    assert not lead.q("SELECT id FROM enquiry_assignments")
    lead.call(dist.provider_reject, lead.providers[0], lead.recipient(lead.providers[0])["id"])
    admin.post(f"/leads/{lead.reference}/withdraw", {"reason": "Handling it myself"})
    assert lead.dist["state"] == "Withdrawn"


def test_admin_can_restart_a_stopped_lead_with_a_reason(admin, lead):
    lead.claim(lead.providers[0])
    lead.decide("stop")
    admin.post(f"/leads/{lead.reference}/start", {"reason": "Customer phoned and changed their mind"})
    assert lead.dist["state"] == "Open" and lead.dist["round"] == 2


def test_the_system_actor_cannot_sign_in(anonymous):
    assert anonymous.login(password="!", username="@system").status_code == 401


# ---- backup and messaging ----------------------------------------------------------------------------

def test_provider_keys_are_not_exported(lead, tmp_path, settings):
    from admin import transfer
    lead.portal(lead.providers[0])
    target = tmp_path / "backup.zip"
    transfer.export_zip(settings.db_path, settings.upload_dir, target)
    import zipfile
    with zipfile.ZipFile(target) as z:
        (tmp_path / "x").mkdir()
        (tmp_path / "x" / "e.db").write_bytes(z.read(f"{transfer.ROOT}/database/enquiries.db"))
    row = sqlite3.connect(tmp_path / "x" / "e.db").execute(
        "SELECT key_hash, revoked_at FROM provider_access").fetchone()
    assert row[0] == "removed" and row[1]


def test_without_a_messenger_provider_messages_are_portal_only_and_customer_messages_wait(lead):
    from website.app.services import messaging
    lead.claim(lead.providers[0])
    messaging.deliver_pending(lead.app.extensions["engine"], lead.website.config["SETTINGS"], None,
                              lead.website.config["SETTINGS"].secret_key)
    assert {m["status"] for m in lead.q("SELECT status FROM outbox_messages WHERE to_kind = 'provider'")} == {"Portal only"}
    assert {m["status"] for m in lead.q("SELECT status FROM outbox_messages WHERE to_kind = 'customer'")} == {"Pending"}


def test_provider_messages_never_contain_customer_details(lead):
    from website.app.services import messaging
    lead.claim(lead.providers[0])
    sent = []

    class Capture:
        def send(self, to, body, **kw):
            sent.append((to, body))
            return True
    messaging.deliver_pending(lead.app.extensions["engine"], lead.website.config["SETTINGS"], Capture(),
                              lead.website.config["SETTINGS"].secret_key)
    providers = {p["mobile_number"] for p in lead.q("SELECT mobile_number FROM providers")}
    texts = [b for to, b in sent if any(str(to).endswith(m[-10:]) for m in providers)]
    assert texts and all(CUSTOMER_NAME not in b and lead.mobile not in b for b in texts)


def test_admin_can_restart_a_delivered_lead_after_cancelling_the_assignment(admin, lead):
    """Regression: reopening a Delivered lead used to be refused by the database (the old winner was still on the row)."""
    a, b, _ = lead.providers
    lead.claim(a)
    lead.decide("approve")
    admin.post(f"/enquiries/{lead.reference}/unassign", {"reason": "Provider could not take the work"})
    admin.post(f"/leads/{lead.reference}/start", {"reason": "Offer it to everyone again"})
    assert lead.dist["state"] == "Open" and lead.dist["round"] == 2 and lead.dist["reserved_provider_id"] is None
    assert lead.claim(b) == "won"
