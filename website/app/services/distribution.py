"""Lead distribution (Phase 4): match, broadcast, first-come claim, customer consent, contact sharing.

How a lead moves (one lead_distributions row per enquiry):

  Open ──claim──▶ Reserved ──customer approves──▶ Delivered      (contact details shared, enquiry Assigned)
   ▲                 │ customer declines / reservation expires / provider lets go
   └──── released ───┘      (back to Open for the others; "Awaiting Provider" when nobody is left)
  Stopped (customer said "share with nobody"), Withdrawn (admin, or the enquiry stopped qualifying)

Rules that matter, each also enforced by a database constraint or trigger (migration 0008):
  * Claiming is one conditional INSERT/UPDATE: only an Open lead can be reserved, so exactly one
    provider wins however many claim at once. At most one open consent per lead.
  * Nothing about the customer's identity is returned before `decide(..., "approve")`. Even the
    winner sees only the project summary until the customer approves.
  * The customer's approval is refused after the reservation expired (checked in the UPDATE and by
    a trigger), and an expiry never overrides an approval (same single-row compare-and-set).
  * The customer gets one request and at most ONE reminder (unique index on the outbox).
  * Who may see contact details is read from the database on every call: the provider holds an
    Active assignment made after the customer's approval. Cancelling it ends access.

Every function takes a SQLAlchemy session that is already inside a write transaction and does not
commit; the caller does. No customer phone number, name or link is ever written to the event log
or the outbox.
"""
import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from website.app.models import utcnow

log = logging.getLogger("website.distribution")
STAMP = "%Y-%m-%d %H:%M:%S.%f"
SYSTEM_USER = "@system"
HOLDING = ("Waiting for Customer Consent", "Assigned", "Contacted Customer")
CLAIMABLE = ("Notified", "Viewed")
# Providers in these states already had their turn on this lead and are not offered it again by a
# release. (An admin restart resets all of them except "Rejected by Provider".)
HAD_TURN = ("Rejected by Provider", "Reservation Expired", "Consent Rejected")
OPEN_STATES = ("Open", "Reserved", "Awaiting Provider")
RECIPIENT_STATUSES = ("Notified", "Viewed", "Waiting for Customer Consent", "Consent Rejected",
                      "Reservation Expired", "Lost to Another Provider", "Assigned",
                      "Contacted Customer", "Rejected by Provider", "Lead Closed")


class LeadError(Exception):
    """A rule refused the action. The message is safe to show."""


class LeadNotFound(LeadError):
    pass


def stamp(moment: datetime) -> str:
    return moment.strftime(STAMP)


def parse(value) -> datetime | None:
    if not value:
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _rows(db, query: str, **params):
    return [dict(row) for row in db.execute(text(query), params).mappings()]


def _row(db, query: str, **params):
    found = db.execute(text(query), params).mappings().first()
    return dict(found) if found else None


def _run(db, query: str, **params) -> int:
    return db.execute(text(query), params).rowcount


def system_user(db) -> int:
    """The automatic actor. Created on first use (inside the caller's write transaction)."""
    found = db.execute(text("SELECT id FROM admin_users WHERE username = :n"), {"n": SYSTEM_USER}).scalar()
    if found is None:
        now = stamp(utcnow())
        db.execute(text("INSERT INTO admin_users (username, password_hash, session_version, created_at, updated_at) "
                        "VALUES (:n, '!', 1, :t, :t)"), {"n": SYSTEM_USER, "t": now})
        found = db.execute(text("SELECT id FROM admin_users WHERE username = :n"), {"n": SYSTEM_USER}).scalar_one()
    return found


def record(db, dist: dict, kind: str, actor: str, summary: str, now: datetime, *, provider_id=None, admin_id=None):
    _run(db, "INSERT INTO lead_events (distribution_id, enquiry_id, provider_id, kind, actor, admin_id, summary, "
             "created_at) VALUES (:d, :e, :p, :k, :a, :ad, :s, :t)",
         d=dist["id"], e=dist["enquiry_id"], p=provider_id, k=kind, a=actor, ad=admin_id, s=summary[:300],
         t=stamp(now))


def distribution_of(db, enquiry_id: int) -> dict | None:
    return _row(db, "SELECT * FROM lead_distributions WHERE enquiry_id = :e", e=enquiry_id)


def _dist(db, dist_id: int) -> dict:
    return _row(db, "SELECT * FROM lead_distributions WHERE id = :d", d=dist_id)


# ---- who matches -------------------------------------------------------------------------------

def offer_column(db, service: str) -> str | None:
    """The providers column saying who offers `service` (does_<service>), or None. Read from the
    table's own columns, so no service name is written into this code."""
    if not re.fullmatch(r"[a-z][a-z_]{1,30}", service or ""):
        return None
    column = f"does_{service}"
    found = {row[1] for row in db.execute(text("PRAGMA table_info(providers)"))}
    return column if column in found else None


def eligible_providers(db, enquiry: dict, provider_id: int | None = None, *, for_claim: bool = False) -> list[dict]:
    """Providers who may receive this lead now: Approved, verification complete, terms Accepted,
    active, accepting projects, offering the service, covering a place in the enquiry's district.
    `for_claim` also leaves out providers an admin has restricted from claiming (Phase 5); a restriction
    never removes a provider from a reservation they already hold, so delivery checks without it."""
    column = offer_column(db, enquiry["service_category"])
    if column is None:
        return []
    return _rows(db, f"""
        SELECT p.id, p.name FROM providers p
         WHERE p.onboarding_status = 'Approved' AND p.verification_status = 'Verified'
           AND p.terms_status = 'Accepted' AND p.is_active = 1
           AND coalesce(p.accepting_projects, 1) = 1 AND p.{column} = 1
           AND EXISTS (SELECT 1 FROM provider_coverage c
                         JOIN locations l ON l.id = c.location_id
                         JOIN districts d ON d.id = l.district_id
                        WHERE c.provider_id = p.id AND d.name = :district)
           AND (:pid IS NULL OR p.id = :pid)
           AND (:claim = 0 OR NOT EXISTS (SELECT 1 FROM provider_billing_accounts b
                                           WHERE b.provider_id = p.id AND b.claim_restricted = 1))
         ORDER BY p.name""", district=enquiry["district"], pid=provider_id, claim=1 if for_claim else 0)


def claim_restriction(db, provider_id: int) -> str | None:
    """Why this provider may not claim new leads (set by an admin), or None."""
    row = _row(db, "SELECT restricted_reason FROM provider_billing_accounts WHERE provider_id = :p AND claim_restricted = 1",
               p=provider_id)
    return row["restricted_reason"] if row else None


def enquiry_facts(db, enquiry_id: int) -> dict | None:
    return _row(db, """
        SELECT e.id, e.reference_number, e.service_category, e.district, e.location, e.language, e.status,
               coalesce(w.status, 'New') AS workflow_status,
               coalesce((SELECT eligible FROM enquiry_eligibility WHERE enquiry_id = e.id), 0) AS eligible,
               (SELECT count(*) FROM enquiry_assignments a WHERE a.enquiry_id = e.id AND a.status = 'Active') AS assigned
          FROM customer_enquiries e LEFT JOIN enquiry_workflow w ON w.enquiry_id = e.id
         WHERE e.id = :e""", e=enquiry_id)


def distribution_problem(facts: dict | None, *, delivered_ok: bool = False) -> str | None:
    """Why this enquiry cannot be offered to providers, or None. Qualification is re-read from the
    database each time: an old status alone never lets a lead out."""
    if facts is None or facts["status"] != "submitted":
        return "The enquiry was not found."
    if facts["workflow_status"] != "Qualified":
        return "Only a Qualified enquiry can be offered to providers."
    if not facts["eligible"]:
        return "The enquiry no longer meets the qualification rules (verification, consent or duplicate review)."
    if facts["assigned"] and not delivered_ok:
        return "The enquiry already has an active provider assignment."
    return None


# ---- what a provider may see before the customer agrees ----------------------------------------

_NUMBER = re.compile(r"(?<![\w])(?:\+?\d[\d\s\-().]{6,}\d)(?![\w])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?i)\b(?:https?://|www\.)\S+")


def scrub(value: str | None, limit: int = 600) -> str:
    """Free text written by the customer or admin, with anything that looks like a phone number,
    e-mail address or web link removed (best effort: a customer can still type a number in words)."""
    value = _URL.sub("[link removed]", _EMAIL.sub("[removed]", _NUMBER.sub("[number removed]", value or "")))
    return value.strip()[:limit]


def lead_summary(db, enquiry_id: int) -> dict:
    """The project, and only the project: no name, number, street, PIN code or photos."""
    return _row(db, """
        SELECT e.reference_number, e.service_category, coalesce(s.name, e.service_category) AS service,
               e.district, e.location AS locality, e.work_type, e.description, e.preferred_date, e.property_type,
               p.painting_type, p.work_kind, p.approx_size_sqft, p.rooms, p.floors, p.expected_start,
               p.additional_requirements
          FROM customer_enquiries e
          LEFT JOIN services s ON s.code = e.service_category
          LEFT JOIN enquiry_project p ON p.enquiry_id = e.id
         WHERE e.id = :e""", e=enquiry_id) or {}


def public_summary(db, enquiry_id: int) -> dict:
    found = lead_summary(db, enquiry_id)
    found["description"] = scrub(found.get("description"))
    found["additional_requirements"] = scrub(found.get("additional_requirements"))
    found.pop("reference_number", None)  # A provider is told a lead number, never the customer's reference.
    return found


# ---- starting, withdrawing, restarting -----------------------------------------------------------

def _queue(db, now, kind, to_kind, dist, *, provider_id=None, consent_id=None):
    _run(db, "INSERT INTO outbox_messages (kind, to_kind, provider_id, enquiry_id, distribution_id, consent_id, "
             "status, created_at) VALUES (:k, :t, :p, :e, :d, :c, 'Pending', :n)",
         k=kind, t=to_kind, p=provider_id, e=dist["enquiry_id"], d=dist["id"], c=consent_id, n=stamp(now))


def _set_recipient(db, rid: int, status: str, now: datetime, **stamps):
    allowed = ("notified_at", "viewed_at", "claimed_at", "decided_at", "contact_shared_at", "contacted_at")
    sets = ["status = :status", "status_changed_at = :now"]
    params = {"status": status, "now": stamp(now), "rid": rid}
    for column, value in stamps.items():
        assert column in allowed
        sets.append(f"{column} = :{column}")
        params[column] = stamp(value)
    _run(db, f"UPDATE lead_recipients SET {', '.join(sets)} WHERE id = :rid", **params)


def _claimable_count(db, dist: dict, facts: dict) -> int:
    ok = {row["id"] for row in eligible_providers(db, facts, for_claim=True)}
    return sum(1 for row in _rows(db, "SELECT provider_id FROM lead_recipients WHERE distribution_id = :d "
                                      "AND status IN ('Notified', 'Viewed')", d=dist["id"])
               if row["provider_id"] in ok)


def _open_round(db, dist: dict, facts: dict, now: datetime, *, reset: bool, actor: str, admin_id=None, why: str):
    """Make the lead available to every provider eligible now who has not had their turn.
    New providers get a recipient row; providers who lost the claim are offered it again."""
    existing = {row["provider_id"]: row for row in _rows(
        db, "SELECT id, provider_id, status FROM lead_recipients WHERE distribution_id = :d", d=dist["id"])}
    announce = []
    for provider in eligible_providers(db, facts, for_claim=True):
        row = existing.get(provider["id"])
        if row is None:
            _run(db, "INSERT INTO lead_recipients (distribution_id, provider_id, status, notified_at, "
                     "status_changed_at) VALUES (:d, :p, 'Notified', :n, :n)", d=dist["id"], p=provider["id"], n=stamp(now))
            announce.append(provider["id"])
        elif row["status"] == "Rejected by Provider" or (row["status"] in HAD_TURN and not reset):
            continue
        elif row["status"] in ("Notified", "Viewed") and not reset:
            continue
        else:  # Lost, closed, or (on a restart) any earlier outcome: offered again.
            _set_recipient(db, row["id"], "Notified", now, notified_at=now)
            announce.append(provider["id"])
    for provider_id in announce:
        _queue(db, now, "lead_available", "provider", dist, provider_id=provider_id)
    claimable = _claimable_count(db, dist, facts)
    # One statement: the reservation fields are cleared in the same step the state changes.
    _run(db, "UPDATE lead_distributions SET state = :s, state_reason = :r, reserved_provider_id = NULL, "
             "current_consent_id = NULL, claimed_at = NULL, updated_at = :n WHERE id = :d",
         d=dist["id"], n=stamp(now), s="Open" if claimable else "Awaiting Provider",
         r=None if claimable else "No eligible provider is available")
    if claimable:
        record(db, dist, "Broadcast", actor, f"{why}: offered to {len(announce)} provider(s) "
               f"({claimable} can claim it).", now, admin_id=admin_id)
    else:
        record(db, dist, "NoProvider", actor, f"{why}: no eligible provider is available. "
               "It stays visible to the admin and is retried automatically.", now, admin_id=admin_id)


def start(db, enquiry_id: int, *, admin_id: int | None = None, restart: bool = False, reason: str = "",
          now: datetime | None = None) -> dict:
    """Offer a Qualified enquiry to every matching provider. Safe to call twice: a lead that is
    already Open or Reserved is left alone. `restart` (admin only) reopens a finished one."""
    now = now or utcnow()
    facts = enquiry_facts(db, enquiry_id)
    actor, who = ("admin", admin_id) if admin_id else ("system", system_user(db))
    existing = distribution_of(db, enquiry_id)
    if existing and existing["state"] in ("Open", "Reserved", "Awaiting Provider") and not restart:
        return existing
    if problem := distribution_problem(facts):
        raise LeadError(problem)
    if existing is None:
        _run(db, "INSERT INTO lead_distributions (enquiry_id, state, started_by, started_at, updated_at) "
                 "VALUES (:e, 'Open', :u, :n, :n)", e=enquiry_id, u=who, n=stamp(now))
        dist = distribution_of(db, enquiry_id)
        record(db, dist, "Started", actor, "Enquiry qualified: matching providers are being found.", now, admin_id=admin_id)
        reset = False
    else:
        if existing["state"] == "Stopped" and not admin_id:
            raise LeadError("The customer asked for the enquiry not to be shared.")
        if existing["state"] == "Reserved":
            raise LeadError("A provider currently holds this lead.")
        # The reservation fields are cleared in the same statement: a Delivered lead still names its old winner,
        # and an Open row may not (a CHECK on the table).
        _run(db, "UPDATE lead_distributions SET state = 'Open', round = round + 1, started_by = :u, reserved_provider_id = NULL, "
                 "current_consent_id = NULL, claimed_at = NULL, updated_at = :n WHERE id = :d", d=existing["id"], u=who, n=stamp(now))
        dist = distribution_of(db, enquiry_id)
        record(db, dist, "Restarted", actor, f"Round {dist['round']} started. Reason: {reason[:200] or 'not given'}",
               now, admin_id=admin_id)
        # Earlier outcomes are cleared (a winner whose assignment was cancelled included); only
        # providers who declined the lead stay out.
        for row in _rows(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND status != "
                             "'Rejected by Provider'", d=dist["id"]):
            _set_recipient(db, row["id"], "Lead Closed", now)
        reset = True
    _open_round(db, dist, facts, now, reset=reset, actor=actor, admin_id=admin_id, why="Broadcast")
    return distribution_of(db, enquiry_id)


def _close_recipients(db, dist, now):
    for row in _rows(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND status IN "
                         "('Notified', 'Viewed', 'Lost to Another Provider', 'Waiting for Customer Consent')", d=dist["id"]):
        _set_recipient(db, row["id"], "Lead Closed", now)


def withdraw(db, enquiry_id: int, reason: str, *, admin_id: int | None = None, now: datetime | None = None) -> bool:
    """Take the lead back from every provider. A delivered lead is ended by cancelling its assignment."""
    now = now or utcnow()
    dist = distribution_of(db, enquiry_id)
    if dist is None or dist["state"] not in OPEN_STATES:
        return False
    actor = "admin" if admin_id else "system"
    _run(db, "UPDATE lead_consents SET outcome = 'Withdrawn', decided_at = :n WHERE distribution_id = :d "
             "AND outcome IS NULL", d=dist["id"], n=stamp(now))
    _close_recipients(db, dist, now)
    _run(db, "UPDATE lead_distributions SET state = 'Withdrawn', state_reason = :r, reserved_provider_id = NULL, "
             "current_consent_id = NULL, updated_at = :n WHERE id = :d", d=dist["id"], r=reason[:300], n=stamp(now))
    record(db, dist, "Withdrawn", actor, f"Lead withdrawn from all providers. {reason[:200]}", now, admin_id=admin_id)
    return True


# ---- provider side -------------------------------------------------------------------------------

def _recipient(db, provider_id: int, recipient_id: int) -> dict:
    """The provider's own row, or LeadNotFound. Every provider-facing function starts here, so a
    provider can never name another provider's lead."""
    found = _row(db, "SELECT r.*, d.enquiry_id, d.state AS dist_state FROM lead_recipients r "
                     "JOIN lead_distributions d ON d.id = r.distribution_id WHERE r.id = :r AND r.provider_id = :p",
                 r=recipient_id, p=provider_id)
    if found is None:
        raise LeadNotFound("Lead not found.")
    return found


def provider_leads(db, provider_id: int) -> list[dict]:
    """A provider's own list: project summary only. Newest first."""
    out = []
    for row in _rows(db, """
            SELECT r.id, r.status, r.notified_at, r.status_changed_at, d.state AS dist_state, d.enquiry_id
              FROM lead_recipients r JOIN lead_distributions d ON d.id = r.distribution_id
             WHERE r.provider_id = :p ORDER BY r.id DESC LIMIT 200""", p=provider_id):
        info = public_summary(db, row["enquiry_id"])
        out.append({"id": row["id"], "status": row["status"], "when": parse(row["notified_at"]),
                    "service": info["service"], "locality": info["locality"], "district": info["district"],
                    "work_type": info["work_type"], "can_claim": _can_claim(db, row, provider_id)})
    return out


def _can_claim(db, rec: dict, provider_id: int) -> bool:
    """Whether the claim button should show. (claim() checks again; this is only for the page.)"""
    if rec["status"] not in CLAIMABLE or rec["dist_state"] != "Open":
        return False
    facts = enquiry_facts(db, rec["enquiry_id"])
    return distribution_problem(facts) is None and bool(eligible_providers(db, facts, provider_id, for_claim=True))


def _needs_terms(db, provider_id: int) -> bool:
    from website.app.services import billing
    return billing.terms_gate(db, provider_id) is not None


def holds_contact_access(db, provider_id: int, enquiry_id: int) -> bool:
    """True only for the provider with the Active assignment that the customer's approval created."""
    return bool(_row(db, """
        SELECT 1 FROM enquiry_assignments a
          JOIN lead_distributions d ON d.id = a.distribution_id AND d.state = 'Delivered'
          JOIN lead_recipients r ON r.distribution_id = d.id AND r.provider_id = a.provider_id
          JOIN lead_consents c ON c.distribution_id = d.id AND c.provider_id = a.provider_id AND c.outcome = 'Approved'
         WHERE a.enquiry_id = :e AND a.provider_id = :p AND a.status = 'Active'
           AND r.status IN ('Assigned', 'Contacted Customer')""", e=enquiry_id, p=provider_id))


def view_lead(db, provider_id: int, recipient_id: int, now: datetime | None = None) -> dict:
    """One lead for its provider. First sight marks it Viewed. The customer's name and number are
    included only for the provider who holds contact access, and each look is logged."""
    now = now or utcnow()
    rec = _recipient(db, provider_id, recipient_id)
    settle(db, rec["distribution_id"], now)
    rec = _recipient(db, provider_id, recipient_id)
    dist = _dist(db, rec["distribution_id"])
    if rec["status"] == "Notified" and _run(
            db, "UPDATE lead_recipients SET status = 'Viewed', viewed_at = :n, status_changed_at = :n "
                "WHERE id = :r AND status = 'Notified'", r=rec["id"], n=stamp(now)):
        record(db, dist, "Viewed", "provider", "The provider opened the lead.", now, provider_id=provider_id)
        rec["status"] = "Viewed"
    out = {"recipient": rec, "dist_state": dist["state"], "summary": public_summary(db, rec["enquiry_id"]),
           "can_claim": _can_claim(db, rec | {"dist_state": dist["state"]}, provider_id),
           "contact": None, "expires_at": None, "restriction": claim_restriction(db, provider_id),
           "needs_terms": _needs_terms(db, provider_id)}
    if rec["status"] == "Waiting for Customer Consent":
        consent = _row(db, "SELECT expires_at FROM lead_consents WHERE id = :c", c=dist["current_consent_id"])
        out["expires_at"] = parse(consent["expires_at"]) if consent else None
    if rec["status"] in ("Assigned", "Contacted Customer") and holds_contact_access(db, provider_id, rec["enquiry_id"]):
        out["contact"] = _row(db, "SELECT full_name, mobile_number, area, pincode, preferred_date, location "
                                  "FROM customer_enquiries WHERE id = :e", e=rec["enquiry_id"])
        record(db, dist, "ContactViewed", "provider", "The provider viewed the customer's contact details.",
               now, provider_id=provider_id)
    return out


def claim(db, provider_id: int, recipient_id: int, *, reminder_minutes: int, expiry_minutes: int,
          now: datetime | None = None) -> str:
    """First come, first served. Returns 'won', 'lost', 'unavailable', 'restricted' or 'terms'. Raises LeadNotFound for a
    lead that is not this provider's. The caller commits on every return (the attempt is logged)."""
    now = now or utcnow()
    rec = _recipient(db, provider_id, recipient_id)
    dist = _dist(db, rec["distribution_id"])
    settle(db, dist["id"], now)
    facts = enquiry_facts(db, dist["enquiry_id"])
    if distribution_problem(facts) is not None:
        withdraw(db, dist["enquiry_id"], "The enquiry no longer qualifies.", now=now)
        record(db, dist, "ClaimAttempt", "provider", "Claim refused: the lead is no longer available.", now, provider_id=provider_id)
        return "unavailable"
    if claim_restriction(db, provider_id) is not None:
        record(db, dist, "ClaimAttempt", "provider", "Claim refused: the provider's claiming is restricted by an admin.", now,
               provider_id=provider_id)
        return "restricted"
    from website.app.services import billing
    if billing.terms_gate(db, provider_id) is not None:
        record(db, dist, "ClaimAttempt", "provider", "Claim refused: the provider has used their free leads and has not accepted "
               "the billing terms.", now, provider_id=provider_id)
        return "terms"
    if not eligible_providers(db, facts, provider_id):
        record(db, dist, "ClaimAttempt", "provider", "Claim refused: the provider is not eligible for this lead.", now, provider_id=provider_id)
        return "unavailable"
    nonce = secrets.token_hex(16)
    # The whole race is these two statements. The first INSERT finds the lead Open and the
    # provider still offered it; the unique index allows only one open consent per lead.
    created = _run(db, """
        INSERT INTO lead_consents (distribution_id, enquiry_id, provider_id, nonce, requested_at, reminder_due_at, expires_at)
        SELECT d.id, d.enquiry_id, :p, :nonce, :now, :due, :exp FROM lead_distributions d
         WHERE d.id = :d AND d.state = 'Open'
           AND EXISTS (SELECT 1 FROM lead_recipients r WHERE r.id = :r AND r.provider_id = :p
                          AND r.distribution_id = d.id AND r.status IN ('Notified', 'Viewed'))
           AND NOT EXISTS (SELECT 1 FROM lead_consents c WHERE c.distribution_id = d.id AND c.outcome IS NULL)""",
                   p=provider_id, nonce=nonce, now=stamp(now), d=dist["id"], r=rec["id"],
                   due=stamp(now + timedelta(minutes=reminder_minutes)), exp=stamp(now + timedelta(minutes=expiry_minutes)))
    if not created:
        record(db, dist, "ClaimAttempt", "provider", "Claim lost: the lead was already claimed or is not open.", now, provider_id=provider_id)
        return "lost"
    consent_id = db.execute(text("SELECT id FROM lead_consents WHERE distribution_id = :d AND outcome IS NULL"),
                            {"d": dist["id"]}).scalar_one()
    try:
        won = _run(db, "UPDATE lead_distributions SET state = 'Reserved', reserved_provider_id = :p, claimed_at = :n, "
                       "current_consent_id = :c, updated_at = :n WHERE id = :d AND state = 'Open'",
                   p=provider_id, c=consent_id, n=stamp(now), d=dist["id"])
    except IntegrityError:  # A database rule (restricted provider, or the billing terms gate) refused the reservation.
        raise LeadError("This lead could not be claimed. Check your Billing page, then try again.") from None
    if won != 1:
        raise LeadError("The lead changed while it was being claimed. Try again.")  # Rolls back.
    _set_recipient(db, rec["id"], "Waiting for Customer Consent", now, claimed_at=now)
    for other in _rows(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND id != :r "
                           "AND status IN ('Notified', 'Viewed')", d=dist["id"], r=rec["id"]):
        _set_recipient(db, other["id"], "Lost to Another Provider", now)
    record(db, dist, "ClaimWon", "provider", "First claim: the lead is reserved for this provider. "
           "Other providers can no longer claim it.", now, provider_id=provider_id)
    _queue(db, now, "consent_request", "customer", dist, provider_id=provider_id, consent_id=consent_id)
    record(db, dist, "ConsentRequested", "system", "The customer was asked whether this provider may contact them. "
           f"Reminder due {stamp(now + timedelta(minutes=reminder_minutes))[:16]} UTC, expiry "
           f"{stamp(now + timedelta(minutes=expiry_minutes))[:16]} UTC.", now, provider_id=provider_id)
    return "won"


def provider_reject(db, provider_id: int, recipient_id: int, now: datetime | None = None) -> str:
    """A provider declines the lead, or gives up a reservation before the customer has agreed."""
    now = now or utcnow()
    rec = _recipient(db, provider_id, recipient_id)
    dist = _dist(db, rec["distribution_id"])
    facts = enquiry_facts(db, dist["enquiry_id"])
    if rec["status"] in CLAIMABLE:
        _set_recipient(db, rec["id"], "Rejected by Provider", now, decided_at=now)
        record(db, dist, "ProviderRejected", "provider", "The provider declined the lead.", now, provider_id=provider_id)
        if dist["state"] == "Open" and facts and not _claimable_count(db, dist, facts):
            _run(db, "UPDATE lead_distributions SET state = 'Awaiting Provider', state_reason = 'No eligible provider is "
                     "available', updated_at = :n WHERE id = :d AND state = 'Open'", d=dist["id"], n=stamp(now))
            record(db, dist, "NoProvider", "system", "No eligible provider is left.", now)
        return "declined"
    if rec["status"] == "Waiting for Customer Consent":
        closed = _run(db, "UPDATE lead_consents SET outcome = 'Released by Provider', decided_at = :n "
                          "WHERE id = :c AND outcome IS NULL", c=dist["current_consent_id"], n=stamp(now))
        if not closed:
            raise LeadError("The customer has just answered. Reload the lead.")
        _set_recipient(db, rec["id"], "Rejected by Provider", now, decided_at=now)
        record(db, dist, "ProviderRejected", "provider", "The provider gave up the reservation before the customer "
               "agreed.", now, provider_id=provider_id)
        _release(db, dist, facts, now, "The provider gave up the lead")
        return "released"
    raise LeadError("This lead can no longer be declined.")


def mark_contacted(db, provider_id: int, recipient_id: int, now: datetime | None = None) -> None:
    now = now or utcnow()
    rec = _recipient(db, provider_id, recipient_id)
    dist = _dist(db, rec["distribution_id"])
    if rec["status"] != "Assigned" or not holds_contact_access(db, provider_id, rec["enquiry_id"]):
        raise LeadError("Only the provider who was given this customer's details can record contact.")
    _set_recipient(db, rec["id"], "Contacted Customer", now, contacted_at=now)
    record(db, dist, "Contacted", "provider", "The provider recorded that they contacted the customer.", now, provider_id=provider_id)


# ---- customer side ------------------------------------------------------------------------------

def consent_token(secret: str, consent_id: int, nonce: str) -> str:
    mac = hmac.new(secret.encode(), f"lead-consent|{consent_id}|{nonce}".encode(), hashlib.sha256).hexdigest()
    return f"{consent_id}.{mac[:40]}"


def consent_for_token(db, secret: str, token: str) -> dict | None:
    """The reservation a private link belongs to, or None. Nothing identifies it but the link."""
    head, _, mac = (token or "").partition(".")
    if not (head.isascii() and head.isdigit() and len(head) < 12 and re.fullmatch(r"[0-9a-f]{40}", mac)):
        return None
    row = _row(db, "SELECT c.*, p.name AS provider_name FROM lead_consents c JOIN providers p ON p.id = c.provider_id "
                   "WHERE c.id = :c", c=int(head))
    if row is None or not hmac.compare_digest(consent_token(secret, row["id"], row["nonce"]), token):
        return None
    return row


def _release(db, dist: dict, facts: dict | None, now: datetime, why: str):
    if facts is None or distribution_problem(facts) is not None:
        withdraw(db, dist["enquiry_id"], "The enquiry no longer qualifies.", now=now)
        return
    record(db, dist, "Released", "system", f"{why}. The lead is released to the next eligible provider.", now)
    _open_round(db, dist, facts, now, reset=False, actor="system", why="Released")


def decide(db, consent_id: int, decision: str, *, ip_hash: str, wording: str, language: str,
           now: datetime | None = None) -> str:
    """The customer's answer: 'approve', 'decline' (not this provider, others may be offered) or
    'stop' (share with nobody). Returns approved / declined / stopped / expired / answered / unavailable."""
    now = now or utcnow()
    consent = _row(db, "SELECT * FROM lead_consents WHERE id = :c", c=consent_id)
    if consent is None or decision not in ("approve", "decline", "stop"):
        raise LeadNotFound("Not found.")
    settle(db, consent["distribution_id"], now)
    consent = _row(db, "SELECT * FROM lead_consents WHERE id = :c", c=consent_id)
    if consent["outcome"] is not None:
        return "expired" if consent["outcome"] in ("Expired", "Released by Provider", "Withdrawn") else "answered"
    dist = _dist(db, consent["distribution_id"])
    provider_id = consent["provider_id"]
    facts = enquiry_facts(db, dist["enquiry_id"])
    rec = _row(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND provider_id = :p",
               d=dist["id"], p=provider_id)
    shown = dict(ip_hash=ip_hash, wording=wording, language=language, n=stamp(now), c=consent_id)
    if decision == "approve":
        if (distribution_problem(facts) is not None or not eligible_providers(db, facts, provider_id)
                or dist["state"] != "Reserved" or dist["current_consent_id"] != consent_id):
            withdraw(db, dist["enquiry_id"], "The lead could not be delivered: it no longer qualifies.", now=now)
            return "unavailable"
        # Compare-and-set: approval only while the reservation is open and unexpired.
        if not _run(db, "UPDATE lead_consents SET outcome = 'Approved', decided_at = :n, decided_ip_hash = :ip_hash, "
                        "consent_text = :wording, consent_language = :language WHERE id = :c AND outcome IS NULL "
                        "AND expires_at > :n", **shown):
            return "expired"
        if _run(db, "UPDATE lead_distributions SET state = 'Delivered', updated_at = :n WHERE id = :d AND state = "
                    "'Reserved' AND current_consent_id = :c AND reserved_provider_id = :p",
                n=stamp(now), d=dist["id"], c=consent_id, p=provider_id) != 1:
            raise LeadError("The lead changed while it was being delivered.")  # Rolls back the approval too.
        _set_recipient(db, rec["id"], "Assigned", now, decided_at=now, contact_shared_at=now)
        system = system_user(db)
        _run(db, "INSERT INTO enquiry_assignments (enquiry_id, provider_id, consent_id, status, notes, assigned_by, "
                 "assigned_at, distribution_id) VALUES (:e, :p, (SELECT id FROM enquiry_consents WHERE enquiry_id = :e), "
                 "'Active', 'Assigned automatically after the customer approved sharing.', :u, :n, :d)",
             e=dist["enquiry_id"], p=provider_id, u=system, n=stamp(now), d=dist["id"])
        assignment_id = _row(db, "SELECT id FROM enquiry_assignments WHERE distribution_id = :d AND provider_id = :p "
                                 "AND status = 'Active' ORDER BY id DESC", d=dist["id"], p=provider_id)["id"]
        if _run(db, "UPDATE enquiry_workflow SET status = 'Assigned', reason = NULL, qualified_by = NULL, "
                    "qualified_at = NULL, updated_at = :n WHERE enquiry_id = :e AND status = 'Qualified'",
                n=stamp(now), e=dist["enquiry_id"]) != 1:
            raise LeadError("The enquiry's status changed while it was being assigned.")
        _run(db, "INSERT INTO enquiry_status_history (enquiry_id, previous_status, new_status, admin_id, changed_at) "
                 "VALUES (:e, 'Qualified', 'Assigned', :u, :n)", e=dist["enquiry_id"], u=system, n=stamp(now))
        name = _row(db, "SELECT name FROM providers WHERE id = :p", p=provider_id)["name"]
        _run(db, "INSERT INTO enquiry_events (enquiry_id, kind, summary, previous_value, new_value, reason, admin_id, "
                 "created_at) VALUES (:e, 'assignment', :s, 'Qualified', 'Assigned', NULL, :u, :n)",
             e=dist["enquiry_id"], s=f"Status: Qualified → Assigned. The customer approved sharing with {name}.",
             u=system, n=stamp(now))
        record(db, dist, "ConsentApproved", "customer", "The customer approved sharing their contact details with this provider.",
               now, provider_id=provider_id)
        record(db, dist, "Delivered", "system", "Contact details were made available to this provider only. "
               "The enquiry is Assigned.", now, provider_id=provider_id)
        _queue(db, now, "lead_assigned", "provider", dist, provider_id=provider_id)
        _bill(db, dist, assignment_id, provider_id, now)
        return "approved"
    outcome = "Declined" if decision == "decline" else "Declined and Stopped"
    if not _run(db, "UPDATE lead_consents SET outcome = :o, decided_at = :n, decided_ip_hash = :ip_hash, consent_text = "
                    ":wording, consent_language = :language WHERE id = :c AND outcome IS NULL", o=outcome, **shown):
        return "expired"
    _set_recipient(db, rec["id"], "Consent Rejected", now, decided_at=now)
    if decision == "stop":
        _close_recipients(db, dist, now)
        _run(db, "UPDATE lead_distributions SET state = 'Stopped', state_reason = 'The customer asked for the enquiry "
                 "not to be shared', reserved_provider_id = NULL, current_consent_id = NULL, updated_at = :n WHERE id = :d",
             n=stamp(now), d=dist["id"])
        record(db, dist, "ConsentRejected", "customer", "The customer declined sharing and asked for it not to be offered "
               "to anyone else. Distribution stopped; no contact details were shared.", now, provider_id=provider_id)
        return "stopped"
    record(db, dist, "ConsentRejected", "customer", "The customer declined this provider but allowed the enquiry to be "
           "offered to another suitable provider. No contact details were shared.", now, provider_id=provider_id)
    _release(db, dist, facts, now, "The customer declined this provider")
    return "declined"


def _bill(db, dist: dict, assignment_id: int, provider_id: int, now: datetime) -> None:
    """The lead was just delivered: bill it (Phase 5). A billing fault must never undo the customer's
    approval or hide the lead from the provider, so it is isolated in a savepoint and retried by the
    background worker (billing.reconcile); the lead's history says so."""
    from website.app.services import billing
    try:
        with db.begin_nested():
            billing.record_delivery(db, assignment_id, now)
    except Exception as error:  # noqa: BLE001 - type only
        log.error("Billing failed at delivery (will retry): %s", type(error).__name__)
        record(db, dist, "BillingDeferred", "system", "The charge could not be recorded just now. It is retried automatically.",
               now, provider_id=provider_id)


# ---- time: reminders, expiry, retries ---------------------------------------------------------------

def settle(db, dist_id: int, now: datetime | None = None) -> None:
    """Apply anything due on one lead: the single reminder, then expiry. Safe to call any time,
    from any process: each step is a compare-and-set, so it happens once."""
    now = now or utcnow()
    dist = _dist(db, dist_id)
    if dist is None or dist["state"] not in OPEN_STATES:
        return
    facts = enquiry_facts(db, dist["enquiry_id"])
    if distribution_problem(facts) is not None:
        withdraw(db, dist["enquiry_id"], "The enquiry no longer qualifies.", now=now)
        return
    if dist["state"] == "Awaiting Provider":
        if eligible_providers(db, facts):
            _open_round(db, dist, facts, now, reset=False, actor="system", why="A provider became available")
        return
    if dist["state"] == "Open" and not _claimable_count(db, dist, facts):
        _run(db, "UPDATE lead_distributions SET state = 'Awaiting Provider', state_reason = 'No eligible provider is "
                 "available', updated_at = :n WHERE id = :d AND state = 'Open'", d=dist["id"], n=stamp(now))
        record(db, dist, "NoProvider", "system", "No provider can claim this lead now.", now)
        return
    if dist["state"] != "Reserved":
        return
    consent = _row(db, "SELECT * FROM lead_consents WHERE id = :c", c=dist["current_consent_id"])
    if consent is None or consent["outcome"] is not None:
        return
    if consent["expires_at"] <= stamp(now):
        if _run(db, "UPDATE lead_consents SET outcome = 'Expired', decided_at = :n WHERE id = :c AND outcome IS NULL "
                    "AND expires_at <= :n", c=consent["id"], n=stamp(now)):
            rec = _row(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND provider_id = :p",
                       d=dist["id"], p=consent["provider_id"])
            _set_recipient(db, rec["id"], "Reservation Expired", now, decided_at=now)
            record(db, dist, "Expired", "system", "The customer did not answer in time. The reservation expired and "
                   "the provider lost access. No charge is made.", now, provider_id=consent["provider_id"])
            _release(db, dist, facts, now, "The reservation expired")
    elif consent["reminder_sent_at"] is None and consent["reminder_due_at"] <= stamp(now):
        # Exactly one reminder: the compare-and-set, the trigger and the unique outbox index all agree.
        if _run(db, "UPDATE lead_consents SET reminder_sent_at = :n WHERE id = :c AND outcome IS NULL AND "
                    "reminder_sent_at IS NULL AND reminder_due_at <= :n AND expires_at > :n", c=consent["id"], n=stamp(now)):
            _queue(db, now, "consent_reminder", "customer", dist, provider_id=consent["provider_id"], consent_id=consent["id"])
            record(db, dist, "ReminderSent", "system", "The one reminder was sent to the customer.", now,
                   provider_id=consent["provider_id"])


def tick(db, now: datetime | None = None) -> int:
    """Settle every lead that has something due. Returns how many were looked at."""
    now = now or utcnow()
    due = [row["id"] for row in _rows(db, "SELECT id FROM lead_distributions WHERE state IN "
                                          "('Open', 'Reserved', 'Awaiting Provider')")]
    for dist_id in due:
        settle(db, dist_id, now)
    _run(db, "INSERT INTO lead_scheduler (id, last_run_at) VALUES (1, :n) ON CONFLICT (id) DO UPDATE SET "
             "last_run_at = :n", n=stamp(now))
    from website.app.services import billing
    billing.reconcile(db, now)  # Bills any delivered lead whose charge could not be recorded at the time.
    return len(due)


def assignment_cancelled(db, enquiry_id: int, provider_id: int, reason: str, *, admin_id: int | None, now: datetime | None = None):
    """An admin cancelled the assignment a customer's approval created: that provider's access to
    the contact details ends at once (holds_contact_access reads the assignment) and the row says so."""
    now = now or utcnow()
    dist = distribution_of(db, enquiry_id)
    if dist is None:
        return
    rec = _row(db, "SELECT id, status FROM lead_recipients WHERE distribution_id = :d AND provider_id = :p",
               d=dist["id"], p=provider_id)
    if rec and rec["status"] in ("Assigned", "Contacted Customer"):
        _set_recipient(db, rec["id"], "Lead Closed", now)
        record(db, dist, "AssignmentCancelled", "admin", f"The assignment was cancelled; the provider no longer has access. "
               f"{reason[:200]}", now, provider_id=provider_id, admin_id=admin_id)
