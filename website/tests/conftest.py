import io
import re
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from website.app import create_app
from website.app.services import validation
from website.config import Settings

BASE = "http://127.0.0.1:8780"


@pytest.fixture
def settings(tmp_path):
    return Settings(env="development", db_path=tmp_path / "enquiries.db",
                    upload_dir=tmp_path / "uploads", secret_key="t" * 40, min_free_bytes=0)


@pytest.fixture
def app(settings):
    return create_app(settings)


def set_active(app, table, where, active):
    """Switch a configured service, district or location on or off, as an admin would."""
    from sqlalchemy import text
    with Session(app.extensions["engine"]) as db:
        db.execute(text(f"UPDATE {table} SET active = :a WHERE {where}"), {"a": int(active)})
        db.commit()


@pytest.fixture
def plumbing(app):
    """Plumbing is a future service, off by default. Tests that need it switch it on."""
    set_active(app, "services", "code = 'plumbing'", True)


def image_bytes(kind="JPEG", size=(40, 30), **save):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format=kind, **save)
    return out.getvalue()


class Visitor:
    """A browser: keeps cookies and sends the CSRF token it was given."""

    def __init__(self, app, ip="127.0.0.1"):
        self.app = app
        self.client = app.test_client()
        self.ip = ip

    def get(self, path):
        return self.client.get(path, base_url=BASE, environ_base={"REMOTE_ADDR": self.ip})

    def session(self, key, default=None):
        with self.client.session_transaction(base_url=BASE) as data:
            return data.get(key, default)

    def post(self, path, data=None, csrf=True):
        data = dict(data or {})
        if csrf:
            if not self.session("csrf"):
                self.get("/")
            data.setdefault("csrf_token", self.session("csrf"))
        return self.client.post(path, data=data, base_url=BASE,
                                environ_base={"REMOTE_ADDR": self.ip},
                                content_type="multipart/form-data")

    def fields(self, **changes):
        return {"full_name": "Test Person", "mobile_number": "98765 43210",
                "district": "Coimbatore", "location": "Peelamedu", "area": "Test Street",
                "pincode": "641004", "service_category": "painting", "work_type": "interior",
                "description": "Two rooms need repainting.",
                "preferred_date": (validation.today() + timedelta(days=3)).isoformat(),
                "property_type": "house", **changes}

    def save(self, images=(), **changes):
        if not self.session("form_token"):
            self.get("/enquiry")
        data = {**self.fields(**changes), "form_token": self.session("form_token")}
        if images:
            data["images"] = [(io.BytesIO(content), name) for name, content in images]
        return self.post("/enquiry", data)

    def code(self):
        return re.search(r'data-dev-code="(\d{6})"', self.get("/enquiry/verify").get_data(as_text=True))[1]

    def verify(self):
        assert self.post("/enquiry/otp/send").status_code == 303
        assert self.post("/enquiry/otp/verify", {"code": self.code()}).status_code == 303

    def consent(self, **changes):
        data = {"form_token": self.session("form_token"), "consent": "yes",
                "consent_version": "2026-12-v1", "consent_language": "en", **changes}
        return self.post("/enquiry/consent", {k: v for k, v in data.items() if v is not None})


@pytest.fixture
def visitor(app):
    return Visitor(app)


@pytest.fixture
def rows(app):
    def query(model):
        with Session(app.extensions["engine"], expire_on_commit=False) as db:
            return db.query(model).order_by(model.id).all()
    return query
