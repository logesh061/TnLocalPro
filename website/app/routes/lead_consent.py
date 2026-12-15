"""The customer's private page: may this provider contact you?

The link in the message is the only credential (an HMAC of the reservation, not guessable). The page
names the provider and the service, never any other customer or provider detail.
"""
from flask import Blueprint, abort, current_app, render_template, request

from sqlalchemy import text

from website.app.routes.enquiry import get_db, settings
from website.app.security import client_hash
from website.app.services import distribution, i18n

bp = Blueprint("lead_consent", __name__, url_prefix="/lead-consent")


@bp.before_request
def prepare():
    get_db(write=True)


def _load(token):
    db = get_db()
    consent = distribution.consent_for_token(db, settings().secret_key, token)
    if consent is None:
        abort(404)
    distribution.settle(db, consent["distribution_id"])  # An overdue reservation expires now.
    facts = db.execute(text("SELECT language FROM customer_enquiries WHERE id = :e"),
                       {"e": consent["enquiry_id"]}).scalar_one()
    consent = distribution.consent_for_token(db, settings().secret_key, token)
    return db, consent, distribution.lead_summary(db, consent["enquiry_id"]), facts


def _page(consent, info, language, result=None, status=200):
    lang = language if language in i18n.LANGUAGES else "en"
    words = lambda key, **values: i18n.translate(key, lang, **values)  # noqa: E731
    state = result or ("open" if consent["outcome"] is None else {
        "Approved": "approved", "Declined": "declined", "Declined and Stopped": "stopped"}.get(consent["outcome"], "expired"))
    return render_template("lead_consent.html", state=state, provider=consent["provider_name"], info=info,
                           service=words(f"service.{info['service_category']}"), reference=info["reference_number"],
                           lang=lang, t=lambda key, **v: i18n.translate(key, lang, **v)), status


@bp.get("/<token>")
def show(token):
    db, consent, info, language = _load(token)
    db.commit()
    return _page(consent, info, language)


@bp.post("/<token>")
def answer(token):
    db, consent, info, language = _load(token)
    lang = language if language in i18n.LANGUAGES else "en"
    decision = request.form.get("decision", "")
    if decision not in ("approve", "decline", "stop"):
        db.commit()
        return _page(consent, info, language, status=400)
    wording = i18n.translate("lead.consent.text", lang, brand=settings().brand_name, provider=consent["provider_name"],
                             service=i18n.translate(f"service.{info['service_category']}", lang), reference=info["reference_number"])
    try:
        result = distribution.decide(db, consent["id"], decision, ip_hash=client_hash(), wording=wording, language=lang)
        db.commit()
    except distribution.LeadError:
        db.rollback()
        current_app.logger.error("Lead consent answer failed")
        return _page(consent, info, language, result="error", status=500)
    return _page(consent, info, language, result=result)
