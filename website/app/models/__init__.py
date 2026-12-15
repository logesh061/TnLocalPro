"""SQLAlchemy models. Schema changes also need a new file in app/migrations/."""
from datetime import datetime, timezone

from sqlalchemy import ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Enquiry(Base):
    __tablename__ = "customer_enquiries"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference_number: Mapped[str | None]
    submission_token: Mapped[str]
    status: Mapped[str] = mapped_column(default="draft")
    full_name: Mapped[str]
    mobile_number: Mapped[str]
    district: Mapped[str]
    location: Mapped[str]
    location_is_other: Mapped[bool] = mapped_column(default=False)
    area: Mapped[str]
    pincode: Mapped[str]
    service_category: Mapped[str]
    work_type: Mapped[str]
    description: Mapped[str]
    preferred_date: Mapped[str]
    property_type: Mapped[str]
    language: Mapped[str]
    campaign_source: Mapped[str | None]
    campaign_medium: Mapped[str | None]
    campaign_name: Mapped[str | None]
    campaign_content: Mapped[str | None]
    fbclid: Mapped[str | None]
    submitted_at: Mapped[datetime | None]
    otp_verified_at: Mapped[datetime | None]  # When the mobile number was verified, if known.
    district_id: Mapped[int | None] = mapped_column()
    location_id: Mapped[int | None] = mapped_column()
    confirmed_new_job: Mapped[bool] = mapped_column(default=False)  # Customer ticked "different job".
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    images: Mapped[list["EnquiryImage"]] = relationship(
        cascade="all, delete-orphan", order_by="EnquiryImage.id")
    consent: Mapped["EnquiryConsent | None"] = relationship(cascade="all, delete-orphan")


class EnquiryImage(Base):
    __tablename__ = "enquiry_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey("customer_enquiries.id"))
    random_filename: Mapped[str]
    original_filename: Mapped[str]
    mime_type: Mapped[str]
    file_size: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class OtpVerification(Base):
    __tablename__ = "enquiry_otp_verifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int | None] = mapped_column(ForeignKey("customer_enquiries.id"))
    mobile_number: Mapped[str]
    ip_hash: Mapped[str]
    hashed_code: Mapped[str]
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(default=0)
    verified_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class EnquiryConsent(Base):
    __tablename__ = "enquiry_consents"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey("customer_enquiries.id"))
    consent_text: Mapped[str]
    consent_version: Mapped[str]
    language: Mapped[str]
    source: Mapped[str] = mapped_column(default="website_form")
    consent_timestamp: Mapped[datetime] = mapped_column(default=utcnow)


class RateEvent(Base):
    __tablename__ = "rate_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    key_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
