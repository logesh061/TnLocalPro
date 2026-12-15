"""Pay-per-lead billing (Phase 5): who is charged for what, what they have paid, and the history.

The billable event is exactly one thing: the customer's approval made a lead's contact details
available to a provider (distribution.decide creates the assignment and calls record_delivery).
Broadcasts, claims, reservations, expiries, refusals and losses never reach this module.

Money is whole paise. The first `free_allowance` valid leads of a provider are free, the rest are
charged at the price in force on the day of delivery, which is stored on the record. Payment is manual
UPI: a provider reports a transaction reference, an admin checks it against their own bank records and
only then does anything become Paid. Nothing here talks to a payment service.

Every function takes the caller's database session and never commits: the caller commits or rolls
back, so each billing or payment change is atomic. Everything that happens is appended to
billing_events (the database refuses edits and deletes). The database also enforces the rules that
matter most (one charge per assignment, free leads used first, no charge without delivery, allowed
status steps), so a bug here cannot double-charge.
"""
import logging
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from website.app.models import utcnow
from website.app.services import distribution
from website.app.services.distribution import _row, _rows, _run, parse, stamp
from website.app.services.validation import IST, clean_text, today

log = logging.getLogger("website.billing")

STATUSES = ("Free", "Unpaid", "Pending Verification", "Paid", "Credited")
DISPUTE_REASONS = {
    "not_submitted": "Customer says they never submitted the enquiry",
    "invalid_contact": "Invalid contact details",
    "duplicate": "Duplicate lead",
    "incorrect": "Customer says the enquiry was submitted incorrectly",
    "other": "Other legitimate issue",
}
MAX_PENDING_SUBMISSIONS = 5
MAX_RECORDS_PER_PAYMENT = 40
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class BillingError(Exception):
    """A change the billing rules refuse; the message is safe to show."""


class BillingNotFound(BillingError):
    """Not found, or not this provider's. The two are never told apart."""


# ---- money and references ------------------------------------------------------------------------

def rupees(paise: int | None) -> str:
    """₹99 or ₹99.50 (never floating point)."""
    paise = int(paise or 0)
    whole, part = divmod(abs(paise), 100)
    return f"{'-' if paise < 0 else ''}₹{whole:,}" + (f".{part:02d}" if part else "")


def to_paise(value: str, *, minimum: int = 0, maximum: int = 10_000_000) -> int:
    """'99' or '99.5' or '99.50' rupees to paise. Anything else is refused."""
    match = re.fullmatch(r"₹?\s*(\d{1,7})(?:\.(\d{1,2}))?", (value or "").strip())
    if not match:
        raise BillingError("Enter an amount in rupees, for example 99 or 99.50.")
    paise = int(match[1]) * 100 + int((match[2] or "0").ljust(2, "0"))
    if not minimum <= paise <= maximum:
        raise BillingError(f"The amount must be between {rupees(minimum)} and {rupees(maximum)}.")
    return paise


def to_whole_rupees(value: str, *, minimum: int = 1, maximum: int = 100_000) -> int:
    """A price in whole rupees ('99'). Prices are never fractions of a rupee."""
    match = re.fullmatch(r"₹?\s*(\d{1,7})", (value or "").strip())
    if not match or not minimum <= int(match[1]) <= maximum:
        raise BillingError(f"Enter the price in whole rupees between ₹{minimum} and ₹{maximum:,}, for example 99.")
    return int(match[1])


def _new_reference(db, table: str, prefix: str) -> str:
    for _ in range(20):
        candidate = prefix + "-" + "".join(secrets.choice(_ALPHABET) for _ in range(8))
        if _row(db, f"SELECT 1 FROM {table} WHERE reference = :r", r=candidate) is None:
            return candidate
    raise BillingError("Could not make a reference. Try again.")


def event(db, kind: str, summary: str, now: datetime, *, provider_id=None, billing_id=None, submission_id=None,
          dispute_id=None, admin_id=None) -> None:
    _run(db, "INSERT INTO billing_events (kind, provider_id, billing_id, submission_id, dispute_id, actor, admin_id, "
             "summary, created_at) VALUES (:k, :p, :b, :s, :d, :a, :u, :m, :n)",
         k=kind, p=provider_id, b=billing_id, s=submission_id, d=dispute_id, u=admin_id, m=summary[:500],
         a="admin" if admin_id else ("provider" if kind.startswith("Provider") else "system"), n=stamp(now))


# ---- settings -------------------------------------------------------------------------------------

def get_settings(db) -> dict:
    return _row(db, "SELECT * FROM billing_settings WHERE id = 1")


def update_settings(db, admin_id: int, *, price: str, free_leads: str, upi_id: str, upi_payee: str, upi_note: str,
                    reminder_days: str, reason: str = "", now: datetime | None = None) -> None:
    now = now or utcnow()
    new_price = to_whole_rupees(price, minimum=1) * 100
    reason = clean_text(reason or "")
    before_price = get_settings(db)["price_paise"]
    if new_price != before_price and not 5 <= len(reason) <= 200:
        raise BillingError("Give the reason for the price change (5 to 200 characters). It is kept in the audit history.")
    if not (free_leads.isascii() and free_leads.isdigit() and 0 <= int(free_leads) <= 100):
        raise BillingError("Free leads per provider must be a whole number from 0 to 100.")
    if not (reminder_days.isascii() and reminder_days.isdigit() and 1 <= int(reminder_days) <= 365):
        raise BillingError("Payment reminder days must be a whole number from 1 to 365.")
    upi_id, upi_payee, upi_note = (clean_text(upi_id or ""), clean_text(upi_payee or ""), clean_text(upi_note or ""))
    if upi_id and not re.fullmatch(r"[A-Za-z0-9._\-]{2,100}@[A-Za-z][A-Za-z0-9]{1,63}", upi_id):
        raise BillingError("That does not look like a UPI ID (for example name@bank).")
    if len(upi_payee) > 80 or len(upi_note) > 300:
        raise BillingError("The payee name is limited to 80 characters and the note to 300.")
    before = get_settings(db)
    _run(db, "UPDATE billing_settings SET price_paise = :p, free_leads = :f, upi_id = :u, upi_payee = :y, upi_note = :t, "
             "reminder_days = :r, updated_by = :a, updated_at = :n WHERE id = 1",
         p=new_price, f=int(free_leads), u=upi_id or None, y=upi_payee or None, t=upi_note or None,
         r=int(reminder_days), a=admin_id, n=stamp(now))
    changes = []
    if before["price_paise"] != new_price:
        legacy = " (correction of a price that was not a whole number of rupees)" if before["price_paise"] % 100 else ""
        changes.append(f"price {rupees(before['price_paise'])} to {rupees(new_price)}{legacy}, reason: {reason} "
                       "(applies to leads delivered from now on; past records keep the price they were billed at)")
    if before["free_leads"] != int(free_leads):
        changes.append(f"free leads for new accounts {before['free_leads']} to {free_leads}")
    if (before["upi_id"] or "") != upi_id:
        changes.append("UPI ID changed")
    if before["reminder_days"] != int(reminder_days):
        changes.append(f"reminder after {before['reminder_days']} to {reminder_days} days")
    reaccept = before["price_paise"] != new_price or before["free_leads"] != int(free_leads)
    event(db, "SettingsChanged", "Billing settings changed: " + ("; ".join(changes) or "no value changed") + "."
          + (" Providers must accept the new terms before their next charge." if reaccept else ""), now, admin_id=admin_id)


def upi_link(settings: dict, amount_paise: int, reference: str) -> str | None:
    """A upi://pay link that opens the provider's UPI app with the amount and our reference filled in."""
    if not settings.get("upi_id"):
        return None
    parts = [("pa", settings["upi_id"]), ("pn", settings.get("upi_payee") or "TnLocalPro"),
             ("am", f"{amount_paise // 100}.{amount_paise % 100:02d}"), ("cu", "INR"), ("tn", reference)]
    return "upi://pay?" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in parts)


# ---- accounts -------------------------------------------------------------------------------------

def ensure_account(db, provider_id: int, now: datetime | None = None) -> dict:
    """The provider's billing account, created with the current free-lead allowance if new."""
    now = now or utcnow()
    if _row(db, "SELECT 1 FROM providers WHERE id = :p", p=provider_id) is None:
        raise BillingNotFound("Provider not found.")
    _run(db, "INSERT OR IGNORE INTO provider_billing_accounts (provider_id, free_allowance, created_at, updated_at) "
             "VALUES (:p, (SELECT free_leads FROM billing_settings WHERE id = 1), :n, :n)", p=provider_id, n=stamp(now))
    return _row(db, "SELECT * FROM provider_billing_accounts WHERE provider_id = :p", p=provider_id)


def restriction(db, provider_id: int) -> dict | None:
    return _row(db, "SELECT restricted_reason AS reason, restricted_at FROM provider_billing_accounts "
                    "WHERE provider_id = :p AND claim_restricted = 1", p=provider_id)


def set_restriction(db, provider_id: int, admin_id: int, restricted: bool, reason: str, now: datetime | None = None) -> None:
    """Admin only. Stops (or allows again) the provider claiming new leads. Leads they already hold
    are not touched; nothing is blocked automatically for an unpaid balance."""
    now = now or utcnow()
    reason = clean_text(reason or "")
    if not 5 <= len(reason) <= 300:
        raise BillingError("Give a reason (5-300 characters).")
    account = ensure_account(db, provider_id, now)
    if bool(account["claim_restricted"]) == restricted:
        raise BillingError("The provider is already restricted." if restricted else "The provider is not restricted.")
    if restricted:
        _run(db, "UPDATE provider_billing_accounts SET claim_restricted = 1, restricted_reason = :r, restricted_by = :a, "
                 "restricted_at = :n, updated_at = :n WHERE provider_id = :p", r=reason, a=admin_id, n=stamp(now), p=provider_id)
    else:
        _run(db, "UPDATE provider_billing_accounts SET claim_restricted = 0, restricted_reason = NULL, restricted_by = NULL, "
                 "restricted_at = NULL, updated_at = :n WHERE provider_id = :p", n=stamp(now), p=provider_id)
    event(db, "Restricted" if restricted else "Restored",
          ("Claiming restricted: " if restricted else "Claiming restored: ") + reason, now, provider_id=provider_id, admin_id=admin_id)


def set_allowance(db, provider_id: int, admin_id: int, allowance: str, reason: str, now: datetime | None = None) -> None:
    """Admin only. Changes how many free leads this provider is granted, with the reason kept."""
    now = now or utcnow()
    reason = clean_text(reason or "")
    if not (allowance.isascii() and allowance.isdigit() and 0 <= int(allowance) <= 100):
        raise BillingError("Free leads must be a whole number from 0 to 100.")
    if not 5 <= len(reason) <= 300:
        raise BillingError("Give a reason (5-300 characters).")
    account = ensure_account(db, provider_id, now)
    if account["free_allowance"] == int(allowance):
        raise BillingError("That is already the provider's free-lead allowance.")
    _run(db, "UPDATE provider_billing_accounts SET free_allowance = :a, updated_at = :n WHERE provider_id = :p",
         a=int(allowance), n=stamp(now), p=provider_id)
    event(db, "AllowanceAdjusted", f"Free leads changed from {account['free_allowance']} to {int(allowance)}: {reason} "
          "(only leads delivered from now on are affected; leads already billed keep their charge).",
          now, provider_id=provider_id, admin_id=admin_id)


# ---- pricing terms the provider must have accepted ----------------------------------------------------

def terms_wording(cfg: dict) -> str:
    """The exact wording a provider agrees to. Built here from the figures in force, never from the form."""
    return (f"I agree that my first {cfg['free_leads']} valid delivered leads are free and that each valid delivered lead after "
            f"that costs {rupees(cfg['price_paise'])}. A lead is delivered, and billed, only when the customer has agreed to share "
            "their contact details with me and they have been shared. I will pay by UPI, and a lead counts as paid only after "
            "TnLocalPro has verified my payment. A lead is a genuine customer enquiry, not a guaranteed booking. I can report a "
            "lead that was not genuine and it will be reviewed.")


def terms_status(db, provider_id: int) -> dict:
    """Has this provider accepted the terms in force? Either they accepted exactly these figures on the provider
    page, or their latest recorded agreement (Phase 2) is an acceptance of exactly these figures. Changing the price
    or the free-lead number therefore asks everyone to accept again before they are next charged."""
    cfg = get_settings(db)
    current = {"price_paise": cfg["price_paise"], "free_leads": cfg["free_leads"]}
    portal = _row(db, "SELECT accepted_at FROM billing_terms_acceptances WHERE provider_id = :p AND price_paise = :pr "
                      "AND free_leads = :f ORDER BY id DESC LIMIT 1", p=provider_id, pr=cfg["price_paise"], f=cfg["free_leads"])
    deal = _row(db, "SELECT action, free_leads, price_rupees, agreed_at, recorded_at FROM provider_agreements WHERE provider_id = :p "
                    "AND action IN ('Accepted', 'Declined') ORDER BY id DESC LIMIT 1", p=provider_id)
    via = at = None
    if portal:
        via, at = "Accepted on the provider page", parse(portal["accepted_at"])
    elif deal and deal["action"] == "Accepted" and deal["price_rupees"] * 100 == cfg["price_paise"] and deal["free_leads"] == cfg["free_leads"]:
        via, at = "Recorded agreement", parse(deal["agreed_at"]) if isinstance(deal["agreed_at"], str) else deal["agreed_at"]
    earlier = None
    if via is None:
        last = _row(db, "SELECT price_paise, free_leads, accepted_at FROM billing_terms_acceptances WHERE provider_id = :p ORDER BY id DESC LIMIT 1",
                    p=provider_id)
        if last:
            earlier = {"price_paise": last["price_paise"], "free_leads": last["free_leads"]}
        elif deal and deal["action"] == "Accepted":
            earlier = {"price_paise": deal["price_rupees"] * 100, "free_leads": deal["free_leads"]}
    return {"accepted": via is not None, "via": via, "at": at, "current": current, "earlier": earlier,
            "declined": bool(deal and deal["action"] == "Declined" and via is None), "wording": terms_wording(cfg)}


def terms_accepted(db, provider_id: int) -> bool:
    return terms_status(db, provider_id)["accepted"]


def accept_terms(db, provider_id: int, shown_price: str, shown_free: str, ip_hash: str, now: datetime | None = None) -> None:
    """The provider agrees to the terms in force. The figures they were shown must still be the current ones."""
    now = now or utcnow()
    cfg = get_settings(db)
    if cfg["price_paise"] % 100:
        raise BillingError("The price in force is not a whole number of rupees. Please ask us to correct it before you accept.")
    if str(cfg["price_paise"]) != (shown_price or "") or str(cfg["free_leads"]) != (shown_free or ""):
        raise BillingError("The terms changed while you were reading them. Please read them again before accepting.")
    if terms_accepted(db, provider_id):
        raise BillingError("You have already accepted these terms.")
    _run(db, "INSERT INTO billing_terms_acceptances (provider_id, price_paise, free_leads, wording, source, ip_hash, accepted_at) "
             "VALUES (:p, :pr, :f, :w, 'Provider portal', :ip, :n)",
         p=provider_id, pr=cfg["price_paise"], f=cfg["free_leads"], w=terms_wording(cfg), ip=ip_hash, n=stamp(now))
    event(db, "ProviderTermsAccepted", f"Accepted the terms: first {cfg['free_leads']} leads free, then {rupees(cfg['price_paise'])} per lead.",
          now, provider_id=provider_id)


def terms_gate(db, provider_id: int) -> str | None:
    """A provider whose free leads are used up must accept the terms before claiming another lead, so that no lead
    is delivered that would be charged without their agreement. Free leads they already hold a reservation for count
    as used, so two claims cannot slip through together on a single remaining free lead. The database enforces the
    same rule in the statement that reserves the lead (trigger lead_reserve_terms_gate). None means they may claim."""
    account = _row(db, "SELECT free_allowance FROM provider_billing_accounts WHERE provider_id = :p", p=provider_id)
    allowance = account["free_allowance"] if account else get_settings(db)["free_leads"]
    used = _row(db, "SELECT count(*) AS n FROM lead_billing_records WHERE provider_id = :p AND charge_type = 'Free' "
                    "AND payment_status != 'Credited'", p=provider_id)["n"]
    held = _row(db, "SELECT count(*) AS n FROM lead_distributions WHERE reserved_provider_id = :p AND state = 'Reserved'",
                p=provider_id)["n"]
    if used + held < allowance or terms_accepted(db, provider_id):
        return None
    return "Your free leads are used up. Accept the billing terms on your Billing page before claiming more leads."


# ---- the billable event ---------------------------------------------------------------------------

def _skip(db, a: dict, reason: str, now: datetime, summary: str, billing_id: int | None = None) -> None:
    _run(db, "INSERT OR IGNORE INTO billing_skipped (assignment_id, provider_id, reason, billing_id, decided_at) VALUES (:a, :p, :r, :b, :n)",
         a=a["id"], p=a["provider_id"], r=reason, b=billing_id, n=stamp(now))
    event(db, "NotCharged", summary, now, provider_id=a["provider_id"], billing_id=billing_id)


def _delivery(db, assignment_id: int) -> dict | None:
    return _row(db, """
        SELECT a.id, a.enquiry_id, a.provider_id, a.distribution_id, a.assigned_at FROM enquiry_assignments a
          JOIN lead_consents c ON c.distribution_id = a.distribution_id AND c.provider_id = a.provider_id AND c.outcome = 'Approved'
         WHERE a.id = :a AND a.distribution_id IS NOT NULL""", a=assignment_id)


def _is_historical(a: dict, cfg: dict) -> bool:
    """Delivered before billing started."""
    return bool(cfg["billing_started_at"]) and str(a["assigned_at"]) < str(cfg["billing_started_at"])


def _bill_one(db, a: dict, now: datetime, *, historical: bool) -> dict | None:
    """Decide and record one delivered lead. A record, or None when the lead is deliberately not charged."""
    same = _row(db, "SELECT * FROM lead_billing_records WHERE provider_id = :p AND enquiry_id = :e", p=a["provider_id"], e=a["enquiry_id"])
    if same:  # The same provider given the same enquiry again: it is not billed a second time.
        event(db, "DuplicateSkipped", f"Not billed again: {same['reference']} already covers this enquiry for this provider.",
              now, provider_id=a["provider_id"], billing_id=same["id"])
        if historical:
            _skip(db, a, "Before billing started: not charged", now, "A repeat delivery from before billing started: not charged.")
        return same
    account = ensure_account(db, a["provider_id"], now)
    cfg = get_settings(db)
    price = cfg["price_paise"]
    used = _row(db, "SELECT count(*) AS n FROM lead_billing_records WHERE provider_id = :p AND charge_type = 'Free' "
                    "AND payment_status != 'Credited'", p=a["provider_id"])["n"]
    free = used < account["free_allowance"]
    if historical and not free:
        _skip(db, a, "Before billing started: not charged", now,
              "Delivered before billing started and the free leads were already used: counted as a valid lead, never charged.")
        return None
    if not free and not terms_accepted(db, a["provider_id"]):
        _skip(db, a, "Terms not accepted: not charged", now,
              "Delivered after the free leads were used but before the provider accepted the pricing terms: not charged.")
        return None
    number = _row(db, "SELECT coalesce(max(sequence_no), 0) + 1 AS n FROM lead_billing_records WHERE provider_id = :p",
                  p=a["provider_id"])["n"]
    reference = _new_reference(db, "lead_billing_records", "BIL")
    when = str(a["assigned_at"]) if historical else stamp(now)           # A historical lead keeps its own delivery time.
    _run(db, "INSERT INTO lead_billing_records (reference, provider_id, enquiry_id, assignment_id, distribution_id, "
             "sequence_no, charge_type, price_paise, amount_paise, payment_status, billed_at, updated_at) "
             "VALUES (:r, :p, :e, :a, :d, :s, :t, :price, :amt, :st, :w, :n)",
         r=reference, p=a["provider_id"], e=a["enquiry_id"], a=a["id"], d=a["distribution_id"], s=number,
         t="Free" if free else "Charged", price=price, amt=0 if free else price, st="Free" if free else "Unpaid", w=when, n=stamp(now))
    record = _row(db, "SELECT * FROM lead_billing_records WHERE assignment_id = :a", a=a["id"])
    if historical:
        _skip(db, a, "Before billing started: counted as free", now,
              f"Delivered before billing started: counted as free lead {used + 1} of {account['free_allowance']}. Never charged.", record["id"])
    else:
        event(db, "Billed", (f"Lead {number} delivered: free ({used + 1} of {account['free_allowance']} free leads)." if free
                             else f"Lead {number} delivered: charged {rupees(price)}."),
              now, provider_id=a["provider_id"], billing_id=record["id"])
    return record


def backfill_provider(db, provider_id: int, now: datetime | None = None) -> int:
    """Deliveries made before billing started: the first ones use the provider's free leads, the rest are
    recorded as not charged. Never creates a charge. Idempotent, and always done before a new delivery is billed so
    that the new delivery cannot take a free lead an earlier one is entitled to."""
    now = now or utcnow()
    cfg = get_settings(db)
    if not cfg["billing_started_at"]:
        return 0
    todo = _rows(db, """
        SELECT a.id FROM enquiry_assignments a
          JOIN lead_consents c ON c.distribution_id = a.distribution_id AND c.provider_id = a.provider_id AND c.outcome = 'Approved'
         WHERE a.provider_id = :p AND a.distribution_id IS NOT NULL AND a.assigned_at < :s
           AND NOT EXISTS (SELECT 1 FROM lead_billing_records b WHERE b.assignment_id = a.id)
           AND NOT EXISTS (SELECT 1 FROM billing_skipped k WHERE k.assignment_id = a.id)
         GROUP BY a.id ORDER BY a.id""", p=provider_id, s=str(cfg["billing_started_at"]))
    for row in todo:
        a = _delivery(db, row["id"])
        if a is not None:
            _bill_one(db, a, now, historical=True)
    return len(todo)


def record_delivery(db, assignment_id: int, now: datetime | None = None) -> dict | None:
    """Bill one delivered lead. Safe to call twice. Returns the billing record, or None when the lead is
    deliberately not charged (delivered before billing started, or before the provider accepted the terms; see
    billing_skipped). Raises BillingError for anything that is not a lead delivered after the customer's approval.
    A manual admin assignment has no customer approval behind it and is never billed."""
    now = now or utcnow()
    done = _row(db, "SELECT * FROM lead_billing_records WHERE assignment_id = :a", a=assignment_id)
    if done:
        return done
    a = _delivery(db, assignment_id)
    if a is None:
        raise BillingError("Only a lead delivered after the customer's approval can be billed.")
    backfill_provider(db, a["provider_id"], now)        # Earlier deliveries first (this one too, if it is one of them).
    done = _row(db, "SELECT * FROM lead_billing_records WHERE assignment_id = :a", a=assignment_id)
    if done:
        return done
    if _row(db, "SELECT 1 FROM billing_skipped WHERE assignment_id = :a", a=assignment_id):
        return None
    return _bill_one(db, a, now, historical=_is_historical(a, get_settings(db)))


def reconcile(db, now: datetime | None = None) -> int:
    """Settle every delivered lead that has no billing decision yet: earlier deliveries count towards free leads, and
    any lead whose billing failed when it was delivered is billed. Idempotent; run by the worker and at start-up.
    Returns how many were looked at."""
    now = now or utcnow()
    missing = [r["id"] for r in _rows(db, """
        SELECT a.id FROM enquiry_assignments a
          JOIN lead_consents c ON c.distribution_id = a.distribution_id AND c.provider_id = a.provider_id AND c.outcome = 'Approved'
         WHERE a.distribution_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM lead_billing_records b WHERE b.assignment_id = a.id)
           AND NOT EXISTS (SELECT 1 FROM billing_skipped k WHERE k.assignment_id = a.id)
         GROUP BY a.id ORDER BY a.id LIMIT 100""")]
    done = 0
    for assignment_id in missing:
        try:
            with db.begin_nested():
                record_delivery(db, assignment_id, now)
            done += 1
        except Exception as error:  # noqa: BLE001 - one bad row must not stop the rest
            log.error("Billing reconcile failed for assignment %s: %s", assignment_id, type(error).__name__)
    return done


def review_flags(db, provider_id: int | None = None) -> list[dict]:
    """Existing charges that conflict with the billing start rules, for an admin to look at. Nothing is changed or
    reclassified: a charge is listed if its lead was delivered before billing started, or if the provider had not
    accepted a matching price by the time it was billed. Credited records are settled and not listed."""
    rows = _rows(db, """
        SELECT b.id, b.reference, b.provider_id, p.name AS provider_name, b.amount_paise, b.payment_status, b.billed_at, a.assigned_at,
               CASE WHEN a.assigned_at < s.billing_started_at THEN 'Charged for a lead delivered before billing started'
                    ELSE 'Charged before the provider had accepted these pricing terms' END AS why
          FROM lead_billing_records b JOIN providers p ON p.id = b.provider_id JOIN enquiry_assignments a ON a.id = b.assignment_id
          JOIN billing_settings s ON s.id = 1
         WHERE b.charge_type = 'Charged' AND b.payment_status != 'Credited' AND (:p IS NULL OR b.provider_id = :p)
           AND (a.assigned_at < coalesce(s.billing_started_at, '')
                OR (NOT EXISTS (SELECT 1 FROM billing_terms_acceptances t WHERE t.provider_id = b.provider_id
                                   AND t.price_paise = b.price_paise AND t.accepted_at <= b.billed_at)
                    AND NOT EXISTS (SELECT 1 FROM provider_agreements g WHERE g.provider_id = b.provider_id AND g.action = 'Accepted'
                                       AND g.price_rupees * 100 = b.price_paise AND g.recorded_at <= b.billed_at)))
         ORDER BY b.id""", p=provider_id)
    return _dates_all(rows)


def start_up(engine) -> None:
    """Run once when an application starts: deliveries made before billing began count towards each provider's free
    leads (and are never charged), and anything delivered but not yet billed is settled. Safe to run from every process."""
    try:
        for _ in range(20):                                     # 100 at a time; a bounded number of passes.
            with Session(engine) as db:
                db.connection(execution_options={"immediate": True})
                looked_at = reconcile(db)
                db.commit()
            if looked_at < 100:
                break
    except Exception as error:  # noqa: BLE001 - never stop an application from starting; the worker retries
        log.error("Billing start-up check failed: %s", type(error).__name__)


# ---- reading --------------------------------------------------------------------------------------

def _dates(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {key: (parse(value) if key.endswith("_at") and isinstance(value, str) else value) for key, value in row.items()}


def _dates_all(rows: list[dict]) -> list[dict]:
    return [_dates(row) for row in rows]


def summary(db, provider_id: int) -> dict:
    """The provider's totals, all in paise and counts. 'Valid' leads exclude credited ones."""
    sums = _row(db, """
        SELECT count(CASE WHEN payment_status != 'Credited' THEN 1 END) AS valid_leads,
               count(CASE WHEN charge_type = 'Free' AND payment_status != 'Credited' THEN 1 END) AS free_used,
               count(CASE WHEN charge_type = 'Charged' AND payment_status != 'Credited' THEN 1 END) AS billable,
               coalesce(sum(CASE WHEN charge_type = 'Charged' AND payment_status != 'Credited' THEN amount_paise END), 0) AS billed,
               coalesce(sum(CASE WHEN payment_status = 'Paid' THEN amount_paise END), 0) AS paid,
               coalesce(sum(CASE WHEN payment_status = 'Unpaid' THEN amount_paise END), 0) AS unpaid,
               coalesce(sum(CASE WHEN payment_status = 'Pending Verification' THEN amount_paise END), 0) AS pending,
               coalesce(sum(CASE WHEN charge_type = 'Charged' AND payment_status = 'Credited' THEN amount_paise END), 0) AS credited,
               min(CASE WHEN payment_status = 'Unpaid' THEN billed_at END) AS oldest_unpaid
          FROM lead_billing_records WHERE provider_id = :p""", p=provider_id)
    account = _row(db, "SELECT * FROM provider_billing_accounts WHERE provider_id = :p", p=provider_id)
    allowance = account["free_allowance"] if account else get_settings(db)["free_leads"]
    uncharged = _row(db, "SELECT count(*) AS n FROM billing_skipped WHERE provider_id = :p AND billing_id IS NULL", p=provider_id)["n"]
    sums["valid_leads"] += uncharged        # Delivered and valid, but never charged (before billing started / terms not accepted).
    return {**sums, "uncharged": uncharged, "allowance": allowance, "free_left": max(0, allowance - sums["free_used"]),
            "outstanding": sums["unpaid"] + sums["pending"],
            "oldest_unpaid": parse(sums["oldest_unpaid"]) if sums["oldest_unpaid"] else None,
            "restricted": bool(account and account["claim_restricted"]),
            "restricted_reason": account["restricted_reason"] if account else None}


def reminder(db, provider_id: int, now: datetime | None = None) -> dict:
    """What to tell the provider: nothing, a balance notice, or an overdue notice. Display only."""
    now = now or utcnow()
    info = summary(db, provider_id)
    days = get_settings(db)["reminder_days"]
    overdue = bool(info["oldest_unpaid"] and now - info["oldest_unpaid"] >= timedelta(days=days))
    return {"outstanding": info["outstanding"], "unpaid": info["unpaid"], "overdue": overdue, "days": days,
            "restricted": info["restricted"], "restricted_reason": info["restricted_reason"]}


def records(db, provider_id: int, limit: int = 300) -> list[dict]:
    rows = _rows(db, """
        SELECT b.id, b.reference, b.sequence_no, b.charge_type, b.amount_paise, b.price_paise, b.payment_status, b.billed_at,
               b.paid_on, b.credited_at,
               (SELECT r.id FROM lead_recipients r WHERE r.distribution_id = b.distribution_id AND r.provider_id = b.provider_id) AS recipient_id,
               (SELECT x.status FROM billing_disputes x WHERE x.billing_id = b.id) AS dispute_status
          FROM lead_billing_records b WHERE b.provider_id = :p ORDER BY b.sequence_no DESC LIMIT :l""", p=provider_id, l=limit)
    return [_dates(row) for row in rows]


def owned_record(db, provider_id: int, billing_id: int) -> dict:
    row = _row(db, "SELECT * FROM lead_billing_records WHERE id = :b AND provider_id = :p", b=billing_id, p=provider_id)
    if row is None:
        raise BillingNotFound("Not found.")
    return _dates(row)


def provider_submissions(db, provider_id: int, limit: int = 50) -> list[dict]:
    rows = _rows(db, """
        SELECT s.id, s.reference, s.utr, s.amount_paise, s.status, s.submitted_at, s.reviewed_at, s.reject_reason,
               s.verified_paid_on, (s.proof_image IS NOT NULL) AS has_proof,
               (SELECT count(*) FROM payment_submission_items i WHERE i.submission_id = s.id) AS leads
          FROM payment_submissions s WHERE s.provider_id = :p ORDER BY s.id DESC LIMIT :l""", p=provider_id, l=limit)
    return [_dates(row) for row in rows]


def record_events(db, billing_id: int, *, for_provider: bool) -> list[dict]:
    """The history of one record. The provider's copy has no admin names."""
    rows = _rows(db, """
        SELECT e.kind, e.actor, e.summary, e.created_at, a.username AS admin_name FROM billing_events e
          LEFT JOIN admin_users a ON a.id = e.admin_id WHERE e.billing_id = :b ORDER BY e.id""", b=billing_id)
    for row in rows:
        if for_provider:
            row.pop("admin_name", None)
    return [_dates(row) for row in rows]


def dashboard(db, provider_id: int) -> dict:
    return {"summary": summary(db, provider_id), "cfg": get_settings(db), "records": records(db, provider_id),
            "submissions": provider_submissions(db, provider_id), "reminder": reminder(db, provider_id),
            "terms": terms_status(db, provider_id), "gate": terms_gate(db, provider_id)}


# ---- payments -------------------------------------------------------------------------------------

def normalise_utr(value: str) -> str:
    utr = re.sub(r"\s+", "", value or "").upper()
    if not re.fullmatch(r"[A-Z0-9]{8,35}", utr):
        raise BillingError("Enter the UPI transaction reference from your payment app (8 to 35 letters and digits).")
    return utr


def _paid_on(value: str, *, required: bool) -> str | None:
    value = (value or "").strip()
    if not value:
        if required:
            raise BillingError("Enter the date the payment was made.")
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise BillingError("Enter the payment date as a real date.") from None
    if day > today() or day < today() - timedelta(days=400):
        raise BillingError("The payment date cannot be in the future or more than a year old.")
    return day.isoformat()


def _create_submission(db, provider_id: int, ids: list[int], utr: str, paid_on: str | None, note: str, proof: dict | None,
                       now: datetime, *, source: str, admin_id: int | None) -> dict:
    ids = list(dict.fromkeys(ids))
    if not 1 <= len(ids) <= MAX_RECORDS_PER_PAYMENT:
        raise BillingError(f"Choose between 1 and {MAX_RECORDS_PER_PAYMENT} leads to pay for.")
    key = normalise_utr(utr)
    note = clean_text(note or "")
    if len(note) > 300:
        raise BillingError("The note is limited to 300 characters.")
    if _row(db, "SELECT 1 FROM payment_submissions WHERE utr_key = :k AND status != 'Rejected'", k=key):
        raise BillingError("That transaction reference has already been submitted.")
    total = 0
    for billing_id in ids:
        rec = owned_record(db, provider_id, billing_id)
        if rec["charge_type"] != "Charged" or rec["payment_status"] != "Unpaid":
            raise BillingError(f"{rec['reference']} cannot be paid for: it is {rec['payment_status'].lower()}.")
        if _row(db, "SELECT 1 FROM billing_disputes WHERE billing_id = :b AND status = 'Open'", b=billing_id):
            raise BillingError(f"{rec['reference']} is being disputed. Wait for the decision before paying for it.")
        total += rec["amount_paise"]
    reference = _new_reference(db, "payment_submissions", "PAY")
    _run(db, "INSERT INTO payment_submissions (reference, provider_id, source, utr, utr_key, amount_paise, paid_on, note, "
             "proof_image, proof_mime, status, submitted_at, submitted_by_admin) VALUES (:r, :p, :src, :utr, :k, :amt, :d, "
             ":note, :img, :mime, 'Pending Verification', :n, :adm)",
         r=reference, p=provider_id, src=source, utr=key, k=key, amt=total, d=paid_on, note=note or None,
         img=proof["data"] if proof else None, mime=proof["mime_type"] if proof else None, n=stamp(now), adm=admin_id)
    submission = _row(db, "SELECT * FROM payment_submissions WHERE reference = :r", r=reference)
    for billing_id in ids:
        rec = owned_record(db, provider_id, billing_id)
        _run(db, "INSERT INTO payment_submission_items (submission_id, billing_id, amount_paise) VALUES (:s, :b, :a)",
             s=submission["id"], b=billing_id, a=rec["amount_paise"])
        if _run(db, "UPDATE lead_billing_records SET payment_status = 'Pending Verification', updated_at = :n WHERE id = :b "
                    "AND provider_id = :p AND payment_status = 'Unpaid'", n=stamp(now), b=billing_id, p=provider_id) != 1:
            raise BillingError("A lead's status changed while the payment was being recorded. Try again.")  # Rolls back.
        event(db, "ProviderPaymentSubmitted" if source == "Provider" else "PaymentRecorded",
              f"Payment {reference} ({key}) covers {rec['reference']}.", now, provider_id=provider_id, billing_id=billing_id,
              submission_id=submission["id"], admin_id=admin_id)
    return submission


def submit_payment(db, provider_id: int, billing_ids: list[int], utr: str, paid_on: str, note: str, proof: dict | None,
                   now: datetime | None = None) -> dict:
    """A provider reports that they paid. This only marks the leads Pending Verification: nothing is
    Paid until an admin has checked the payment."""
    now = now or utcnow()
    if _row(db, "SELECT count(*) AS n FROM payment_submissions WHERE provider_id = :p AND status = 'Pending Verification'",
            p=provider_id)["n"] >= MAX_PENDING_SUBMISSIONS:
        raise BillingError("You already have several payments waiting to be checked. Wait for those to be verified first.")
    return _create_submission(db, provider_id, billing_ids, utr, _paid_on(paid_on, required=False), note, proof, now,
                              source="Provider", admin_id=None)


def submission_detail(db, submission_id: int, provider_id: int | None = None) -> dict:
    where, params = ("AND s.provider_id = :p", {"p": provider_id}) if provider_id is not None else ("", {})
    row = _row(db, f"SELECT s.*, (s.proof_image IS NOT NULL) AS has_proof FROM payment_submissions s WHERE s.id = :s {where}",
               s=submission_id, **params)
    if row is None:
        raise BillingNotFound("Not found.")
    row.pop("proof_image", None)
    row["items"] = _rows(db, "SELECT b.id, b.reference, b.sequence_no, b.amount_paise, b.payment_status FROM payment_submission_items i "
                             "JOIN lead_billing_records b ON b.id = i.billing_id WHERE i.submission_id = :s ORDER BY b.sequence_no", s=submission_id)
    return _dates(row)


def proof_of(db, submission_id: int, provider_id: int | None = None) -> tuple[bytes, str] | None:
    where, params = ("AND provider_id = :p", {"p": provider_id}) if provider_id is not None else ("", {})
    row = _row(db, f"SELECT proof_image, proof_mime FROM payment_submissions WHERE id = :s {where}", s=submission_id, **params)
    if row is None:
        raise BillingNotFound("Not found.")
    return (bytes(row["proof_image"]), row["proof_mime"]) if row["proof_image"] else None


def verify_payment(db, submission_id: int, admin_id: int, received: str, paid_on: str, now: datetime | None = None) -> None:
    """Admin only: the money is in the bank/UPI records. The amount received must equal the amount due."""
    now = now or utcnow()
    sub = _row(db, "SELECT * FROM payment_submissions WHERE id = :s", s=submission_id)
    if sub is None:
        raise BillingNotFound("Payment not found.")
    if sub["status"] != "Pending Verification":
        raise BillingError(f"This payment was already {sub['status'].lower()}.")
    amount = to_paise(received, minimum=1, maximum=10**9)
    if amount != sub["amount_paise"]:
        raise BillingError(f"The amount received ({rupees(amount)}) does not match the amount due ({rupees(sub['amount_paise'])}). "
                           "Reject this submission and record the real payment separately.")
    day = _paid_on(paid_on, required=True)
    if _run(db, "UPDATE payment_submissions SET status = 'Verified', reviewed_by = :a, reviewed_at = :n, verified_paid_on = :d, "
                "received_paise = :amt WHERE id = :s AND status = 'Pending Verification'",
            a=admin_id, n=stamp(now), d=day, amt=amount, s=submission_id) != 1:
        raise BillingError("This payment was just decided by someone else.")
    for item in _rows(db, "SELECT billing_id FROM payment_submission_items WHERE submission_id = :s", s=submission_id):
        if _run(db, "UPDATE lead_billing_records SET payment_status = 'Paid', paid_on = :d, paid_at = :n, updated_at = :n "
                    "WHERE id = :b AND payment_status = 'Pending Verification'", d=day, n=stamp(now), b=item["billing_id"]) != 1:
            raise BillingError("A lead on this payment is no longer waiting for verification.")  # Rolls back all of it.
        event(db, "PaymentVerified", f"Payment {sub['reference']} ({sub['utr']}) of {rupees(amount)} verified, paid on {day}.",
              now, provider_id=sub["provider_id"], billing_id=item["billing_id"], submission_id=submission_id, admin_id=admin_id)


def reject_payment(db, submission_id: int, admin_id: int, reason: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    reason = clean_text(reason or "")
    if not 5 <= len(reason) <= 300:
        raise BillingError("Give the provider a reason (5-300 characters).")
    sub = _row(db, "SELECT * FROM payment_submissions WHERE id = :s", s=submission_id)
    if sub is None:
        raise BillingNotFound("Payment not found.")
    if sub["status"] != "Pending Verification":
        raise BillingError(f"This payment was already {sub['status'].lower()}.")
    if _run(db, "UPDATE payment_submissions SET status = 'Rejected', reviewed_by = :a, reviewed_at = :n, reject_reason = :r "
                "WHERE id = :s AND status = 'Pending Verification'", a=admin_id, n=stamp(now), r=reason, s=submission_id) != 1:
        raise BillingError("This payment was just decided by someone else.")
    for item in _rows(db, "SELECT billing_id FROM payment_submission_items WHERE submission_id = :s", s=submission_id):
        _run(db, "UPDATE lead_billing_records SET payment_status = 'Unpaid', updated_at = :n WHERE id = :b "
                 "AND payment_status = 'Pending Verification'", n=stamp(now), b=item["billing_id"])
        event(db, "PaymentRejected", f"Payment {sub['reference']} ({sub['utr']}) rejected: {reason}",
              now, provider_id=sub["provider_id"], billing_id=item["billing_id"], submission_id=submission_id, admin_id=admin_id)


def record_payment(db, provider_id: int, billing_ids: list[int], utr: str, paid_on: str, admin_id: int,
                   now: datetime | None = None) -> dict:
    """Admin only: a payment that arrived without the provider reporting it. Recorded and verified in one step,
    from the admin's own bank/UPI records, and kept as an 'Admin' submission."""
    now = now or utcnow()
    day = _paid_on(paid_on, required=True)
    sub = _create_submission(db, provider_id, billing_ids, utr, day, "", None, now, source="Admin", admin_id=admin_id)
    verify_payment(db, sub["id"], admin_id, rupees_plain(sub["amount_paise"]), day, now)
    return sub


def rupees_plain(paise: int) -> str:
    return f"{paise // 100}.{paise % 100:02d}"


# ---- disputes -------------------------------------------------------------------------------------

def raise_dispute(db, provider_id: int, billing_id: int, reason: str, details: str, now: datetime | None = None) -> dict:
    """A provider says a billed lead was not genuine. It only asks for review; nothing changes until an admin decides."""
    now = now or utcnow()
    rec = owned_record(db, provider_id, billing_id)
    if reason not in DISPUTE_REASONS:
        raise BillingError("Choose a reason.")
    details = clean_text(details or "")
    if not 10 <= len(details) <= 1000:
        raise BillingError("Tell us what is wrong (10-1000 characters).")
    if rec["payment_status"] == "Credited":
        raise BillingError("This lead has already been credited.")
    if rec["payment_status"] == "Pending Verification":
        raise BillingError("A payment for this lead is waiting to be checked. Raise the dispute after it is decided.")
    if _row(db, "SELECT 1 FROM billing_disputes WHERE billing_id = :b", b=billing_id):
        raise BillingError("A dispute has already been raised for this lead.")
    _run(db, "INSERT INTO billing_disputes (billing_id, provider_id, reason, details, status, raised_at) "
             "VALUES (:b, :p, :r, :d, 'Open', :n)", b=billing_id, p=provider_id, r=reason, d=details, n=stamp(now))
    dispute = _row(db, "SELECT * FROM billing_disputes WHERE billing_id = :b", b=billing_id)
    event(db, "ProviderDisputeRaised", f"Dispute raised ({DISPUTE_REASONS[reason]}).", now, provider_id=provider_id,
          billing_id=billing_id, dispute_id=dispute["id"])
    return dispute


def decide_dispute(db, dispute_id: int, admin_id: int, approve: bool, note: str, now: datetime | None = None) -> None:
    """Admin only. Approve: the record is credited (kept, marked Credited) and it can never be billed again.
    Reject: nothing changes. A customer not going ahead is never a reason to credit by itself."""
    now = now or utcnow()
    note = clean_text(note or "")
    if not 5 <= len(note) <= 500:
        raise BillingError("Write the reason for your decision (5-500 characters).")
    dispute = _row(db, "SELECT * FROM billing_disputes WHERE id = :d", d=dispute_id)
    if dispute is None:
        raise BillingNotFound("Dispute not found.")
    if dispute["status"] != "Open":
        raise BillingError("This dispute was already decided.")
    rec = _row(db, "SELECT * FROM lead_billing_records WHERE id = :b", b=dispute["billing_id"])
    if approve:
        if rec["payment_status"] not in ("Free", "Unpaid", "Paid"):
            raise BillingError(f"This lead is {rec['payment_status'].lower()} and cannot be credited now.")
        if _run(db, "UPDATE lead_billing_records SET payment_status = 'Credited', credited_at = :n, updated_at = :n "
                    "WHERE id = :b AND payment_status = :old", n=stamp(now), b=rec["id"], old=rec["payment_status"]) != 1:
            raise BillingError("The lead changed while you were deciding. Reload and check.")
        refund = rec["amount_paise"] if rec["payment_status"] == "Paid" else 0
        _run(db, "INSERT INTO payment_adjustments (billing_id, dispute_id, kind, amount_paise, free_lead_restored, "
                 "refund_due_paise, reason, admin_id, created_at) VALUES (:b, :d, 'Credit', :a, :f, :r, :why, :u, :n)",
             b=rec["id"], d=dispute_id, a=rec["amount_paise"], f=1 if rec["charge_type"] == "Free" else 0, r=refund,
             why=note, u=admin_id, n=stamp(now))
    if _run(db, "UPDATE billing_disputes SET status = :s, decided_by = :a, decided_at = :n, decision_note = :note "
                "WHERE id = :d AND status = 'Open'", s="Approved" if approve else "Rejected", a=admin_id, n=stamp(now),
            note=note, d=dispute_id) != 1:
        raise BillingError("This dispute was just decided by someone else.")
    what = ("credited" + (f"; {rupees(rec['amount_paise'])} was already paid and is to be returned" if rec["payment_status"] == "Paid" else "")
            if approve else "rejected")
    event(db, "DisputeApproved" if approve else "DisputeRejected", f"Dispute {what}: {note}", now,
          provider_id=dispute["provider_id"], billing_id=rec["id"], dispute_id=dispute_id, admin_id=admin_id)


def record_refund(db, adjustment_id: int, admin_id: int, reference: str, now: datetime | None = None) -> None:
    """Admin only: the money was returned to the provider by UPI, outside this system."""
    now = now or utcnow()
    reference = normalise_utr(reference)
    adj = _row(db, "SELECT * FROM payment_adjustments WHERE id = :a", a=adjustment_id)
    if adj is None:
        raise BillingNotFound("Adjustment not found.")
    if adj["refund_due_paise"] <= 0 or adj["refunded_at"]:
        raise BillingError("There is no refund to record for this adjustment.")
    if _run(db, "UPDATE payment_adjustments SET refunded_at = :n, refunded_by = :a, refund_reference = :r "
                "WHERE id = :i AND refunded_at IS NULL", n=stamp(now), a=admin_id, r=reference, i=adjustment_id) != 1:
        raise BillingError("This refund was just recorded by someone else.")
    rec = _row(db, "SELECT provider_id FROM lead_billing_records WHERE id = :b", b=adj["billing_id"])
    event(db, "RefundRecorded", f"Refund of {rupees(adj['refund_due_paise'])} returned by UPI ({reference}).", now,
          provider_id=rec["provider_id"], billing_id=adj["billing_id"], admin_id=admin_id)


# ---- admin reporting ------------------------------------------------------------------------------

def ist_bounds(start: str | None, end: str | None) -> tuple[str | None, str | None]:
    """IST calendar dates (inclusive) as UTC timestamp strings for comparing with stored times."""
    def edge(value, days):
        if not value:
            return None
        try:
            day = datetime.fromisoformat(value).replace(tzinfo=IST) + timedelta(days=days)
        except ValueError:
            return None
        return stamp(day.astimezone(timezone.utc).replace(tzinfo=None))
    return edge(start, 0), edge(end, 1)


def revenue(db, start: str | None = None, end: str | None = None) -> dict:
    """Revenue is verified payments only (by the date the payment was made), less refunds returned.
    Billed and outstanding amounts are shown separately and are never counted as revenue."""
    pay_where, pay_params = "", {}
    ref_where, ref_params = "", {}
    if start:
        pay_where += " AND verified_paid_on >= :a"; pay_params["a"] = start
    if end:
        pay_where += " AND verified_paid_on <= :b"; pay_params["b"] = end
    lo, hi = ist_bounds(start, end)
    if lo:
        ref_where += " AND refunded_at >= :a"; ref_params["a"] = lo
    if hi:
        ref_where += " AND refunded_at < :b"; ref_params["b"] = hi
    verified = _row(db, f"SELECT coalesce(sum(received_paise), 0) AS total, count(*) AS n FROM payment_submissions "
                        f"WHERE status = 'Verified'{pay_where}", **pay_params)
    refunded = _row(db, f"SELECT coalesce(sum(refund_due_paise), 0) AS total FROM payment_adjustments "
                        f"WHERE refunded_at IS NOT NULL{ref_where}", **ref_params)
    totals = _row(db, """
        SELECT coalesce(sum(CASE WHEN charge_type = 'Charged' AND payment_status != 'Credited' THEN amount_paise END), 0) AS billed,
               coalesce(sum(CASE WHEN payment_status = 'Unpaid' THEN amount_paise END), 0) AS unpaid,
               coalesce(sum(CASE WHEN payment_status = 'Pending Verification' THEN amount_paise END), 0) AS pending,
               coalesce(sum(CASE WHEN charge_type = 'Charged' AND payment_status = 'Credited' THEN amount_paise END), 0) AS credited,
               count(CASE WHEN charge_type = 'Free' AND payment_status != 'Credited' THEN 1 END) AS free_leads,
               count(CASE WHEN charge_type = 'Charged' AND payment_status != 'Credited' THEN 1 END) AS charged_leads
          FROM lead_billing_records""")
    owed = _row(db, "SELECT coalesce(sum(refund_due_paise), 0) AS total FROM payment_adjustments "
                    "WHERE refunded_at IS NULL AND refund_due_paise > 0")
    return {"verified": verified["total"], "verified_count": verified["n"], "refunded": refunded["total"],
            "net": verified["total"] - refunded["total"], "refunds_owed": owed["total"], **totals,
            "outstanding": totals["unpaid"] + totals["pending"]}
