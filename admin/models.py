"""Admin tables (schema: website/app/migrations/0002_admin.sql)."""
from datetime import datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from website.app.models import Base, Enquiry, utcnow

ENQUIRY_STATUSES = ("New", "Contacted", "Qualified", "Assigned", "In Progress", "Completed",
                    "Closed", "Rejected")
AGREEMENT_STATES = ("Not Contacted", "Contacted", "Interested", "Approved", "Declined", "Inactive")
CONTACT_STATUSES = ("Not tried", "Reached", "Not reachable")


class AdminUser(Base):
    __tablename__ = "admin_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str]
    password_hash: Mapped[str]
    session_version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class LoginFailure(Base):
    __tablename__ = "admin_login_failures"
    id: Mapped[int] = mapped_column(primary_key=True)
    username_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Workflow(Base):
    __tablename__ = "enquiry_workflow"
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id), primary_key=True)
    status: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class StatusChange(Base):
    __tablename__ = "enquiry_status_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    previous_status: Mapped[str]
    new_status: Mapped[str]
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    changed_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


class Note(Base):
    __tablename__ = "enquiry_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    body: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


class Provider(Base):
    __tablename__ = "providers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    mobile_number: Mapped[str]
    district: Mapped[str]
    locality: Mapped[str | None]
    pincode: Mapped[str | None]
    does_painting: Mapped[bool] = mapped_column(default=False)
    does_plumbing: Mapped[bool] = mapped_column(default=False)
    contact_status: Mapped[str] = mapped_column(default="Not tried")
    agreement_state: Mapped[str] = mapped_column(default="Not Contacted")
    notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    def offers(self, service: str) -> bool:
        return {"painting": self.does_painting, "plumbing": self.does_plumbing}.get(service, False)


class AgreementChange(Base):
    __tablename__ = "provider_agreement_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    previous_state: Mapped[str | None]
    new_state: Mapped[str]
    evidence: Mapped[str | None]
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    changed_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


class Assignment(Base):
    __tablename__ = "enquiry_assignments"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    consent_id: Mapped[int] = mapped_column(ForeignKey("enquiry_consents.id"))
    status: Mapped[str] = mapped_column(default="Active")
    notes: Mapped[str | None]
    assigned_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    assigned_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_by: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    ended_at: Mapped[datetime | None]
    end_reason: Mapped[str | None]
    provider: Mapped[Provider] = relationship()
    admin: Mapped[AdminUser] = relationship(foreign_keys=[assigned_by])
    ender: Mapped[AdminUser | None] = relationship(foreign_keys=[ended_by])
