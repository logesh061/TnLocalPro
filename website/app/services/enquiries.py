"""Draft and submission rules. A draft becomes an enquiry only after OTP and consent."""
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from website.app.models import (Enquiry, EnquiryConsent, EnquiryImage, OtpVerification,
                                RateEvent, utcnow)
from website.app.services import consent, images, otp

CONSENT_VERSION = consent.CURRENT_VERSION
DRAFT_LIFETIME = timedelta(hours=24)
# A second submission with the same verified mobile, service and place inside this window is
# treated as accidental unless the customer says it is a different job. After it, anything goes.
DUPLICATE_WINDOW = timedelta(hours=24)
SAVES_PER_IP_HOUR = 30
REFERENCE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
ATTRIBUTION = {"utm_source": "campaign_source", "utm_medium": "campaign_medium",
               "utm_campaign": "campaign_name", "utm_content": "campaign_content",
               "fbclid": "fbclid"}
COLUMNS = ("full_name", "mobile_number", "district", "area", "pincode", "service_category",
           "work_type", "description", "preferred_date", "property_type", "location_is_other")


class SubmitError(Exception):
    def __init__(self, key: str, reference: str | None = None):
        super().__init__(key)
        self.key = key
        self.reference = reference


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
    place = db.execute(text(
        "SELECT d.id, (SELECT l.id FROM locations l WHERE l.district_id = d.id AND l.name = :loc "
        "AND :other = 0) FROM districts d WHERE d.name = :district"),
        {"district": enquiry.district, "loc": enquiry.location,
         "other": int(bool(values["location_is_other"]))}).first()
    enquiry.district_id, enquiry.location_id = (place or (None, None))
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


def recent_duplicate(db, enquiry) -> str | None:
    """Reference of an open enquiry from the same mobile for the same service and place within
    DUPLICATE_WINDOW. "Same place" is the same district and the same PIN code or locality.
    Rejected and Closed enquiries do not count: the customer may be trying again."""
    row = db.execute(text(
        "SELECT e.reference_number FROM customer_enquiries e "
        "LEFT JOIN enquiry_workflow w ON w.enquiry_id = e.id "
        "WHERE e.status = 'submitted' AND e.id != :id AND e.mobile_number = :mobile "
        "AND e.service_category = :service AND e.district = :district "
        "AND (e.pincode = :pincode OR lower(e.location) = lower(:location)) "
        "AND e.submitted_at > :cutoff AND coalesce(w.status, 'New') NOT IN ('Rejected', 'Closed') "
        "ORDER BY e.id DESC LIMIT 1"),
        {"id": enquiry.id, "mobile": enquiry.mobile_number, "service": enquiry.service_category,
         "district": enquiry.district, "pincode": enquiry.pincode, "location": enquiry.location,
         "cutoff": utcnow() - DUPLICATE_WINDOW}).first()
    return row[0] if row else None


def still_offered(db, enquiry) -> bool:
    """The service, district and (unless the customer typed their own place) location are all
    still switched on. Checked again at submission because a draft can outlive a change."""
    found = db.execute(text(
        "SELECT (SELECT active FROM services WHERE code = :service), "
        "(SELECT active FROM districts WHERE name = :district), "
        "(SELECT active FROM locations WHERE id = :loc)"),
        {"service": enquiry.service_category, "district": enquiry.district,
         "loc": enquiry.location_id}).first()
    service, district, location = found
    return bool(service) and bool(district) and (enquiry.location_is_other or bool(location))


def submit(db, enquiry, consent_given, consent_text, language, allow_repeat=False) -> str:
    """Runs inside a write transaction. Submitting twice returns the same reference.
    A likely duplicate is refused once, with the earlier reference; `allow_repeat` is the
    customer confirming it is a different job."""
    if enquiry.status == "submitted":
        return enquiry.reference_number
    if not otp.is_verified(db, enquiry):
        raise SubmitError("error.verify_first")
    if not consent_given:
        raise SubmitError("error.consent")
    if not still_offered(db, enquiry):  # An admin may have switched it off since the form was saved.
        raise SubmitError("error.unavailable")
    earlier = recent_duplicate(db, enquiry)
    if earlier and not allow_repeat:
        raise SubmitError("error.duplicate", earlier)
    enquiry.reference_number = _reference(db)
    enquiry.status = "submitted"
    enquiry.submitted_at = utcnow()
    enquiry.otp_verified_at = otp.latest(db, enquiry).verified_at  # is_verified() was true above.
    enquiry.confirmed_new_job = bool(earlier)  # The customer said this is a different job.
    enquiry.language = language
    enquiry.consent = EnquiryConsent(consent_text=consent_text, consent_version=CONSENT_VERSION,
                                     language=language, source="website_form")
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
