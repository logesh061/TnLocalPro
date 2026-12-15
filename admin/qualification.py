"""Customer enquiry verification and qualification.

A submitted enquiry has already passed a mobile OTP and recorded consent. It becomes Qualified
only after a person has contacted the customer and every rule below holds:

  * the mobile number is recorded as OTP verified (a fact read from the record)
  * the consent on record is the approved wording with a real brand, not withdrawn (read from
    the record: an admin can withdraw a consent the customer withdrew, but can never create one)
  * five checklist items are confirmed, each with written evidence (genuine need, supported
    service, supported location, project details collected, willing to talk to a painter)
  * project details are reviewed, and the customer's latest decision on a call is "confirmed"
  * no possible duplicate is left unreviewed (or each was reviewed as a different job)

The database repeats these rules in a trigger on the status table (migration 0005), so a bug
here cannot qualify an enquiry. If a fact later stops holding, the Qualified status is withdrawn
with a history entry. Nothing is sent to providers or customers from here.
"""
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select, text

from admin.errors import RuleError
from admin.models import (STATUS_LABELS, ConsentEvent, DuplicateReview, EnquiryCheck,
                          EnquiryContact, EnquiryEvent, EnquiryProject, StatusChange, Workflow)
from website.app.models import Enquiry, utcnow
from website.app.services import consent as consent_rules
from website.app.services.catalog import PROPERTY_TYPES
from website.app.services.validation import IST, clean_text

CHECKS = (
    ("genuine", "Customer genuinely requires house-painting services"),
    ("service", "Service is supported by TnLocalPro"),
    ("location", "Customer's location is within the supported service area"),
    ("project", "Project details have been collected"),
    ("willing", "Customer is willing to discuss the requirement with a painter"),
)
CONTACT_METHODS = ("Phone call", "WhatsApp message", "SMS", "Other")
CONTACT_OUTCOMES = ("Customer confirmed requirement", "Customer not interested",
                    "Customer requested callback", "Customer unavailable", "Invalid number",
                    "Customer cancelled requirement")
CONFIRMED = "Customer confirmed requirement"
DECISIVE = (CONFIRMED, "Customer not interested", "Customer cancelled requirement")
PAINTING_TYPES = ("Interior", "Exterior", "Both")
WORK_KINDS = ("New painting", "Repainting")
QUALIFY_FROM = ("New", "Contacted", "Unable to Reach", "On Hold")
CLOSED_TO_EDITS = ("Rejected", "Closed")


def label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def key(value) -> str:
    return re.sub(r"[\W_]+", "", (value or "").casefold())


def log(db, enquiry, kind: str, summary: str, admin, previous=None, new=None, reason=None) -> None:
    db.add(EnquiryEvent(enquiry_id=enquiry.id, kind=kind, summary=summary, previous_value=previous,
                        new_value=new, reason=reason, admin_id=admin.id))


def current_status(db, enquiry) -> str:
    row = db.get(Workflow, enquiry.id)
    return row.status if row else "New"


def _open(db, enquiry) -> None:
    status = current_status(db, enquiry)
    if status in CLOSED_TO_EDITS:
        raise RuleError(f"This enquiry is {status}. Reopen it before recording anything else.")


# ---- facts read from records --------------------------------------------------------------

def contacts(db, enquiry) -> list[EnquiryContact]:
    return list(db.scalars(select(EnquiryContact).where(EnquiryContact.enquiry_id == enquiry.id)
                           .order_by(EnquiryContact.attempted_at.desc(), EnquiryContact.id.desc())))


def latest_decisive(db, enquiry) -> EnquiryContact | None:
    return db.scalar(select(EnquiryContact).where(
        EnquiryContact.enquiry_id == enquiry.id, EnquiryContact.outcome.in_(DECISIVE))
        .order_by(EnquiryContact.id.desc()).limit(1))


def project_of(db, enquiry) -> EnquiryProject | None:
    return db.get(EnquiryProject, enquiry.id)


def checks_of(db, enquiry) -> dict:
    return {row.item: row for row in db.scalars(select(EnquiryCheck).where(
        EnquiryCheck.enquiry_id == enquiry.id))}


def consent_problem(db, enquiry) -> str | None:
    """Why the consent on record cannot cover sharing details with a painter, or None."""
    consent = enquiry.consent
    if enquiry.status != "submitted" or consent is None:
        return "No consent to share details is recorded for this enquiry."
    if problem := consent_rules.problem(consent.consent_text, consent.consent_version, consent.language):
        return problem
    if consent.source != "website_form":
        return "The consent was not given by the customer through the website form."
    withdrawn = db.scalar(select(ConsentEvent).where(
        ConsentEvent.enquiry_id == enquiry.id, ConsentEvent.event == "Withdrawn").limit(1))
    if withdrawn:
        return "The customer has withdrawn their consent to share details."
    return None


def active_places(db) -> list[tuple[str, str, set]]:
    """(district, location, configured PIN codes) for every active place in an active district."""
    found = []
    for ident, district, name in db.execute(text(
            "SELECT l.id, d.name, l.name FROM locations l JOIN districts d ON d.id = l.district_id "
            "WHERE l.active = 1 AND d.active = 1 ORDER BY d.name, l.name")):
        pins = {p for p, in db.execute(text("SELECT pincode FROM location_pincodes WHERE location_id = :i"),
                                       {"i": ident})}
        found.append((district, name, pins))
    return found


def location_of(enquiry, project) -> str:
    return (project.confirmed_locality if project and project.confirmed_locality else enquiry.location)


def in_service_area(db, enquiry, project) -> bool:
    """The place is an active, configured one in an active district, and where PIN codes are
    configured for it the PIN is one of them. Read from the database: no code change to add one."""
    here = key(location_of(enquiry, project))
    pin = (project.confirmed_pincode if project and project.confirmed_pincode else enquiry.pincode)
    for district, name, pins in active_places(db):
        if district == enquiry.district and here and key(name) in here:
            return not pins or pin in pins
    return False


def area_text(db) -> str:
    by_district = {}
    for district, name, _ in active_places(db):
        by_district.setdefault(district, []).append(name)
    parts = []
    for district, names in by_district.items():
        shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
        parts.append(f"{district}: {shown}")
    return "; ".join(parts) or "no area is switched on"


def service_active(db, code: str) -> bool:
    return bool(db.scalar(text("SELECT active FROM services WHERE code = :c"), {"c": code}))


def pair_decision(db, one: int, other: int):
    """The latest review of this pair from either side (the pair is one question, not two)."""
    return db.scalar(select(DuplicateReview).where(
        ((DuplicateReview.enquiry_id == one) & (DuplicateReview.duplicate_of_id == other))
        | ((DuplicateReview.enquiry_id == other) & (DuplicateReview.duplicate_of_id == one)))
        .order_by(DuplicateReview.id.desc()).limit(1))


def duplicates(db, enquiry) -> dict:
    """Look-alikes on either side of this enquiry, each with the latest decision on the pair."""
    def side(sql):
        ids = db.execute(text(sql), {"id": enquiry.id}).scalars().all()
        return [(db.get(Enquiry, ident), current_status(db, db.get(Enquiry, ident)),
                 pair_decision(db, enquiry.id, ident)) for ident in ids]
    earlier = side("SELECT earlier_id FROM enquiry_possible_duplicates WHERE enquiry_id = :id ORDER BY earlier_id")
    later = side("SELECT enquiry_id FROM enquiry_possible_duplicates WHERE earlier_id = :id ORDER BY enquiry_id")
    reviews = list(db.scalars(select(DuplicateReview).where(
        (DuplicateReview.enquiry_id == enquiry.id) | (DuplicateReview.duplicate_of_id == enquiry.id))
        .order_by(DuplicateReview.id.desc())))
    return {"earlier": earlier, "later": later, "reviews": reviews}


def unresolved_duplicates(db, enquiry) -> list:
    """Look-alikes, on either side, whose latest decision is not 'Different job'."""
    found = duplicates(db, enquiry)
    return [(other, review) for other, _, review in found["earlier"] + found["later"]
            if not review or review.decision != "Different job"]


# ---- the rules ----------------------------------------------------------------------------

def check_support(db, enquiry, item: str) -> str | None:
    """Why this checklist item cannot be confirmed right now, or None."""
    project = project_of(db, enquiry)
    if item in ("genuine", "willing"):
        decisive = latest_decisive(db, enquiry)
        if not decisive or decisive.outcome != CONFIRMED:
            return ("Record a contact attempt in which the customer confirmed the requirement "
                    "(and has not since cancelled).")
    if item == "service" and not service_active(db, enquiry.service_category):
        return f'"{enquiry.service_category}" is not a service TnLocalPro currently offers.'
    if item == "location" and not in_service_area(db, enquiry, project):
        return f'"{location_of(enquiry, project)}" is outside the supported area: {area_text(db)}.'
    if item == "project" and (missing := project_missing(enquiry, project)):
        return missing
    return None


# Service-specific project facts. The common rules (OTP, consent, contact, location, duplicate
# review) apply to every service; a service only adds what its own project details must hold.
SERVICE_PROJECT_FIELDS = {"painting": (("painting_type", "painting type"), ("work_kind", "new painting or repainting"))}


def project_missing(enquiry, project) -> str | None:
    if not (project and project.reviewed_at):
        return "Record and review the project details first."
    for column, label_ in SERVICE_PROJECT_FIELDS.get(enquiry.service_category, ()):
        if not getattr(project, column):
            return f"Record and review the project details first (the {label_})."
    return None


def qualification_problems(db, enquiry) -> list[str]:
    """Everything still stopping this enquiry from being Qualified. Empty means it can be."""
    problems = []
    if enquiry.status != "submitted":
        return ["The enquiry has not been submitted."]
    if enquiry.otp_verified_at is None:
        problems.append("The customer's mobile number is not recorded as OTP verified.")
    if problem := consent_problem(db, enquiry):
        problems.append(problem)
    done = {item for item, row in checks_of(db, enquiry).items() if row.done}
    for item, text_ in CHECKS:
        if item not in done:
            problems.append(f'Checklist: "{text_}" is not confirmed.')
        elif support := check_support(db, enquiry, item):
            problems.append(f'Checklist: "{text_}" no longer holds. {support}')
    decisive = latest_decisive(db, enquiry)
    if not decisive:
        problems.append("The customer has not been contacted and confirmed the requirement.")
    elif decisive.outcome != CONFIRMED:
        problems.append(f"The customer's latest answer was: {decisive.outcome.lower()}.")
    for other, review in unresolved_duplicates(db, enquiry):
        if review:  # Reviewed as the same job: neither may be qualified as a separate job.
            problems.append(f"Reviewed as the same job as {other.reference_number}. Reject one of the two; "
                            "they cannot both be qualified.")
        else:
            problems.append(f"Possible duplicate of {other.reference_number}: review the pair as a different "
                            "job (with a reason), or reject one of them.")
    return problems


# ---- status -------------------------------------------------------------------------------

def apply_status(db, enquiry, new: str, admin, reason: str = "", *, kind: str = "status") -> bool:
    """Write a status change with its history. Qualified is refused unless every rule holds."""
    previous = current_status(db, enquiry)
    if previous == new:
        return False
    if new == "Qualified" and (problems := qualification_problems(db, enquiry)):
        raise RuleError("Cannot qualify yet. " + " ".join(problems))
    row = db.get(Workflow, enquiry.id)
    if row is None:
        row = Workflow(enquiry_id=enquiry.id, status=new)
        db.add(row)
    row.status, row.reason = new, reason or None
    row.qualified_by, row.qualified_at = (admin.id, utcnow()) if new == "Qualified" else (None, None)
    db.add(StatusChange(enquiry_id=enquiry.id, previous_status=previous, new_status=new,
                        admin_id=admin.id))
    log(db, enquiry, kind, f"Status: {label(previous)} → {label(new)}", admin, previous, new, reason or None)
    db.flush()
    if previous == "Qualified" and new not in ("Qualified", "Assigned", "In Progress"):
        from admin import leads  # Phase 4: a lead that stopped qualifying is taken back from providers.
        leads.left_qualified(db, enquiry, admin, reason or "")
    return True


def reconcile(db, enquiry, admin, cause: str) -> None:
    """Withdraw Qualified if a fact behind it no longer holds."""
    if current_status(db, enquiry) != "Qualified":
        return
    if problems := qualification_problems(db, enquiry):
        apply_status(db, enquiry, "Contacted", admin, f"Qualification withdrawn ({cause}): {problems[0]}",
                     kind="qualification")


def qualify(db, enquiry, form, admin) -> None:
    status = current_status(db, enquiry)
    if status == "Qualified":
        raise RuleError("This enquiry is already Qualified.")
    if status not in QUALIFY_FROM:
        raise RuleError(f"A {label(status)} enquiry cannot be qualified"
                        + (". Reopen it first." if status == "Rejected" else "."))
    if problems := qualification_problems(db, enquiry):
        raise RuleError("Cannot qualify yet. " + " ".join(problems))
    if form.get("confirm_qualify") != "yes":
        raise RuleError("Tick the box to confirm you have spoken to the customer and checked everything.")
    note = clean_text(form.get("note", ""))[:500]
    apply_status(db, enquiry, "Qualified", admin, note, kind="qualification")
    from admin import leads  # Phase 4: a Qualified enquiry is offered to every matching provider.
    leads.after_qualify(db, enquiry, admin)


# ---- checklist ----------------------------------------------------------------------------

def save_checks(db, enquiry, form, admin) -> None:
    _open(db, enquiry)
    existing = checks_of(db, enquiry)
    labels = dict(CHECKS)
    changes = []
    for item, text_ in CHECKS:
        wanted = form.get(f"check_{item}") == "yes"
        evidence = clean_text(form.get(f"evidence_{item}", ""))
        row = existing.get(item)
        was = bool(row and row.done)
        if len(evidence) > 500:
            raise RuleError(f'Evidence for "{text_}" is limited to 500 characters.')
        if wanted:
            if problem := check_support(db, enquiry, item):
                raise RuleError(f'"{text_}": {problem}')
            if len(evidence) < 5:
                raise RuleError(f'"{text_}": write how you confirmed it (at least 5 characters). '
                                "Do not tick an item you have not actually checked.")
            if was and row.evidence == evidence:
                continue
            if row is None:
                row = EnquiryCheck(enquiry_id=enquiry.id, item=item, done=True)
                db.add(row)
            row.done, row.evidence, row.checked_by, row.checked_at = True, evidence, admin.id, utcnow()
            changes.append((f"Confirmed: {labels[item]}" if not was else f"Evidence updated: {labels[item]}",
                            "Not confirmed" if not was else "Confirmed", "Confirmed", evidence))
        elif was:
            row.done, row.checked_by, row.checked_at = False, admin.id, utcnow()
            changes.append((f"Unconfirmed: {labels[item]}", "Confirmed", "Not confirmed", None))
    db.flush()
    for summary, previous, new, evidence in changes:
        log(db, enquiry, "check", summary, admin, previous, new, evidence)
    reconcile(db, enquiry, admin, "the checklist changed")
    db.flush()


def _withdraw_unsupported(db, enquiry, admin, why: str) -> None:
    """Un-confirm any ticked item the record no longer supports."""
    labels = dict(CHECKS)
    for item, row in checks_of(db, enquiry).items():
        if row.done and (problem := check_support(db, enquiry, item)):
            row.done, row.checked_by, row.checked_at = False, admin.id, utcnow()
            log(db, enquiry, "check", f"Unconfirmed: {labels[item]} ({why})", admin,
                "Confirmed", "Not confirmed", problem)
    db.flush()


# ---- project details ----------------------------------------------------------------------

def _int(raw: str, label_: str, low: int, high: int) -> int | None:
    raw = clean_text(raw).replace(",", "")
    if not raw:
        return None
    if not raw.isascii() or not raw.isdigit() or not low <= int(raw) <= high:
        raise RuleError(f"{label_} must be a whole number from {low} to {high}, or left empty.")
    return int(raw)


def save_project(db, enquiry, form, admin) -> None:
    _open(db, enquiry)
    painting = form.get("painting_type", "")
    kind = form.get("work_kind", "")
    prop = form.get("property_type", "")
    if painting not in ("", *PAINTING_TYPES):
        raise RuleError("Choose Interior, Exterior or Both.")
    if kind not in ("", *WORK_KINDS):
        raise RuleError("Choose New painting or Repainting.")
    if prop not in ("", *PROPERTY_TYPES):
        raise RuleError("Choose the property type from the list.")
    size = _int(form.get("approx_size_sqft", ""), "Approximate size", 50, 1_000_000)
    rooms = _int(form.get("rooms", ""), "Number of rooms", 1, 100)
    floors = _int(form.get("floors", ""), "Number of floors", 1, 50)
    locality = clean_text(form.get("confirmed_locality", ""))
    pincode = clean_text(form.get("confirmed_pincode", ""))
    extra = clean_text(form.get("additional_requirements", ""), multiline=True)
    if len(locality) > 120 or len(extra) > 1000:
        raise RuleError("A field is too long.")
    if pincode and not re.fullmatch(r"[1-9][0-9]{5}", pincode):
        raise RuleError("PIN code must be 6 digits, or empty.")
    start = clean_text(form.get("expected_start", ""))
    start_on = None
    if start:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
                raise ValueError
            start_on = date.fromisoformat(start)
        except ValueError:
            raise RuleError("Expected start date must be a date.") from None
        today = datetime.now(IST).date()
        if not today - timedelta(days=30) <= start_on <= today + timedelta(days=365):
            raise RuleError("Expected start date is out of range.")
    fields = {"painting_type": painting or None, "work_kind": kind or None, "property_type": prop or None,
              "approx_size_sqft": size, "rooms": rooms, "floors": floors, "expected_start": start_on,
              "confirmed_locality": locality or None, "confirmed_pincode": pincode or None,
              "additional_requirements": extra or None}
    row = project_of(db, enquiry)
    before = {name: getattr(row, name) for name in fields} if row else {name: None for name in fields}
    if row is None:
        row = EnquiryProject(enquiry_id=enquiry.id)
        db.add(row)
    for name, value in fields.items():
        setattr(row, name, value)
    needed = SERVICE_PROJECT_FIELDS.get(enquiry.service_category)
    # A service's own required facts must be present; a service with none just needs the property type.
    complete = all(fields[column] for column, _ in needed) if needed else bool(prop)
    was_complete = bool(row.reviewed_at)
    row.reviewed_by, row.reviewed_at = (admin.id, utcnow()) if complete else (None, None)
    changed = [name.replace("_", " ") for name in fields if before[name] != fields[name]]
    db.flush()
    if changed or complete != was_complete:
        log(db, enquiry, "project", "Project details " + ("reviewed" if complete else "saved (incomplete)")
            + (": " + ", ".join(changed) if changed else ""), admin)
    stale = checks_of(db, enquiry).get("project")
    if changed and stale and stale.done:
        stale.done, stale.checked_by, stale.checked_at = False, admin.id, utcnow()
        log(db, enquiry, "check", f"Unconfirmed: {dict(CHECKS)['project']} (the details changed)", admin,
            "Confirmed", "Not confirmed")
    _withdraw_unsupported(db, enquiry, admin, "the project details changed")
    reconcile(db, enquiry, admin, "the project details changed")
    db.flush()


# ---- contact attempts and follow-up -------------------------------------------------------

def _moment(raw: str) -> datetime:
    raw = clean_text(raw)
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
            raise ValueError
        local = datetime.fromisoformat(raw.replace(" ", "T")).replace(tzinfo=IST)
    except ValueError:
        raise RuleError("Enter the date and time of the contact attempt.") from None
    moment = local.astimezone(timezone.utc).replace(tzinfo=None)
    if moment > utcnow() + timedelta(minutes=5):
        raise RuleError("The contact attempt cannot be in the future.")
    if moment < utcnow() - timedelta(days=120):
        raise RuleError("The contact attempt is more than 120 days ago.")
    return moment


def _follow_up(raw: str, required: bool = False) -> date | None:
    raw = clean_text(raw)
    if not raw:
        if required:
            raise RuleError("Set the next follow-up date.")
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            raise ValueError
        value = date.fromisoformat(raw)
    except ValueError:
        raise RuleError("Follow-up date must be a date.") from None
    today = datetime.now(IST).date()
    if not today <= value <= today + timedelta(days=180):
        raise RuleError("The follow-up date must be from today to 180 days ahead.")
    return value


def _set_follow_up(db, enquiry, value, admin, why: str) -> None:
    row = db.get(Workflow, enquiry.id)
    if row is None:
        row = Workflow(enquiry_id=enquiry.id, status="New")
        db.add(row)
    previous = row.follow_up_on
    if previous == value:
        return
    row.follow_up_on = value
    log(db, enquiry, "follow_up", ("Follow-up set for " + value.strftime("%d %b %Y")) if value
        else "Follow-up cleared", admin, previous.isoformat() if previous else None,
        value.isoformat() if value else None, why)


def record_contact(db, enquiry, form, admin) -> None:
    _open(db, enquiry)
    method, outcome = form.get("method", ""), form.get("outcome", "")
    if method not in CONTACT_METHODS or outcome not in CONTACT_OUTCOMES:
        raise RuleError("Choose the contact method and the outcome.")
    attempted = _moment(form.get("attempted_at", ""))
    notes = clean_text(form.get("notes", ""), multiline=True)
    if len(notes) > 1000:
        raise RuleError("Notes are limited to 1000 characters.")
    if outcome == CONFIRMED and len(notes) < 5:
        raise RuleError("Write what the customer confirmed (at least 5 characters).")
    follow_up = _follow_up(form.get("next_follow_up_on", ""), required=outcome == "Customer requested callback")
    db.add(EnquiryContact(enquiry_id=enquiry.id, attempted_at=attempted, method=method, outcome=outcome,
                          notes=notes or None, next_follow_up_on=follow_up, recorded_by=admin.id))
    db.flush()
    log(db, enquiry, "contact", f"Contact attempt ({method}): {outcome}", admin, None, outcome, notes or None)
    status = current_status(db, enquiry)
    if status == "New":
        apply_status(db, enquiry, "Contacted", admin, "First contact attempt recorded", kind="system")
    elif status in ("Unable to Reach", "On Hold") and outcome in (CONFIRMED, "Customer requested callback"):
        apply_status(db, enquiry, "Contacted", admin, f"Customer reached: {outcome.lower()}", kind="system")
    if follow_up:
        _set_follow_up(db, enquiry, follow_up, admin, f"After contact: {outcome}")
    reconcile(db, enquiry, admin, "a contact attempt was recorded")
    db.flush()


def set_follow_up(db, enquiry, form, admin) -> None:
    _open(db, enquiry)
    _set_follow_up(db, enquiry, _follow_up(form.get("follow_up_on", "")), admin,
                   clean_text(form.get("reason", ""))[:300] or None)
    db.flush()


# ---- duplicates and consent ---------------------------------------------------------------

def review_duplicate(db, enquiry, form, admin) -> None:
    _open(db, enquiry)
    both = duplicates(db, enquiry)
    found = {other.reference_number: other for other, _, _ in both["earlier"] + both["later"]}
    other = found.get(form.get("duplicate_of", ""))
    decision = form.get("decision", "")
    reason = clean_text(form.get("reason", ""))
    if other is None:
        raise RuleError("That enquiry is not a possible duplicate of this one.")
    if decision not in ("Different job", "Same job"):
        raise RuleError("Choose whether this is a different job or the same job.")
    if not 10 <= len(reason) <= 500:
        raise RuleError("Write why (10-500 characters): for a different job, how the customer confirmed it.")
    db.add(DuplicateReview(enquiry_id=enquiry.id, duplicate_of_id=other.id, decision=decision,
                           reason=reason, reviewed_by=admin.id))
    db.flush()
    log(db, enquiry, "duplicate", f"Reviewed against {other.reference_number}: {decision}", admin,
        None, decision, reason)
    for each in (enquiry, other):  # The pair is one question: the decision applies to both.
        reconcile(db, each, admin, "a duplicate review was recorded")
    db.flush()


def withdraw_consent(db, enquiry, form, admin) -> None:
    """Record that the customer withdrew consent. There is no way to record consent being given."""
    if enquiry.consent is None:
        raise RuleError("No consent is recorded for this enquiry.")
    reason = clean_text(form.get("reason", ""))
    if form.get("customer_withdrew") != "yes":
        raise RuleError("Tick the box to confirm the customer told you they withdraw consent.")
    if not 10 <= len(reason) <= 500:
        raise RuleError("Write how and when the customer withdrew consent (10-500 characters).")
    if db.scalar(select(func.count()).select_from(ConsentEvent).where(
            ConsentEvent.enquiry_id == enquiry.id, ConsentEvent.event == "Withdrawn")):
        raise RuleError("Consent is already recorded as withdrawn.")
    db.add(ConsentEvent(enquiry_id=enquiry.id, consent_id=enquiry.consent.id, event="Withdrawn",
                        reason=reason, recorded_by=admin.id))
    db.flush()
    log(db, enquiry, "consent", "Customer withdrew consent to share their details", admin,
        "Consent given", "Consent withdrawn", reason)
    reconcile(db, enquiry, admin, "consent was withdrawn")
    db.flush()
