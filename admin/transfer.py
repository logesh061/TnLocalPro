"""Complete database export and restore (one ZIP), for moving TnLocalPro between computers.

The ZIP holds both databases: `enquiries.db` (customers, providers, assignments, coverage) and,
where it exists, `tnscrap.db` (the dashboard's scraped businesses and leads), plus the photos.

Export: SQLite's backup API takes a consistent snapshot of each live database (safe in WAL mode,
never touches the source), the photos the database refers to are added, and a manifest with a
checksum for every file is written. NOT included, on purpose: admin password hashes, login-attempt
records, one-time-code (OTP) hashes and capture-session token hashes (blanked in the snapshot),
and secrets kept in files outside the databases (never read). A restore keeps the destination's
own admin accounts and passwords.

Restore replaces the destination completely. The archive is fully checked first (structure,
names, checksums, schema, integrity, photo references). Then the destination is backed up, the
snapshot is written into the live database with the SQLite backup API (one atomic transaction:
it fails untouched if anyone is writing), the photo folder is swapped, and everything is
verified. Any failure puts the previous database and photos back.
"""
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from backend.services import db as scraper_database
from website.app.services import db as database

log = logging.getLogger("admin.transfer")

FORMAT_VERSION = 2  # 2 added tnscrap.db. Format 1 archives can still be restored.
SUPPORTED_FORMATS = (1, 2)
APP_NAME = "TnLocalPro"
APP_VERSION = "phase-3c"
ROOT = "TNlocalpro-backup"
DB_NAME = "database/enquiries.db"
SCRAPER_NAME = "database/tnscrap.db"
SCRAPER_TABLES = ("businesses", "leads", "capture_sessions", "session_businesses", "districts", "locations")
SCRAPER_COUNTED = ("businesses", "leads", "business_phones", "capture_sessions", "upload_batches")
PHOTO = re.compile(r"[0-9a-f]{32}\.(jpg|png|webp)")
MAX_FILES = 50_000
MAX_BYTES = 4 * 1024 ** 3
UNUSABLE = "!"  # Not a valid password hash: nobody can log in with it.
REQUIRED_TABLES = ("customer_enquiries", "enquiry_consents", "enquiry_images", "providers",
                   "enquiry_assignments", "admin_users", "enquiry_workflow", "districts", "locations", "services")
COUNTED = ("customer_enquiries", "enquiry_consents", "enquiry_images", "providers",
           "enquiry_assignments", "enquiry_events", "districts", "locations", "services")
CONFIRM_PHRASE = "REPLACE DATABASE"


class TransferError(Exception):
    """A problem described safely for the admin (never contains customer data)."""


def latest_schema() -> int:
    return max(int(p.name.split("_")[0]) for p in database.MIGRATIONS.glob("[0-9]*.sql"))


def latest_scraper_schema() -> int:
    return max(int(p.name.split("_")[0]) for p in scraper_database.MIGRATIONS.glob("[0-9]*.sql"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _status_file(db_path: Path) -> Path:
    return db_path.parent / "transfer_status.json"


def read_status(db_path: Path) -> dict:
    try:
        return json.loads(_status_file(db_path).read_text())
    except (OSError, ValueError):
        return {}


def _record(db_path: Path, key: str, **values) -> None:
    status = read_status(db_path)
    status[key] = values
    path = _status_file(db_path)
    path.write_text(json.dumps(status, indent=1))
    path.chmod(0o600)


def _check_database(path: Path) -> int:
    """Integrity and foreign keys of a SQLite file, opened read-only. Returns its schema version."""
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise TransferError("The database in the archive failed its integrity check.")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise TransferError("The database in the archive has broken references between records.")
            return conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as error:
        raise TransferError("The database in the archive cannot be opened.") from error


# ---- export -------------------------------------------------------------------------------

def _snapshot_scraper(source_path: Path, snapshot: Path) -> tuple[int, dict]:
    """A consistent copy of the dashboard database, without capture-session token hashes."""
    with closing(sqlite3.connect(source_path, timeout=30)) as source, closing(sqlite3.connect(snapshot)) as copy:
        source.backup(copy)
    with closing(sqlite3.connect(snapshot)) as copy:
        copy.execute("UPDATE capture_sessions SET token_hash = 'removed'")
        copy.commit()
        copy.execute("PRAGMA journal_mode=DELETE")
        counts = {name: copy.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in SCRAPER_COUNTED}
    return _check_database(snapshot), counts


def export_zip(db_path: Path, upload_dir: Path, target: Path, now: datetime | None = None,
               scraper_db: Path | None = None) -> dict:
    """Write a complete backup ZIP to `target`. The source database is only read."""
    now = now or datetime.now(timezone.utc)
    if not db_path.is_file():
        raise TransferError("The database file does not exist.")
    with tempfile.TemporaryDirectory(dir=db_path.parent, prefix=".export-") as tmp:
        snapshot = Path(tmp) / "enquiries.db"
        with closing(sqlite3.connect(db_path, timeout=30)) as source, closing(sqlite3.connect(snapshot)) as copy:
            source.backup(copy)  # Consistent even while the apps write (WAL included).
        with closing(sqlite3.connect(snapshot)) as copy:
            # Passwords never travel. The destination keeps its own (see restore).
            copy.execute("UPDATE admin_users SET password_hash = ?, session_version = session_version + 1",
                         (UNUSABLE,))
            copy.execute("DELETE FROM admin_login_failures")
            copy.execute("UPDATE enquiry_otp_verifications SET hashed_code = 'removed'")
            if copy.execute("SELECT 1 FROM sqlite_master WHERE name = 'provider_access'").fetchone():
                # Provider portal keys are credentials too: revoked in the copy, re-issued on the new computer.
                copy.execute("UPDATE provider_access SET key_hash = 'removed', generation = generation + 1, "
                             "revoked_at = coalesce(revoked_at, strftime('%Y-%m-%d %H:%M:%f', 'now'))")
            copy.commit()
            copy.execute("PRAGMA journal_mode=DELETE")
            version = copy.execute("PRAGMA user_version").fetchone()[0]
            present_tables = {n for n, in copy.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            counts = {name: copy.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                      for name in COUNTED if name in present_tables}
            names = sorted(n for n, in copy.execute("SELECT random_filename FROM enquiry_images"))
        if _check_database(snapshot) != version:
            raise TransferError("The snapshot failed its checks.")
        databases = [{"name": "enquiries.db", "path": DB_NAME, "bytes": snapshot.stat().st_size,
                      "schema_version": version}]
        files = {DB_NAME: snapshot}
        scraper_db = scraper_db or db_path.parent / "tnscrap.db"
        scraper_counts = {}
        if scraper_db.is_file():
            scraper_copy = Path(tmp) / "tnscrap.db"
            scraper_version, scraper_counts = _snapshot_scraper(scraper_db, scraper_copy)
            databases.append({"name": "tnscrap.db", "path": SCRAPER_NAME, "bytes": scraper_copy.stat().st_size,
                              "schema_version": scraper_version})
            files[SCRAPER_NAME] = scraper_copy
        present = [n for n in names if PHOTO.fullmatch(n) and (upload_dir / n).is_file()
                   and not (upload_dir / n).is_symlink()]
        missing = [n for n in names if n not in present]
        files.update({f"uploads/{n}": upload_dir / n for n in present})
        checks = {name: _sha256(path) for name, path in files.items()}
        manifest = {
            "backup_format_version": FORMAT_VERSION, "application": APP_NAME, "application_version": APP_VERSION,
            "schema_version": version, "created_at": now.isoformat(timespec="seconds"),
            "databases": databases,
            "record_counts": counts,
            "scraper_record_counts": scraper_counts,
            "uploads": {"referenced": len(names), "included": len(present), "missing": len(missing),
                        "missing_files": missing},
            "excluded": ["admin password hashes", "login attempt records", "one-time-code (OTP) hashes",
                         "provider portal key hashes", "capture-session token hashes", "environment files and secret keys", "logs and caches"],
            "checksum_algorithm": "sha256", "checksum_file": "checksums.json",
        }
        manifest_bytes = json.dumps(manifest, indent=1).encode()
        checks["manifest.json"] = hashlib.sha256(manifest_bytes).hexdigest()
        checksums = json.dumps({"algorithm": "sha256", "files": checks}, indent=1).encode()
        partial = target.with_name(target.name + ".partial")
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(f"{ROOT}/manifest.json", manifest_bytes)
                archive.writestr(f"{ROOT}/checksums.json", checksums)
                for name, path in files.items():
                    archive.write(path, f"{ROOT}/{name}")
            partial.chmod(0o600)
            partial.rename(target)
        finally:
            partial.unlink(missing_ok=True)
    log.info("Export OK: schema %d, %d photos (%d missing)", version, len(present), len(missing))
    return manifest


# ---- validation ---------------------------------------------------------------------------

def _check_scraper(archive, entry: str, staged: Path, listed: dict) -> None:
    with archive.open(entry) as source, staged.open("wb") as out:
        shutil.copyfileobj(source, out)
    staged.chmod(0o600)
    schema = _check_database(staged)
    if schema != listed.get("schema_version"):
        raise TransferError("The dashboard database version does not match the manifest.")
    if not 1 <= schema <= latest_scraper_schema():
        raise TransferError(f"Incompatible dashboard database: schema version {schema}; this program supports "
                            f"1 to {latest_scraper_schema()}.")
    with closing(sqlite3.connect(f"file:{staged}?mode=ro", uri=True)) as conn:
        tables = {n for n, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if missing := [t for t in SCRAPER_TABLES if t not in tables]:
        raise TransferError("The dashboard database is missing required tables: " + ", ".join(missing) + ".")


def validate_archive(zip_path: Path, extract_to: Path | None = None) -> dict:
    """Check an archive completely and return its manifest. With `extract_to`, also unpack it
    (only into that folder, only files that passed). Raises TransferError otherwise."""
    if not zipfile.is_zipfile(zip_path):
        raise TransferError("This is not a ZIP file, or it is corrupt.")
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as error:
        raise TransferError("This is not a ZIP file, or it is corrupt.") from error
    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if not infos or len(infos) > MAX_FILES:
            raise TransferError("The archive is empty or has too many files.")
        if sum(i.file_size for i in infos) > MAX_BYTES:
            raise TransferError("The archive is larger than the allowed size once unpacked.")
        required = {f"{ROOT}/manifest.json", f"{ROOT}/checksums.json", f"{ROOT}/{DB_NAME}"}
        scraper_entry = f"{ROOT}/{SCRAPER_NAME}"
        for info in infos:
            name = info.filename
            if name in required or name == scraper_entry or (name.startswith(f"{ROOT}/uploads/") and PHOTO.fullmatch(name.rsplit("/", 1)[1])
                                   and name.count("/") == 2):
                continue
            raise TransferError("The archive contains a file that does not belong in a TnLocalPro backup.")
        if len({i.filename for i in infos}) != len(infos):
            raise TransferError("The archive lists the same file twice.")
        for name in required:
            if name not in {i.filename for i in infos}:
                raise TransferError(f"The archive is incomplete: {name.split('/', 1)[1]} is missing.")
        try:
            if archive.testzip():
                raise TransferError("The archive is corrupt (a file failed its CRC check).")
            manifest = json.loads(archive.read(f"{ROOT}/manifest.json"))
            listed = json.loads(archive.read(f"{ROOT}/checksums.json"))
        except (ValueError, zipfile.BadZipFile) as error:
            raise TransferError("The manifest or checksum list cannot be read.") from error
        if not isinstance(manifest, dict) or manifest.get("application") != APP_NAME:
            raise TransferError("This is not a TnLocalPro backup.")
        version = manifest.get("backup_format_version")
        if version not in SUPPORTED_FORMATS:
            raise TransferError(f"Unsupported backup format {version!r}; this version reads formats 1 and 2.")
        entries = manifest.get("databases")
        listed_scraper = next((d for d in entries if isinstance(d, dict) and d.get("path") == SCRAPER_NAME), None) \
            if isinstance(entries, list) else None
        has_scraper = any(i.filename == scraper_entry for i in infos)
        if bool(listed_scraper) != has_scraper:
            raise TransferError("The archive is incomplete or altered: the dashboard database (tnscrap.db) "
                                "does not match the manifest.")
        sums = listed.get("files") if isinstance(listed, dict) else None
        expected = {i.filename.removeprefix(f"{ROOT}/") for i in infos} - {"checksums.json"}
        if not isinstance(sums, dict) or set(sums) != expected:
            raise TransferError("The checksum list does not match the files in the archive.")
        for info in infos:
            short = info.filename.removeprefix(f"{ROOT}/")
            if short == "checksums.json":
                continue
            digest = hashlib.sha256()
            with archive.open(info) as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            if digest.hexdigest() != sums[short]:
                raise TransferError(f"Checksum mismatch: {short.split('/')[0]} has been changed or damaged.")
        # The database: unpack to a private folder to check it with SQLite.
        owned = extract_to is None
        folder = Path(tempfile.mkdtemp(prefix=".validate-")) if owned else extract_to
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            staged = folder / "enquiries.db"
            with archive.open(f"{ROOT}/{DB_NAME}") as source, staged.open("wb") as out:
                shutil.copyfileobj(source, out)
            staged.chmod(0o600)
            schema = _check_database(staged)
            if schema != manifest.get("schema_version"):
                raise TransferError("The schema version in the manifest does not match the database.")
            if schema < 1 or schema > latest_schema():
                raise TransferError(
                    f"Incompatible database: schema version {schema}; this program supports 1 to {latest_schema()}. "
                    + ("Update TnLocalPro on this computer first." if schema > latest_schema() else ""))
            with closing(sqlite3.connect(f"file:{staged}?mode=ro", uri=True)) as conn:
                tables = {n for n, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                legacy = REQUIRED_TABLES[:7]  # Older schemas lack the configuration tables.
                needed = REQUIRED_TABLES if schema >= 6 else legacy
                if missing_tables := [t for t in needed if t not in tables]:
                    raise TransferError("The database is missing required tables: " + ", ".join(missing_tables) + ".")
                referenced = {n for n, in conn.execute("SELECT random_filename FROM enquiry_images")}
            if has_scraper:
                _check_scraper(archive, scraper_entry, folder / "tnscrap.db", listed_scraper)
            in_zip = {n.rsplit("/", 1)[1] for n in (i.filename for i in infos) if "/uploads/" in n}
            excused = set(manifest.get("uploads", {}).get("missing_files", []))
            lost = referenced - in_zip - excused
            if lost:
                raise TransferError(f"{len(lost)} photo(s) referenced by the database are missing from the archive.")
            if extract_to is not None:
                uploads = folder / "uploads"
                uploads.mkdir(mode=0o700)
                for info in infos:
                    if "/uploads/" in info.filename:
                        with archive.open(info) as source, (uploads / info.filename.rsplit("/", 1)[1]).open("wb") as out:
                            shutil.copyfileobj(source, out)
                        (uploads / info.filename.rsplit("/", 1)[1]).chmod(0o600)
        except BaseException:
            if extract_to is not None:
                shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            if owned:
                shutil.rmtree(folder, ignore_errors=True)
    return manifest


def summary(manifest: dict) -> dict:
    """What the admin may see before confirming: counts and dates only, never personal data."""
    return {"created_at": manifest.get("created_at"), "schema_version": manifest.get("schema_version"),
            "application_version": manifest.get("application_version"),
            "records": manifest.get("record_counts", {}), "uploads": manifest.get("uploads", {}),
            "has_scraper": any(d.get("path") == SCRAPER_NAME for d in manifest.get("databases", [])),
            "scraper_records": manifest.get("scraper_record_counts", {}),
            "needs_upgrade": manifest.get("schema_version", 0) < latest_schema()}


# ---- restore ------------------------------------------------------------------------------

def _copy_database(source: Path, destination: Path) -> None:
    """Write `source` into `destination` as one atomic SQLite transaction (all or nothing)."""
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(destination, timeout=2)) as dst:
        try:
            src.backup(dst)
        except sqlite3.OperationalError as error:
            raise TransferError("The database is in use by another process that is writing to it. "
                                "Stop the website and dashboard, then try again.") from error
        dst.execute("PRAGMA journal_mode=WAL")
    destination.chmod(0o600)


def _writers_active(db_path: Path) -> bool:
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(db_path, timeout=0.2, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()


def _keep_destination_accounts(live_path: Path, staged_path: Path) -> None:
    """The destination's admin accounts survive the restore unchanged: same usernames and the same
    password hashes, including accounts the archive does not have. Accounts that exist only in the
    archive arrive with no usable password. Every session version moves on, so no browser session
    from before the restore is accepted afterwards."""
    with closing(sqlite3.connect(live_path)) as live, closing(sqlite3.connect(staged_path)) as copy:
        accounts = live.execute("SELECT username, password_hash, session_version, created_at, updated_at "
                                "FROM admin_users").fetchall()
        newest = max([row[2] for row in accounts]
                     + [copy.execute("SELECT coalesce(max(session_version), 0) FROM admin_users").fetchone()[0]])
        for username, password_hash, _version, created, updated in accounts:
            found = copy.execute("UPDATE admin_users SET password_hash = ? WHERE lower(username) = lower(?)",
                                 (password_hash, username)).rowcount
            if not found:
                copy.execute("INSERT INTO admin_users (username, password_hash, session_version, created_at, "
                             "updated_at) VALUES (?, ?, 1, ?, ?)", (username, password_hash, created, updated))
        copy.execute("UPDATE admin_users SET session_version = ?", (newest + 1,))
        copy.commit()


def _verify_live(path: Path, version: int, label: str) -> None:
    with closing(sqlite3.connect(path)) as live:
        if live.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise TransferError(f"The restored {label} failed its integrity check.")
        if live.execute("PRAGMA foreign_key_check").fetchone():
            raise TransferError(f"The restored {label} has broken references.")
        if live.execute("PRAGMA user_version").fetchone()[0] != version:
            raise TransferError(f"The restored {label} has the wrong schema version.")


def restore(zip_path: Path, db_path: Path, upload_dir: Path, now: datetime | None = None,
            scraper_db: Path | None = None) -> dict:
    """Replace the databases and photos with the archive's. Returns the manifest. On any failure
    the previous databases and photos are put back and TransferError is raised. An archive without
    a dashboard database leaves the destination's dashboard database as it is."""
    now = now or datetime.now(timezone.utc)
    stamp = f"{now:%Y%m%d-%H%M%S}"
    scraper_db = scraper_db or db_path.parent / "tnscrap.db"
    work = db_path.parent / f".restore-{stamp}"
    keep = db_path.parent / "backups" / f"pre-restore-{stamp}"
    done = {"db": False, "scraper": False, "uploads_moved": False, "uploads_placed": False}
    scraper_existed = scraper_db.is_file()
    try:
        manifest = validate_archive(zip_path, extract_to=work)           # Fully checked and staged.
        staged, staged_scraper = work / "enquiries.db", work / "tnscrap.db"
        if manifest["schema_version"] < latest_schema():
            database.migrate(staged)                                     # Older snapshot: upgrade the copy.
        if _check_database(staged) != latest_schema():
            raise TransferError("The imported database could not be brought to the current schema.")
        if staged_scraper.is_file():
            scraper_database.migrate(staged_scraper)
            if _check_database(staged_scraper) != latest_scraper_schema():
                raise TransferError("The imported dashboard database could not be brought to the current schema.")
        _keep_destination_accounts(db_path, staged)
        if _writers_active(db_path) or (staged_scraper.is_file() and _writers_active(scraper_db)):
            raise TransferError("Another process is writing to the database right now. "
                                "Stop the website and dashboard, then try again.")
        # Recoverable copy of everything being replaced, before anything changes.
        keep.mkdir(parents=True, mode=0o700, exist_ok=True)
        for source, name in ((db_path, "enquiries.db"), (scraper_db, "tnscrap.db")):
            if source.is_file():
                with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(keep / name)) as dst:
                    src.backup(dst)
                (keep / name).chmod(0o600)
        _copy_database(staged, db_path)
        done["db"] = True
        if staged_scraper.is_file():
            scraper_db.parent.mkdir(parents=True, exist_ok=True)
            done["scraper"] = True      # Set first: a half-made new file must be removed too.
            _copy_database(staged_scraper, scraper_db)
        if upload_dir.exists():
            shutil.move(str(upload_dir), str(keep / "uploads"))
            done["uploads_moved"] = True
        shutil.move(str(work / "uploads"), str(upload_dir))
        done["uploads_placed"] = True
        upload_dir.chmod(0o700)
        # Verify what is now live.
        _verify_live(db_path, latest_schema(), "database")
        if done["scraper"]:
            _verify_live(scraper_db, latest_scraper_schema(), "dashboard database")
        with closing(sqlite3.connect(db_path)) as live:
            names = [n for n, in live.execute("SELECT random_filename FROM enquiry_images")]
        excused = set(manifest["uploads"].get("missing_files", []))
        if any(n not in excused and not (upload_dir / n).is_file() for n in names):
            raise TransferError("A photo referenced by the restored database is missing.")
    except BaseException as error:
        _rollback(db_path, scraper_db, scraper_existed, upload_dir, keep, done)
        message = str(error) if isinstance(error, TransferError) else "an unexpected error occurred"
        _record(db_path, "last_restore", ok=False, at=now.isoformat(timespec="seconds"), error=message,
                backup=keep.name if keep.exists() else None)
        log.error("Restore FAILED and was rolled back: %s", type(error).__name__)
        if isinstance(error, TransferError):
            raise
        raise TransferError("The restore failed and the previous data was put back. "
                            f"({type(error).__name__})") from error
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _record(db_path, "last_restore", ok=True, at=now.isoformat(timespec="seconds"),
            source_created=manifest["created_at"], schema=manifest["schema_version"], backup=keep.name,
            dashboard_database=done["scraper"])
    log.info("Restore OK (pre-restore copy: %s)", keep.name)
    return manifest


def _rollback(db_path, scraper_db, scraper_existed, upload_dir, keep, done) -> None:
    """Put the previous databases and photos back. Never raises: each step is attempted."""
    try:
        if done["uploads_placed"]:
            shutil.rmtree(upload_dir, ignore_errors=True)
        if done["uploads_moved"] and (keep / "uploads").exists():
            shutil.move(str(keep / "uploads"), str(upload_dir))
    except OSError:
        log.error("Rollback: the photo folder could not be put back; the copy is in %s", keep.name)
    for changed, target, name in ((done["db"], db_path, "enquiries.db"), (done["scraper"], scraper_db, "tnscrap.db")):
        try:
            if not changed:
                continue
            if name == "tnscrap.db" and not scraper_existed:  # There was none: remove what was created.
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{target}{suffix}").unlink(missing_ok=True)
            elif (keep / name).is_file():
                _copy_database(keep / name, target)
        except Exception:  # noqa: BLE001 - the pre-restore copy stays on disk for a manual restore
            log.error("Rollback: %s could not be put back; the copy is in %s", name, keep.name)
