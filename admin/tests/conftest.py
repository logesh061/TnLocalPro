import re

import pytest
from sqlalchemy.orm import Session

from admin import auth
from admin.app import create_app
from admin.config import AdminSettings
from website.app import create_app as create_website
from website.config import Settings
from website.tests.conftest import Visitor, image_bytes

BASE = "https://127.0.0.1:8781"  # https so the test client returns the Secure cookie.
PASSWORD = "test-only-password-123"


@pytest.fixture
def website(tmp_path):
    return create_website(Settings(env="development", db_path=tmp_path / "enquiries.db",
                                   upload_dir=tmp_path / "uploads", secret_key="w" * 40, brand_name="Acme Home Services",
                                   min_free_bytes=0))


@pytest.fixture
def settings(tmp_path, website):
    return AdminSettings("a" * 40, db_path=tmp_path / "enquiries.db", upload_dir=tmp_path / "uploads")


@pytest.fixture
def app(settings):
    app = create_app(settings)
    with Session(app.extensions["engine"]) as db:
        auth.set_password(db, "operator", PASSWORD, create=True)
    return app


class Admin:
    def __init__(self, app):
        self.client = app.test_client()

    def get(self, path):
        return self.client.get(path, base_url=BASE)

    def token(self):
        with self.client.session_transaction(base_url=BASE) as data:
            return data.get("csrf")

    def post(self, path, data=None, csrf=True):
        data = dict(data or {})
        if csrf:
            if not self.token():
                self.get("/login")
            data["csrf_token"] = self.token()
        return self.client.post(path, data=data, base_url=BASE)

    def login(self, password=PASSWORD, username="operator"):
        return self.post("/login", {"username": username, "password": password})

    def text(self, path):
        return self.get(path).get_data(as_text=True)


@pytest.fixture
def anonymous(app):
    return Admin(app)


@pytest.fixture
def admin(app):
    client = Admin(app)
    assert client.login().status_code == 303
    return client


@pytest.fixture
def submit(website):
    """A real submission through the public website."""
    count = [0]

    def run(images=0, **changes):
        count[0] += 1
        visitor = Visitor(website, ip=f"10.1.0.{count[0]}")
        changes.setdefault("mobile_number", f"98765{count[0]:05d}")
        files = [(f"{i}.jpg", image_bytes()) for i in range(images)]
        assert visitor.save(images=files, **changes).status_code == 303
        visitor.verify()
        assert visitor.consent().status_code == 303
        return re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]

    return run


@pytest.fixture
def rows(app):
    def query(model):
        with Session(app.extensions["engine"], expire_on_commit=False) as db:
            return db.query(model).all()
    return query


def provider_form(**changes):
    """The profile form. A painter based in Coimbatore who also covers Palladam (places by code)."""
    form = {"name": "Test Painter", "contact_person": "Ravi Kumar", "mobile_number": "9000000001",
            "business_address": "12 Main Road, Peelamedu", "district": "Coimbatore",
            "locality": "Peelamedu", "pincode": "641004", "services": "painting",
            "painting_types": ["interior", "exterior"], "localities": ["CBE-peelamedu", "TPR-palladam"],
            "accepting_projects": "yes", "contact_status": "Reached"}
    form.update(changes)
    return form


CHECK_KEYS = ("identity", "phone", "house_painting", "capabilities", "coverage", "accepting",
              "contact_person")


def verification_form(**changes):
    form = {f"check_{key}": "yes" for key in CHECK_KEYS}
    form.update({f"evidence_{key}": f"Checked by phone call ({key})" for key in CHECK_KEYS})
    form.update(changes)
    return form


def terms_form(action="Accepted", **changes):
    from datetime import datetime, timedelta
    from website.app.services.validation import IST
    agreed = (datetime.now(IST) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    form = {"action": action, "pricing_model": "Pay per qualified lead", "free_leads": "2",
            "price_rupees": "99", "payment_method": "UPI after each paid lead",
            "dispute_policy": "Duplicate or invalid leads are replaced.", "notes": ""}
    if action == "Accepted":
        form.update(provider_agreed="yes", agreed_at=agreed, evidence="Agreed on a phone call")
    form.update(changes)
    return form


STAGES = ("Prospect", "Contacted", "Interested", "Verification Pending", "Verified",
          "Terms Agreed", "Approved")


def advance(admin, ident, stage):
    """Take a provider to `stage` the real way: status moves, checklist, terms. Raises if refused."""
    def post(path, data):
        response = admin.post(f"/providers/{ident}/{path}", data)
        assert response.status_code == 303
    reach = STAGES.index(stage)
    if reach >= 2:
        post("status", {"status": "Interested"})
    if reach >= 3:
        post("verification", verification_form())
        assert "Verification Pending" in admin.text(f"/providers/{ident}")
    if reach >= 4:
        post("status", {"status": "Verified"})
    if reach >= 5:
        post("terms", terms_form())
        post("status", {"status": "Terms Agreed"})
    if reach >= 6:
        post("status", {"status": "Approved", "confirm_approval": "yes"})


@pytest.fixture
def provider(admin):
    """Create a provider. `stage` is how far onboarding goes (default Approved)."""
    legacy = {"Interested": "Interested", "Declined": "Rejected", "Approved": "Approved"}

    def create(stage="Approved", **changes):
        stage = legacy.get(changes.pop("agreement_state", None), stage)
        changes.pop("agreement_confirmed", None)
        changes.pop("evidence", None)
        deactivate = changes.pop("is_active", None), changes.pop("active_reason", "")
        response = admin.post("/providers/new", provider_form(**changes))
        assert response.status_code == 303, response.get_data(as_text=True)
        ident = int(response.headers["Location"].rsplit("/", 1)[1])
        if stage == "Rejected":
            admin.post(f"/providers/{ident}/status", {"status": "Rejected", "reason": "Not suitable"})
        else:
            advance(admin, ident, stage)
        if deactivate[0] == "no":
            admin.post(f"/providers/{ident}/active", {"is_active": "no", "active_reason": deactivate[1] or "Paused"})
        return ident
    return create


# ---- customer enquiry qualification helpers ------------------------------------------------

ENQUIRY_CHECKS = ("genuine", "service", "location", "project", "willing")


def now_ist(minutes_ago=10):
    from datetime import datetime, timedelta
    from website.app.services.validation import IST
    return (datetime.now(IST) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M")


def contact_form(**changes):
    form = {"attempted_at": now_ist(), "method": "Phone call", "outcome": "Customer confirmed requirement",
            "notes": "Customer confirmed they want the house painted", "next_follow_up_on": ""}
    form.update(changes)
    return form


def project_form(**changes):
    form = {"painting_type": "Interior", "work_kind": "Repainting", "property_type": "house",
            "approx_size_sqft": "1200", "rooms": "4", "floors": "1", "additional_requirements": "Two coats"}
    form.update(changes)
    return form


def checks_form(**changes):
    form = {f"check_{key}": "yes" for key in ENQUIRY_CHECKS}
    form.update({f"evidence_{key}": f"Confirmed on the call ({key})" for key in ENQUIRY_CHECKS})
    form.update(changes)
    return form


def qualify(admin, reference):
    """Qualify an enquiry the real way: contact, project details, checklist, then Qualify."""
    if "Qualified. Every rule holds" in admin.text(f"/enquiries/{reference}"):
        return
    base = f"/enquiries/{reference}"
    admin.post(f"{base}/contact", contact_form())
    admin.post(f"{base}/project", project_form())
    admin.post(f"{base}/checks", checks_form())
    admin.post(f"{base}/qualify", {"confirm_qualify": "yes"})


@pytest.fixture
def plumbing(website):
    """Plumbing is a future service and is off by default; tests that need it switch it on."""
    from website.tests.conftest import set_active
    set_active(website, "services", "code = 'plumbing'", True)
