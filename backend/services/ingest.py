"""Store captured records: per-record accept/reject, idempotent batches."""
import hashlib
import json
import logging
import re

from sqlalchemy.exc import IntegrityError

from backend.models import Business, BusinessPhone, CaptureSession, Lead, SessionBusiness, UploadBatch, utcnow
from backend.services.dedupe import find_duplicate
from backend.services.errors import ApiError
from backend.services.normalize import FIELDS, clean_record, text_key

log = logging.getLogger(__name__)
MAX_BATCH = 50


PIN = re.compile(r"(?<!\d)[1-9]\d{2} ?\d{3}(?!\d)")


def _fuller_address(old: str | None, new: str) -> bool:
    """Results cards show only the street; a business page shows the full postal address."""
    if old is None:
        return True
    if PIN.search(old):
        return False
    old_key, new_key = text_key(old), text_key(new)
    return bool(PIN.search(new)) or (len(new_key) > len(old_key) and old_key in new_key)


def _store(db, session: CaptureSession, data: dict, raw: dict) -> dict:
    phones = data["phones"]
    sponsored = data["is_sponsored"]
    data = {key: value for key, value in data.items() if key not in ("phones", "is_sponsored")}
    business, matched_by = find_duplicate(db, {**data, "phones": phones})
    if business is None:
        business = Business(**data)
        db.add(business)
    else:
        located = (business.address, business.latitude, business.longitude)
        for key, value in data.items():
            # Keep the original URL and name; never overwrite a value with nothing.
            if value is None or key in ("maps_url", "name", "name_key"):
                continue
            if key == "address_key":
                continue  # Set together with address.
            if key == "address" and _fuller_address(business.address, value):
                business.address, business.address_key = value, data["address_key"]
            elif key in ("rating", "review_count") or getattr(business, key) is None:
                setattr(business, key, value)
        if business.address_key is None:
            business.address_key = data["address_key"]
        if located != (business.address, business.latitude, business.longitude):
            business.location_verified = False
        business.updated_at = utcnow()
    db.flush()
    for phone_raw, key in phones:
        if not db.get(BusinessPhone, (business.id, key or phone_raw)):
            db.add(BusinessPhone(business_id=business.id, number=key or phone_raw,
                                 phone_raw=phone_raw, phone_key=key))
            db.flush()
    sighting = db.get(SessionBusiness, (session.id, business.id))
    if sighting is None:
        sighting = SessionBusiness(session_id=session.id, business_id=business.id)
        db.add(sighting)
    # Once seen as an ad in this capture it stays so; unknown never replaces an answer.
    if sponsored is not None:
        sighting.is_sponsored = bool(sighting.is_sponsored) or sponsored
    # Later observations add or update fields; blanks never erase earlier ones.
    seen = json.loads(sighting.raw_record or "{}")
    seen.update({key: value for key, value in raw.items() if value not in (None, "", []) and key != "is_sponsored"})
    sighting.raw_record = json.dumps(seen, ensure_ascii=False)
    service_id = session.campaign.service_id
    if not db.query(Lead).filter_by(business_id=business.id, service_id=service_id).first():
        db.add(Lead(business_id=business.id, service_id=service_id, first_session_id=session.id))
    db.flush()
    return {"business_id": business.id, "duplicate": matched_by is not None,
            "matched_by": matched_by}


def submit_batch(db, session: CaptureSession, key: str, records: list) -> dict:
    if not isinstance(key, str) or not 8 <= len(key) <= 80:
        raise ApiError("idempotency_key must be 8-80 characters")
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_BATCH:
        raise ApiError(f"records must be a list of 1-{MAX_BATCH}")
    digest = hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
    previous = db.get(UploadBatch, (session.id, key))
    if previous:
        if previous.payload_hash != digest:
            raise ApiError("idempotency_key was already used with different records", 409)
        return json.loads(previous.receipt)
    if session.status == "completed":
        raise ApiError("This capture is already completed", 409)

    accepted, rejected = [], []
    for index, raw in enumerate(records):
        try:
            data = clean_record(raw)
            with db.begin_nested():
                result = {"index": index, **_store(db, session, data, raw)}
            if unknown := sorted(set(raw) - FIELDS):
                result["unmapped_fields"] = unknown  # Kept in raw_record only.
            accepted.append(result)
        except ValueError as error:
            rejected.append({"index": index, "error": str(error)})
        except IntegrityError:
            log.warning("Conflicting record in session %s", session.id, exc_info=True)
            rejected.append({"index": index, "error": "conflicts with an existing business"})
    receipt = {"saved_count": len(accepted), "accepted": accepted, "rejected": rejected}
    db.add(UploadBatch(session_id=session.id, idempotency_key=key,
                       payload_hash=digest, receipt=json.dumps(receipt)))
    session.updated_at = utcnow()
    log.info("Session %s: %d saved, %d rejected", session.id, len(accepted), len(rejected))
    return receipt
