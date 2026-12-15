"""Enquiry journey: form -> OTP -> review and consent -> confirmation.

Which enquiry a visitor may see is decided only by the token in their signed session cookie;
no URL or form field can select another one.
"""
import secrets
from datetime import timedelta

from flask import (Blueprint, current_app, g, redirect, render_template, request, session, url_for)
from sqlalchemy.orm import Session

from website.app.security import client_hash
from website.app.services import consent as consent_rules, enquiries, i18n, images, otp, validation
from website.app.services import catalog
from website.app.services.catalog import OTHER, PROPERTY_TYPES

bp = Blueprint("enquiry", __name__, url_prefix="/enquiry")


def get_db(write: bool = False) -> Session:
    """The request's session. `write` takes the write lock from the first statement, for GET pages
    that record something (a provider opening a lead)."""
    if "db" not in g:
        g.db = Session(current_app.extensions["engine"])
        if write or request.method not in ("GET", "HEAD"):
            g.db.connection(execution_options={"immediate": True})
    return g.db


def settings():
    return current_app.config["SETTINGS"]


def current_enquiry():
    return enquiries.find_by_token(get_db(), session.get("form_token"))


def new_token() -> str:
    session["form_token"] = secrets.token_urlsafe(24)
    session.permanent = True
    return session["form_token"]


def render_form(values, errors, enquiry, status=200):
    today = validation.today()
    return render_template(
        "enquiry.html", values=values, errors=errors, catalog=catalog.configured(get_db()),
        other=OTHER, property_types=PROPERTY_TYPES, form_token=session["form_token"],
        saved_images=enquiry.images if enquiry else [], min_date=today.isoformat(),
        max_date=(today + timedelta(days=validation.MAX_DAYS_AHEAD)).isoformat()), status


@bp.get("")
def form():
    enquiry = current_enquiry()
    if not session.get("form_token") or (enquiry and enquiry.status == "submitted"):
        new_token()
        enquiry = None
    values = {}
    if enquiry:
        values = {key: getattr(enquiry, key, "") for key in validation.FIELDS if key != "location_other"}
        values["mobile_number"] = enquiry.mobile_number.removeprefix("+91")
        if enquiry.location_is_other:
            values["location"], values["location_other"] = OTHER, enquiry.location
    service = request.args.get("service")
    if service in catalog.configured(get_db())["work_types"] and service != values.get("service_category"):
        values.update(service_category=service, work_type="")
    return render_form(values, {}, enquiry)


@bp.post("")
def save():
    token = session.get("form_token")
    submitted_token = request.form.get("form_token", "")
    if not token or not secrets.compare_digest(submitted_token.encode(), token.encode()):
        # An old tab or expired session: keep what was typed under a fresh token.
        new_token()
        return render_form(request.form, {"form": "error.expired_form"}, None, 400)
    # Validate and re-encode photos before opening the database: the write lock blocks others.
    values, errors = validation.validate_enquiry(request.form, catalog.configured(get_db()))
    processed = []
    try:
        processed = images.process(request.files.getlist("images"))
    except images.ImageError as error:
        errors["images"] = error.key
    enquiry = current_enquiry()
    if enquiry and enquiry.status == "submitted":
        return redirect(url_for("enquiry.done"), code=303)
    if errors:
        return render_form(request.form, errors, enquiry, 422)

    db = get_db()
    if not enquiries.allow_save(db, client_hash()):
        return render_form(request.form, {"form": "error.too_many_saves"}, enquiry, 429)
    try:
        enquiries.save_draft(db, settings(), token, values, processed,
                             request.form.get("remove_images") == "yes",
                             i18n.current_language(), session.get("attribution", {}))
    except images.ImageError as error:
        return render_form(request.form, {"images": error.key}, current_enquiry(), 507)
    enquiries.purge_stale(current_app.extensions["engine"], settings())
    return redirect(url_for("enquiry.verify"), code=303)


def render_verify(enquiry, message=None, status=200):
    db, sender = get_db(), current_app.extensions["otp_sender"]
    row = otp.latest(db, enquiry)
    active = bool(row and not row.verified_at and row.expires_at > enquiries.utcnow()
                  and row.attempts < otp.MAX_ATTEMPTS)
    dev_code = sender.codes.get(row.id) if active and getattr(sender, "development", False) else None
    return render_template(
        "verify.html", mobile="******" + enquiry.mobile_number[-4:], active=active,
        cooldown=otp.cooldown_left(db, enquiry.mobile_number), dev_code=dev_code,
        message=message), status


def open_draft():
    enquiry = current_enquiry()
    if enquiry is None:
        return None, redirect(url_for("enquiry.form"), code=303)
    if enquiry.status == "submitted":
        return None, redirect(url_for("enquiry.done"), code=303)
    return enquiry, None


@bp.get("/verify")
def verify():
    enquiry, elsewhere = open_draft()
    if elsewhere:
        return elsewhere
    if otp.is_verified(get_db(), enquiry):
        return redirect(url_for("enquiry.consent"))
    return render_verify(enquiry)


@bp.post("/otp/send")
def send():
    enquiry, elsewhere = open_draft()
    if elsewhere:
        return elsewhere
    try:
        otp.send_code(get_db(), current_app.extensions["otp_sender"], enquiry, client_hash(),
                      settings().otp_daily_limit)
    except otp.OtpError as error:
        return render_verify(enquiry, (error.key, error.values), 429)
    return redirect(url_for("enquiry.verify"), code=303)


@bp.post("/otp/verify")
def check():
    enquiry, elsewhere = open_draft()
    if elsewhere:
        return elsewhere
    try:
        otp.verify_code(get_db(), enquiry, request.form.get("code", "")[:12])
    except otp.OtpError as error:
        return render_verify(enquiry, (error.key, error.values), 422)
    return redirect(url_for("enquiry.consent"), code=303)


def consent_text(lang: str) -> str:
    return i18n.translate("consent.text", lang, brand=settings().brand_name)


@bp.route("/consent", methods=["GET", "POST"])
def consent():
    enquiry = current_enquiry()
    if request.method == "POST":
        token = request.form.get("form_token", "")
        # A resubmitted or stale review page must never submit a different draft.
        if enquiry is None or token != enquiry.submission_token:
            return redirect(url_for("enquiry.form"), code=303)
    if enquiry is None:
        return redirect(url_for("enquiry.form"))
    if enquiry.status == "submitted":
        return redirect(url_for("enquiry.done"), code=303)
    if not otp.is_verified(get_db(), enquiry):
        return redirect(url_for("enquiry.verify"), code=303)
    lang, error_key, earlier = i18n.current_language(), None, None
    if request.method == "POST":
        # The language field records exactly which wording was on screen.
        shown = request.form.get("consent_language")
        shown = shown if shown in i18n.LANGUAGES else lang
        if request.form.get("consent_version") != enquiries.CONSENT_VERSION:
            error_key = "error.consent"
        elif not settings().development and consent_rules.problem(
                consent_text(shown), enquiries.CONSENT_VERSION, shown):
            # Never record a consent with placeholder wording on a live site.
            current_app.logger.error("Consent wording is not valid; submission refused")
            error_key = "error.generic"
        else:
            try:
                enquiries.submit(get_db(), enquiry, request.form.get("consent") == "yes",
                                 consent_text(shown), shown,
                                 allow_repeat=request.form.get("confirm_new") == "yes")
                return redirect(url_for("enquiry.done"), code=303)
            except enquiries.SubmitError as error:
                error_key, earlier = error.key, error.reference
    return render_template("consent.html", enquiry=enquiry, error_key=error_key, earlier=earlier,
                           consent_text=consent_text(lang),
                           consent_version=enquiries.CONSENT_VERSION), 422 if error_key else 200


@bp.get("/done")
def done():
    enquiry = current_enquiry()
    if enquiry is None or enquiry.status != "submitted":
        return redirect(url_for("enquiry.form"))
    return render_template("done.html", reference=enquiry.reference_number)
