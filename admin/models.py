"""Admin tables (schema: website/app/migrations/0002_admin.sql)."""
from datetime import date, datetime

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from website.app.models import Base, Enquiry, utcnow

# One status system for customer enquiries. In the customer-verification workflow "New" is
# "Verification Pending" and "Contacted" is "Contacting Customer" (every submitted enquiry has
# already passed OTP at submission, so "Submitted" and "OTP verified" are facts, not states).
ENQUIRY_STATUSES = ("New", "Contacted", "Qualified", "Assigned", "In Progress", "Completed",
                    "Closed", "Rejected", "Unable to Reach", "On Hold")
STATUS_LABELS = {"New": "Verification Pending", "Contacted": "Contacting Customer"}
# "Inactive" is a legacy agreement state, kept so old rows stay valid; whether a provider is
# active is now its own flag (Provider.is_active). New saves cannot choose it.
AGREEMENT_STATES = ("Not Contacted", "Contacted", "Interested", "Approved", "Declined")
LEGACY_AGREEMENT_STATES = ("Inactive",)
# Status moves an admin may make by hand. "Assigned" is reached only by assigning a provider,
# and an assignment is undone only by cancelling it.
TRANSITIONS = {
    "New": ("Contacted", "On Hold", "Rejected", "Closed"),
    "Contacted": ("Unable to Reach", "On Hold", "Rejected", "Closed"),
    "Unable to Reach": ("Contacted", "On Hold", "Rejected", "Closed"),
    "On Hold": ("Contacted", "Unable to Reach", "Rejected", "Closed"),
    "Qualified": ("Contacted", "On Hold", "Rejected", "Closed"),  # Back to Contacted withdraws it.
    "Assigned": ("In Progress",),
    "In Progress": ("Completed",),
    "Completed": ("Closed",),
    "Rejected": ("New",),
    "Closed": (),
}
# Qualified is reached only through qualification.qualify(), never by a plain status change.
# Moves that need a written reason.
REASON_REQUIRED = ("Rejected", "On Hold", "Unable to Reach")
# Provider onboarding: where a painter is in the process. Verification (the checklist) and the
# commercial terms are separate facts; Verified/Terms Agreed/Approved need them (see onboarding.py).
ONBOARDING = ("Prospect", "Contacted", "Interested", "Verification Pending", "Verified",
              "Terms Agreed", "Approved", "Rejected")
ONBOARDING_MOVES = {
    "Prospect": ("Contacted", "Interested", "Rejected"),
    "Contacted": ("Interested", "Rejected"),
    "Interested": ("Contacted", "Verification Pending", "Rejected"),
    "Verification Pending": ("Interested", "Verified", "Rejected"),
    "Verified": ("Verification Pending", "Terms Agreed", "Rejected"),
    "Terms Agreed": ("Verified", "Verification Pending", "Approved", "Rejected"),
    "Approved": ("Terms Agreed", "Verification Pending", "Rejected"),
    "Rejected": ("Prospect",),
}
VERIFICATION = ("Not Started", "In Progress", "Verified")
TERMS_STATUSES = ("Not Presented", "Presented", "Accepted", "Declined")
TEAM_TYPES = ("Own team", "Subcontractors", "Both")
# The verification checklist: (key, label).
CHECK_ITEMS = (
    ("identity", "Business identity verified"),
    ("phone", "Phone number verified"),
    ("house_painting", "House painting service confirmed"),
    ("capabilities", "Interior / exterior capabilities recorded"),
    ("coverage", "Service coverage confirmed"),
    ("accepting", "Currently accepting projects"),
    ("contact_person", "Contact person confirmed"),
)
# Only a Qualified enquiry is given to a provider (Assigned / In Progress are reassignments).
ASSIGNABLE = ("Qualified", "Assigned", "In Progress")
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
    reason: Mapped[str | None]
    follow_up_on: Mapped[date | None]
    qualified_by: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    qualified_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class EnquiryCheck(Base):
    __tablename__ = "enquiry_checks"
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id), primary_key=True)
    item: Mapped[str] = mapped_column(primary_key=True)
    done: Mapped[bool]
    evidence: Mapped[str | None]
    checked_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    checked_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped["AdminUser"] = relationship()


class EnquiryProject(Base):
    __tablename__ = "enquiry_project"
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id), primary_key=True)
    painting_type: Mapped[str | None]
    property_type: Mapped[str | None]
    work_kind: Mapped[str | None]
    approx_size_sqft: Mapped[int | None]
    rooms: Mapped[int | None]
    floors: Mapped[int | None]
    expected_start: Mapped[date | None]
    confirmed_locality: Mapped[str | None]
    confirmed_pincode: Mapped[str | None]
    additional_requirements: Mapped[str | None]
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    reviewed_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class EnquiryContact(Base):
    __tablename__ = "enquiry_contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    attempted_at: Mapped[datetime]
    method: Mapped[str]
    outcome: Mapped[str]
    notes: Mapped[str | None]
    next_follow_up_on: Mapped[date | None]
    recorded_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    recorded_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped["AdminUser"] = relationship()


class DuplicateReview(Base):
    __tablename__ = "enquiry_duplicate_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    duplicate_of_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    decision: Mapped[str]
    reason: Mapped[str]
    reviewed_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    reviewed_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped["AdminUser"] = relationship()


class ConsentEvent(Base):
    __tablename__ = "enquiry_consent_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    consent_id: Mapped[int] = mapped_column(ForeignKey("enquiry_consents.id"))
    event: Mapped[str]
    reason: Mapped[str]
    recorded_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    recorded_at: Mapped[datetime] = mapped_column(default=utcnow)


class EnquiryEvent(Base):
    __tablename__ = "enquiry_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    enquiry_id: Mapped[int] = mapped_column(ForeignKey(Enquiry.id))
    kind: Mapped[str]
    summary: Mapped[str]
    previous_value: Mapped[str | None]
    new_value: Mapped[str | None]
    reason: Mapped[str | None]
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped["AdminUser"] = relationship()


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
    is_active: Mapped[bool] = mapped_column(default=True)
    contact_person: Mapped[str | None]
    alternate_number: Mapped[str | None]
    business_address: Mapped[str | None]
    website: Mapped[str | None]
    maps_url: Mapped[str | None]
    does_interior: Mapped[bool] = mapped_column(default=False)
    does_exterior: Mapped[bool] = mapped_column(default=False)
    does_new_house: Mapped[bool] = mapped_column(default=False)
    does_repainting: Mapped[bool] = mapped_column(default=False)
    service_area_notes: Mapped[str | None]
    team_type: Mapped[str | None]
    accepting_projects: Mapped[bool | None]
    availability_notes: Mapped[str | None]
    min_project_value: Mapped[int | None]
    max_project_value: Mapped[int | None]
    follow_up_on: Mapped[date | None]
    rejection_reason: Mapped[str | None]
    onboarding_status: Mapped[str] = mapped_column(default="Prospect")
    verification_status: Mapped[str] = mapped_column(default="Not Started")
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    verified_at: Mapped[datetime | None]
    verification_notes: Mapped[str | None]
    terms_status: Mapped[str] = mapped_column(default="Not Presented")
    terms_accepted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    coverage: Mapped[list["ProviderCoverage"]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    checks: Mapped[list["ProviderCheck"]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    verifier: Mapped[AdminUser | None] = relationship(foreign_keys=[verified_by])

    def offers(self, service: str) -> bool:
        return {"painting": self.does_painting, "plumbing": self.does_plumbing}.get(service, False)

    @property
    def locality_names(self) -> list[str]:
        """Names of the configured places this provider covers."""
        return sorted((row.location.name for row in self.coverage), key=str.casefold)

    @property
    def checks_done(self) -> dict:
        return {row.item: row for row in self.checks if row.done}


class District(Base):
    __tablename__ = "districts"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str]
    name: Mapped[str]
    active: Mapped[bool]


class Location(Base):
    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str]
    district_id: Mapped[int] = mapped_column(ForeignKey("districts.id"))
    name: Mapped[str]
    active: Mapped[bool]
    district: Mapped[District] = relationship(lazy="joined")


class ProviderCoverage(Base):
    __tablename__ = "provider_coverage"
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"), primary_key=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), primary_key=True)
    location: Mapped[Location] = relationship(lazy="joined")


class ProviderCheck(Base):
    __tablename__ = "provider_checks"
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"), primary_key=True)
    item: Mapped[str] = mapped_column(primary_key=True)
    done: Mapped[bool]
    evidence: Mapped[str | None]
    checked_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    checked_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


class ProviderAgreement(Base):
    __tablename__ = "provider_agreements"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    action: Mapped[str]
    terms_version: Mapped[str]
    pricing_model: Mapped[str]
    free_leads: Mapped[int]
    price_rupees: Mapped[int]
    payment_method: Mapped[str]
    dispute_policy: Mapped[str]
    agreed_at: Mapped[datetime | None]
    evidence: Mapped[str | None]
    notes: Mapped[str | None]
    recorded_by: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    recorded_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


class ProviderEvent(Base):
    __tablename__ = "provider_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    kind: Mapped[str]
    summary: Mapped[str]
    admin_id: Mapped[int] = mapped_column(ForeignKey("admin_users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    admin: Mapped[AdminUser] = relationship()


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


class ActivityChange(Base):
    __tablename__ = "provider_activity_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    previous_active: Mapped[bool]
    new_active: Mapped[bool]
    reason: Mapped[str | None]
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
