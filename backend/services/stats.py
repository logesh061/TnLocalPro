"""Dashboard numbers, overall or for one campaign."""
from sqlalchemy import func, select

from backend.models import (Business, Campaign, CaptureSession, District, Location,
                            SessionBusiness)


def _campaign_stats(db, campaign_id: int | None) -> dict:
    seen = select(SessionBusiness.business_id).join(CaptureSession)
    if campaign_id:
        seen = seen.where(CaptureSession.campaign_id == campaign_id)

    def businesses(*where):
        return db.scalar(select(func.count(Business.id))
                         .where(Business.id.in_(seen), *where))

    return {
        # Sightings count a business once per capture; unique counts it once.
        "total_collected": db.scalar(select(func.count()).select_from(seen.subquery())),
        "unique_businesses": businesses(),
        "with_phone": businesses(Business.phone_raw.is_not(None)),
        "with_website": businesses(Business.website.is_not(None)),
    }


def _locations(db, campaign: Campaign) -> dict:
    """A location is completed once any capture for it in this campaign is completed."""
    done = set(db.scalars(select(CaptureSession.search_location_id).where(
        CaptureSession.campaign_id == campaign.id, CaptureSession.status == "completed")))
    rows = db.scalars(select(Location).where(
        Location.district_id == campaign.district_id, Location.active).order_by(Location.name))
    started = {status: set(db.scalars(select(CaptureSession.search_location_id).where(
        CaptureSession.campaign_id == campaign.id, CaptureSession.status == status)))
        for status in ("capturing", "incomplete")}
    # completed_locations / pending_locations keep their meaning; location_status is finer.
    result = {"completed_locations": [], "pending_locations": [], "location_status": []}
    for location in rows:
        bucket = "completed_locations" if location.id in done else "pending_locations"
        result[bucket].append({"id": location.id, "name": location.name})
        status = ("completed" if location.id in done
                  else "capturing" if location.id in started["capturing"]
                  else "paused" if location.id in started["incomplete"] else "pending")
        result["location_status"].append(
            {"id": location.id, "name": location.name, "status": status})
    return result


def dashboard_stats(db) -> dict:
    campaigns = db.scalars(select(Campaign).join(District).order_by(District.name, Campaign.id))
    return {
        "overall": _campaign_stats(db, None),
        "campaigns": [{
            "id": c.id, "district": c.district.name, "service": c.service.name,
            **_campaign_stats(db, c.id), **_locations(db, c),
        } for c in campaigns],
    }
