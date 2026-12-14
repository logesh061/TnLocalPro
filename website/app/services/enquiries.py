"""Draft and submission rules. A draft becomes an enquiry only after OTP and consent."""
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from website.app.models import (Enquiry, EnquiryConsent, EnquiryImage, OtpVerification,
                                RateEvent, utcnow)
from website.app.services import images, otp

CONSENT_VERSION = "2026-12-v1"
DRAFT_LIFETIME = timedelta(hours=24)
SAVES_PER_IP_HOUR = 30
REFERENCE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
ATTRIBUTION = {"utm_source": "campaign_source", "utm_medium": "campaign_medium",
               "utm_campaign": "campaign_name", "utm_content": "campaign_content",
               "fbclid": "fbclid"}
COLUMNS = ("full_name", "mobile_number", "district", "area", "pincode", "service_category",
           "work_type", "description", "preferred_date", "property_type", "location_is_other")


class SubmitError(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def allow_save(db, ip_hash: str) -> bool:
    count = db.scalar(select(func.count()).select_from(RateEvent).where(
        RateEvent.key_hash == ip_hash, RateEvent.created_at > utcnow() - timedelta(hours=1)))
    if count >= SAVES_PER_IP_HOUR:
        return False
    db.add(RateEvent(key_hash=ip_hash))
    return True


def find_by_token(db, token: str) -> Enquiry | None:
    return db.scalar(select(Enquiry).where(Enquiry.submission_token == token)) if token else None


def save_draft(db, settings, token, values, processed, remove_images, language, attribution):
    """Create or update the draft for this form token. Commits, and returns the enquiry."""
    enquiry = find_by_token(db, token)
    if enquiry and enquiry.status == "submitted":
        return enquiry
    if enquiry is None:
        enquiry = Enquiry(submission_token=token)
        db.add(enquiry)
    for column in COLUMNS:
        setattr(enquiry, column, values[column])
    enquiry.location = values["location_other"] if values["location_is_other"] else values["location"]
    enquiry.language = language
    for source, column in ATTRIBUTION.items():
        setattr(enquiry, column, attribution.get(source))

    old, written = [], []
    if processed or remove_images:
        old = [settings.upload_dir / i.random_filename for i in enquiry.images]
        enquiry.images.clear()
    try:
        written = images.store(processed, settings.upload_dir,
                               settings.max_storage_bytes, settings.min_free_bytes)
        enquiry.images.extend(EnquiryImage(
            random_filename=i["random_filename"], original_filename=i["original_filename"],
            mime_type=i["mime_type"], file_size=len(i["data"])) for i in processed)
        db.commit()
    except Exception:
        db.rollback()
        images.remove(written)
        raise
    images.remove(old)
    return enquiry


def _reference(db) -> str:
    while True:
        value = "HS-" + "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(8))
        if not db.scalar(select(Enquiry.id).where(Enquiry.reference_number == value)):
            return value


def submit(db, enquiry, consent_given, consent_text, language) -> str:
    """Runs inside a write transaction. Submitting twice returns the same reference."""
    if enquiry.status == "submitted":
        return enquiry.reference_number
    if not otp.is_verified(db, enquiry):
        raise SubmitError("error.verify_first")
    if not consent_given:
        raise SubmitError("error.consent")
    enquiry.reference_number = _reference(db)
    enquiry.status = "submitted"
    enquiry.submitted_at = utcnow()
    enquiry.language = language
    enquiry.consent = EnquiryConsent(consent_text=consent_text, consent_version=CONSENT_VERSION,
                                     language=language)
    db.commit()
    return enquiry.reference_number


def purge_stale(engine, settings) -> int:
    """Delete unfinished drafts after 24 hours, and old rate-limit records."""
    cutoff = utcnow() - DRAFT_LIFETIME
    with Session(engine) as db:
        db.connection(execution_options={"immediate": True})
        stale = db.scalars(select(Enquiry).where(
            Enquiry.status == "draft", Enquiry.updated_at < cutoff)).all()
        paths = [settings.upload_dir / i.random_filename for e in stale for i in e.images]
        for enquiry in stale:
            db.delete(enquiry)
        db.execute(delete(RateEvent).where(RateEvent.created_at < cutoff))
        # Keep the verified record of an enquiry: it is the evidence its mobile was checked.
        db.execute(delete(OtpVerification).where(
            OtpVerification.created_at < utcnow() - timedelta(days=2),
            or_(OtpVerification.verified_at.is_(None), OtpVerification.enquiry_id.is_(None))))
        db.commit()
    images.remove(paths)
    return len(stale)
