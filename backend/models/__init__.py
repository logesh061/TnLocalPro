"""SQLAlchemy models. Schema changes also need a new file in backend/migrations/."""
from datetime import date, datetime, timezone

from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

LEAD_STATUSES = ("New", "Verified", "Qualified", "Rejected")
RELEVANCE = ("Painting Contractor", "Related Business", "Paint Shop", "Unrelated", "Uncertain")
VERIFICATION = ("Not Verified", "Verified", "Rejected")
ONBOARDING = ("Not Contacted", "Contacted", "Interested", "Approved")
PRIORITIES = ("High", "Medium", "Low")
SESSION_STATUSES = ("capturing", "completed", "incomplete")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class District(Timestamps, Base):
    __tablename__ = "districts"
    __table_args__ = (UniqueConstraint("state", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(80), default="Tamil Nadu")
    name: Mapped[str] = mapped_column(String(80, collation="NOCASE"))
    active: Mapped[bool] = mapped_column(default=True)


class Location(Timestamps, Base):
    __tablename__ = "locations"
    __table_args__ = (UniqueConstraint("district_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    district_id: Mapped[int] = mapped_column(ForeignKey("districts.id"), index=True)
    name: Mapped[str] = mapped_column(String(120, collation="NOCASE"))
    active: Mapped[bool] = mapped_column(default=True)
    district: Mapped[District] = relationship()


class Service(Timestamps, Base):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120, collation="NOCASE"), unique=True)
    active: Mapped[bool] = mapped_column(default=True)


class SearchPhrase(Timestamps, Base):
    __tablename__ = "service_search_phrases"
    __table_args__ = (UniqueConstraint("service_id", "phrase"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"), index=True)
    phrase: Mapped[str] = mapped_column(String(150, collation="NOCASE"))
    active: Mapped[bool] = mapped_column(default=True)
    service: Mapped[Service] = relationship()


class Campaign(Timestamps, Base):
    __tablename__ = "campaigns"
    __table_args__ = (UniqueConstraint("district_id", "service_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    district_id: Mapped[int] = mapped_column(ForeignKey("districts.id"))
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"), index=True)
    district: Mapped[District] = relationship()
    service: Mapped[Service] = relationship()


class CaptureSession(Timestamps, Base):
    __tablename__ = "capture_sessions"
    __table_args__ = (CheckConstraint("status IN ('capturing','completed','incomplete')"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    # Where we searched. It says nothing about where a business actually is.
    search_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    search_phrase_id: Mapped[int] = mapped_column(ForeignKey("service_search_phrases.id"))
    search_query: Mapped[str] = mapped_column(Text)
    maps_url: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="capturing")
    reached_end: Mapped[bool] = mapped_column(default=False)
    completed_at: Mapped[datetime | None]
    campaign: Mapped[Campaign] = relationship()
    search_location: Mapped[Location] = relationship()


class Business(Timestamps, Base):
    __tablename__ = "businesses"
    id: Mapped[int] = mapped_column(primary_key=True)
    place_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    feature_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(250))
    name_key: Mapped[str] = mapped_column(String(250), index=True)
    phone_raw: Mapped[str | None] = mapped_column(String(40))
    phone_key: Mapped[str | None] = mapped_column(String(15), index=True)
    website: Mapped[str | None] = mapped_column(Text)
    address: Mapped[str | None] = mapped_column("business_address", Text)
    address_key: Mapped[str | None] = mapped_column(Text)
    maps_url: Mapped[str] = mapped_column(Text, index=True)
    rating: Mapped[float | None]
    review_count: Mapped[int | None]
    latitude: Mapped[float | None] = mapped_column("business_latitude")
    longitude: Mapped[float | None] = mapped_column("business_longitude")
    # Set by a person only; cleared when the address or coordinates change.
    location_verified: Mapped[bool] = mapped_column(default=False)
    category: Mapped[str | None] = mapped_column(String(120))
    phones: Mapped[list["BusinessPhone"]] = relationship(order_by="BusinessPhone.created_at")


class BusinessPhone(Timestamps, Base):
    __tablename__ = "business_phones"
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), primary_key=True)
    number: Mapped[str] = mapped_column(String(40), primary_key=True)  # key, else raw
    phone_raw: Mapped[str] = mapped_column(String(40))
    phone_key: Mapped[str | None] = mapped_column(String(15), index=True)


class Lead(Timestamps, Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("business_id", "service_id"),
        CheckConstraint("status IN ('New','Verified','Qualified','Rejected')"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"))
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id"), index=True)
    # Where this lead was first discovered; later sightings are in session_businesses.
    first_session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="New", index=True)
    notes: Mapped[str | None] = mapped_column(Text)  # Internal notes.
    # Management fields, set by a person only (schema: migration 0005).
    service_relevance: Mapped[str] = mapped_column(String(20), default="Uncertain", index=True)
    verification_status: Mapped[str] = mapped_column(String(12), default="Not Verified", index=True)
    onboarding_status: Mapped[str] = mapped_column(String(14), default="Not Contacted", index=True)
    contact_priority: Mapped[str] = mapped_column(String(6), default="Medium")
    last_contacted_on: Mapped[date | None]
    business: Mapped[Business] = relationship()
    service: Mapped[Service] = relationship()
    first_session: Mapped[CaptureSession] = relationship()


class SessionBusiness(Timestamps, Base):
    __tablename__ = "session_businesses"
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), primary_key=True, index=True)
    raw_record: Mapped[str | None] = mapped_column(Text)  # As captured, all fields.
    is_sponsored: Mapped[bool | None]  # None: this sighting could not tell.


class UploadBatch(Timestamps, Base):
    __tablename__ = "upload_batches"
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    receipt: Mapped[str] = mapped_column(Text)


class SeedEntry(Timestamps, Base):
    __tablename__ = "seed_entries"
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    row_id: Mapped[int]
