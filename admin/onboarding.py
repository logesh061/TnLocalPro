"""Provider onboarding, verification and commercial terms.

Four facts are kept apart and each has its own record:
  * onboarding_status   where the painter is in the process (admin moves it, within rules)
  * verification        the seven-item checklist, each item with written evidence
  * terms_status        the commercial agreement, recorded only by an explicit admin entry
  * is_active           whether they may receive leads at all (a pause switch)

A provider is eligible for leads only when all four agree (see eligibility_problems). The
database repeats the key rules in triggers (migration 0004), so a bug here cannot approve
someone. Nothing is ever filled in automatically: ticking an item or accepting terms needs
the admin's explicit input and written evidence.
"""
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import selectinload

from admin.errors import RuleError
from admin.models import (CHECK_ITEMS, CONTACT_STATUSES, ONBOARDING, ONBOARDING_MOVES, TEAM_TYPES,
                          ActivityChange, Provider, ProviderAgreement, ProviderCheck, ProviderEvent,
                          Location, ProviderCoverage)
from website.app.models import utcnow
from website.app.services.validation import IST, clean_text, normalize_mobile

PAGE_SIZE = 25
PAINTING_TYPES = (("interior", "does_interior", "Interior painting"),
                  ("exterior", "does_exterior", "Exterior painting"),
                  ("new_house", "does_new_house", "New house painting"),
                  ("repainting", "does_repainting", "Repainting"))
# The pilot terms offered to painters. The admin may adjust the numbers for one provider; what
# was presented and accepted is stored with each record.
PILOT_TERMS = {
    "terms_version": "2026-12-pilot-v1",
    "pricing_model": "Pay per qualified lead",
    "free_leads": 2,
    "price_rupees": 99,
    "payment_method": "UPI, after each paid lead is received",
    "dispute_policy": ("A duplicate lead, or a lead verified as invalid, is replaced or credited "
                       "as agreed with the provider. Raise it soon after receiving the lead."),
}
NO_GUARANTEE = "No guarantee of project conversion or of the number of customer enquiries."
# Legacy agreement_state is kept in step so old records and exports still read sensibly.
LEGACY_STATE = {"Prospect": "Not Contacted", "Contacted": "Contacted", "Interested": "Interested",
                "Verification Pending": "Interested", "Verified": "Interested",
                "Terms Agreed": "Interested", "Approved": "Approved", "Rejected": "Declined"}
PROFILE_FIELDS = {
    "name": "name", "contact_person": "contact person", "mobile_number": "mobile number",
    "alternate_number": "alternate number", "business_address": "business address",
    "website": "website", "maps_url": "Google Maps link", "district": "district",
    "locality": "business locality", "pincode": "PIN code", "does_painting": "house painting",
    "does_plumbing": "plumbing", "does_interior": "interior", "does_exterior": "exterior",
    "does_new_house": "new house", "does_repainting": "repainting",
    "service_area_notes": "service area notes",
    "team_type": "team type", "accepting_projects": "accepting projects",
    "availability_notes": "availability notes", "min_project_value": "minimum project",
    "max_project_value": "maximum project", "follow_up_on": "follow-up date", "notes": "internal notes",
    "contact_status": "contact status"}


def log(db, provider, kind: str, summary: str, admin) -> None:
    db.add(ProviderEvent(provider_id=provider.id, kind=kind, summary=summary, admin_id=admin.id))


# ---- field validation ---------------------------------------------------------------------

def _letters(value: str) -> int:
    return sum(unicodedata.category(c).startswith("L") for c in value)


def _web_url(raw: str, label: str, maps: bool = False) -> str | None:
    """Only http(s) addresses, never javascript: or data: (these are shown as links)."""
    raw = clean_text(raw)
    if not raw:
        return None
    if " " in raw or len(raw) > 300:
        raise RuleError(f"{label} must be one web address of at most 300 characters.")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or "." not in host or parts.username or parts.password:
        raise RuleError(f"{label} must be a web address such as https://example.com.")
    if maps:
        ok = (host in ("maps.app.goo.gl", "goo.gl", "g.page", "maps.google.com")
              or re.fullmatch(r"(www\.)?google\.[a-z.]+", host) and parts.path.startswith("/maps"))
        if parts.scheme != "https" or not ok:
            raise RuleError("Google Maps link must be a https://maps.app.goo.gl/… or "
                            "https://www.google.com/maps/… address.")
    return parts.geturl()


def _money(raw: str, label: str) -> int | None:
    raw = clean_text(raw).replace(",", "")
    if not raw:
        return None
    if not raw.isascii() or not raw.isdigit() or len(raw) > 8:
        raise RuleError(f"{label} must be a whole number of rupees.")
    return int(raw)


def _date(raw: str, label: str, past_days=365, future_days=365) -> date | None:
    raw = clean_text(raw)
    if not raw:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            raise ValueError
        value = date.fromisoformat(raw)
    except ValueError:
        raise RuleError(f"{label} must be a date.") from None
    today = datetime.now(IST).date()
    if not today - timedelta(days=past_days) <= value <= today + timedelta(days=future_days):
        raise RuleError(f"{label} is out of range.")
    return value


def _covered_places(db, form) -> list[Location]:
    """The configured places ticked on the form (submitted by their stable codes)."""
    codes = set(form.getlist("localities"))
    if len(codes) > 200:
        raise RuleError("Choose at most 200 places.")
    found = db.scalars(select(Location).where(Location.code.in_(codes))).all() if codes else []
    if len(found) != len(codes):
        raise RuleError("Choose covered places from the list. A missing place is added under Coverage first.")
    return sorted(found, key=lambda place: (place.district.name, place.name.casefold()))


def _normal_text(value) -> str:
    return re.sub(r"[\W_]+", "", (value or "").casefold())


# ---- profile ------------------------------------------------------------------------------

def save_profile(db, provider: Provider | None, form, catalog: dict, admin) -> Provider:
    """Create or edit the business profile. Never changes onboarding status, verification or
    terms directly; it only withdraws verification items the new details no longer support."""
    name = clean_text(form.get("name", ""))
    contact_person = clean_text(form.get("contact_person", ""))
    mobile = normalize_mobile(form.get("mobile_number", ""))
    alternate_raw = clean_text(form.get("alternate_number", ""))
    alternate = normalize_mobile(alternate_raw) if alternate_raw else None
    address = clean_text(form.get("business_address", ""), multiline=True)
    district = form.get("district", "")
    locality = clean_text(form.get("locality", ""))
    pincode = clean_text(form.get("pincode", ""))
    services = set(form.getlist("services"))
    painting_types = set(form.getlist("painting_types"))
    contact = form.get("contact_status", "")
    notes = clean_text(form.get("notes", ""), multiline=True)
    area_notes = clean_text(form.get("service_area_notes", ""), multiline=True)
    availability = clean_text(form.get("availability_notes", ""), multiline=True)
    team = form.get("team_type", "")
    accepting_raw = form.get("accepting_projects", "")

    if not 2 <= len(name) <= 120 or _letters(name) < 2:
        raise RuleError("Enter the provider or business name (2-120 characters, with letters).")
    if contact_person and (not 2 <= len(contact_person) <= 80 or _letters(contact_person) < 2):
        raise RuleError("Contact person: 2-80 characters, with letters.")
    if not mobile:
        raise RuleError("Enter a valid 10-digit Indian mobile number.")
    if alternate_raw and not alternate:
        raise RuleError("The alternate number is not a valid 10-digit Indian mobile number.")
    if alternate and alternate == mobile:
        raise RuleError("The alternate number must differ from the main mobile number.")
    if not 5 <= len(address) <= 300:
        raise RuleError("Enter the business address (5-300 characters).")
    if district not in catalog["districts"]:
        raise RuleError("Choose a district.")
    if len(locality) > 120 or len(notes) > 2000 or len(area_notes) > 1000 or len(availability) > 1000:
        raise RuleError("A field is too long.")
    if pincode and not re.fullmatch(r"[1-9][0-9]{5}", pincode):
        raise RuleError("PIN code must be 6 digits, or empty.")
    if not services or services - {"painting", "plumbing"}:
        raise RuleError("Choose at least one service.")
    if painting_types - {key for key, _, _ in PAINTING_TYPES}:
        raise RuleError("Choose painting types from the list.")
    if painting_types and "painting" not in services:
        raise RuleError("Painting types need House painting to be ticked.")
    if contact not in CONTACT_STATUSES:
        raise RuleError("Choose the contact status.")
    if team not in ("", *TEAM_TYPES):
        raise RuleError("Choose the team type from the list.")
    if accepting_raw not in ("", "yes", "no"):
        raise RuleError("Choose whether the provider is accepting projects.")
    website = _web_url(form.get("website", ""), "Website")
    maps_url = _web_url(form.get("maps_url", ""), "Google Maps link", maps=True)
    low, high = _money(form.get("min_project_value", ""), "Minimum project"), \
        _money(form.get("max_project_value", ""), "Maximum project")
    if low is not None and high is not None and low > high:
        raise RuleError("The minimum project value cannot be above the maximum.")
    follow_up = _date(form.get("follow_up_on", ""), "Follow-up date")
    places = _covered_places(db, form)

    own = provider.id if provider else 0
    if db.scalar(select(Provider.id).where(Provider.mobile_number == mobile, Provider.id != own)):
        raise RuleError("Another provider already has this mobile number.")
    if alternate and db.scalar(select(Provider.id).where(
            or_(Provider.mobile_number == alternate, Provider.alternate_number == alternate),
            Provider.id != own)):
        raise RuleError("The alternate number already belongs to another provider.")

    # Active / inactive (its own flag; a form that leaves it out keeps the current value).
    active_raw = form.get("is_active")
    if active_raw not in (None, "yes", "no"):
        raise RuleError("Choose whether the provider is active.")
    active = True if provider is None else (provider.is_active if active_raw is None else active_raw == "yes")
    active_reason = clean_text(form.get("active_reason", ""))
    if provider and provider.is_active and not active and not 5 <= len(active_reason) <= 500:
        raise RuleError("To make a provider inactive, give a reason (5-500 characters).")

    before = _snapshot(provider) if provider else {}
    was_active = provider.is_active if provider else None
    created = provider is None
    if created:
        provider = Provider(onboarding_status="Prospect", verification_status="Not Started",
                            terms_status="Not Presented", agreement_state="Not Contacted")
        db.add(provider)
    provider.name, provider.contact_person = name, contact_person or None
    provider.mobile_number, provider.alternate_number = mobile, alternate
    provider.business_address, provider.website, provider.maps_url = address, website, maps_url
    provider.district, provider.locality, provider.pincode = district, locality or None, pincode or None
    provider.does_painting, provider.does_plumbing = "painting" in services, "plumbing" in services
    for key, column, _ in PAINTING_TYPES:
        setattr(provider, column, key in painting_types)
    provider.service_area_notes = area_notes or None
    provider.team_type = team or None
    provider.accepting_projects = None if accepting_raw == "" else accepting_raw == "yes"
    provider.availability_notes = availability or None
    provider.min_project_value, provider.max_project_value = low, high
    provider.follow_up_on, provider.contact_status = follow_up, contact
    provider.notes, provider.is_active = notes or None, active
    wanted = {place.id: place for place in places}
    for row in list(provider.coverage):
        if row.location_id not in wanted:
            provider.coverage.remove(row)
    have = {row.location_id for row in provider.coverage}
    for ident, place in wanted.items():
        if ident not in have:
            provider.coverage.append(ProviderCoverage(location=place))
    db.flush()

    if created:
        log(db, provider, "created", "Provider added.", admin)
    else:
        changed = [label for key, label in PROFILE_FIELDS.items() if before[key] != _snapshot(provider)[key]]
        if before["coverage"] != _snapshot(provider)["coverage"]:
            changed.append("service coverage")
        if changed:
            log(db, provider, "profile", "Profile updated: " + ", ".join(changed) + ".", admin)
        _withdraw_unsupported_checks(db, provider, before, admin)
    if was_active is not None and was_active != active:
        db.add(ActivityChange(provider_id=provider.id, previous_active=was_active, new_active=active,
                              reason=active_reason or None, admin_id=admin.id))
        log(db, provider, "active", ("Made active." if active else "Made inactive: " + active_reason), admin)
    db.flush()
    return provider


def _snapshot(provider: Provider) -> dict:
    values = {key: getattr(provider, key) for key in PROFILE_FIELDS}
    values["coverage"] = sorted(row.location.code for row in provider.coverage)
    return values


def _supports(provider: Provider, item: str) -> str | None:
    """Why this checklist item cannot be ticked for this profile, or None."""
    if item == "house_painting" and not provider.does_painting:
        return "House painting is not ticked on the profile."
    if item == "capabilities" and not (provider.does_interior or provider.does_exterior):
        return "Record interior and/or exterior painting on the profile first."
    if item == "coverage" and not any(row.location.active and row.location.district.active
                                      for row in provider.coverage):
        return "Tick at least one covered place that is switched on."
    if item == "accepting" and provider.accepting_projects is not True:
        return "The profile does not say the provider is currently accepting projects."
    if item == "contact_person" and not provider.contact_person:
        return "Record the contact person on the profile first."
    return None


def _withdraw_unsupported_checks(db, provider, before, admin) -> None:
    """Edits that undo what a ticked item relied on remove the tick (with a history entry)."""
    stale = {row.item: row for row in provider.checks if row.done}
    reasons = {}
    if "phone" in stale and before["mobile_number"] != provider.mobile_number:
        reasons["phone"] = "the mobile number changed"
    if "identity" in stale and (_normal_text(before["name"]) != _normal_text(provider.name) or
                                _normal_text(before["business_address"]) != _normal_text(provider.business_address)):
        reasons["identity"] = "the business name or address changed"
    if "contact_person" in stale and _normal_text(before["contact_person"]) != _normal_text(provider.contact_person):
        reasons["contact_person"] = "the contact person changed"
    for item in stale:
        if item not in reasons and (problem := _supports(provider, item)):
            reasons[item] = problem.rstrip(".").lower()
    if not reasons:
        return
    labels = dict(CHECK_ITEMS)
    for item, why in reasons.items():
        stale[item].done = False
        stale[item].checked_by, stale[item].checked_at = admin.id, utcnow()
        log(db, provider, "check", f'Checklist item withdrawn: "{labels[item]}" ({why}).', admin)
    db.flush()
    _refresh_verification(db, provider, admin)
    reconcile(db, provider, admin, "a verification item was withdrawn")
    db.flush()


# ---- verification checklist ---------------------------------------------------------------

def _require_open(provider: Provider) -> None:
    if provider.onboarding_status == "Rejected":
        raise RuleError("This provider is Rejected. Reopen them before recording anything else.")


def save_verification(db, provider: Provider, form, admin) -> None:
    _require_open(provider)
    if provider.onboarding_status in ("Prospect", "Contacted"):
        raise RuleError("Record that the provider is Interested before verifying them.")
    notes = clean_text(form.get("verification_notes", ""), multiline=True)
    if len(notes) > 2000:
        raise RuleError("Verification notes are limited to 2000 characters.")
    existing = {row.item: row for row in provider.checks}
    labels = dict(CHECK_ITEMS)
    changes = []
    for item, label in CHECK_ITEMS:
        wanted = form.get(f"check_{item}") == "yes"
        evidence = clean_text(form.get(f"evidence_{item}", ""))
        row = existing.get(item)
        was = bool(row and row.done)
        if len(evidence) > 500:
            raise RuleError(f'Evidence for "{label}" is limited to 500 characters.')
        if wanted:
            if problem := _supports(provider, item):
                raise RuleError(f'"{label}": {problem}')
            if len(evidence) < 5:
                raise RuleError(f'"{label}": write how it was checked (at least 5 characters). '
                                "Do not tick an item you have not actually checked.")
            if was and row.evidence == evidence:
                continue
            if row is None:
                row = ProviderCheck(provider_id=provider.id, item=item, done=True)
                db.add(row)
            row.done, row.evidence = True, evidence
            row.checked_by, row.checked_at = admin.id, utcnow()
            changes.append((f'Checked: "{labels[item]}"' if not was else
                            f'Evidence updated: "{labels[item]}"'))
        elif was:
            row.done = False
            row.checked_by, row.checked_at = admin.id, utcnow()
            changes.append(f'Unchecked: "{labels[item]}"')
    if notes != (provider.verification_notes or ""):
        provider.verification_notes = notes or None
        changes.append("Verification notes updated")
    db.flush()
    for text in changes:
        log(db, provider, "check", text + ".", admin)
    _refresh_verification(db, provider, admin)
    # The first ticked item starts verification for someone who has only shown interest.
    if provider.onboarding_status == "Interested" and provider.verification_status != "Not Started":
        _set_status(db, provider, "Verification Pending", admin, "Verification started.")
    reconcile(db, provider, admin, "the checklist changed")
    db.flush()


def _refresh_verification(db, provider: Provider, admin) -> None:
    db.flush()
    done = db.scalar(select(func.count()).select_from(ProviderCheck).where(
        ProviderCheck.provider_id == provider.id, ProviderCheck.done.is_(True)))
    new = "Verified" if done == len(CHECK_ITEMS) else "In Progress" if done else "Not Started"
    if new == provider.verification_status:
        return
    old = provider.verification_status
    provider.verification_status = new
    if new == "Verified":
        provider.verified_by, provider.verified_at = admin.id, utcnow()
    else:
        provider.verified_by = provider.verified_at = None
    log(db, provider, "verification", f"Verification: {old} → {new}.", admin)


# ---- commercial terms ---------------------------------------------------------------------

def _agreed_at(raw: str) -> datetime:
    """The admin's entry in IST (datetime-local), stored as UTC. Not in the future."""
    raw = clean_text(raw)
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
            raise ValueError
        local = datetime.fromisoformat(raw.replace(" ", "T")).replace(tzinfo=IST)
    except ValueError:
        raise RuleError("Enter the date and time the provider agreed.") from None
    moment = local.astimezone(timezone.utc).replace(tzinfo=None)
    if moment > utcnow() + timedelta(minutes=5):
        raise RuleError("The agreement time cannot be in the future.")
    if moment < utcnow() - timedelta(days=730):
        raise RuleError("The agreement time is more than two years ago.")
    return moment


def record_terms(db, provider: Provider, form, admin) -> None:
    """Append one agreement record. Accepted needs the explicit tick, a time and evidence."""
    _require_open(provider)
    action = form.get("action", "")
    if action not in ("Presented", "Accepted", "Declined"):
        raise RuleError("Choose what to record: terms presented, accepted or declined.")
    if provider.onboarding_status in ("Prospect", "Contacted") and action == "Accepted":
        raise RuleError("Record that the provider is Interested before recording acceptance.")
    pricing = clean_text(form.get("pricing_model", ""))
    payment = clean_text(form.get("payment_method", ""))
    policy = clean_text(form.get("dispute_policy", ""), multiline=True)
    notes = clean_text(form.get("notes", ""), multiline=True)
    evidence = clean_text(form.get("evidence", ""))
    try:
        free, price = form.get("free_leads", ""), form.get("price_rupees", "")
        if not (free.isascii() and free.isdigit() and price.isascii() and price.isdigit()
                and len(free) <= 2 and len(price) <= 5):
            raise ValueError
        free, price = int(free), int(price)
    except ValueError:
        raise RuleError("Free leads and the price per lead must be whole numbers.") from None
    if not (2 <= len(pricing) <= 100 and 2 <= len(payment) <= 100 and 10 <= len(policy) <= 1000):
        raise RuleError("Pricing model, payment method (2-100 characters) and dispute policy "
                        "(10-1000 characters) are required.")
    if len(notes) > 1000 or len(evidence) > 500:
        raise RuleError("A field is too long.")
    agreed_at = None
    if action == "Accepted":
        if form.get("provider_agreed") != "yes":
            raise RuleError("Tick the box to confirm the provider has personally agreed to these terms.")
        if len(evidence) < 10:
            raise RuleError("Record how the agreement was given, for example a call, message or "
                            "meeting (at least 10 characters).")
        agreed_at = _agreed_at(form.get("agreed_at", ""))
    elif action == "Declined" and len(notes) < 5 and len(evidence) < 5:
        raise RuleError("Write why or how the provider declined (notes or evidence).")
    db.add(ProviderAgreement(
        provider_id=provider.id, action=action, terms_version=PILOT_TERMS["terms_version"],
        pricing_model=pricing, free_leads=free, price_rupees=price, payment_method=payment,
        dispute_policy=policy, agreed_at=agreed_at, evidence=evidence or None, notes=notes or None,
        recorded_by=admin.id))
    old = provider.terms_status
    provider.terms_status = action if action != "Presented" else "Presented"
    provider.terms_accepted_at = agreed_at if action == "Accepted" else None
    log(db, provider, "terms", f"Commercial terms {action.lower()} "
        f"({free} free, then ₹{price} per lead). Status: {old} → {provider.terms_status}.", admin)
    # The terms and any status step-back go to the database in one UPDATE (its triggers check them together).
    reconcile(db, provider, admin, "the commercial terms changed")
    db.flush()


# ---- onboarding status --------------------------------------------------------------------

def next_statuses(provider: Provider) -> list[str]:
    return list(ONBOARDING_MOVES[provider.onboarding_status])


def approval_problems(provider: Provider) -> list[str]:
    """Everything still missing before this provider may be Approved."""
    problems = []
    done = provider.checks_done
    for item, label in CHECK_ITEMS:
        if item not in done:
            problems.append(f'Checklist: "{label}" is not done.')
        elif problem := _supports(provider, item):
            problems.append(f'Checklist: "{label}" no longer holds ({problem[:-1].lower()}).')
    if provider.verification_status != "Verified":
        problems.append("Verification is not complete.")
    if provider.terms_status != "Accepted":
        problems.append(f"Commercial terms are not accepted (status: {provider.terms_status}).")
    if not provider.business_address:
        problems.append("The business address is missing.")
    return problems


def _set_status(db, provider, new, admin, why, kind="onboarding") -> None:
    old = provider.onboarding_status
    provider.onboarding_status = new
    provider.agreement_state = LEGACY_STATE[new]
    if new == "Rejected":
        provider.rejection_reason = why
    elif old == "Rejected":
        provider.rejection_reason = None
    db.flush()
    log(db, provider, kind, f"Onboarding: {old} → {new}. {why}".strip(), admin)


def move_onboarding(db, provider: Provider, form, admin) -> None:
    new = form.get("status", "")
    if new not in ONBOARDING:
        raise RuleError("Choose a status from the list.")
    old = provider.onboarding_status
    if new == old:
        raise RuleError(f"The provider is already {old}.")
    if new not in ONBOARDING_MOVES[old]:
        raise RuleError(f"A {old} provider cannot be moved to {new}. "
                        f"Allowed: {', '.join(ONBOARDING_MOVES[old]) or 'none'}.")
    reason = clean_text(form.get("reason", ""))
    if len(reason) > 500:
        raise RuleError("The reason is limited to 500 characters.")
    if new == "Rejected" and len(reason) < 5:
        raise RuleError("Give a reason for rejecting this provider (at least 5 characters).")
    if old == "Rejected" and len(reason) < 5:
        raise RuleError("Give a reason for reopening this provider (at least 5 characters).")
    if new in ("Verified", "Terms Agreed", "Approved"):
        if provider.verification_status != "Verified":
            raise RuleError("Verification is not complete: all seven checklist items need evidence.")
    if new in ("Terms Agreed", "Approved") and provider.terms_status != "Accepted":
        raise RuleError("The commercial terms have not been recorded as accepted by the provider.")
    if new == "Approved":
        if problems := approval_problems(provider):
            raise RuleError("Cannot approve yet. " + " ".join(problems))
        if form.get("confirm_approval") != "yes":
            raise RuleError("Tick the box to confirm this provider is verified and has agreed to "
                            "the terms.")
    _set_status(db, provider, new, admin, reason)


def reconcile(db, provider: Provider, admin, cause: str) -> None:
    """If the facts behind Verified / Terms Agreed / Approved no longer hold, step back."""
    if provider.onboarding_status in ("Verified", "Terms Agreed", "Approved") \
            and provider.verification_status != "Verified":
        _set_status(db, provider, "Verification Pending", admin,
                    f"Moved back automatically: {cause}.", kind="system")
    elif provider.onboarding_status in ("Terms Agreed", "Approved") and provider.terms_status != "Accepted":
        _set_status(db, provider, "Verified", admin,
                    f"Moved back automatically: {cause}.", kind="system")
    elif provider.onboarding_status == "Approved" and (problems := approval_problems(provider)):
        _set_status(db, provider, "Verification Pending", admin,
                    f"Moved back automatically: {problems[0]}", kind="system")


def set_active(db, provider: Provider, form, admin) -> None:
    value = form.get("is_active")
    if value not in ("yes", "no"):
        raise RuleError("Choose active or inactive.")
    active = value == "yes"
    reason = clean_text(form.get("active_reason", ""))
    if active == provider.is_active:
        raise RuleError("The provider is already " + ("active." if active else "inactive."))
    if not active and not 5 <= len(reason) <= 500:
        raise RuleError("To make a provider inactive, give a reason (5-500 characters).")
    db.add(ActivityChange(provider_id=provider.id, previous_active=provider.is_active,
                          new_active=active, reason=reason or None, admin_id=admin.id))
    provider.is_active = active
    log(db, provider, "active", "Made active." if active else "Made inactive: " + reason, admin)


# ---- eligibility --------------------------------------------------------------------------

def eligibility_problems(provider: Provider) -> list[str]:
    """Why this provider may not be given a lead. Empty means eligible. Repeats the database
    triggers so the admin sees a clear reason, and so a broken row is still refused."""
    problems = []
    if provider.onboarding_status == "Rejected":
        problems.append("The provider was rejected.")
    elif provider.onboarding_status != "Approved":
        problems.append(f"The provider is not approved (onboarding status: {provider.onboarding_status}).")
    if not provider.is_active:
        problems.append("The provider is inactive.")
    if provider.onboarding_status == "Approved":
        problems.extend(approval_problems(provider))
    return problems


# ---- listing ------------------------------------------------------------------------------

def _filters(query, filters: dict, today: date):
    if value := filters.get("onboarding"):
        query = query.where(Provider.onboarding_status == value)
    if value := filters.get("verification"):
        query = query.where(Provider.verification_status == value)
    if value := filters.get("terms"):
        query = query.where(Provider.terms_status == value)
    if value := filters.get("district"):
        query = query.where(Provider.district == value)
    if value := filters.get("locality"):
        query = query.where(exists().where(ProviderCoverage.provider_id == Provider.id,
                                           ProviderCoverage.location_id == Location.id,
                                           Location.name == value))
    if filters.get("active") == "yes":
        query = query.where(Provider.is_active.is_(True))
    elif filters.get("active") == "no":
        query = query.where(Provider.is_active.is_(False))
    if filters.get("follow_up") == "due":
        query = query.where(Provider.follow_up_on.is_not(None), Provider.follow_up_on <= today)
    if term := clean_text(filters.get("q", ""))[:80]:
        matches = [Provider.name.icontains(term, autoescape=True),
                   Provider.contact_person.icontains(term, autoescape=True)]
        digits = re.sub(r"[\s\-+()]", "", term)
        if digits.isdigit() and len(digits) >= 3:
            digits = digits.removeprefix("91") if len(digits) > 10 else digits
            matches += [Provider.mobile_number.contains(digits.lstrip("0"), autoescape=True),
                        Provider.alternate_number.contains(digits.lstrip("0"), autoescape=True)]
        query = query.where(or_(*matches))
    return query


def search(db, filters: dict, page: int):
    today = datetime.now(IST).date()
    query = _filters(select(Provider), filters, today)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), pages)
    rows = db.scalars(query.options(selectinload(Provider.checks), selectinload(Provider.coverage))
                      .order_by(Provider.name, Provider.id).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)).all()
    return rows, total, page, pages


def summary(db) -> dict:
    """Each onboarding status counted on its own (they add up to the total); Inactive is a
    separate flag and may overlap any of them."""
    by_status = dict(db.execute(select(Provider.onboarding_status, func.count())
                                .group_by(Provider.onboarding_status)).all())
    out = {"Total": sum(by_status.values())}
    out.update({status: by_status.get(status, 0) for status in ONBOARDING})
    out["Inactive"] = db.scalar(select(func.count()).select_from(Provider).where(
        Provider.is_active.is_(False)))
    return out


def all_localities(db) -> list[str]:
    return list(db.scalars(select(Location.name).join(ProviderCoverage, ProviderCoverage.location_id == Location.id)
                           .distinct().order_by(Location.name)))
