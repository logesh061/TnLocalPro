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
                                   upload_dir=tmp_path / "uploads", secret_key="w" * 40,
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
    return {"name": "Test Painter", "mobile_number": "9000000001", "district": "Coimbatore",
            "locality": "Peelamedu", "pincode": "641004", "services": "painting",
            "contact_status": "Reached", "agreement_state": "Approved",
            "agreement_confirmed": "yes", "evidence": "Agreed by phone on 4 Dec 2026", **changes}


@pytest.fixture
def provider(admin):
    def create(**changes):
        response = admin.post("/providers/new", provider_form(**changes))
        assert response.status_code == 303, response.get_data(as_text=True)
        return int(response.headers["Location"].rsplit("/", 1)[1])
    return create
