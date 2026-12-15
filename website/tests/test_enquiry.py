import io
import logging
import re
import subprocess
import sys
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import update
from sqlalchemy.orm import Session

from website import manage
from website.app.models import (Enquiry, EnquiryConsent, EnquiryImage, OtpVerification, utcnow)
from website.app.services import db as database, enquiries, otp, validation
from website.config import PROJECT_ROOT, WEBSITE_ROOT

from .conftest import Visitor, image_bytes


def submitted(visitor, **changes):
    assert visitor.save(**changes).status_code == 303
    visitor.verify()
    assert visitor.consent().status_code == 303
    return re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]


def age(app, column, delta, model=OtpVerification):
    with Session(app.extensions["engine"]) as db:
        for row in db.query(model):
            if getattr(row, column):
                setattr(row, column, getattr(row, column) - delta)
        db.commit()


def test_full_journey_stores_enquiry_consent_and_attribution(visitor, rows):
    visitor.get("/painting?utm_source=instagram&utm_medium=paid&utm_campaign=c1&utm_content=v2&fbclid=F1")
    reference = submitted(visitor)
    [row] = rows(Enquiry)
    assert (row.reference_number, row.status, row.mobile_number) == (reference, "submitted", "+919876543210")
    assert (row.campaign_source, row.campaign_medium, row.campaign_name, row.campaign_content,
            row.fbclid) == ("instagram", "paid", "c1", "v2", "F1")
    [consent] = rows(EnquiryConsent)
    assert consent.enquiry_id == row.id and consent.consent_version == "2026-12-v1"
    assert "share my name" in consent.consent_text and consent.consent_timestamp


def test_tamil_consent_text_is_what_gets_stored(visitor, rows):
    visitor.get("/?lang=ta")
    visitor.save()
    visitor.verify()
    visitor.consent(consent_language="ta")
    assert "ஒப்புக்கொள்கிறேன்" in rows(EnquiryConsent)[0].consent_text


@pytest.mark.parametrize("field,value", [
    ("full_name", ""), ("full_name", "A"), ("mobile_number", "12345"), ("mobile_number", "5876543210"),
    ("mobile_number", "98765432101"), ("pincode", "64100"), ("pincode", "041004"),
    ("pincode", "64100A"), ("district", "Chennai"), ("location", "Palladam"),
    ("work_type", "leak"), ("property_type", "villa"), ("description", "short"),
    ("preferred_date", "2000-01-01"), ("preferred_date", "not-a-date"), ("area", "")])
def test_invalid_input_is_rejected_and_preserved(visitor, rows, field, value):
    response = visitor.save(**{field: value, "full_name": value if field == "full_name" else "Kept Name"})
    assert response.status_code == 422
    body = response.get_data(as_text=True)
    assert f'id="{field}-error"' in body
    assert field == "full_name" or 'value="Kept Name"' in body
    assert rows(Enquiry) == []


def test_mobile_formats_and_other_locality(visitor, rows):
    for raw in ("9876543210", "+91 98765-43210", "919876543210", "098765 43210"):
        assert validation.normalize_mobile(raw) == "+919876543210"
    assert visitor.save(location="__other__").status_code == 422
    assert visitor.save(location="__other__", location_other="New Layout").status_code == 303
    assert (rows(Enquiry)[0].location, rows(Enquiry)[0].location_is_other) == ("New Layout", True)


def test_nothing_is_submitted_without_otp_or_consent(visitor, rows):
    visitor.save()
    assert visitor.consent().headers["Location"].endswith("/enquiry/verify")
    visitor.verify()
    for changes in ({"consent": None}, {"consent": "no"}, {"consent_version": "old"}):
        assert visitor.consent(**changes).status_code == 422
    assert rows(Enquiry)[0].status == "draft" and rows(EnquiryConsent) == []
    assert visitor.get("/enquiry/done").status_code == 302


def test_changing_mobile_requires_new_verification(visitor):
    visitor.save()
    visitor.verify()
    visitor.save(mobile_number="9123456780")
    assert visitor.consent().headers["Location"].endswith("/enquiry/verify")


def test_otp_is_hashed_never_logged_and_wrong_code_counts(visitor, rows, caplog):
    caplog.set_level(logging.DEBUG)
    visitor.save()
    visitor.post("/enquiry/otp/send")
    code = visitor.code()
    assert code not in rows(OtpVerification)[0].hashed_code
    wrong = "000000" if code != "000000" else "111111"
    assert visitor.post("/enquiry/otp/verify", {"code": wrong}).status_code == 422
    assert rows(OtpVerification)[0].attempts == 1
    assert code not in caplog.text and "9876543210" not in caplog.text


def test_otp_attempt_limit(visitor, rows):
    visitor.save()
    visitor.post("/enquiry/otp/send")
    code = visitor.code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert visitor.post("/enquiry/otp/verify", {"code": wrong}).status_code == 422
    assert visitor.post("/enquiry/otp/verify", {"code": code}).status_code == 422
    assert rows(OtpVerification)[0].verified_at is None


def test_otp_expiry_and_verification_lifetime(app, visitor):
    visitor.save()
    visitor.post("/enquiry/otp/send")
    code = visitor.code()
    age(app, "expires_at", timedelta(minutes=6))
    response = visitor.post("/enquiry/otp/verify", {"code": code})
    assert response.status_code == 422 and "expired" in response.get_data(as_text=True)
    age(app, "created_at", timedelta(minutes=2))
    visitor.verify()
    age(app, "verified_at", timedelta(minutes=31))
    assert visitor.consent().headers["Location"].endswith("/enquiry/verify")


def test_otp_cooldown_and_resend_invalidates_old_code(app, visitor):
    visitor.save()
    visitor.post("/enquiry/otp/send")
    old = visitor.code()
    assert visitor.post("/enquiry/otp/send").status_code == 429
    age(app, "created_at", timedelta(seconds=61))
    assert visitor.post("/enquiry/otp/send").status_code == 303
    if visitor.code() != old:
        assert visitor.post("/enquiry/otp/verify", {"code": old}).status_code == 422


def test_otp_per_number_limit_across_visitors(app):
    for number in range(otp.PER_MOBILE_HOUR + 1):
        visitor = Visitor(app, ip=f"10.0.0.{number}")
        visitor.save()
        status = visitor.post("/enquiry/otp/send").status_code
        assert status == (303 if number < otp.PER_MOBILE_HOUR else 429)
        age(app, "created_at", timedelta(seconds=61))


def test_otp_per_ip_limit(app, monkeypatch):
    monkeypatch.setattr(otp, "PER_IP_HOUR", 2)
    for number in range(3):
        visitor = Visitor(app)
        visitor.save(mobile_number=f"987654320{number}")
        assert visitor.post("/enquiry/otp/send").status_code == (303 if number < 2 else 429)


def test_otp_daily_limit(settings):
    from dataclasses import replace
    from website.app import create_app
    app = create_app(replace(settings, otp_daily_limit=1))
    for number, expected in ((0, 303), (1, 429)):
        visitor = Visitor(app, ip=f"10.0.1.{number}")
        visitor.save(mobile_number=f"987654321{number}")
        assert visitor.post("/enquiry/otp/send").status_code == expected


def test_draft_saves_are_rate_limited(visitor, monkeypatch):
    monkeypatch.setattr(enquiries, "SAVES_PER_IP_HOUR", 2)
    assert [visitor.save().status_code for _ in range(3)] == [303, 303, 429]


def test_duplicates_are_prevented_but_repeat_requests_allowed(visitor, rows, plumbing):
    visitor.save()
    first_token = visitor.session("form_token")
    visitor.save()
    assert len(rows(Enquiry)) == 1
    visitor.verify()
    visitor.consent()
    reference = rows(Enquiry)[0].reference_number
    assert visitor.consent().headers["Location"].endswith("/enquiry/done")
    assert visitor.save().headers["Location"].endswith("/enquiry/done")  # Back button resubmit.
    assert len(rows(Enquiry)) == 1 and rows(Enquiry)[0].reference_number == reference
    assert len(rows(EnquiryConsent)) == 1
    visitor.get("/enquiry")  # A genuine new request from the same person.
    assert visitor.session("form_token") != first_token
    age_otp = timedelta(seconds=61)
    age(visitor.app, "created_at", age_otp)
    # A different service from the same mobile is a genuinely new request.
    assert submitted(visitor, service_category="plumbing", work_type="leak") != reference
    assert len(rows(Enquiry)) == 2


def test_other_visitors_cannot_see_an_enquiry(app, visitor):
    reference = submitted(visitor)
    stranger = Visitor(app)
    for path in ("/enquiry/done", "/enquiry/consent", "/enquiry/verify", "/enquiry"):
        body = stranger.get(path).get_data(as_text=True)
        assert reference not in body and "9876543210" not in body and "Test Person" not in body
    for path in (f"/enquiry/{reference}", "/enquiries", "/api/enquiries", "/data/enquiries.db",
                 "/static/../config.py"):
        assert stranger.get(path).status_code == 404
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    assert routes == {"/", "/painting", "/plumbing", "/privacy", "/terms", "/favicon.ico", "/language",
                      "/enquiry", "/enquiry/verify", "/enquiry/otp/send", "/enquiry/otp/verify",
                      "/enquiry/consent", "/enquiry/done", "/static/<path:filename>",
                      # Phase 4: the provider portal (sign-in required) and the customer's private consent link.
                      "/provider", "/provider/login", "/provider/logout", "/provider/leads/<int:rid>",
                      "/provider/leads/<int:rid>/claim", "/provider/leads/<int:rid>/reject",
                      "/provider/leads/<int:rid>/contacted", "/lead-consent/<token>",
                      # Phase 5: the provider's own billing (sign-in required).
                      "/provider/billing", "/provider/billing/pay", "/provider/billing/records/<int:bid>",
                      "/provider/billing/records/<int:bid>/dispute", "/provider/billing/proof/<int:sid>"}


def test_stale_review_page_cannot_submit_another_draft(visitor, rows):
    visitor.save()
    visitor.verify()
    assert visitor.consent(form_token="stale").headers["Location"].endswith("/enquiry")
    assert rows(Enquiry)[0].status == "draft"


def test_html_is_escaped_and_control_characters_removed(visitor, rows):
    visitor.save(full_name="<script>x</script>", area="A\x1b[2J rea")
    visitor.verify()
    body = visitor.get("/enquiry/consent").get_data(as_text=True)
    assert "<script>x" not in body and "&lt;script&gt;" in body
    assert "\x1b" not in rows(Enquiry)[0].area
    assert visitor.save(full_name="Robert'); DROP TABLE customer_enquiries;--").status_code == 303
    assert len(rows(Enquiry)) == 1


def stored(settings):
    return sorted(settings.upload_dir.iterdir())


def test_images_are_reencoded_private_and_stripped(visitor, rows, settings):
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraMake"
    photo = image_bytes(exif=exif.tobytes())
    assert b"SecretCameraMake" in photo
    assert visitor.save(images=[("../../evil.php.jpg", photo + b"<?php evil(); ?>"),
                                ("b.png", image_bytes("PNG")),
                                ("c.webp", image_bytes("WEBP", size=(4000, 100)))]).status_code == 303
    files = stored(settings)
    assert len(files) == 3
    for path in files:
        data = path.read_bytes()
        assert b"SecretCameraMake" not in data and b"<?php" not in data
        assert path.stat().st_mode & 0o777 == 0o600
        assert re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp)", path.name)
        assert max(Image.open(path).size) <= 2000
        assert visitor.get(f"/static/{path.name}").status_code == 404
    assert rows(EnquiryImage)[0].original_filename == "evil.php.jpg"
    assert WEBSITE_ROOT not in settings.upload_dir.parents


@pytest.mark.parametrize("files", [
    [("a.jpg", b"not an image")], [("a.jpg", b"<?php ?>")], [("a.gif", image_bytes("GIF"))],
    [("a.jpg", b"\xff" * (5 * 1024 * 1024 + 1))], [(f"{i}.jpg", image_bytes()) for i in range(4)],
    [("ok.jpg", image_bytes()), ("bad.jpg", b"nope")]])
def test_bad_uploads_are_rejected_without_writing(visitor, rows, settings, files):
    response = visitor.save(images=files)
    assert response.status_code == 422 and 'id="images-error"' in response.get_data(as_text=True)
    assert stored(settings) == [] and rows(Enquiry) == []


def test_oversized_request_is_rejected(visitor):
    assert visitor.save(images=[("a.jpg", b"0" * (17 * 1024 * 1024))]).status_code == 413


def test_replacing_and_removing_images_deletes_old_files(visitor, settings, rows):
    visitor.save(images=[("a.jpg", image_bytes())])
    first = stored(settings)
    visitor.save()
    assert stored(settings) == first  # Editing text keeps the photos.
    visitor.save(images=[("b.jpg", image_bytes())])
    assert len(stored(settings)) == 1 and stored(settings) != first
    visitor.save(remove_images="yes")
    assert stored(settings) == [] and rows(EnquiryImage) == []


def test_storage_limit_and_disk_errors(settings, monkeypatch, rows):
    from dataclasses import replace
    from website.app import create_app
    full = Visitor(create_app(replace(settings, max_storage_bytes=10)))
    assert full.save(images=[("a.jpg", image_bytes())]).status_code == 507
    low = Visitor(create_app(replace(settings, min_free_bytes=10**18)))
    assert low.save(images=[("a.jpg", image_bytes())]).status_code == 507
    assert stored(settings) == [] and rows(Enquiry) == []

    def explode(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("website.app.services.images.os.fdopen", explode)
    assert Visitor(create_app(settings)).save(images=[("a.jpg", image_bytes())]).status_code == 507
    assert stored(settings) == [] and rows(Enquiry) == []


def test_old_drafts_are_purged_and_submitted_ones_kept(app, visitor, settings, rows):
    submitted(visitor, mobile_number="9123456780")
    other = Visitor(app)
    other.save(images=[("a.jpg", image_bytes())])
    age(app, "updated_at", timedelta(hours=25), model=Enquiry)
    assert enquiries.purge_stale(app.extensions["engine"], settings) == 1
    assert [e.status for e in rows(Enquiry)] == ["submitted"] and stored(settings) == []


def test_manage_commands(visitor, settings, capsys):
    reference = submitted(visitor)
    assert manage.main(["list-enquiries"], settings) == 0
    listing = capsys.readouterr().out
    assert reference in listing and "******3210" in listing and "9876543210" not in listing
    assert manage.main(["show-enquiry", reference.lower()], settings) == 0
    shown = capsys.readouterr().out
    assert "+919876543210" in shown and "2026-12-v1" in shown
    assert manage.main(["show-enquiry", "HS-NOPE"], settings) == 1


def test_migration_upgrade_takes_a_backup(tmp_path):
    folder = tmp_path / "m"
    folder.mkdir()
    (folder / "0001_a.sql").write_text("CREATE TABLE a (x);")
    db = tmp_path / "e.db"
    assert database.migrate(db, folder) == 1 and not (tmp_path / "backups").exists()
    (folder / "0002_b.sql").write_text("CREATE TABLE b (x);")
    assert database.migrate(db, folder) == 2
    assert len(list((tmp_path / "backups").iterdir())) == 1


def test_website_never_touches_the_scraped_business_database(tmp_path):
    for path in WEBSITE_ROOT.rglob("*.py"):
        if "tests" in path.parts or path.name == "config.py":
            continue
        source = path.read_text()
        assert "tnscrap" not in source.lower(), path
        assert not re.search(r"^\s*(from|import) backend", source, re.M), path
    # Observe every SQLite open during a real journey, in a clean interpreter.
    script = f"""
import sys
opened = []
sys.addaudithook(lambda event, args: event == "sqlite3.connect" and opened.append(str(args[0])))
from pathlib import Path
from website.app import create_app
from website.config import Settings
from website.tests.conftest import Visitor
tmp = Path({str(tmp_path)!r})
app = create_app(Settings(env="development", db_path=tmp / "e.db", upload_dir=tmp / "u",
                          secret_key="s" * 40, min_free_bytes=0))
v = Visitor(app); v.save(); v.verify(); assert v.consent().status_code == 303
assert opened and all(str(tmp) in name for name in opened), opened
assert not any(m == "backend" or m.startswith("backend.") for m in sys.modules)
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_config_refuses_the_scraped_database(settings):
    from dataclasses import replace
    from website.app import create_app
    from website.config import ConfigError
    with pytest.raises(ConfigError):
        create_app(replace(settings, db_path=PROJECT_ROOT / "data" / "tnscrap.db"))
