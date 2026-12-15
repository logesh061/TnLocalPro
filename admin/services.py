"""Enquiry, provider and assignment rules. Every write runs inside a write transaction."""
import re
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from admin import onboarding, qualification
from admin.errors import RuleError  # noqa: F401  (re-exported)
from admin.models import (ASSIGNABLE, ENQUIRY_STATUSES, REASON_REQUIRED, TRANSITIONS, Assignment,
                          EnquiryCheck, Note, Workflow)
from website.app.models import Enquiry, utcnow
from website.app.services import consent as consent_rules
from website.app.services.validation import IST, clean_text

PAGE_SIZE = 25
status_column = func.coalesce(Workflow.status, "New")


checks_done = (select(func.count()).where(EnquiryCheck.enquiry_id == Enquiry.id,
                                          EnquiryCheck.done.is_(True)).scalar_subquery())
VERIFICATION_FILTERS = ("none", "partial", "complete")


def enquiries_query():
    """Only submitted enquiries: drafts are unverified and carry no consent."""
    return (select(Enquiry, status_column.label("status"), checks_done.label("checks"),
                   Workflow.follow_up_on.label("follow_up"))
            .outerjoin(Workflow, Workflow.enquiry_id == Enquiry.id)
            .where(Enquiry.status == "submitted"))


def _ist_day(raw: str, plus_days: int = 0):
    """Start of an IST calendar day as the UTC time the database stores, or None."""
    try:
        day = date.fromisoformat(raw) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw or "") else None
    except ValueError:
        return None
    if day is None:
        return None
    local = datetime.combine(day, time()).replace(tzinfo=IST) + timedelta(days=plus_days)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def search(db, filters: dict, page: int):
    query = enquiries_query()
    if filters.get("status") in ENQUIRY_STATUSES:
        query = query.where(status_column == filters["status"])
    if filters.get("district"):
        query = query.where(Enquiry.district == filters["district"])
    if filters.get("service"):
        query = query.where(Enquiry.service_category == filters["service"])
    if filters.get("locality"):
        query = query.where(func.lower(Enquiry.location) == filters["locality"].lower())
    if start := _ist_day(filters.get("date_from", "")):
        query = query.where(Enquiry.submitted_at >= start)
    if end := _ist_day(filters.get("date_to", ""), 1):
        query = query.where(Enquiry.submitted_at < end)
    if filters.get("verification") == "none":
        query = query.where(checks_done == 0)
    elif filters.get("verification") == "partial":
        query = query.where(checks_done > 0, checks_done < len(qualification.CHECKS))
    elif filters.get("verification") == "complete":
        query = query.where(checks_done == len(qualification.CHECKS))
    if filters.get("otp") == "yes":
        query = query.where(Enquiry.otp_verified_at.is_not(None))
    elif filters.get("otp") == "no":
        query = query.where(Enquiry.otp_verified_at.is_(None))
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


def summary(db) -> dict:
    """Dashboard numbers. OTP verified is a fact about the record, not a status, so it is
    counted separately and can overlap every status."""
    found = counts(db)
    out = {"Total": sum(found.values()), **found}
    out["OTP verified"] = db.scalar(select(func.count()).select_from(Enquiry).where(
        Enquiry.status == "submitted", Enquiry.otp_verified_at.is_not(None)))
    return out


def localities(db) -> list[str]:
    return list(db.scalars(select(Enquiry.location).where(Enquiry.status == "submitted")
                           .distinct().order_by(Enquiry.location)))


def status_of(db, enquiry) -> str:
    row = db.get(Workflow, enquiry.id)
    return row.status if row else "New"


def next_statuses(db, enquiry) -> list[str]:
    """Statuses an admin may move this enquiry to by hand, for the status form."""
    return [new for new in TRANSITIONS[status_of(db, enquiry)]
            if not _blocked(db, enquiry, status_of(db, enquiry), new)]


def _blocked(db, enquiry, previous: str, new: str) -> str | None:
    """Why a manual move is refused, or None. An active assignment pins the status."""
    if new == "Assigned":
        return "Use Assign provider: a provider must be chosen."
    if new in ("Rejected", "Closed", "On Hold", "Unable to Reach", "Contacted", "New") \
            and previous not in ("Completed", "Rejected", "Closed") and active_assignment(db, enquiry):
        return "Cancel the provider assignment first."
    return None


def set_status(db, enquiry, new: str, admin, *, system: bool = False, reason: str = "") -> bool:
    """Move an enquiry to `new`. Manual moves must follow TRANSITIONS and give a reason where
    one is required; `system` is for assigning, cancelling and qualifying, which have their
    own checks. Qualified is never reachable by a manual move."""
    if new not in ENQUIRY_STATUSES:
        raise RuleError("Choose a status from the list.")
    previous = status_of(db, enquiry)
    if previous == new:
        return False
    reason = clean_text(reason)
    if len(reason) > 500:
        raise RuleError("The reason is limited to 500 characters.")
    if not system:
        if new == "Qualified":
            raise RuleError("An enquiry is qualified with the Qualify button, after the customer "
                            "has been contacted and every check is confirmed.")
        repair = (previous in ("Assigned", "In Progress") and new == "Contacted"
                  and not active_assignment(db, enquiry))  # Status with no provider behind it.
        if new not in TRANSITIONS[previous] and not repair:
            raise RuleError(f"A {qualification.label(previous)} enquiry cannot be moved to "
                            f"{qualification.label(new)}." + (" Use Assign provider." if new == "Assigned" else ""))
        if reason_ := _blocked(db, enquiry, previous, new):
            raise RuleError(reason_)
        if (new in REASON_REQUIRED or previous in ("Rejected", "Qualified")) and len(reason) < 5:
            raise RuleError("Give a reason (at least 5 characters).")
    return qualification.apply_status(db, enquiry, new, admin, reason)


def add_note(db, enquiry, body: str, admin) -> None:
    body = clean_text(body, multiline=True)
    if not 1 <= len(body) <= 2000:
        raise RuleError("A note needs 1 to 2000 characters.")
    db.add(Note(enquiry_id=enquiry.id, admin_id=admin.id, body=body))


def consent_problem(enquiry, db=None) -> str | None:
    """With `db`, also whether the customer has withdrawn consent."""
    if db is not None:
        return qualification.consent_problem(db, enquiry)
    consent = enquiry.consent
    if enquiry.status != "submitted" or consent is None:
        return "No consent to share details is recorded for this enquiry."
    return consent_rules.problem(consent.consent_text, consent.consent_version, consent.language)


def key(value) -> str:
    return re.sub(r"[\W_]+", "", (value or "").casefold())


def area_warning(enquiry, provider) -> str | None:
    """Covering the district is required elsewhere; this flags a possible mismatch of the exact
    place. The provider's covered places decide; without any, their base."""
    if provider.coverage:
        here = key(enquiry.location)
        covered = any(row.location_id == enquiry.location_id
                      or (row.location.district.name == enquiry.district and key(row.location.name) == here)
                      for row in provider.coverage)
        return None if covered else "Not in the provider's covered places."
    if provider.pincode and provider.pincode == enquiry.pincode:
        return None
    if provider.locality and key(provider.locality) == key(enquiry.location):
        return None
    if provider.locality or provider.pincode:
        return "Different locality and PIN code."
    return "Provider has no locality or PIN recorded."


def assignment_problems(enquiry, provider, db=None) -> list[str]:
    problems = []
    if problem := consent_problem(enquiry, db):
        problems.append(problem)
    problems.extend(onboarding.eligibility_problems(provider))
    if not provider.offers(enquiry.service_category):
        problems.append(f"The provider does not offer {enquiry.service_category}.")
    if not any(row.location.district.name == enquiry.district for row in provider.coverage):
        problems.append(f"The provider does not cover any place in {enquiry.district}.")
    return problems


def active_assignment(db, enquiry) -> Assignment | None:
    return db.scalar(select(Assignment).where(
        Assignment.enquiry_id == enquiry.id, Assignment.status == "Active"))


def enquiry_problem(db, enquiry) -> str | None:
    """Why this enquiry cannot be given to a provider whatever the provider, or None."""
    status = status_of(db, enquiry)
    if status not in ASSIGNABLE:
        return (f"The enquiry is {qualification.label(status)}, so it cannot be assigned. "
                "Only a Qualified enquiry can be.")
    # A status alone is never enough (a legacy row can say Qualified without the evidence):
    # OTP, consent, checklist, contact, project and duplicate review are checked again now.
    if problems := qualification.qualification_problems(db, enquiry):
        return "The enquiry does not currently meet the qualification rules. " + " ".join(problems)
    return None


def assign(db, enquiry, provider, form, admin) -> None:
    if problem := enquiry_problem(db, enquiry):
        raise RuleError(problem)
    if problems := assignment_problems(enquiry, provider, db):
        raise RuleError(" ".join(problems))
    if area_warning(enquiry, provider) and form.get("confirm_area") != "yes":
        raise RuleError("The locality does not match. Tick the box confirming this provider "
                        "serves the customer's area.")
    notes = clean_text(form.get("notes", ""), multiline=True)
    if len(notes) > 1000:
        raise RuleError("Assignment notes are limited to 1000 characters.")
    from admin import leads  # Phase 4: an open broadcast is replaced; a reservation must be withdrawn first.
    leads.before_manual_assign(db, enquiry, admin)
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
    try:
        db.flush()
    except IntegrityError:  # The database also refuses a second active assignment.
        raise RuleError("This enquiry was just assigned by someone else. Reload and check.") from None
    set_status(db, enquiry, "Assigned", admin, system=True)


def cancel_assignment(db, enquiry, reason: str, admin) -> None:
    current = active_assignment(db, enquiry)
    reason = clean_text(reason)
    if not current:
        raise RuleError("There is no active assignment.")
    status = status_of(db, enquiry)
    if status not in ("Assigned", "In Progress"):
        raise RuleError(f"A {status} enquiry's assignment is part of its record and cannot be cancelled.")
    if not 5 <= len(reason) <= 500:
        raise RuleError("Give a reason (5-500 characters).")
    _end(current, "Cancelled", reason, admin)
    from website.app.services import distribution
    distribution.assignment_cancelled(db, enquiry.id, current.provider_id, reason, admin_id=admin.id)
    # Back to Qualified if it still qualifies (it needs a provider again); otherwise to Contacted.
    db.flush()
    still = not qualification.qualification_problems(db, enquiry)
    set_status(db, enquiry, "Qualified" if still else "Contacted", admin, system=True,
               reason="Assignment cancelled: " + reason)


def _end(assignment, status, reason, admin):
    assignment.status, assignment.end_reason = status, reason
    assignment.ended_by, assignment.ended_at = admin.id, utcnow()
