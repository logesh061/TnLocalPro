"""Admin side of lead distribution (Phase 4): what was offered, to whom, who claimed it, what the
customer answered, and what is overdue. The rules themselves live in
website.app.services.distribution, shared with the provider portal and the customer page.

Admins can start, restart or withdraw a distribution and issue provider portal keys. They cannot
claim for a provider or answer for a customer: there is no function for either here.
"""
import logging

from sqlalchemy import text

from admin.errors import RuleError
from website.app.services import distribution, provider_access
from website.app.services.validation import clean_text

log = logging.getLogger("admin.leads")
PAGE = 25
STATES = ("Open", "Reserved", "Delivered", "Awaiting Provider", "Stopped", "Withdrawn")


def _convert(row: dict) -> dict:
    return {key: (distribution.parse(value) if key.endswith("_at") or key in ("expires_at",) else value)
            for key, value in row.items()}


def _all(db, query: str, **params) -> list[dict]:
    return [_convert(row) for row in distribution._rows(db, query, **params)]


def overview(db) -> dict:
    counts = {state: 0 for state in STATES}
    counts.update({row["state"]: row["n"] for row in distribution._rows(
        db, "SELECT state, count(*) AS n FROM lead_distributions GROUP BY state")})
    return counts


def health(db, sender_configured: bool = True) -> dict:
    """Is the background worker running, and is anything waiting to be sent?"""
    beat = distribution._row(db, "SELECT last_run_at FROM lead_scheduler WHERE id = 1")
    pending = distribution._rows(db, "SELECT to_kind, count(*) AS n FROM outbox_messages WHERE status = 'Pending' GROUP BY to_kind")
    return {"last_run": distribution.parse(beat["last_run_at"]) if beat else None,
            "pending": {row["to_kind"]: row["n"] for row in pending},
            "failed": distribution._row(db, "SELECT count(*) AS n FROM outbox_messages WHERE status = 'Failed'")["n"],
            "unstarted": distribution._row(db, """
                SELECT count(*) AS n FROM enquiry_workflow w WHERE w.status = 'Qualified'
                   AND NOT EXISTS (SELECT 1 FROM lead_distributions d WHERE d.enquiry_id = w.enquiry_id)""")["n"]}


def listing(db, state: str, page: int):
    where, params = ("WHERE d.state = :s", {"s": state}) if state in STATES else ("", {})
    total = distribution._row(db, f"SELECT count(*) AS n FROM lead_distributions d {where}", **params)["n"]
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = min(max(1, page), pages)
    rows = _all(db, f"""
        SELECT d.id, d.state, d.round, d.updated_at, d.claimed_at, e.reference_number, e.service_category, e.district,
               e.location, p.name AS provider_name,
               (SELECT count(*) FROM lead_recipients r WHERE r.distribution_id = d.id) AS recipients,
               (SELECT count(*) FROM lead_recipients r WHERE r.distribution_id = d.id AND r.status IN ('Notified', 'Viewed')) AS waiting
          FROM lead_distributions d JOIN customer_enquiries e ON e.id = d.enquiry_id
          LEFT JOIN providers p ON p.id = d.reserved_provider_id {where}
         ORDER BY d.updated_at DESC, d.id DESC LIMIT :l OFFSET :o""", l=PAGE, o=(page - 1) * PAGE, **params)
    return rows, total, page, pages


def detail(db, enquiry) -> dict:
    """Everything for one enquiry's distribution. No customer contact details."""
    dist = distribution.distribution_of(db, enquiry.id)
    out = {"dist": _convert(dist) if dist else None, "recipients": [], "consents": [], "events": [], "messages": [],
           "matching": [], "facts": distribution.enquiry_facts(db, enquiry.id)}
    out["problem"] = distribution.distribution_problem(out["facts"])
    out["matching"] = distribution.eligible_providers(db, out["facts"]) if out["facts"] else []
    if dist:
        out["recipients"] = _all(db, """
            SELECT r.*, p.name AS provider_name FROM lead_recipients r JOIN providers p ON p.id = r.provider_id
             WHERE r.distribution_id = :d ORDER BY r.id""", d=dist["id"])
        out["consents"] = _all(db, """
            SELECT c.id, c.provider_id, c.requested_at, c.reminder_due_at, c.reminder_sent_at, c.expires_at, c.outcome,
                   c.decided_at, p.name AS provider_name
              FROM lead_consents c JOIN providers p ON p.id = c.provider_id WHERE c.distribution_id = :d ORDER BY c.id""", d=dist["id"])
        out["events"] = _all(db, """
            SELECT v.id, v.kind, v.actor, v.summary, v.created_at, p.name AS provider_name, a.username AS admin_name
              FROM lead_events v LEFT JOIN providers p ON p.id = v.provider_id LEFT JOIN admin_users a ON a.id = v.admin_id
             WHERE v.distribution_id = :d ORDER BY v.id""", d=dist["id"])
        out["messages"] = _all(db, """
            SELECT m.id, m.kind, m.to_kind, m.status, m.attempts, m.error, m.created_at, m.sent_at, p.name AS provider_name
              FROM outbox_messages m LEFT JOIN providers p ON p.id = m.provider_id WHERE m.distribution_id = :d ORDER BY m.id""", d=dist["id"])
    return out


def _wrap(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except distribution.LeadError as error:
        raise RuleError(str(error)) from None


def start(db, enquiry, form, admin) -> None:
    reason = clean_text(form.get("reason", ""))
    existing = distribution.distribution_of(db, enquiry.id)
    restart = bool(existing and existing["state"] not in ("Open", "Awaiting Provider"))
    if restart and not 5 <= len(reason) <= 300:
        raise RuleError("Give a reason for starting again (5-300 characters).")
    if existing and existing["state"] == "Open":
        raise RuleError("This lead is already open to providers.")
    _wrap(distribution.start, db, enquiry.id, admin_id=admin.id, restart=restart or bool(existing), reason=reason)


def withdraw(db, enquiry, form, admin) -> None:
    reason = clean_text(form.get("reason", ""))
    if not 5 <= len(reason) <= 300:
        raise RuleError("Give a reason (5-300 characters).")
    if not distribution.withdraw(db, enquiry.id, reason, admin_id=admin.id):
        raise RuleError("There is no open lead to withdraw.")


def after_qualify(db, enquiry, admin) -> None:
    """Qualifying offers the lead to every matching provider. A failure here never undoes the
    qualification: the admin sees the lead as not started and can start it by hand."""
    try:
        with db.begin_nested():
            distribution.start(db, enquiry.id, admin_id=None)
    except distribution.LeadError as error:
        log.warning("Lead not started for enquiry %s: %s", enquiry.id, error)
    except Exception as error:  # noqa: BLE001
        log.error("Lead distribution failed to start: %s", type(error).__name__)


def left_qualified(db, enquiry, admin, reason: str) -> None:
    distribution.withdraw(db, enquiry.id, f"The enquiry is no longer Qualified. {reason}"[:300], admin_id=admin.id)


def before_manual_assign(db, enquiry, admin) -> None:
    """A manual assignment replaces an open broadcast, but never takes a lead a provider is holding
    while the customer decides: that needs the distribution withdrawn first, on purpose."""
    current = distribution.distribution_of(db, enquiry.id)
    if current is None:
        return
    if current["state"] == "Reserved":
        raise RuleError("A provider has claimed this lead and the customer is being asked for permission. "
                        "Withdraw the lead distribution first if you really want to assign someone else.")
    if current["state"] in ("Open", "Awaiting Provider"):
        distribution.withdraw(db, enquiry.id, "An admin assigned a provider by hand.", admin_id=admin.id)


def issue_key(db, provider, admin) -> str:
    from admin.models import ProviderEvent
    if provider.onboarding_status != "Approved" or not provider.is_active:
        raise RuleError("Only an Approved, active provider can be given portal access.")
    key = provider_access.issue_key(db, provider.id, admin.id)
    db.add(ProviderEvent(provider_id=provider.id, kind="access", summary="Provider portal key issued (any earlier key stopped working).", admin_id=admin.id))
    return key


def revoke_key(db, provider, admin) -> None:
    from admin.models import ProviderEvent
    if not provider_access.revoke(db, provider.id):
        raise RuleError("This provider has no active portal key.")
    db.add(ProviderEvent(provider_id=provider.id, kind="access", summary="Provider portal key revoked.", admin_id=admin.id))
