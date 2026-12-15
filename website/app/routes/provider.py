"""Provider portal: sign in, see offered leads, claim one, see contact details once the customer agrees.

Every lead URL carries the provider's own recipient id, and every query also requires that the
recipient belongs to the signed-in provider (distribution._recipient), so another provider's id
is a plain 404. The customer's name and number are returned only by distribution.view_lead, and
only for the provider holding the Active assignment the customer's approval created.
"""
import time

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from website.app.models import RateEvent, utcnow
from website.app.routes.enquiry import get_db, settings
from website.app.security import client_hash, keyed_hash
from website.app.services import billing, distribution, images, provider_access

bp = Blueprint("provider", __name__, url_prefix="/provider")
SESSION_SECONDS = 8 * 3600
FAILURE_WINDOW_MINUTES = 15
MAX_FAILURES_PER_ADDRESS, MAX_FAILURES_PER_NUMBER = 10, 5


@bp.before_request
def prepare():
    get_db(write=True)  # First statement takes the write lock: opening a lead records that it was seen.
    g.provider = None
    data = session.get("provider")
    if isinstance(data, dict) and request.endpoint != "provider.login":
        fresh = time.time() - float(data.get("at", 0)) < SESSION_SECONDS
        g.provider = provider_access.session_provider(get_db(), int(data.get("id", 0)), int(data.get("gen", 0))) if fresh else None
        if g.provider is None:
            session.pop("provider", None)
    if g.provider is None and request.endpoint not in ("provider.login", "provider.logout"):
        return redirect(url_for("provider.login"), code=303)  # Default deny, including unknown lead ids.
    return None


def _signed_in():
    return g.provider


def _too_many(db, key: str, limit: int) -> bool:
    from datetime import timedelta
    from sqlalchemy import func
    since = utcnow() - timedelta(minutes=FAILURE_WINDOW_MINUTES)
    return db.scalar(select(func.count()).select_from(RateEvent).where(
        RateEvent.key_hash == key, RateEvent.created_at > since)) >= limit


@bp.route("/login", methods=["GET", "POST"])
def login():
    db = get_db()
    if request.method == "GET":
        return render_template("provider_login.html", error=None)
    number = provider_access.normalize_mobile(request.form.get("mobile", "")) or "invalid"
    by_address, by_number = client_hash(), keyed_hash("provider-login", number)
    if _too_many(db, "pa:" + by_address, MAX_FAILURES_PER_ADDRESS) or _too_many(db, "pn:" + by_number, MAX_FAILURES_PER_NUMBER):
        return render_template("provider_login.html", error="Too many attempts. Wait 15 minutes and try again."), 429
    found = provider_access.authenticate(db, request.form.get("mobile", ""), request.form.get("key", ""))
    if found is None:
        db.add(RateEvent(key_hash="pa:" + by_address))
        db.add(RateEvent(key_hash="pn:" + by_number))
        db.commit()
        return render_template("provider_login.html", error="That mobile number and key do not match."), 400
    db.commit()
    session.clear()  # A fresh session: nothing from before sign-in carries over.
    session["provider"] = {"id": found["id"], "gen": found["generation"], "at": time.time()}
    session.permanent = False
    return redirect(url_for("provider.leads"), code=303)


@bp.post("/logout")
def logout():
    session.pop("provider", None)
    return redirect(url_for("provider.login"), code=303)


@bp.get("")
def leads():
    provider = _signed_in()
    db = get_db()
    return render_template("provider_leads.html", provider=provider, leads=distribution.provider_leads(db, provider["id"]),
                           reminder=billing.reminder(db, provider["id"]))


def _back(rid):
    return redirect(url_for("provider.lead", rid=rid), code=303)


@bp.get("/leads/<int:rid>")
def lead(rid):
    provider = _signed_in()
    db = get_db()
    try:
        found = distribution.view_lead(db, provider["id"], rid)
    except distribution.LeadNotFound:
        abort(404)
    db.commit()
    return render_template("provider_lead.html", provider=provider, rid=rid, **found)


def _act(action, rid, success):
    from flask import flash
    provider = _signed_in()
    db = get_db()
    try:
        result = action(db, provider["id"], rid)
        db.commit()
        flash(success(result), "ok")
    except distribution.LeadNotFound:
        db.rollback()
        abort(404)
    except distribution.LeadError as error:
        db.rollback()
        flash(str(error), "error")
    return _back(rid)


@bp.post("/leads/<int:rid>/claim")
def claim(rid):
    cfg = settings()

    def do(db, provider_id, recipient_id):
        return distribution.claim(db, provider_id, recipient_id, reminder_minutes=cfg.lead_reminder_minutes,
                                  expiry_minutes=cfg.lead_expiry_minutes)
    return _act(do, rid, lambda result: {
        "won": "You claimed this lead. We have asked the customer for permission to share their details with you. "
               "You will see them here once the customer agrees.",
        "lost": "Already claimed by another provider.",
        "unavailable": "This lead is no longer available.",
        "restricted": "Claiming is paused on your account. See Billing for why, or contact us.",
        "terms": "Your free leads are used up. Accept the billing terms on your Billing page before claiming more leads."}[result])


@bp.post("/leads/<int:rid>/reject")
def reject(rid):
    return _act(distribution.provider_reject, rid, lambda result: "You declined this lead."
                if result == "declined" else "You released this lead. It has been offered to the next provider.")


@bp.post("/leads/<int:rid>/contacted")
def contacted(rid):
    return _act(distribution.mark_contacted, rid, lambda _r: "Recorded that you contacted the customer.")


# ---- billing (Phase 5) ------------------------------------------------------------------------
# Every query below is scoped to the signed-in provider's id taken from the session, never from the
# request: another provider's record, payment or proof is a 404, the same as one that does not exist.

def _billing_back():
    return redirect(url_for("provider.billing_page"), code=303)


@bp.get("/billing")
def billing_page():
    provider = _signed_in()
    return render_template("provider_billing.html", provider=provider, reasons=billing.DISPUTE_REASONS,
                           **billing.dashboard(get_db(), provider["id"]), upi_link=billing.upi_link)


@bp.post("/billing/accept-terms")
def billing_accept_terms():
    provider = _signed_in()
    db = get_db()
    try:
        if request.form.get("agree") != "yes":
            raise billing.BillingError("Tick the box to say you agree to the terms.")
        billing.accept_terms(db, provider["id"], request.form.get("price_paise", ""), request.form.get("free_leads", ""), client_hash())
        db.commit()
        flash("Thank you. You have accepted the billing terms.", "ok")
    except billing.BillingError as error:
        db.rollback()
        flash(str(error), "error")
    return _billing_back()


@bp.post("/billing/pay")
def billing_pay():
    provider = _signed_in()
    db = get_db()
    ids = []
    for raw in request.form.getlist("record")[:billing.MAX_RECORDS_PER_PAYMENT + 1]:
        if not (raw.isascii() and raw.isdigit() and len(raw) < 12):
            abort(400)
        ids.append(int(raw))
    try:
        proof = None
        upload = request.files.get("proof")
        if upload and upload.filename:
            try:
                proof = images.process([upload])[0]
            except images.ImageError:
                raise billing.BillingError("The proof must be a JPEG, PNG or WEBP picture under 5 MB.") from None
        sub = billing.submit_payment(db, provider["id"], ids, request.form.get("utr", ""), request.form.get("paid_on", ""),
                                     request.form.get("note", ""), proof)
        db.commit()
        flash(f"Payment {sub['reference']} was sent for checking. It shows as Paid once we have confirmed it.", "ok")
    except billing.BillingNotFound:
        db.rollback()
        abort(404)
    except billing.BillingError as error:
        db.rollback()
        flash(str(error), "error")
    except IntegrityError:  # A duplicate reference lost a race, or a database rule refused the change.
        db.rollback()
        flash("That payment could not be recorded. Check the transaction reference was not already submitted.", "error")
    return _billing_back()


@bp.get("/billing/records/<int:bid>")
def billing_record(bid):
    provider = _signed_in()
    db = get_db()
    try:
        record = billing.owned_record(db, provider["id"], bid)
    except billing.BillingNotFound:
        abort(404)
    dispute = billing._dates(distribution._row(
        db, "SELECT reason, details, status, raised_at, decided_at, decision_note FROM billing_disputes WHERE billing_id = :b", b=bid))
    recipient = distribution._row(db, "SELECT id FROM lead_recipients WHERE distribution_id = :d AND provider_id = :p",
                                  d=record["distribution_id"], p=provider["id"])
    return render_template("provider_billing_record.html", provider=provider, r=record, dispute=dispute,
                           recipient_id=recipient["id"] if recipient else None, reasons=billing.DISPUTE_REASONS,
                           events=billing.record_events(db, bid, for_provider=True), cfg=billing.get_settings(db),
                           upi_link=billing.upi_link)


@bp.post("/billing/records/<int:bid>/dispute")
def billing_dispute(bid):
    provider = _signed_in()
    db = get_db()
    try:
        billing.raise_dispute(db, provider["id"], bid, request.form.get("reason", ""), request.form.get("details", ""))
        db.commit()
        flash("Your dispute was sent. We will review it and tell you the decision here.", "ok")
    except billing.BillingNotFound:
        db.rollback()
        abort(404)
    except billing.BillingError as error:
        db.rollback()
        flash(str(error), "error")
    return redirect(url_for("provider.billing_record", bid=bid), code=303)


@bp.get("/billing/proof/<int:sid>")
def billing_proof(sid):
    provider = _signed_in()
    try:
        found = billing.proof_of(get_db(), sid, provider["id"])
    except billing.BillingNotFound:
        abort(404)
    if found is None:
        abort(404)
    data, mime = found
    return Response(data, mimetype=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                                  "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'; img-src 'self'"})
