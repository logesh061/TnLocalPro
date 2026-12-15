"""Phase 1 regression tests: duplicate enquiries, backups, proxy and rate-limit settings."""
import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from website import backup as backup_cli
from website.app import create_app
from website.app.models import Enquiry, EnquiryImage
from website.app.security import client_address
from website.app.services import backups, enquiries
from website.config import ConfigError, Settings, _proxy_count

from .conftest import Visitor, image_bytes
from .test_enquiry import age, submitted


def person(app, n):
    return Visitor(app, ip=f"10.2.0.{n}")


def age_sent(app, delta):
    with Session(app.extensions["engine"]) as db:
        db.execute(update(Enquiry).values(submitted_at=Enquiry.submitted_at - delta))
        db.commit()


def second_attempt(app, rows, n=2, **changes):
    """The same mobile number submits again, after the OTP cooldown."""
    age(app, "created_at", timedelta(seconds=61))
    visitor = person(app, n)
    assert visitor.save(**changes).status_code == 303
    visitor.verify()
    return visitor, visitor.consent()


# ---- duplicate enquiries ------------------------------------------------------------------

def test_an_accidental_duplicate_is_held_back_with_the_earlier_reference(app, rows):
    first = submitted(person(app, 1))
    visitor, response = second_attempt(app, rows)
    body = response.get_data(as_text=True)
    assert response.status_code == 422 and first in body and 'name="confirm_new"' in body
    assert len(rows(Enquiry)) == 2 and [e.status for e in rows(Enquiry)] == ["submitted", "draft"]


def test_a_repeat_customer_can_confirm_it_is_a_different_job(app, rows):
    first = submitted(person(app, 1))
    visitor, held = second_attempt(app, rows)
    assert held.status_code == 422
    done = visitor.consent(confirm_new="yes")
    assert done.status_code == 303
    new = re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]
    assert new != first and [e.status for e in rows(Enquiry)] == ["submitted", "submitted"]


@pytest.mark.parametrize("changes", [
    {"service_category": "plumbing", "work_type": "leak"},         # another service
    {"district": "Tiruppur", "location": "Palladam", "pincode": "641664"},  # another place
    {"mobile_number": "98765 43211"},                              # another person
])
def test_similar_but_different_enquiries_are_not_duplicates(app, rows, plumbing, changes):
    submitted(person(app, 1))
    visitor, response = second_attempt(app, rows, **changes)
    assert response.status_code == 303 and len(rows(Enquiry)) == 2


def test_same_locality_or_same_pin_counts_as_the_same_place(app, rows):
    submitted(person(app, 1))
    _, by_pin = second_attempt(app, rows, location="Saibaba Colony")   # Same PIN, other locality.
    assert by_pin.status_code == 422
    _, by_locality = second_attempt(app, rows, 3, pincode="641005")    # Same locality, other PIN.
    assert by_locality.status_code == 422


def test_the_same_enquiry_after_the_window_is_allowed(app, rows):
    submitted(person(app, 1))
    age_sent(app, enquiries.DUPLICATE_WINDOW + timedelta(minutes=1))
    _, response = second_attempt(app, rows)
    assert response.status_code == 303 and enquiries.DUPLICATE_WINDOW == timedelta(hours=24)


@pytest.mark.parametrize("closed", ["Rejected", "Closed"])
def test_a_rejected_or_closed_enquiry_does_not_block_a_new_one(app, rows, closed):
    submitted(person(app, 1))
    with Session(app.extensions["engine"]) as db:
        from admin.models import Workflow  # Table comes from the admin migration.
        db.add(Workflow(enquiry_id=rows(Enquiry)[0].id, status=closed))
        db.commit()
    _, response = second_attempt(app, rows)
    assert response.status_code == 303


def test_submitting_the_same_draft_twice_still_gives_one_reference(app, rows):
    visitor = person(app, 1)
    first = submitted(visitor)
    assert visitor.consent().headers["Location"].endswith("/enquiry/done")
    assert len(rows(Enquiry)) == 1 and rows(Enquiry)[0].reference_number == first


# ---- backups ------------------------------------------------------------------------------

@pytest.fixture
def populated(app, settings, tmp_path):
    visitor = person(app, 1)
    reference = submitted_with_photos(visitor)
    return reference, tmp_path / "backups"


def submitted_with_photos(visitor):
    assert visitor.save(images=[("a.jpg", image_bytes()), ("b.jpg", image_bytes(size=(50, 40)))],
                        full_name="Zainab Unique").status_code == 303
    visitor.verify()
    assert visitor.consent().status_code == 303
    return re.search(r"HS-[A-Z2-9]{8}", visitor.get("/enquiry/done").get_data(as_text=True))[0]


def test_backup_copies_database_and_photos_and_can_be_restored(app, settings, populated, rows):
    reference, dest = populated
    snapshot = backups.run(settings.db_path, settings.upload_dir, dest)
    manifest = json.loads((snapshot / "manifest.json").read_text())
    assert manifest["photos"] == {"referenced": 2, "copied": 2, "missing": 0}
    assert len(list((snapshot / "uploads").iterdir())) == 2
    with sqlite3.connect(snapshot / "enquiries.db") as conn:  # Restorable and complete.
        assert conn.execute("SELECT reference_number FROM customer_enquiries").fetchone()[0] == reference
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert (snapshot.stat().st_mode & 0o777) == 0o700
    assert all((f.stat().st_mode & 0o077) == 0 for f in snapshot.rglob("*") if f.is_file())
    assert backups.check(dest) is None
    # Later deletion of a photo from the live folder does not touch the backup.
    for image in settings.upload_dir.iterdir():
        image.unlink()
    assert len(list((snapshot / "uploads").iterdir())) == 2


def test_backup_logs_carry_no_customer_data(app, settings, populated, caplog):
    reference, dest = populated
    with caplog.at_level(logging.INFO):
        backups.run(settings.db_path, settings.upload_dir, dest)
    logged = caplog.text
    assert "Backup OK" in logged
    for private in ("Zainab", "Unique", "9876543210", "a.jpg", "b.jpg", reference, "Test Street"):
        assert private not in logged
    assert "Zainab" not in (dest / "status.json").read_text()


def test_backup_failure_is_logged_reported_and_leaves_nothing_half_made(app, settings, tmp_path, caplog):
    dest = tmp_path / "backups"
    with caplog.at_level(logging.INFO), pytest.raises(backups.BackupError):
        backups.run(tmp_path / "missing.db", settings.upload_dir, dest)
    assert "Backup FAILED at prepare" in caplog.text
    status = json.loads((dest / "status.json").read_text())
    assert status["last_error"].startswith("prepare:") and "last_failure" in status
    assert not list(dest.glob("snapshot-*"))
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database" * 100)
    with pytest.raises(backups.BackupError):
        backups.run(broken, settings.upload_dir, dest)
    assert not list(dest.glob("snapshot-*"))  # No ".partial" folder is left either.
    assert backups.check(dest) == "No backup snapshot exists."


def test_failure_log_does_not_leak_row_data(app, settings, populated, caplog, monkeypatch):
    reference, dest = populated

    def boom(*args, **kwargs):
        raise ValueError("Zainab Unique 9876543210")  # A non-OS error might carry customer text.
    monkeypatch.setattr(backups, "_sha256", boom)
    with caplog.at_level(logging.INFO), pytest.raises(backups.BackupError):
        backups.run(settings.db_path, settings.upload_dir, dest)
    assert "Zainab" not in caplog.text and "9876543210" not in caplog.text
    assert "Backup FAILED at manifest: ValueError" in caplog.text


def test_missing_photos_are_reported_but_do_not_fail_the_backup(app, settings, populated, caplog):
    reference, dest = populated
    next(settings.upload_dir.iterdir()).unlink()
    with caplog.at_level(logging.WARNING):
        snapshot = backups.run(settings.db_path, settings.upload_dir, dest)
    assert "1 of 2 photos" in caplog.text
    assert json.loads((snapshot / "manifest.json").read_text())["photos"]["missing"] == 1


def test_old_snapshots_are_pruned_and_the_check_notices_staleness_and_damage(app, settings, populated):
    reference, dest = populated
    start = datetime(2026, 12, 1, 2, 30)
    made = [backups.run(settings.db_path, settings.upload_dir, dest, keep=3, now=start + timedelta(days=i))
            for i in range(5)]
    assert backups.snapshots(dest) == made[2:]
    assert backups.check(dest, now=start + timedelta(days=4, hours=1)) is None
    assert "older than" in backups.check(dest, now=start + timedelta(days=8))
    (made[-1] / "enquiries.db").write_bytes(b"damaged")
    assert "checksum" in backups.check(dest, now=start + timedelta(days=4, hours=1))


def test_backup_command_exit_codes(app, settings, populated, monkeypatch, tmp_path):
    reference, dest = populated
    monkeypatch.setattr(backup_cli, "LOG_FILE", tmp_path / "logs" / "backup.log")
    where = dict(db_path=settings.db_path, upload_dir=settings.upload_dir, dest=dest)
    monkeypatch.setattr(backup_cli.config, "load_settings", lambda: settings)
    assert backup_cli.main(["--check"], **where) == 2     # Nothing yet.
    assert backup_cli.main([], **where) == 0
    assert backup_cli.main(["--check"], **where) == 0
    assert backup_cli.main([], **{**where, "db_path": tmp_path / "gone.db"}) == 1
    log_file = tmp_path / "logs" / "backup.log"
    assert "Backup FAILED" in log_file.read_text() and (log_file.stat().st_mode & 0o077) == 0


# ---- proxies and rate limits --------------------------------------------------------------

@pytest.mark.parametrize("raw,ok", [("0", True), ("", True), ("1", True), ("3", True),
                                    ("4", False), ("-1", False), ("two", False), ("1.5", False)])
def test_trusted_proxy_count_must_be_exact(raw, ok):
    if ok:
        assert _proxy_count(raw) == int(raw or 0)
    else:
        with pytest.raises(ConfigError):
            _proxy_count(raw)


def test_ipv6_clients_are_limited_per_64_not_per_address():
    assert client_address("203.0.113.7") == "203.0.113.7"
    assert client_address("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == client_address("2001:db8:1:2::1")
    assert client_address("2001:db8:1:2::1") != client_address("2001:db8:1:3::1")
    assert client_address("::ffff:203.0.113.7") == "203.0.113.7"
    assert client_address("not an address") == client_address(None) == "unknown"


def make(tmp_path, proxies):
    return create_app(Settings(env="development", db_path=tmp_path / "p.db", upload_dir=tmp_path / "u",
                               secret_key="t" * 40, min_free_bytes=0, trusted_proxies=proxies))


def seen_address(app, forwarded, remote="10.0.0.1"):
    """The address rate limits would count, after proxy handling."""
    captured = []

    @app.get("/_ip")
    def ip():
        from flask import request
        captured.append(request.remote_addr)
        return "ok"
    app.test_client().get("/_ip", base_url="http://127.0.0.1:8780", environ_base={"REMOTE_ADDR": remote},
                          headers={"X-Forwarded-For": forwarded})
    return captured[0]


def test_forwarded_for_is_ignored_unless_a_proxy_is_trusted_and_cannot_be_forged(tmp_path):
    direct = seen_address(make(tmp_path / "a", 0), "198.51.100.9")
    assert direct == "10.0.0.1"                        # A visitor cannot pick their own address.
    behind = seen_address(make(tmp_path / "b", 1), "198.51.100.9")
    assert behind == "198.51.100.9"                    # One proxy: the address it saw.
    forged = seen_address(make(tmp_path / "c", 1), "1.2.3.4, 198.51.100.9")
    assert forged == "198.51.100.9"                    # Extra entries added by the visitor are ignored.
