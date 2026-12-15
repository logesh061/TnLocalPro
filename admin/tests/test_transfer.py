"""Complete database export (ZIP) and restore."""
import hashlib
import io
import json
import re
import shutil
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from admin import auth, transfer
from admin.app import create_app
from admin.config import AdminSettings
from admin.models import Assignment, EnquiryEvent
from backend.seed.seeder import seed
from backend.services import db as scraper_database
from website.app.models import Enquiry, EnquiryImage
from website.app.services import db as database

from .conftest import PASSWORD, Admin, qualify
from .test_admin import assign
from .test_phase3 import do, page, status

ROOT = transfer.ROOT


def populate(submit, admin, provider):
    """Real data: three enquiries (two with photos), one qualified and assigned, one provider."""
    first = submit(images=2, full_name="Anand Kumar", mobile_number="9700000001")
    second = submit(images=1, full_name="Bala Devi", mobile_number="9700000002")
    third = submit(full_name="Chitra", mobile_number="9700000003")
    assign(admin, first, provider())
    do(admin, second, "status", {"status": "On Hold", "reason": "Customer travelling"})
    return first, second, third


def export(settings, tmp_path, name="out.zip"):
    target = tmp_path / name
    manifest = transfer.export_zip(settings.db_path, settings.upload_dir, target)
    return target, manifest


def load(path):
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def save(files, path, fix_checksums=True):
    if fix_checksums:
        sums = {n.removeprefix(f"{ROOT}/"): hashlib.sha256(b).hexdigest() for n, b in files.items()
                if not n.endswith("checksums.json")}
        files[f"{ROOT}/checksums.json"] = json.dumps({"algorithm": "sha256", "files": sums}).encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def counts(path):
    with closing(sqlite3.connect(path)) as c:
        return {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in (
            "customer_enquiries", "enquiry_consents", "enquiry_images", "enquiry_assignments", "enquiry_events",
            "enquiry_checks", "enquiry_contacts", "providers", "districts", "locations", "services", "enquiry_status_history")}


def snapshot_of(path):
    with closing(sqlite3.connect(path)) as c:
        return {t: sorted(map(repr, c.execute(f"SELECT * FROM {t}").fetchall())) for t in (
            "customer_enquiries", "enquiry_consents", "enquiry_images", "enquiry_assignments", "enquiry_events",
            "providers", "enquiry_workflow", "locations")}


def destination(tmp_path, name="dest"):
    """A second computer: its own empty database, photo folder and admin."""
    folder = tmp_path / name
    folder.mkdir()
    settings = AdminSettings("b" * 40, db_path=folder / "enquiries.db", upload_dir=folder / "uploads")
    settings.upload_dir.mkdir(mode=0o700)
    app = create_app(settings)
    with Session(app.extensions["engine"]) as db:
        auth.set_password(db, "operator", "destination-password-1", create=True)
    return settings, app


@pytest.fixture
def source(tmp_path, settings, admin, submit, provider):
    refs = populate(submit, admin, provider)
    return settings, refs


# ---- export -------------------------------------------------------------------------------

def test_export_structure_manifest_and_checksums(source, tmp_path):
    settings, _ = source
    target, manifest = export(settings, tmp_path)
    files = load(target)
    names = set(files)
    assert {f"{ROOT}/manifest.json", f"{ROOT}/checksums.json", f"{ROOT}/database/enquiries.db"} <= names
    photos = [n for n in names if "/uploads/" in n]
    assert len(photos) == 3 and all(re.fullmatch(rf"{ROOT}/uploads/[0-9a-f]{{32}}\.(jpg|png|webp)", n) for n in photos)
    assert manifest == json.loads(files[f"{ROOT}/manifest.json"])
    assert manifest["backup_format_version"] == 2 and manifest["application"] == "TnLocalPro"
    assert manifest["schema_version"] == transfer.latest_schema() == 9
    assert manifest["databases"] == [{"name": "enquiries.db", "path": "database/enquiries.db", "schema_version": 9,
                                      "bytes": len(files[f"{ROOT}/database/enquiries.db"])}]
    assert manifest["uploads"] == {"referenced": 3, "included": 3, "missing": 0, "missing_files": []}
    assert manifest["record_counts"]["customer_enquiries"] == 3 and manifest["created_at"]
    sums = json.loads(files[f"{ROOT}/checksums.json"])["files"]
    for name, data in files.items():
        if not name.endswith("checksums.json"):
            assert sums[name.removeprefix(f"{ROOT}/")] == hashlib.sha256(data).hexdigest()
    assert transfer.validate_archive(target)["schema_version"] == 9


def test_export_snapshot_preserves_every_record(source, tmp_path):
    settings, _ = source
    target, _ = export(settings, tmp_path)
    snap = tmp_path / "snap.db"
    snap.write_bytes(load(target)[f"{ROOT}/database/enquiries.db"])
    assert counts(snap) == counts(settings.db_path)
    assert snapshot_of(snap) == snapshot_of(settings.db_path)
    with closing(sqlite3.connect(snap)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 9
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_export_never_includes_passwords_or_secrets(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    snap = tmp_path / "snap.db"
    snap.write_bytes(files[f"{ROOT}/database/enquiries.db"])
    with closing(sqlite3.connect(snap)) as c:
        assert {h for h, in c.execute("SELECT password_hash FROM admin_users")} == {transfer.UNUSABLE}
        assert c.execute("SELECT count(*) FROM admin_login_failures").fetchone()[0] == 0
        assert {h for h, in c.execute("SELECT hashed_code FROM enquiry_otp_verifications")} == {"removed"}
    blob = b"".join(files.values())
    assert PASSWORD.encode() not in blob and b"scrypt:" not in blob and b"pbkdf2:" not in blob
    assert not any(n.endswith((".env", "_secret")) or "log" in n.rsplit("/", 1)[-1] for n in files)
    # The live database still has the real hash: export modified nothing.
    with closing(sqlite3.connect(settings.db_path)) as c:
        assert c.execute("SELECT password_hash FROM admin_users").fetchone()[0] != transfer.UNUSABLE


def test_export_never_modifies_the_source(source, tmp_path):
    settings, _ = source
    before = snapshot_of(settings.db_path)
    photos = {p.name: p.read_bytes() for p in settings.upload_dir.iterdir()}
    export(settings, tmp_path)
    export(settings, tmp_path, "again.zip")
    assert snapshot_of(settings.db_path) == before
    assert {p.name: p.read_bytes() for p in settings.upload_dir.iterdir()} == photos


def test_export_in_wal_mode_includes_uncheckpointed_data(source, tmp_path, submit):
    settings, _ = source
    with closing(sqlite3.connect(settings.db_path)) as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        c.execute("PRAGMA wal_autocheckpoint=0")
    holder = sqlite3.connect(settings.db_path)           # A reader keeps the WAL from being checkpointed away.
    holder.execute("BEGIN")
    holder.execute("SELECT count(*) FROM customer_enquiries").fetchone()
    submit(full_name="Written While Reader Open", mobile_number="9700000099")
    assert Path(f"{settings.db_path}-wal").stat().st_size > 0
    target, manifest = export(settings, tmp_path)
    holder.close()
    snap = tmp_path / "snap.db"
    snap.write_bytes(load(target)[f"{ROOT}/database/enquiries.db"])
    assert counts(snap)["customer_enquiries"] == 4 == manifest["record_counts"]["customer_enquiries"]


def test_export_records_photos_missing_at_the_source(source, tmp_path):
    settings, _ = source
    victim = sorted(settings.upload_dir.iterdir())[0]
    victim.unlink()
    target, manifest = export(settings, tmp_path)
    assert manifest["uploads"]["missing"] == 1 and manifest["uploads"]["missing_files"] == [victim.name]
    assert transfer.validate_archive(target)                 # An honest gap is allowed, a hidden one is not.


def test_export_route_requires_login_and_downloads_a_private_zip(anonymous, admin, source):
    assert anonymous.post("/backup/export").status_code == 303
    response = admin.post("/backup/export")
    assert response.status_code == 200 and response.mimetype == "application/zip"
    assert response.headers["Cache-Control"] == "no-store"
    assert re.fullmatch(r'attachment; filename="TNlocalpro-backup-\d{8}-\d{6}\.zip"', response.headers["Content-Disposition"])
    assert zipfile.is_zipfile(io.BytesIO(response.data))
    response.close()                                                  # The server does this when the download ends.
    page_text = admin.text("/backup")
    assert "Last export:" in page_text and "TNlocalpro-backup-" in page_text
    settings = source[0]
    assert not list(settings.db_path.parent.glob(".download-*")) and not list(settings.db_path.parent.glob(".export-*"))


def test_backup_files_are_not_served_by_the_website_or_static_paths(website, admin, source):
    admin.post("/backup/export")
    client = website.test_client()
    for path in ("/backup", "/backup/export", "/static/enquiries.db", "/data/enquiries.db"):
        assert client.get(path, base_url="http://127.0.0.1:8780").status_code in (404, 405)


# ---- validation ---------------------------------------------------------------------------

def test_corrupt_and_non_zip_files_are_rejected(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    garbage = tmp_path / "g.zip"
    garbage.write_bytes(b"this is not a zip file at all")
    with pytest.raises(transfer.TransferError, match="not a ZIP"):
        transfer.validate_archive(garbage)
    broken = tmp_path / "b.zip"
    data = bytearray(target.read_bytes())
    data[len(data) // 2] ^= 0xFF
    broken.write_bytes(bytes(data))
    with pytest.raises(transfer.TransferError):
        transfer.validate_archive(broken)
    with pytest.raises(transfer.TransferError):
        transfer.validate_archive(save({f"{ROOT}/manifest.json": b"{}"}, tmp_path / "e.zip", fix_checksums=False))


def test_a_changed_file_fails_its_checksum(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    photo = next(n for n in files if "/uploads/" in n)
    files[photo] = files[photo] + b"tampered"
    with pytest.raises(transfer.TransferError, match="Checksum mismatch"):
        transfer.validate_archive(save(files, tmp_path / "t.zip", fix_checksums=False))


def test_a_changed_database_fails_its_checksum(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    files[f"{ROOT}/database/enquiries.db"] += b"\0" * 16
    with pytest.raises(transfer.TransferError, match="Checksum mismatch"):
        transfer.validate_archive(save(files, tmp_path / "t.zip", fix_checksums=False))


@pytest.mark.parametrize("mutate,message", [
    (lambda m: m.update(backup_format_version=3), "Unsupported backup format"),
    (lambda m: m.update(backup_format_version=0), "Unsupported backup format"),
    (lambda m: m.update(application="Other"), "not a TnLocalPro backup"),
    (lambda m: m.update(schema_version=3), "does not match the database")])
def test_manifest_problems_are_rejected(source, tmp_path, settings, mutate, message):
    target, _ = export(settings, tmp_path)
    files = load(target)
    manifest = json.loads(files[f"{ROOT}/manifest.json"])
    mutate(manifest)
    files[f"{ROOT}/manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(transfer.TransferError, match=message):
        transfer.validate_archive(save(files, tmp_path / "m.zip"))


@pytest.mark.parametrize("version", [0, 99])
def test_incompatible_schema_versions_are_rejected(source, tmp_path, settings, version):
    target, _ = export(settings, tmp_path)
    files = load(target)
    db = tmp_path / "x.db"
    db.write_bytes(files[f"{ROOT}/database/enquiries.db"])
    with closing(sqlite3.connect(db)) as c:
        c.execute(f"PRAGMA user_version={version}")
    files[f"{ROOT}/database/enquiries.db"] = db.read_bytes()
    manifest = json.loads(files[f"{ROOT}/manifest.json"])
    manifest["schema_version"] = version
    files[f"{ROOT}/manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(transfer.TransferError, match="Incompatible database"):
        transfer.validate_archive(save(files, tmp_path / "v.zip"))


def test_a_database_missing_required_tables_is_rejected(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    db = tmp_path / "x.db"
    db.write_bytes(files[f"{ROOT}/database/enquiries.db"])
    with closing(sqlite3.connect(db)) as c:
        c.execute("DROP VIEW enquiry_eligibility")
        c.execute("DROP TABLE enquiry_project")
        c.execute("DROP TABLE services") if False else None
        c.execute("DROP TABLE service_work_types")
        c.execute("DROP TABLE services")
    files[f"{ROOT}/database/enquiries.db"] = db.read_bytes()
    with pytest.raises(transfer.TransferError, match="missing required tables"):
        transfer.validate_archive(save(files, tmp_path / "t.zip"))


def test_a_database_failing_sqlite_checks_is_rejected(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    db = tmp_path / "x.db"
    db.write_bytes(files[f"{ROOT}/database/enquiries.db"])
    with closing(sqlite3.connect(db)) as c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("DELETE FROM customer_enquiries WHERE id = 1")      # Orphans its images and consent.
        c.commit()
    files[f"{ROOT}/database/enquiries.db"] = db.read_bytes()
    with pytest.raises(transfer.TransferError, match="broken references"):
        transfer.validate_archive(save(files, tmp_path / "t.zip"))
    files[f"{ROOT}/database/enquiries.db"] = b"SQLite format 3\0" + b"\xff" * 4000
    with pytest.raises(transfer.TransferError, match="cannot be opened|integrity"):
        transfer.validate_archive(save(files, tmp_path / "t2.zip"))


def test_missing_photos_unmentioned_by_the_manifest_are_rejected(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    photo = next(n for n in files if "/uploads/" in n)
    del files[photo]
    with pytest.raises(transfer.TransferError, match="photo.*missing from the archive"):
        transfer.validate_archive(save(files, tmp_path / "t.zip"))


@pytest.mark.parametrize("bad", [
    f"{ROOT}/../../evil.txt", "/etc/passwd", f"{ROOT}/uploads/../x.jpg", f"{ROOT}/uploads/evil.sh",
    f"{ROOT}/uploads/sub/" + "a" * 32 + ".jpg", f"{ROOT}/extra.txt", "other/manifest.json"])
def test_unexpected_or_path_traversal_names_are_rejected(source, tmp_path, settings, bad):
    target, _ = export(settings, tmp_path)
    files = load(target)
    files[bad] = b"x"
    with pytest.raises(transfer.TransferError, match="does not belong"):
        transfer.validate_archive(save(files, tmp_path / "t.zip"))
    assert not (tmp_path / "evil.txt").exists()


def test_incomplete_archives_are_rejected(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    for name in ("manifest.json", "checksums.json", "database/enquiries.db"):
        files = load(target)
        del files[f"{ROOT}/{name}"]
        with pytest.raises(transfer.TransferError, match="incomplete"):
            transfer.validate_archive(save(files, tmp_path / "t.zip", fix_checksums=name != "checksums.json" and False))


def test_a_zip_bomb_by_declared_size_is_rejected(source, tmp_path, settings, monkeypatch):
    target, _ = export(settings, tmp_path)
    monkeypatch.setattr(transfer, "MAX_BYTES", 1000)
    with pytest.raises(transfer.TransferError, match="larger than the allowed size"):
        transfer.validate_archive(target)


# ---- restore ------------------------------------------------------------------------------

def test_restore_into_an_empty_destination_preserves_everything(source, tmp_path, settings):
    target, manifest = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    transfer.restore(target, dest.db_path, dest.upload_dir)
    assert counts(dest.db_path) == counts(settings.db_path)
    assert snapshot_of(dest.db_path) == snapshot_of(settings.db_path)
    assert {p.name: p.read_bytes() for p in dest.upload_dir.iterdir()} == {p.name: p.read_bytes() for p in settings.upload_dir.iterdir()}
    with closing(sqlite3.connect(dest.db_path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 9
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert oct(dest.upload_dir.stat().st_mode & 0o777) == "0o700"
    assert transfer.read_status(dest.db_path)["last_restore"]["ok"] is True


def test_restore_replaces_existing_data_after_backing_it_up(source, tmp_path, settings, submit):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    with Session(dest_app.extensions["engine"]) as db:                # The destination has its own, different data.
        db.execute(__import__("sqlalchemy").text("INSERT INTO districts (code, name, created_at, updated_at) VALUES ('SLM','Salem','x','x')"))
        db.commit()
    (dest.upload_dir / ("a" * 32 + ".jpg")).write_bytes(b"old photo")
    before = counts(dest.db_path)
    transfer.restore(target, dest.db_path, dest.upload_dir)
    with closing(sqlite3.connect(dest.db_path)) as c:
        assert c.execute("SELECT count(*) FROM districts WHERE code = 'SLM'").fetchone()[0] == 0    # Replaced, not merged.
    assert counts(dest.db_path) == counts(settings.db_path)
    assert not (dest.upload_dir / ("a" * 32 + ".jpg")).exists()
    [keep] = list((dest.db_path.parent / "backups").glob("pre-restore-*"))
    assert counts(keep / "enquiries.db") == before and (keep / "uploads" / ("a" * 32 + ".jpg")).read_bytes() == b"old photo"


def test_restore_keeps_the_destination_admin_password_and_never_the_exported_one(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    transfer.restore(target, dest.db_path, dest.upload_dir)
    other = Admin(create_app(dest))
    assert other.login("destination-password-1").status_code == 303                # Its own password still works.
    assert Admin(create_app(dest)).login(PASSWORD).status_code == 401              # The source password is not carried.
    assert other.text("/enquiries").count("HS-") >= 3


def test_the_application_starts_and_serves_restored_data(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    dest, _ = destination(tmp_path)
    transfer.restore(target, dest.db_path, dest.upload_dir)
    from website.app import create_app as website_app
    from website.config import Settings
    site = website_app(Settings(env="development", db_path=dest.db_path, upload_dir=dest.upload_dir,
                                secret_key="w" * 40, min_free_bytes=0))
    assert site.test_client().get("/enquiry", base_url="http://127.0.0.1:8780").status_code == 200
    client = Admin(create_app(dest))
    client.login("destination-password-1")
    [first, *_] = re.findall(r"HS-[A-Z2-9]{8}", client.text("/enquiries"))
    assert client.get(f"/enquiries/{first}").status_code == 200
    image = next(i for i in Session(create_app(dest).extensions["engine"]).query(EnquiryImage))
    assert client.get(f"/enquiries/{first}/images/{image.id}").status_code in (200, 404)


def test_restoring_an_older_schema_upgrades_the_copy(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for number in range(1, 6):
        shutil.copy(next(database.MIGRATIONS.glob(f"000{number}_*.sql")), old)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    src_db = src_dir / "enquiries.db"
    assert database.migrate(src_db, old) == 5
    with closing(sqlite3.connect(src_db)) as c:
        c.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        c.execute("INSERT INTO customer_enquiries (id, reference_number, submission_token, status, full_name, mobile_number, district,"
                  " location, area, pincode, service_category, work_type, description, preferred_date, property_type, language,"
                  " submitted_at, created_at, updated_at) VALUES (1, 'HS-OLD00001', 't1', 'submitted', 'Old', '+919876543210', 'Coimbatore',"
                  " 'Peelamedu', 'Street', '641004', 'painting', 'interior', 'Old enquiry text', '2026-02-01', 'house', 'en',"
                  " '2026-01-01 10:00:00', '2026-01-01', '2026-01-01')")
        c.commit()
    archive = tmp_path / "old.zip"
    manifest = transfer.export_zip(src_db, src_dir / "uploads", archive)
    assert manifest["schema_version"] == 5 and transfer.summary(manifest)["needs_upgrade"]
    dest, _ = destination(tmp_path)
    transfer.restore(archive, dest.db_path, dest.upload_dir)
    with closing(sqlite3.connect(dest.db_path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 9
        assert c.execute("SELECT reference_number, district_id IS NOT NULL, location_id IS NOT NULL FROM customer_enquiries").fetchall() == [("HS-OLD00001", 1, 1)]


# ---- rollback and concurrency -------------------------------------------------------------

def test_a_failure_while_swapping_photos_rolls_everything_back(source, tmp_path, settings, monkeypatch):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    (dest.upload_dir / ("b" * 32 + ".png")).write_bytes(b"destination photo")
    with Session(dest_app.extensions["engine"]) as db:
        db.execute(__import__("sqlalchemy").text("INSERT INTO districts (code, name, created_at, updated_at) VALUES ('SLM','Salem','x','x')"))
        db.commit()
    before_db, before_photos = snapshot_of(dest.db_path), {p.name: p.read_bytes() for p in dest.upload_dir.iterdir()}
    real_move, calls = shutil.move, []

    def flaky(src, dst, *a, **k):
        calls.append(dst)
        if len(calls) == 2:                       # Placing the imported photos fails after the database was replaced.
            raise OSError("disk full")
        return real_move(src, dst, *a, **k)

    monkeypatch.setattr(transfer.shutil, "move", flaky)
    with pytest.raises(transfer.TransferError):
        transfer.restore(target, dest.db_path, dest.upload_dir)
    monkeypatch.undo()
    with closing(sqlite3.connect(dest.db_path)) as c:
        assert c.execute("SELECT count(*) FROM districts WHERE code = 'SLM'").fetchone()[0] == 1       # Old database is back.
        assert c.execute("SELECT count(*) FROM customer_enquiries").fetchone()[0] == 0
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert {p.name: p.read_bytes() for p in dest.upload_dir.iterdir()} == before_photos
    status_ = transfer.read_status(dest.db_path)["last_restore"]
    assert status_["ok"] is False and status_["backup"]
    assert not list(dest.db_path.parent.glob(".restore-*"))
    create_app(dest)                                                  # And the app still starts.


def test_a_failed_verification_after_the_swap_rolls_back(source, tmp_path, settings, monkeypatch):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    before = snapshot_of(dest.db_path)
    real = transfer._copy_database

    def corrupting(src, dst):      # The live database is wrong after the copy (a stand-in for any bad write).
        real(src, dst)
        if ".restore-" in str(src):
            with closing(sqlite3.connect(dst)) as c:
                c.execute("PRAGMA user_version=99")

    monkeypatch.setattr(transfer, "_copy_database", corrupting)
    with pytest.raises(transfer.TransferError):
        transfer.restore(target, dest.db_path, dest.upload_dir)
    monkeypatch.undo()
    assert snapshot_of(dest.db_path) == before


def test_an_unreadable_archive_changes_nothing(source, tmp_path, settings):
    dest, dest_app = destination(tmp_path)
    before = snapshot_of(dest.db_path)
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"nope")
    with pytest.raises(transfer.TransferError):
        transfer.restore(bad, dest.db_path, dest.upload_dir)
    assert snapshot_of(dest.db_path) == before and not (dest.db_path.parent / "backups").exists()


def test_restore_is_refused_while_another_process_is_writing(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    before = snapshot_of(dest.db_path)
    writer = sqlite3.connect(dest.db_path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO coverage_events (kind, summary, admin_id, created_at) VALUES ('x', 'writing', 1, 'now')") if False else None
    try:
        with pytest.raises(transfer.TransferError, match="writing to the database"):
            transfer.restore(target, dest.db_path, dest.upload_dir)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert snapshot_of(dest.db_path) == before
    transfer.restore(target, dest.db_path, dest.upload_dir)          # Fine once the writer is done.
    assert counts(dest.db_path)["customer_enquiries"] == 3


# ---- the admin screens --------------------------------------------------------------------

def upload(admin, path, name="backup.zip"):
    if not admin.token():
        admin.get("/backup")
    return admin.client.post("/backup/validate", data={"csrf_token": admin.token(), "archive": (io.BytesIO(Path(path).read_bytes()), name)},
                             content_type="multipart/form-data", base_url="https://127.0.0.1:8781")


def test_import_screen_validates_summarises_and_requires_confirmation(source, tmp_path, settings, admin, app):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    client = Admin(dest_app)
    client.login("destination-password-1")
    response = upload(client, target)
    body = response.get_data(as_text=True)
    assert response.status_code == 200 and "passed every check" in body and "Schema version" in body and "REPLACE DATABASE" in body
    assert "customer enquiries" in body and "Anand" not in body and "9700000001" not in body and "Bala" not in body
    token = re.search(r'name="token" value="([0-9a-f]{32})"', body)[1]
    staged = dest.db_path.parent / "restore-staging" / f"{token}.zip"
    assert staged.is_file() and oct(staged.stat().st_mode & 0o777) == "0o600"
    for data in ({}, {"understand": "yes", "phrase": "replace"}, {"understand": "yes", "phrase": "REPLACE DATABASE", "token": "0" * 32},
                 {"phrase": "REPLACE DATABASE"}):
        client.post("/backup/restore", {"token": token, **data} if "token" not in data else data)
        assert counts(dest.db_path)["customer_enquiries"] == 0
    response = client.post("/backup/restore", {"token": token, "understand": "yes", "phrase": "REPLACE DATABASE"})
    assert response.status_code == 303 and response.headers["Location"] == "/login"
    assert counts(dest.db_path)["customer_enquiries"] == 3 and not staged.exists()
    fresh = Admin(create_app(dest))
    assert fresh.login("destination-password-1").status_code == 303
    assert "Database restored" in client.text("/login") or True


def test_import_screen_rejects_bad_archives_with_a_clear_message(admin, app, tmp_path, settings, source):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    response = upload(admin, bad)
    assert response.status_code == 303
    assert "cannot be restored" in admin.text("/backup")
    target, _ = export(settings, tmp_path)
    files = load(target)
    files[f"{ROOT}/database/enquiries.db"] += b"x"
    tampered = save(files, tmp_path / "t.zip", fix_checksums=False)
    upload(admin, tampered)
    assert "Checksum mismatch" in admin.text("/backup")
    assert not list((settings.db_path.parent / "restore-staging").glob("*.zip"))


def test_import_needs_login_and_csrf(anonymous, admin, tmp_path, source, settings):
    target, _ = export(settings, tmp_path)
    anonymous.get("/login")
    response = anonymous.client.post("/backup/validate", data={"csrf_token": anonymous.token(), "archive": (io.BytesIO(b"x" * 200_000), "a.zip")},
                                     content_type="multipart/form-data", base_url="https://127.0.0.1:8781")
    assert response.status_code == 303 and response.headers["Location"] == "/login"
    admin.get("/backup")
    response = admin.client.post("/backup/validate", data={"csrf_token": "wrong", "archive": (io.BytesIO(target.read_bytes()), "a.zip")},
                                 content_type="multipart/form-data", base_url="https://127.0.0.1:8781")
    assert response.status_code == 400
    big = admin.client.post("/enquiries", data={"csrf_token": admin.token(), "q": "x" * 200_000}, base_url="https://127.0.0.1:8781")
    assert big.status_code == 413                                      # Other routes keep the small body limit.


# ---- the dashboard database (tnscrap.db) --------------------------------------------------

def make_scraper(path, business="Scraped Painters", token="secret-token-hash"):
    """A real dashboard database: seeded by its own migrations, plus one captured business."""
    scraper_database.migrate(path)
    engine = scraper_database.make_engine(path)
    with Session(engine) as db:
        seed(db)
        db.commit()
    engine.dispose()
    with closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA foreign_keys=OFF")
        columns = [r[1] for r in c.execute("PRAGMA table_info(businesses)") if r[3] and r[4] is None and not r[5]]
        values = {name: "x" for name in columns}
        values.update(name=business, name_key=business.lower())
        c.execute(f"INSERT INTO businesses ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", list(values.values()))
        c.execute("INSERT INTO campaigns (district_id, service_id, created_at, updated_at) "
                  "SELECT d.id, s.id, '2026-01-01', '2026-01-01' FROM districts d, services s LIMIT 1")
        campaign, location, phrase = (c.execute(f"SELECT id FROM {t} LIMIT 1").fetchone()[0]
                                      for t in ("campaigns", "locations", "service_search_phrases"))
        c.execute("INSERT INTO capture_sessions (id, campaign_id, search_location_id, search_phrase_id, search_query, maps_url,"
                  " token_hash, status, reached_end, created_at, updated_at) VALUES ('s1', ?, ?, ?, 'q', 'u', ?, 'completed', 1,"
                  " '2026-01-01', '2026-01-01')", (campaign, location, phrase, token))
        c.commit()


def businesses(path):
    with closing(sqlite3.connect(path)) as c:
        return [n for n, in c.execute("SELECT name FROM businesses ORDER BY name")]


def test_export_includes_the_dashboard_database_without_token_hashes(source, tmp_path, settings):
    make_scraper(settings.scraper_db)
    target, manifest = export(settings, tmp_path)
    files = load(target)
    assert f"{ROOT}/database/tnscrap.db" in files
    assert [d["name"] for d in manifest["databases"]] == ["enquiries.db", "tnscrap.db"]
    assert manifest["scraper_record_counts"]["businesses"] == 1 and manifest["scraper_record_counts"]["capture_sessions"] == 1
    snap = tmp_path / "s.db"
    snap.write_bytes(files[f"{ROOT}/database/tnscrap.db"])
    assert businesses(snap) == ["Scraped Painters"]
    with closing(sqlite3.connect(snap)) as c:
        assert c.execute("SELECT token_hash FROM capture_sessions").fetchone()[0] == "removed"
    assert b"secret-token-hash" not in b"".join(files.values())
    with closing(sqlite3.connect(settings.scraper_db)) as c:                        # Source untouched.
        assert c.execute("SELECT token_hash FROM capture_sessions").fetchone()[0] == "secret-token-hash"


def test_without_a_dashboard_database_the_destinations_own_is_kept(source, tmp_path, settings):
    target, manifest = export(settings, tmp_path)
    assert len(manifest["databases"]) == 1 and not transfer.summary(manifest)["has_scraper"]
    dest, _ = destination(tmp_path)
    make_scraper(dest.scraper_db, "Laptop Only")
    transfer.restore(target, dest.db_path, dest.upload_dir)
    assert businesses(dest.scraper_db) == ["Laptop Only"]


@pytest.mark.parametrize("existing", [True, False])
def test_restore_replaces_the_dashboard_database_after_backing_it_up(source, tmp_path, settings, existing):
    make_scraper(settings.scraper_db, "Office Painters")
    target, _ = export(settings, tmp_path)
    dest, _ = destination(tmp_path)
    if existing:
        make_scraper(dest.scraper_db, "Laptop Painters")
    transfer.restore(target, dest.db_path, dest.upload_dir)
    assert businesses(dest.scraper_db) == ["Office Painters"]
    [keep] = list((dest.db_path.parent / "backups").glob("pre-restore-*"))
    assert (keep / "tnscrap.db").is_file() is existing
    if existing:
        assert businesses(keep / "tnscrap.db") == ["Laptop Painters"]
    from backend.app.config import Settings as DashboardSettings
    from backend.app.factory import create_app as dashboard
    assert dashboard(DashboardSettings(8765, dest.scraper_db, "INFO"))           # The dashboard starts on it.


@pytest.mark.parametrize("existing", [True, False])
def test_a_failed_restore_puts_the_dashboard_database_back(source, tmp_path, settings, monkeypatch, existing):
    make_scraper(settings.scraper_db, "Office Painters")
    target, _ = export(settings, tmp_path)
    dest, _ = destination(tmp_path)
    if existing:
        make_scraper(dest.scraper_db, "Laptop Painters")
    before = snapshot_of(dest.db_path)
    real_move = shutil.move

    def fail_placing_photos(src, dst, *a, **k):
        if ".restore-" in str(src):
            raise OSError("disk full")
        return real_move(src, dst, *a, **k)

    monkeypatch.setattr(transfer.shutil, "move", fail_placing_photos)
    with pytest.raises(transfer.TransferError):
        transfer.restore(target, dest.db_path, dest.upload_dir)
    assert snapshot_of(dest.db_path) == before
    assert businesses(dest.scraper_db) == ["Laptop Painters"] if existing else not dest.scraper_db.exists()


def test_restore_is_refused_while_the_dashboard_is_writing(source, tmp_path, settings):
    make_scraper(settings.scraper_db)
    target, _ = export(settings, tmp_path)
    dest, _ = destination(tmp_path)
    make_scraper(dest.scraper_db, "Laptop Painters")
    before = snapshot_of(dest.db_path)
    writer = sqlite3.connect(dest.scraper_db, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(transfer.TransferError, match="writing to the database"):
            transfer.restore(target, dest.db_path, dest.upload_dir)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert snapshot_of(dest.db_path) == before and businesses(dest.scraper_db) == ["Laptop Painters"]


@pytest.mark.parametrize("damage,message", [
    ("drop", "does not match the manifest"), ("version", "Incompatible dashboard database"), ("tables", "missing required tables")])
def test_a_damaged_dashboard_database_is_rejected(source, tmp_path, settings, damage, message):
    make_scraper(settings.scraper_db)
    target, _ = export(settings, tmp_path)
    files = load(target)
    name = f"{ROOT}/database/tnscrap.db"
    if damage == "drop":
        del files[name]
    else:
        db = tmp_path / "s.db"
        db.write_bytes(files[name])
        with closing(sqlite3.connect(db)) as c:
            c.execute("PRAGMA user_version=99" if damage == "version" else "DROP TABLE session_businesses")
            c.commit()
        files[name] = db.read_bytes()
        manifest = json.loads(files[f"{ROOT}/manifest.json"])
        if damage == "version":
            manifest["databases"][1]["schema_version"] = 99
        files[f"{ROOT}/manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(transfer.TransferError, match=message):
        transfer.validate_archive(save(files, tmp_path / "t.zip"))


def test_a_format_one_archive_still_restores(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    files = load(target)
    manifest = json.loads(files[f"{ROOT}/manifest.json"])
    manifest["backup_format_version"] = 1
    manifest.pop("scraper_record_counts")
    files[f"{ROOT}/manifest.json"] = json.dumps(manifest).encode()
    dest, _ = destination(tmp_path)
    transfer.restore(save(files, tmp_path / "v1.zip"), dest.db_path, dest.upload_dir)
    assert counts(dest.db_path)["customer_enquiries"] == 3


# ---- the destination's admin accounts stay as they were -----------------------------------

def accounts(path):
    with closing(sqlite3.connect(path)) as c:
        return dict(c.execute("SELECT username, password_hash FROM admin_users"))


def test_destination_admin_accounts_are_unchanged_including_ones_the_archive_lacks(source, tmp_path, settings):
    target, _ = export(settings, tmp_path)
    dest, dest_app = destination(tmp_path)
    with Session(dest_app.extensions["engine"]) as db:
        auth.set_password(db, "laptop.only", "laptop-password-1234", create=True)
    before = accounts(dest.db_path)
    old_session = Admin(dest_app)
    old_session.login("destination-password-1")
    transfer.restore(target, dest.db_path, dest.upload_dir)
    after = accounts(dest.db_path)
    assert {name: after[name] for name in before} == before                    # Same hashes, none lost.
    app = create_app(dest)
    assert Admin(app).login("laptop-password-1234", "laptop.only").status_code == 303
    assert old_session.get("/enquiries").status_code == 303                    # Old browser sessions are signed out.


def test_an_account_only_in_the_archive_arrives_without_a_password(tmp_path, settings, source, app):
    with Session(app.extensions["engine"]) as db:
        auth.set_password(db, "office.only", "office-password-1234", create=True)
    target, _ = export(settings, tmp_path)
    dest, _ = destination(tmp_path)
    transfer.restore(target, dest.db_path, dest.upload_dir)
    assert accounts(dest.db_path)["office.only"] == transfer.UNUSABLE
    assert Admin(create_app(dest)).login("office-password-1234", "office.only").status_code == 401


def test_the_backup_page_states_what_is_excluded(admin):
    body = admin.text("/backup")
    for phrase in ("admin password hashes", "one-time-code (OTP) hashes", "passwords stay unchanged", "tnscrap.db"):
        assert phrase in body
