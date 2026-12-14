"""Provider management: duplicate detection and the computed filters.

Duplicates are only ever flagged for a person to review; nothing is merged or deleted.
A business is a possible duplicate of another one when
  - they share a normalised phone number (business_phones.phone_key), or
  - they have the same normalised name and the addresses do not disagree (equal, or one is
    missing). Branches of one chain with different addresses are therefore not flagged.
"""
from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import aliased

from backend.models import Business, BusinessPhone, Lead

LOCAL_AREA = "palladam"


def _same_phone(business):
    mine, theirs = aliased(BusinessPhone), aliased(BusinessPhone)
    return exists().where(mine.business_id == business.id, mine.phone_key.is_not(None),
                          theirs.phone_key == mine.phone_key,
                          theirs.business_id != mine.business_id)


def _same_name(business):
    other = aliased(Business)
    return exists().where(other.id != business.id, other.name_key == business.name_key,
                          or_(other.address_key.is_(None), business.address_key.is_(None),
                              other.address_key == business.address_key))


def possible_duplicate():
    """SQL condition (for a query joined to Business) that is true for flagged leads."""
    return or_(_same_phone(Business), _same_name(Business))


def in_local_area():
    return func.coalesce(Business.address, "").icontains(LOCAL_AREA, autoescape=True)


def duplicate_matches(db, business: Business) -> list[dict]:
    """Other businesses that match, each with the reasons, for the review panel."""
    reasons: dict[int, list[str]] = {}
    keys = {p.phone_key for p in business.phones if p.phone_key}
    if keys:
        for other_id, number in db.execute(
                select(BusinessPhone.business_id, BusinessPhone.phone_raw)
                .where(BusinessPhone.phone_key.in_(keys), BusinessPhone.business_id != business.id)):
            reasons.setdefault(other_id, []).append(f"Same phone number ({number})")
    for other_id in db.scalars(select(Business.id).where(
            Business.id != business.id, Business.name_key == business.name_key,
            or_(Business.address_key.is_(None), business.address_key is None,
                Business.address_key == business.address_key))):
        why = ("Same name and address" if business.address_key
               else "Same name (address missing on one or both)")
        if why not in reasons.setdefault(other_id, []):
            reasons[other_id].append(why)
    others = db.scalars(select(Business).where(Business.id.in_(reasons)).order_by(Business.id))
    return [{"business_id": o.id, "business_name": o.name, "phones": [p.phone_raw for p in o.phones],
             "business_address": o.address, "website": o.website, "maps_url": o.maps_url,
             "category": o.category, "rating": o.rating, "review_count": o.review_count,
             "reasons": reasons[o.id],
             "lead_ids": [lead.id for lead in db.scalars(select(Lead).where(Lead.business_id == o.id))]}
            for o in others]


def priority_rank():
    return case({"High": 0, "Medium": 1, "Low": 2}, value=Lead.contact_priority)
