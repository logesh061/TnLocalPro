"""Admin side of billing (Phase 5): billing summaries, payment verification, disputes and restrictions.

The rules live in website.app.services.billing (shared with the provider portal). This module adds the
admin's views and turns the service's refusals into the admin's RuleError.

Only an admin can verify or reject a payment, record one, decide a dispute, adjust a free-lead
allowance, restrict or restore claiming, change prices or UPI details. A provider has no route to any of
these. Revenue is verified payments less refunds returned; invoiced (billed) amounts are never revenue.
"""
from datetime import datetime

from sqlalchemy import text

from admin.errors import RuleError
from website.app.services import billing, distribution

PAGE = 25
PAYMENT_STATUSES = ("Pending Verification", "Verified", "Rejected")
DISPUTE_STATUSES = ("Open", "Approved", "Rejected")


def _wrap(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except billing.BillingError as error:
        raise RuleError(str(error)) from None


def _rows(db, query: str, **params) -> list[dict]:
    return billing._dates_all(distribution._rows(db, query, **params))


def _page(page: int, total: int) -> tuple[int, int]:
    pages = max(1, (total + PAGE - 1) // PAGE)
    return min(max(1, page), pages), pages


def clean_date(value: str) -> str:
    try:
        return datetime.fromisoformat((value or "").strip()).date().isoformat() if value else ""
    except ValueError:
        return ""


def overview(db, start: str, end: str) -> dict:
    waiting = distribution._row(db, "SELECT count(*) AS n, coalesce(sum(amount_paise), 0) AS paise FROM payment_submissions "
                                    "WHERE status = 'Pending Verification'")
    return {"revenue": billing.revenue(db, start or None, end or None), "waiting": waiting,
            "disputes": distribution._row(db, "SELECT count(*) AS n FROM billing_disputes WHERE status = 'Open'")["n"],
            "restricted": distribution._row(db, "SELECT count(*) AS n FROM provider_billing_accounts WHERE claim_restricted = 1")["n"],
            "settings": billing.get_settings(db), "flags": billing.review_flags(db)}


def provider_rows(db, query: str = "") -> list[dict]:
    default = billing.get_settings(db)["free_leads"]
    rows = _rows(db, """
        SELECT p.id, p.name, p.onboarding_status, coalesce(a.free_allowance, :default) AS allowance,
               coalesce(a.claim_restricted, 0) AS restricted,
               count(CASE WHEN b.payment_status != 'Credited' THEN 1 END) AS valid_leads,
               count(CASE WHEN b.charge_type = 'Free' AND b.payment_status != 'Credited' THEN 1 END) AS free_used,
               count(CASE WHEN b.charge_type = 'Charged' AND b.payment_status != 'Credited' THEN 1 END) AS billable,
               coalesce(sum(CASE WHEN b.charge_type = 'Charged' AND b.payment_status != 'Credited' THEN b.amount_paise END), 0) AS billed,
               coalesce(sum(CASE WHEN b.payment_status = 'Paid' THEN b.amount_paise END), 0) AS paid,
               coalesce(sum(CASE WHEN b.payment_status = 'Unpaid' THEN b.amount_paise END), 0) AS unpaid,
               coalesce(sum(CASE WHEN b.payment_status = 'Pending Verification' THEN b.amount_paise END), 0) AS pending,
               (SELECT count(*) FROM billing_skipped k WHERE k.provider_id = p.id AND k.billing_id IS NULL) AS uncharged
          FROM providers p LEFT JOIN provider_billing_accounts a ON a.provider_id = p.id
          LEFT JOIN lead_billing_records b ON b.provider_id = p.id
         WHERE (p.onboarding_status = 'Approved' OR b.id IS NOT NULL OR a.provider_id IS NOT NULL)
           AND (:q = '' OR p.name LIKE '%' || :q || '%' ESCAPE '\\')
         GROUP BY p.id ORDER BY (coalesce(sum(CASE WHEN b.payment_status = 'Unpaid' THEN b.amount_paise END), 0)
                                 + coalesce(sum(CASE WHEN b.payment_status = 'Pending Verification' THEN b.amount_paise END), 0)) DESC, p.name""",
                 default=default, q=query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")[:60])
    for row in rows:
        row["terms_ok"] = billing.terms_accepted(db, row["id"])
    return rows


def record_listing(db, filters: dict, page: int):
    where, params = ["1 = 1"], {}
    if filters.get("provider"):
        where.append("b.provider_id = :provider"); params["provider"] = int(filters["provider"])
    if filters.get("status") in billing.STATUSES:
        where.append("b.payment_status = :status"); params["status"] = filters["status"]
    lo, hi = billing.ist_bounds(filters.get("date_from"), filters.get("date_to"))
    if lo:
        where.append("b.billed_at >= :lo"); params["lo"] = lo
    if hi:
        where.append("b.billed_at < :hi"); params["hi"] = hi
    clause = " AND ".join(where)
    total = distribution._row(db, f"SELECT count(*) AS n FROM lead_billing_records b WHERE {clause}", **params)["n"]
    page, pages = _page(page, total)
    rows = _rows(db, f"""
        SELECT b.id, b.reference, b.sequence_no, b.charge_type, b.amount_paise, b.payment_status, b.billed_at, p.id AS provider_id,
               p.name AS provider_name, e.reference_number AS enquiry_reference,
               (SELECT x.status FROM billing_disputes x WHERE x.billing_id = b.id) AS dispute_status
          FROM lead_billing_records b JOIN providers p ON p.id = b.provider_id JOIN customer_enquiries e ON e.id = b.enquiry_id
         WHERE {clause} ORDER BY b.id DESC LIMIT {PAGE} OFFSET {(page - 1) * PAGE}""", **params)
    return rows, total, page, pages


def record_detail(db, reference: str) -> dict | None:
    rec = distribution._row(db, """
        SELECT b.*, p.name AS provider_name, e.reference_number AS enquiry_reference
          FROM lead_billing_records b JOIN providers p ON p.id = b.provider_id JOIN customer_enquiries e ON e.id = b.enquiry_id
         WHERE b.reference = :r""", r=reference)
    if rec is None:
        return None
    rec = billing._dates(rec)
    return {"r": rec, "events": billing.record_events(db, rec["id"], for_provider=False),
            "payments": _rows(db, """
                SELECT s.id, s.reference, s.utr, s.status, s.amount_paise, s.submitted_at, s.reject_reason FROM payment_submissions s
                  JOIN payment_submission_items i ON i.submission_id = s.id WHERE i.billing_id = :b ORDER BY s.id""", b=rec["id"]),
            "dispute": _rows(db, "SELECT d.*, a.username AS decided_by_name FROM billing_disputes d LEFT JOIN admin_users a "
                                 "ON a.id = d.decided_by WHERE d.billing_id = :b", b=rec["id"]),
            "adjustment": _rows(db, "SELECT * FROM payment_adjustments WHERE billing_id = :b", b=rec["id"])}


def payment_listing(db, status: str, page: int):
    where, params = ("WHERE s.status = :s", {"s": status}) if status in PAYMENT_STATUSES else ("", {})
    total = distribution._row(db, f"SELECT count(*) AS n FROM payment_submissions s {where}", **params)["n"]
    page, pages = _page(page, total)
    rows = _rows(db, f"""
        SELECT s.id, s.reference, s.source, s.utr, s.amount_paise, s.paid_on, s.note, s.status, s.submitted_at, s.reviewed_at,
               s.reject_reason, s.verified_paid_on, (s.proof_image IS NOT NULL) AS has_proof, p.id AS provider_id, p.name AS provider_name,
               u.username AS reviewer
          FROM payment_submissions s JOIN providers p ON p.id = s.provider_id LEFT JOIN admin_users u ON u.id = s.reviewed_by
          {where} ORDER BY CASE s.status WHEN 'Pending Verification' THEN 0 ELSE 1 END, s.id DESC
         LIMIT {PAGE} OFFSET {(page - 1) * PAGE}""", **params)
    for row in rows:
        row["items"] = _rows(db, "SELECT b.reference, b.sequence_no, i.amount_paise FROM payment_submission_items i "
                                 "JOIN lead_billing_records b ON b.id = i.billing_id WHERE i.submission_id = :s ORDER BY b.sequence_no",
                             s=row["id"])
    return rows, total, page, pages


def dispute_listing(db, status: str, page: int):
    where, params = ("WHERE d.status = :s", {"s": status}) if status in DISPUTE_STATUSES else ("", {})
    total = distribution._row(db, f"SELECT count(*) AS n FROM billing_disputes d {where}", **params)["n"]
    page, pages = _page(page, total)
    rows = _rows(db, f"""
        SELECT d.id, d.reason, d.details, d.status, d.raised_at, d.decided_at, d.decision_note, p.id AS provider_id, p.name AS provider_name,
               b.reference AS billing_reference, b.charge_type, b.amount_paise, b.payment_status, e.reference_number AS enquiry_reference,
               u.username AS decided_by_name, a.id AS adjustment_id, a.refund_due_paise, a.refunded_at, a.refund_reference
          FROM billing_disputes d JOIN providers p ON p.id = d.provider_id JOIN lead_billing_records b ON b.id = d.billing_id
          JOIN customer_enquiries e ON e.id = b.enquiry_id LEFT JOIN admin_users u ON u.id = d.decided_by
          LEFT JOIN payment_adjustments a ON a.dispute_id = d.id
          {where} ORDER BY CASE d.status WHEN 'Open' THEN 0 ELSE 1 END, d.id DESC LIMIT {PAGE} OFFSET {(page - 1) * PAGE}""", **params)
    return rows, total, page, pages


def provider_detail(db, provider_id: int) -> dict | None:
    provider = distribution._row(db, "SELECT id, name, onboarding_status, is_active FROM providers WHERE id = :p", p=provider_id)
    if provider is None:
        return None
    account = billing._dates(distribution._row(
        db, "SELECT a.*, u.username AS restricted_by_name FROM provider_billing_accounts a LEFT JOIN admin_users u "
            "ON u.id = a.restricted_by WHERE a.provider_id = :p", p=provider_id))
    cfg = billing.get_settings(db)
    return {"p": provider, "summary": billing.summary(db, provider_id), "account": account, "cfg": cfg, "terms": billing.terms_status(db, provider_id), "flags": billing.review_flags(db, provider_id),
            "records": billing.records(db, provider_id), "submissions": billing.provider_submissions(db, provider_id),
            "unpaid": [r for r in billing.records(db, provider_id) if r["payment_status"] == "Unpaid"],
            "adjustments": _rows(db, "SELECT a.*, b.reference AS billing_reference FROM payment_adjustments a JOIN lead_billing_records b "
                                     "ON b.id = a.billing_id WHERE b.provider_id = :p ORDER BY a.id DESC", p=provider_id),
            "skipped": _rows(db, "SELECT k.reason, k.decided_at, e.reference_number AS enquiry_reference, a.assigned_at FROM billing_skipped k "
                                 "JOIN enquiry_assignments a ON a.id = k.assignment_id JOIN customer_enquiries e ON e.id = a.enquiry_id "
                                 "WHERE k.provider_id = :p ORDER BY k.assignment_id", p=provider_id),
            "acceptances": _rows(db, "SELECT price_paise, free_leads, accepted_at, source FROM billing_terms_acceptances "
                                     "WHERE provider_id = :p ORDER BY id DESC", p=provider_id),
            "events": _rows(db, "SELECT e.kind, e.summary, e.created_at, e.actor, u.username AS admin_name FROM billing_events e "
                                "LEFT JOIN admin_users u ON u.id = e.admin_id WHERE e.provider_id = :p ORDER BY e.id DESC LIMIT 100",
                            p=provider_id)}


# ---- changes (each raises RuleError for a refusal; the caller commits) ----------------------------------

def save_settings(db, form, admin) -> None:
    _wrap(billing.update_settings, db, admin.id, price=form.get("price", ""), free_leads=form.get("free_leads", ""),
          upi_id=form.get("upi_id", ""), upi_payee=form.get("upi_payee", ""), upi_note=form.get("upi_note", ""),
          reminder_days=form.get("reminder_days", ""), reason=form.get("reason", ""))


def verify(db, submission_id: int, form, admin) -> None:
    _wrap(billing.verify_payment, db, submission_id, admin.id, form.get("received", ""), form.get("paid_on", ""))


def reject(db, submission_id: int, form, admin) -> None:
    _wrap(billing.reject_payment, db, submission_id, admin.id, form.get("reason", ""))


def record_payment(db, provider_id: int, form, admin) -> None:
    ids = []
    for raw in form.getlist("record"):
        if not (raw.isascii() and raw.isdigit() and len(raw) < 12):
            raise RuleError("Choose the leads this payment covers.")
        ids.append(int(raw))
    _wrap(billing.record_payment, db, provider_id, ids, form.get("utr", ""), form.get("paid_on", ""), admin.id)


def decide_dispute(db, dispute_id: int, form, admin) -> None:
    decision = form.get("decision", "")
    if decision not in ("approve", "reject"):
        raise RuleError("Choose approve or reject.")
    _wrap(billing.decide_dispute, db, dispute_id, admin.id, decision == "approve", form.get("note", ""))


def refund(db, adjustment_id: int, form, admin) -> None:
    _wrap(billing.record_refund, db, adjustment_id, admin.id, form.get("reference", ""))


def restrict(db, provider_id: int, form, admin, restricted: bool) -> None:
    _wrap(billing.set_restriction, db, provider_id, admin.id, restricted, form.get("reason", ""))


def allowance(db, provider_id: int, form, admin) -> None:
    _wrap(billing.set_allowance, db, provider_id, admin.id, form.get("allowance", ""), form.get("reason", ""))


def proof(db, submission_id: int):
    return _wrap(billing.proof_of, db, submission_id)
