"""Find an existing business for a cleaned record."""
from difflib import SequenceMatcher

from sqlalchemy import select

from backend.models import Business, BusinessPhone


def _conflicts(business: Business, data: dict) -> bool:
    """Two different Google IDs mean two different listings."""
    return any(data[k] and getattr(business, k) and data[k] != getattr(business, k)
               for k in ("place_id", "feature_id"))


def _similar(a: str, b: str) -> bool:
    return SequenceMatcher(None, a, b).ratio() >= 0.85


def find_duplicate(db, data: dict) -> tuple[Business | None, str | None]:
    for key in ("place_id", "feature_id"):
        if data[key]:
            match = db.scalar(select(Business).where(getattr(Business, key) == data[key]))
            if match:
                return match, key
    keys = [key for _, key in data["phones"] if key]
    if keys:
        shared = select(BusinessPhone.business_id).where(BusinessPhone.phone_key.in_(keys))
        for other in db.scalars(select(Business).where(Business.id.in_(shared))):
            if _conflicts(other, data):
                continue
            same_address = data["address_key"] and other.address_key == data["address_key"]
            if same_address or _similar(other.name_key, data["name_key"]):
                return other, "phone"
    for other in db.scalars(select(Business).where(Business.name_key == data["name_key"])):
        if _conflicts(other, data):
            continue
        if data["address_key"] and other.address_key == data["address_key"]:
            return other, "name_address"
        if other.maps_url == data["maps_url"]:
            return other, "maps_url"
    return None, None
