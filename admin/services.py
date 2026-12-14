"""Enquiry, provider and assignment rules. Every write runs inside a write transaction."""
import re

from sqlalchemy import func, or_, select

from admin.models import (AGREEMENT_STATES, CONTACT_STATUSES, ENQUIRY_STATUSES, AgreementChange,
                          Assignment, Note, Provider, StatusChange, Workflow)
from website.app.models import Enquiry, utcnow
from website.app.services.validation import clean_text, normalize_mobile

PAGE_SIZE = 25
# Consent wordings that permit sharing details with a matched service provider.
SHARING_CONSENT_VERSIONS = {"2026-12-v1"}
status_column = func.coalesce(Workflow.status, "New")


class RuleError(Exception):
    pass


def enquiries_query():
    """Only submitted enquiries: drafts are unverified and carry no consent."""
    return (select(Enquiry, status_column.label("status"))
            .outerjoin(Workflow, Workflow.enquiry_id == Enquiry.id)
            .where(Enquiry.status == "submitted"))


def search(db, filters: dict, page: int):
    query = enquiries_query()
    if filters.get("status") in ENQUIRY_STATUSES:
        query = query.where(status_column == filters["status"])
    if filters.get("district"):
        query = query.where(Enquiry.district == filters["district"])
    if filters.get("service"):
        query = query.where(Enquiry.service_category == filters["service"])
    if term := clean_text(filters.get("q", ""))[:80]:
        matches = [Enquiry.reference_number.icontains(term, autoescape=True),
                   Enquiry.full_name.icontains(term, autoescape=True)]
        digits = re.sub(r"[\s\-+()]", "", term)
        if digits.isdigit() and len(digits) >= 4:
            matches.append(Enquiry.mobile_number.contains(digits.lstrip("0"), autoescape=True))
        query = query.where(or_(*matches))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), pages)
    rows = db.execute(query.order_by(Enquiry.submitted_at.desc(), Enquiry.id.desc())
                      .limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)).all()
    return rows, total, page, pages


def counts(db) -> dict:
    query = (select(status_column, func.count()).select_from(Enquiry)
             .outerjoin(Workflow, Workflow.enquiry_id == Enquiry.id)
             .where(Enquiry.status == "submitted").group_by(status_column))
    found = dict(db.execute(query).all())
    return {name: found.get(name, 0) for name in ENQUIRY_STATUSES}


def status_of(db, enquiry) -> str:
    row = db.get(Workflow, enquiry.id)
    return row.status if row else "New"


def set_status(db, enquiry, new: str, admin) -> bool:
    if new not in ENQUIRY_STATUSES:
        raise RuleError("Choose a status from the list.")
    previous = status_of(db, enquiry)
    if previous == new:
        return False
    row = db.get(Workflow, enquiry.id)
    if row:
        row.status = new
    else:
        db.add(Workflow(enquiry_id=enquiry.id, status=new))
    db.add(StatusChange(enquiry_id=enquiry.id, previous_status=previous, new_status=new,
                        admin_id=admin.id))
    return True


def add_note(db, enquiry, body: str, admin) -> None:
    body = clean_text(body, multiline=True)
    if not 1 <= len(body) <= 2000:
        raise RuleError("A note needs 1 to 2000 characters.")
    db.add(Note(enquiry_id=enquiry.id, admin_id=admin.id, body=body))


def save_provider(db, provider: Provider | None, form, catalog: dict, admin) -> Provider:
    name = clean_text(form.get("name", ""))
    mobile = normalize_mobile(form.get("mobile_number", ""))
    district = form.get("district", "")
    locality = clean_text(form.get("locality", ""))
    pincode = clean_text(form.get("pincode", ""))
    services = set(form.getlist("services"))
    state = form.get("agreement_state", "")
    contact = form.get("contact_status", "")
    notes = clean_text(form.get("notes", ""), multiline=True)
    evidence = clean_text(form.get("evidence", ""))
    if not 2 <= len(name) <= 120:
        raise RuleError("Enter the provider or business name (2-120 characters).")
    if not mobile:
        raise RuleError("Enter a valid 10-digit Indian mobile number.")
    if district not in catalog["districts"]:
        raise RuleError("Choose a district.")
    if len(locality) > 120 or len(notes) > 2000 or len(evidence) > 500:
        raise RuleError("A field is too long.")
    if pincode and not re.fullmatch(r"[1-9][0-9]{5}", pincode):
        raise RuleError("PIN code must be 6 digits, or empty.")
    if not services or services - {"painting", "plumbing"}:
        raise RuleError("Choose at least one service.")
    if state not in AGREEMENT_STATES or contact not in CONTACT_STATUSES:
        raise RuleError("Choose the contact status and agreement state.")
    own = provider.id if provider else None
    if db.scalar(select(Provider.id).where(Provider.mobile_number == mobile, Provider.id != (own or 0))):
        raise RuleError("Another provider already has this mobile number.")

    previous = provider.agreement_state if provider else None
    # A new mobile number may be a different person: their agreement must be recorded again.
    renewed = provider is not None and provider.mobile_number != mobile
    needs_proof = state == "Approved" and (previous != "Approved" or renewed)
    if needs_proof and (form.get("agreement_confirmed") != "yes" or len(evidence) < 10):
        raise RuleError("To approve, tick the confirmation and record how and when the provider "
                        "agreed (at least 10 characters).")
    if provider is None:
        provider = Provider()
        db.add(provider)
    provider.name, provider.mobile_number, provider.district = name, mobile, district
    provider.locality, provider.pincode = locality or None, pincode or None
    provider.does_painting, provider.does_plumbing = "painting" in services, "plumbing" in services
    provider.contact_status, provider.agreement_state = contact, state
    provider.notes = notes or None
    db.flush()
    if previous != state or needs_proof:
        db.add(AgreementChange(provider_id=provider.id, previous_state=previous, new_state=state,
                               evidence=evidence or None, admin_id=admin.id))
    return provider


def consent_problem(enquiry) -> str | None:
    consent = enquiry.consent
    if enquiry.status != "submitted" or consent is None:
        return "No consent to share details is recorded for this enquiry."
    if consent.consent_version not in SHARING_CONSENT_VERSIONS:
        return (f"The recorded consent ({consent.consent_version}) is not known to cover sharing "
                "details with a service provider.")
    return None


def key(value) -> str:
    return re.sub(r"[\W_]+", "", (value or "").casefold())


def area_warning(enquiry, provider) -> str | None:
    """Same district is required elsewhere; this flags a possible locality mismatch."""
    if provider.pincode and provider.pincode == enquiry.pincode:
        return None
    if provider.locality and key(provider.locality) == key(enquiry.location):
        return None
    if provider.locality or provider.pincode:
        return "Different locality and PIN code."
    return "Provider has no locality or PIN recorded."


def assignment_problems(enquiry, provider) -> list[str]:
    problems = []
    if problem := consent_problem(enquiry):
        problems.append(problem)
    if provider.agreement_state != "Approved":
        problems.append(f"The provider is not approved (state: {provider.agreement_state}).")
    if not provider.offers(enquiry.service_category):
        problems.append(f"The provider does not offer {enquiry.service_category}.")
    if provider.district != enquiry.district:
        problems.append("The provider is in a different district.")
    return problems


def active_assignment(db, enquiry) -> Assignment | None:
    return db.scalar(select(Assignment).where(
        Assignment.enquiry_id == enquiry.id, Assignment.status == "Active"))


def assign(db, enquiry, provider, form, admin) -> None:
    if problems := assignment_problems(enquiry, provider):
        raise RuleError(" ".join(problems))
    if area_warning(enquiry, provider) and form.get("confirm_area") != "yes":
        raise RuleError("The locality does not match. Tick the box confirming this provider "
                        "serves the customer's area.")
    notes = clean_text(form.get("notes", ""), multiline=True)
    if len(notes) > 1000:
        raise RuleError("Assignment notes are limited to 1000 characters.")
    current = active_assignment(db, enquiry)
    if current:
        if current.provider_id == provider.id:
            raise RuleError("This provider is already assigned.")
        reason = clean_text(form.get("reason", ""))
        if form.get("confirm_reassign") != "yes" or not 5 <= len(reason) <= 500:
            raise RuleError("To reassign, tick the reassignment confirmation and give a reason "
                            "(5-500 characters).")
        _end(current, "Replaced", reason, admin)
        db.flush()  # Free the one-active slot before inserting.
    db.add(Assignment(enquiry_id=enquiry.id, provider_id=provider.id, consent_id=enquiry.consent.id,
                      notes=notes or None, assigned_by=admin.id))
    set_status(db, enquiry, "Assigned", admin)


def cancel_assignment(db, enquiry, reason: str, admin) -> None:
    current = active_assignment(db, enquiry)
    reason = clean_text(reason)
    if not current:
        raise RuleError("There is no active assignment.")
    if not 5 <= len(reason) <= 500:
        raise RuleError("Give a reason (5-500 characters).")
    _end(current, "Cancelled", reason, admin)


def _end(assignment, status, reason, admin):
    assignment.status, assignment.end_reason = status, reason
    assignment.ended_by, assignment.ended_at = admin.id, utcnow()
