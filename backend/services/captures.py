"""Capture session creation, authorisation and completion."""
import hashlib
import hmac
import secrets
import uuid
from urllib.parse import quote

from sqlalchemy import select

from backend.models import Campaign, CaptureSession, Location, SearchPhrase, utcnow
from backend.services.errors import ApiError


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def get_or_create_campaign(db, district_id: int, service_id: int) -> tuple[Campaign, bool]:
    campaign = db.scalar(select(Campaign).filter_by(district_id=district_id, service_id=service_id))
    if campaign:
        return campaign, False
    campaign = Campaign(district_id=district_id, service_id=service_id)
    db.add(campaign)
    db.flush()
    return campaign, True


def create_session(db, location_id: int, search_phrase_id: int) -> tuple[CaptureSession, str]:
    location = db.get(Location, location_id)
    phrase = db.get(SearchPhrase, search_phrase_id)
    if not location or not location.active or not location.district.active:
        raise ApiError("Unknown or inactive location", 404)
    if not phrase or not phrase.active or not phrase.service.active:
        raise ApiError("Unknown or inactive search phrase", 404)
    district = location.district
    campaign, _ = get_or_create_campaign(db, district.id, phrase.service_id)
    query = f"{phrase.phrase} in {location.name}, {district.name} District, {district.state}, India"
    token = secrets.token_urlsafe(32)
    session = CaptureSession(
        id=str(uuid.uuid4()), campaign=campaign, search_location=location,
        search_phrase_id=phrase.id, search_query=query,
        maps_url=f"https://www.google.com/maps/search/{quote(query, safe='')}/",
        token_hash=_hash(token))
    db.add(session)
    db.flush()
    return session, token


def authorise(db, session_id: str, authorization: str) -> CaptureSession:
    session = db.get(CaptureSession, session_id)
    if not session:
        raise ApiError("Capture session not found", 404)
    scheme, _, token = authorization.partition(" ")
    if scheme != "Bearer" or not hmac.compare_digest(_hash(token), session.token_hash):
        raise ApiError("Invalid capture token", 401)
    return session


def finish(session: CaptureSession, status: str, reached_end: bool) -> None:
    if status not in ("completed", "incomplete"):
        raise ApiError("status must be completed or incomplete")
    if status == "completed" and reached_end is not True:
        raise ApiError("A completed capture needs reached_end: true")
    if session.status == "completed":
        if status != "completed":
            raise ApiError("A completed capture cannot be reopened", 409)
        return
    session.status = status
    session.reached_end = reached_end is True
    session.completed_at = utcnow() if status == "completed" else None
