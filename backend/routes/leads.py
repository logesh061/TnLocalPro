from datetime import datetime

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import func, or_, select

from datetime import date

from backend.models import (LEAD_STATUSES, ONBOARDING, PRIORITIES, RELEVANCE, VERIFICATION,
                            Business, Campaign, CaptureSession, Lead, SessionBusiness, utcnow)
from backend.routes.common import body, find, get_db, int_arg
from backend.services import csv_export, providers
from backend.services.errors import ApiError
from backend.services.stats import dashboard_stats

bp = Blueprint("leads", __name__, url_prefix="/api/v1")


def _sightings(column):
    """Sightings of the lead's business in captures for the lead's own service."""
    return (select(column).select_from(SessionBusiness).join(CaptureSession).join(Campaign)
            .where(Campaign.service_id == Lead.service_id,
                   SessionBusiness.business_id == Lead.business_id))


def _sponsored(lead: Lead) -> bool | None:
    """True if ever shown as an ad, False if only seen organically, None if unknown."""
    return get_db().scalar(
        select(func.max(SessionBusiness.is_sponsored)).join(CaptureSession).join(Campaign)
        .where(Campaign.service_id == lead.service_id,
               SessionBusiness.business_id == lead.business_id))


def _flag(name: str) -> bool | None:
    raw = request.args.get(name)
    if raw in (None, ""):
        return None
    if raw not in ("true", "false"):
        raise ApiError(f"{name} must be true or false")
    return raw == "true"


def _flagged(leads) -> set[int]:
    """Ids of the given leads that are possible duplicates (one query)."""
    ids = [lead.id for lead in leads]
    flagged = set()
    for start in range(0, len(ids), 500):  # Stay under SQLite's variable limit.
        flagged.update(get_db().scalars(select(Lead.id).join(Business).where(
            Lead.id.in_(ids[start:start + 500]), providers.possible_duplicate())))
    return flagged


def _view(lead: Lead, flagged: set[int]) -> dict:
    b, session = lead.business, lead.first_session
    return {
        "id": lead.id, "business_id": b.id, "status": lead.status, "notes": lead.notes,
        "business_name": b.name, "phone": b.phone_raw, "phone_normalized": b.phone_key,
        "phones": [p.phone_raw for p in b.phones], "category": b.category,
        "feature_id": b.feature_id,
        "website": b.website, "business_address": b.address,
        "search_district": session.campaign.district.name,
        "search_location": session.search_location.name,
        "search_location_id": session.search_location_id,
        "location_verified": b.location_verified, "is_sponsored": _sponsored(lead), "service": lead.service.name, "rating": b.rating,
        "review_count": b.review_count, "maps_url": b.maps_url, "place_id": b.place_id,
        "business_latitude": b.latitude, "business_longitude": b.longitude,
        "service_relevance": lead.service_relevance,
        "verification_status": lead.verification_status,
        "onboarding_status": lead.onboarding_status,
        "contact_priority": lead.contact_priority,
        "last_contacted_on": lead.last_contacted_on.isoformat() if lead.last_contacted_on else None,
        "in_local_area": providers.LOCAL_AREA in (b.address or "").casefold(),
        "possible_duplicate": lead.id in flagged,
    }


def _choice(name: str, allowed: tuple) -> str | None:
    value = request.args.get(name)
    if value in (None, ""):
        return None
    if value not in allowed:
        raise ApiError(f"{name} must be one of {', '.join(allowed)}")
    return value


def _management_filters(query):
    for name, column, allowed in (("relevance", Lead.service_relevance, RELEVANCE),
                                  ("verification", Lead.verification_status, VERIFICATION),
                                  ("onboarding", Lead.onboarding_status, ONBOARDING),
                                  ("priority", Lead.contact_priority, PRIORITIES)):
        if (value := _choice(name, allowed)) is not None:
            query = query.where(column == value)
    if (phone := _choice("has_phone", ("true", "false"))) is not None:
        query = query.where(Business.phone_raw.is_not(None) if phone == "true"
                            else Business.phone_raw.is_(None))
    if (site := _choice("has_website", ("true", "false"))) is not None:
        query = query.where(Business.website.is_not(None) if site == "true"
                            else Business.website.is_(None))
    if (area := _choice("location", ("Palladam", "Other"))) is not None:
        query = query.where(providers.in_local_area() if area == "Palladam"
                            else ~providers.in_local_area())
    if (dup := _choice("duplicate", ("Unique", "Possible Duplicate"))) is not None:
        query = query.where(providers.possible_duplicate() if dup == "Possible Duplicate"
                            else ~providers.possible_duplicate())
    return query


SORTS = {
    "id": (Lead.id,),
    "name": (func.lower(Business.name),),
    "rating": (Business.rating.is_(None), Business.rating),
    "reviews": (Business.review_count.is_(None), Business.review_count),
    "relevance": (Lead.service_relevance,),
    "verification": (Lead.verification_status,),
    "onboarding": (Lead.onboarding_status,),
    "priority": (providers.priority_rank(),),
    "last_contacted": (Lead.last_contacted_on.is_(None), Lead.last_contacted_on),
}


def _ordering():
    key = _choice("sort", tuple(SORTS)) or "id"
    descending = _choice("order", ("asc", "desc")) == "desc"
    null_flag, *value = SORTS[key] if len(SORTS[key]) > 1 else (None, *SORTS[key])
    # Missing values always sort last, whichever the direction.
    columns = ([null_flag] if null_flag is not None else []) + [
        c.desc() if descending else c.asc() for c in value]
    return [*columns, Lead.id]


def filtered_leads():
    """Filters match any capture that saw the business, not only the first one."""
    query = select(Lead).join(Business)
    columns = {"campaign_id": Campaign.id, "district_id": Campaign.district_id,
               "search_location_id": CaptureSession.search_location_id}
    wanted = {name: int_arg(name) for name in columns}
    if any(wanted.values()):
        seen = _sightings(SessionBusiness.business_id)
        for name, value in wanted.items():
            if value:
                seen = seen.where(columns[name] == value)
        query = query.where(seen.correlate(Lead).exists())
    if (sponsored := _flag("sponsored")) is not None:
        ads = (_sightings(SessionBusiness.business_id)
               .where(SessionBusiness.is_sponsored.is_(True)).correlate(Lead).exists())
        query = query.where(ads if sponsored else ~ads)  # false keeps unknown ones.
    if (verified := _flag("location_verified")) is not None:
        query = query.where(Business.location_verified.is_(verified))
    if service_id := int_arg("service_id"):
        query = query.where(Lead.service_id == service_id)
    if status := request.args.get("status"):
        if status not in LEAD_STATUSES:
            raise ApiError(f"status must be one of {', '.join(LEAD_STATUSES)}")
        query = query.where(Lead.status == status)
    query = _management_filters(query)
    if term := request.args.get("q", "").strip():
        query = query.where(or_(*(c.icontains(term, autoescape=True)
                                  for c in (Business.name, Business.phone_raw, Business.address))))
    return query


@bp.get("/leads")
def list_leads():
    page, size = int_arg("page", 1, high=10**9), int_arg("page_size", 50, high=200)
    query = filtered_leads()
    total = get_db().scalar(select(func.count()).select_from(query.subquery()))
    rows = get_db().scalars(query.order_by(*_ordering()).offset((page - 1) * size).limit(size)).all()
    flagged = _flagged(rows)
    return jsonify(items=[_view(r, flagged) for r in rows], total=total, page=page, page_size=size)


@bp.get("/leads/export.csv")
def export_leads():
    """Every provider matching the current filters and sort (not just one page), as CSV."""
    db = get_db()
    rows = db.scalars(filtered_leads().order_by(*_ordering())).all()
    flagged = _flagged(rows)
    # UTF-8 with a BOM so Excel shows Tamil and other scripts correctly.
    views = [_view(r, flagged) for r in rows]
    body_iter = ["\ufeff", *csv_export.rows(views)]
    name = f"providers-{datetime.now():%Y%m%d-%H%M}.csv"
    return Response(body_iter, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"})


@bp.get("/leads/summary")
def leads_summary():
    """Counts over every lead, ignoring any filters."""
    def count(*where):
        return get_db().scalar(select(func.count(Lead.id)).join(Business).where(*where))

    return jsonify(
        total=count(), with_phone=count(Business.phone_raw.is_not(None)),
        without_phone=count(Business.phone_raw.is_(None)),
        possible_duplicates=count(providers.possible_duplicate()),
        relevant_painting_contractors=count(Lead.service_relevance == "Painting Contractor"),
        verified=count(Lead.verification_status == "Verified"),
        interested=count(Lead.onboarding_status == "Interested"))


@bp.get("/leads/<int:ident>/duplicates")
def lead_duplicates(ident):
    lead = find(Lead, ident)
    return jsonify(items=providers.duplicate_matches(get_db(), lead.business))


CHOICES = {"service_relevance": RELEVANCE, "verification_status": VERIFICATION,
           "onboarding_status": ONBOARDING, "contact_priority": PRIORITIES}
EDITABLE = {"status", "notes", "location_verified", "last_contacted_on", *CHOICES}


def _date(value) -> date | None:
    if value is None:
        return None
    try:
        parsed = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise ApiError("last_contacted_on must be a date like 2026-12-31 or null")
    if parsed > date.today():
        raise ApiError("last_contacted_on cannot be in the future")
    return parsed


@bp.patch("/leads/<int:ident>")
def update_lead(ident):
    lead, data = find(Lead, ident), body()
    if not data or set(data) - EDITABLE:
        raise ApiError(f"Only {', '.join(sorted(EDITABLE))} can be changed")
    for field, allowed in CHOICES.items():
        if field in data:
            if data[field] not in allowed:
                raise ApiError(f"{field} must be one of {', '.join(allowed)}")
            setattr(lead, field, data[field])
    if "last_contacted_on" in data:
        lead.last_contacted_on = _date(data["last_contacted_on"])
    if "status" in data:
        if data["status"] not in LEAD_STATUSES:
            raise ApiError(f"status must be one of {', '.join(LEAD_STATUSES)}")
        lead.status = data["status"]
    if "notes" in data:
        notes = data["notes"]
        if notes is not None and (not isinstance(notes, str) or len(notes) > 2000):
            raise ApiError("notes must be text up to 2000 characters")
        lead.notes = notes
    if "location_verified" in data:
        verified = data["location_verified"]
        if not isinstance(verified, bool):
            raise ApiError("location_verified must be true or false")
        business = lead.business
        if verified and not (business.address or business.latitude is not None):
            raise ApiError("There is no address or coordinates to verify", 409)
        business.location_verified = verified
    lead.updated_at = utcnow()
    get_db().flush()
    result = _view(lead, _flagged([lead]))
    get_db().commit()
    return jsonify(result)


@bp.get("/stats")
def stats():
    return jsonify(dashboard_stats(get_db()))
