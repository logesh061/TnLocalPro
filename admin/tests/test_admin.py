import logging
import re
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin import auth, manage, services
from admin.models import (AdminUser, AgreementChange, Assignment, Note, Provider, StatusChange,
                          Workflow)
from website.app.models import Enquiry, EnquiryConsent, OtpVerification
from website.app.services import enquiries

from .conftest import BASE, PASSWORD, Admin, provider_form


def test_every_route_requires_login(app, anonymous, submit):
    reference = submit(images=1)
    values = {"reference": reference, "image_id": 1, "ident": 1, "code": "CBE", "work_type": "interior", "sid": 1, "did": 1, "aid": 1}
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.endpoint in ("static", "login"):
            continue
        path = re.sub(r"<(?:[^:>]+:)?([^>]+)>", lambda m: str(values[m[1]]), rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            response = anonymous.get(path) if method == "GET" else anonymous.post(path)
            assert response.status_code == 303 and response.headers["Location"] == "/login", (method, path)
            body = response.get_data(as_text=True)
            assert reference not in body and "Test Person" not in body
            checked += 1
    assert checked >= 15
    assert anonymous.get("/anything").status_code == 303
    assert anonymous.get("/enquiry_uploads/x.jpg").status_code == 303


def test_login_logout_and_cookie_replay(app, anonymous):
    anonymous.get("/login")
    before = anonymous.token()
    assert anonymous.login("wrong-password-here").status_code == 401
    assert anonymous.login(username="nobody").status_code == 401
    response = anonymous.login()
    assert response.status_code == 303
    cookie = response.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=Strict"))
    assert anonymous.get("/").status_code == 200 and anonymous.token() != before
    stolen = anonymous.client.get_cookie("homeservices_admin", domain="127.0.0.1").value
    assert anonymous.post("/logout").status_code == 303
    assert anonymous.get("/").status_code == 303
    thief = app.test_client()
    thief.set_cookie("homeservices_admin", stolen, domain="127.0.0.1")
    assert thief.get("/", base_url=BASE).status_code == 303


def test_sessions_expire_and_password_reset_signs_out(app, admin):
    with admin.client.session_transaction(base_url=BASE) as data:
        data["seen"] -= auth.IDLE_SECONDS + 1
    assert admin.get("/").status_code == 303
    admin.login()
    with admin.client.session_transaction(base_url=BASE) as data:
        data["started"] -= auth.ABSOLUTE_SECONDS + 1
    assert admin.get("/").status_code == 303
    admin.login()
    with Session(app.extensions["engine"]) as db:
        auth.set_password(db, "operator", "another-test-password", create=False)
    assert admin.get("/").status_code == 303
    assert admin.login().status_code == 401


def test_login_rate_limit(anonymous):
    for _ in range(auth.PER_USERNAME):
        assert anonymous.login("wrong-password-here").status_code == 401
    response = anonymous.login()  # Even the right password is refused now.
    assert response.status_code == 401 and "Too many" in response.get_data(as_text=True)


def test_password_is_hashed_and_never_logged(app, anonymous, rows, caplog):
    caplog.set_level(logging.DEBUG)
    anonymous.login()
    [user] = [u for u in rows(AdminUser) if u.username != "@system"]
    assert user.password_hash.startswith("scrypt:") and PASSWORD not in user.password_hash
    assert PASSWORD not in caplog.text


def test_manage_commands(settings, capsys):
    from admin.app import create_app
    create_app(settings)
    answers = lambda value: (lambda prompt: value)
    assert manage.main(["create-admin", "owner"], settings, answers("short")) == 1
    assert manage.main(["create-admin", "owner"], settings, answers("long-enough-password")) == 0
    assert manage.main(["create-admin", "OWNER"], settings, answers("long-enough-password")) == 1
    assert manage.main(["reset-password", "owner"], settings, answers("a-different-password")) == 0
    assert manage.main(["reset-password", "ghost"], settings, answers("a-different-password")) == 1
    typed = iter(["one-long-password", "other-long-password"])
    assert manage.main(["create-admin", "x_y"], settings, lambda prompt: next(typed)) == 1


def test_csrf_is_required(admin, submit, rows):
    reference = submit()
    for path, data in ((f"/enquiries/{reference}/status", {"status": "Closed"}),
                       (f"/enquiries/{reference}/notes", {"body": "x"}),
                       ("/providers/new", provider_form()), ("/logout", {}),
                       ("/login", {"username": "operator", "password": PASSWORD})):
        assert admin.post(path, data, csrf=False).status_code == 400
        assert admin.post(path, {**data, "csrf_token": "wrong"}, csrf=False).status_code == 400
    assert rows(Workflow) == [] and rows(Note) == [] and rows(Provider) == []


def test_headers_and_host(app, admin):
    response = admin.get("/")
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Cache-Control"] == "no-store"
    assert app.test_client().get("/login", base_url="http://evil.example").status_code == 403
    assert app.test_client().get("/login", base_url="http://192.168.1.10:8781").status_code == 403


def test_list_search_filters_and_order(admin, submit, plumbing):
    first = submit(full_name="Anand Kumar")
    second = submit(full_name="Bala", district="Tiruppur", location="Palladam",
                    service_category="plumbing", work_type="leak", mobile_number="9111122222")
    listing = admin.text("/enquiries")
    assert listing.index(second) < listing.index(first)  # Newest first.

    def found(**form):
        body = admin.post("/enquiries", form).get_data(as_text=True)
        return {r for r in (first, second) if r in body}

    assert found(q="anand") == {first}
    assert found(q=second.lower()) == {second}
    assert found(q="91111 22222") == {second}
    assert found(q="+91 9111122222") == {second}
    assert found(q="%") == set() and found(q="_") == set()
    assert found(q="' OR 1=1 --") == set()
    assert found(district="Tiruppur") == {second}
    assert found(service="painting") == {first}
    assert found(status="New") == {first, second}
    admin.post(f"/enquiries/{first}/status", {"status": "Contacted"})
    assert found(status="Contacted") == {first} and found(status="New") == {second}
    assert first in admin.text("/enquiries?status=Contacted")
    assert second not in admin.text("/enquiries?status=Contacted")


def test_pagination_and_overview(admin, submit, monkeypatch):
    monkeypatch.setattr(services, "PAGE_SIZE", 2)
    references = [submit() for _ in range(3)]
    assert "Page 1 of 2" in admin.text("/enquiries")
    last = admin.post("/enquiries", {"page": "2"}).get_data(as_text=True)
    assert references[0] in last and references[2] not in last
    assert "Page 2 of 2" in admin.post("/enquiries", {"page": "99"}).get_data(as_text=True)
    overview = admin.text("/")
    assert re.search(r"Total</span><strong>3<", overview) and re.search(r"Verification pending</span><strong>3<", overview)


def test_drafts_are_not_shown(admin, website, rows):
    from website.tests.conftest import Visitor
    Visitor(website).save(full_name="Unfinished Person")
    assert "Unfinished Person" not in admin.text("/enquiries")


def test_detail_shows_consent_verification_and_escapes(admin, submit):
    reference = submit(description="<script>alert(1)</script> needs painting")
    body = admin.text(f"/enquiries/{reference}")
    for expected in ("Test Person", "641004", "2026-12-v1", "OTP verified", "share my name"):
        assert expected in body
    assert "<script>" not in body and "&lt;script&gt;" in body
    assert admin.get("/enquiries/HS-NOPE").status_code == 404


def test_photos_need_login_and_ownership(admin, app, submit, settings):
    first, second = submit(images=1), submit(images=1)
    path = f"/enquiries/{first}/images/1"
    response = admin.get(path)
    assert response.status_code == 200 and response.mimetype == "image/jpeg"
    assert response.headers["Cache-Control"] == "no-store"
    assert Admin(app).get(path).status_code == 303
    assert admin.get(f"/enquiries/{second}/images/1").status_code == 404
    assert admin.get(f"/enquiries/{first}/images/999").status_code == 404
    for file in settings.upload_dir.iterdir():
        assert admin.get(f"/static/{file.name}").status_code == 404


def test_status_history_is_kept_and_append_only(admin, submit, rows, app):
    reference = submit()
    for status in ("Contacted", "Contacted", "On Hold"):
        admin.post(f"/enquiries/{reference}/status", {"status": status, "reason": "Customer asked to wait"})
    admin.post(f"/enquiries/{reference}/status", {"status": "Bogus"})
    assert [(c.previous_status, c.new_status, c.admin_id) for c in rows(StatusChange)] == [
        ("New", "Contacted", 1), ("Contacted", "On Hold", 1)]
    for statement in ("DELETE FROM enquiry_status_history", "UPDATE enquiry_status_history SET new_status='New'"):
        with pytest.raises(IntegrityError), Session(app.extensions["engine"]) as db:
            db.execute(text(statement))


def test_notes_have_author_and_stay_private(admin, submit, rows, website):
    reference = submit()
    admin.post(f"/enquiries/{reference}/notes", {"body": "Call after 6pm <b>"})
    admin.post(f"/enquiries/{reference}/notes", {"body": "   "})
    [note] = rows(Note)
    assert note.admin_id == 1 and note.created_at
    body = admin.text(f"/enquiries/{reference}")
    assert "Call after 6pm &lt;b&gt;" in body and "by operator" in body
    public = website.test_client().get("/enquiry/done", base_url="http://127.0.0.1:8780")
    assert "Call after" not in public.get_data(as_text=True)


def test_provider_create_and_edit_basics(admin, provider, rows):
    for changes in ({"mobile_number": "123"}, {"services": []}, {"district": "Chennai"},
                    {"pincode": "12"}, {"name": ""}, {"business_address": ""}):
        assert admin.post("/providers/new", provider_form(**changes)).status_code == 422, changes
    assert rows(Provider) == []
    ident = provider(stage="Interested")
    assert admin.post("/providers/new", provider_form()).status_code == 422  # Duplicate mobile.
    assert admin.post(f"/providers/{ident}", provider_form(name="Renamed")).status_code == 303
    assert rows(Provider)[0].name == "Renamed" and rows(Provider)[0].onboarding_status == "Interested"
    assert "Renamed" in admin.text("/providers")


def assign(admin, reference, ident, **extra):
    """Qualify the enquiry first (only a Qualified enquiry can be assigned), then assign."""
    from .conftest import qualify
    qualify(admin, reference)
    admin.post(f"/enquiries/{reference}/assign", {"provider_id": str(ident), **extra})


def flashed(admin, reference):
    return admin.text(f"/enquiries/{reference}")


def test_assignment_succeeds_and_records_who_when_and_consent(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident, notes="Spoke to them")
    [row] = rows(Assignment)
    assert (row.provider_id, row.status, row.assigned_by, row.notes) == (ident, "Active", 1, "Spoke to them")
    assert row.consent_id and row.assigned_at
    assert rows(Workflow)[0].status == "Assigned"


@pytest.mark.parametrize("changes,reason", [
    ({"agreement_state": "Interested"}, "not approved"), ({"is_active": "no", "active_reason": "On leave"}, "inactive"),
    ({"agreement_state": "Declined"}, "rejected"),
    ({"district": "Tiruppur", "locality": "Palladam", "localities": ["TPR-palladam"]}, "does not cover any place")])
def test_assignment_blocked_for_unsuitable_providers(admin, submit, provider, rows, changes, reason):
    reference, ident = submit(), provider(**changes)
    assign(admin, reference, ident, confirm_area="yes")
    assert rows(Assignment) == [] and reason in flashed(admin, reference)


@pytest.mark.parametrize("breakage", ["missing", "unknown_version"])
def test_assignment_blocked_without_consent(admin, submit, provider, rows, app, breakage):
    reference, ident = submit(), provider()
    with Session(app.extensions["engine"]) as db:
        if breakage == "missing":
            db.execute(delete(EnquiryConsent))
        else:
            db.execute(text("DROP TRIGGER consent_no_update"))  # Simulate corrupted data.
            db.query(EnquiryConsent).one().consent_version = "other-v9"
        db.commit()
    assert "Assignment is blocked" in admin.text(f"/enquiries/{reference}")
    assign(admin, reference, ident)
    assert rows(Assignment) == []        # It cannot even be qualified without a valid consent.
    assert all(w.status != "Qualified" for w in rows(Workflow))


def test_locality_mismatch_needs_confirmation(admin, submit, provider, rows):
    reference, ident = submit(), provider(localities=["CBE-singanallur", "TPR-palladam"])
    assign(admin, reference, ident)
    assert rows(Assignment) == []
    assign(admin, reference, ident, confirm_area="yes")
    assert len(rows(Assignment)) == 1


def test_reassignment_is_explicit_and_history_is_kept(admin, submit, provider, rows, app):
    reference = submit()
    one, two = provider(), provider(name="Second", mobile_number="9000000002")
    assign(admin, reference, one)
    for extra in ({}, {"reason": "Not available"}, {"confirm_reassign": "yes"}):
        assign(admin, reference, two, **extra)
        assert [a.provider_id for a in rows(Assignment)] == [one]
    assign(admin, reference, two, confirm_reassign="yes", reason="Not available")
    assert [(a.provider_id, a.status) for a in rows(Assignment)] == [(one, "Replaced"), (two, "Active")]
    assert rows(Assignment)[0].end_reason == "Not available" and rows(Assignment)[0].ended_by == 1
    admin.post(f"/enquiries/{reference}/unassign", {"reason": "Customer cancelled"})
    assert [a.status for a in rows(Assignment)] == ["Replaced", "Cancelled"]
    with pytest.raises(IntegrityError), Session(app.extensions["engine"]) as db:
        db.execute(text("DELETE FROM enquiry_assignments"))
    with pytest.raises(IntegrityError), Session(app.extensions["engine"]) as db:
        db.execute(text("UPDATE enquiry_assignments SET status='Active'"))  # Two active rows.


def test_verification_record_survives_cleanup(website, settings, submit, rows, app):
    submit()
    with Session(app.extensions["engine"]) as db:
        for row in db.query(OtpVerification):
            row.created_at -= timedelta(days=5)
        db.commit()
    enquiries.purge_stale(website.extensions["engine"], website.config["SETTINGS"])
    assert len(rows(OtpVerification)) == 1 and len(rows(Enquiry)) == 1


def test_upgrade_from_phase_one_keeps_data_and_backs_up(tmp_path):
    import shutil
    from website.app.services import db as database
    old = tmp_path / "old"
    old.mkdir()
    shutil.copy(database.MIGRATIONS / "0001_initial.sql", old)
    path = tmp_path / "e.db"
    database.migrate(path, old)
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO rate_events (key_hash, created_at) VALUES ('k', '2026-01-01')")
    c.close()
    assert database.migrate(path) == 9
    [copy] = (tmp_path / "backups").iterdir()
    with sqlite3.connect(copy) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    c = sqlite3.connect(path)
    assert c.execute("SELECT count(*) FROM rate_events").fetchone()[0] == 1
    c.close()


def test_admin_never_uses_the_scraped_database(settings):
    from dataclasses import replace
    from admin.app import create_app
    from website.config import PROJECT_ROOT
    with pytest.raises(ValueError):
        create_app(replace(settings, db_path=PROJECT_ROOT / "data" / "tnscrap.db"))
    for path in (PROJECT_ROOT / "admin").rglob("*.py"):
        # Only backup/restore (and the settings and routes that feed it) may know the file.
        if "tests" not in path.parts and path.name not in ("app.py", "config.py", "transfer.py"):
            assert "tnscrap" not in path.read_text().lower(), path


def test_no_password_mode_is_opt_in(settings, submit, rows, app):
    from dataclasses import replace
    from admin.app import create_app
    assert settings.no_password is False
    reference = submit()
    open_app = create_app(replace(settings, no_password=True, env="development"))
    visitor = Admin(open_app)
    assert reference in visitor.text("/enquiries") and "No password mode" in visitor.text("/")
    assert visitor.get("/login").headers["Location"] == "/"
    path = f"/enquiries/{reference}/notes"
    assert visitor.post(path, {"body": "x"}, csrf=False).status_code == 400  # CSRF still applies.
    visitor.get(f"/enquiries/{reference}")
    assert visitor.post(path, {"body": "hello"}).status_code == 303
    assert len(rows(Note)) == 1
    assert open_app.test_client().get("/", base_url="http://evil.example").status_code == 403
    # With the password on again, the local account cannot be used to log in.
    for password in ("", "!", PASSWORD):
        assert Admin(app).login(password, auth.LOCAL_USER).status_code == 401
    assert Admin(app).get("/").status_code == 303
