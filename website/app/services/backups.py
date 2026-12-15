"""Scheduled backups of the customer database and its uploaded photos.

Each run writes one snapshot folder: a consistent copy of the database (SQLite backup API,
safe while the apps are running), the photos it references, and a manifest. A snapshot is built
as `*.partial` and renamed only when complete and verified, so an interrupted run never looks
like a good backup. Logs carry counts and folder names only, never customer data or the
original photo file names.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger("backup")
KEEP_DEFAULT = 14
PHOTO_NAME = re.compile(r"[0-9a-f]{32}\.(jpg|png|webp)")
SNAPSHOT = re.compile(r"snapshot-\d{8}-\d{6}")
MIN_FREE_BYTES = 50 * 1024 * 1024


class BackupError(Exception):
    def __init__(self, stage: str, cause: Exception):
        super().__init__(f"{stage}: {type(cause).__name__}")
        self.stage = stage
        self.cause = cause


def _safe_detail(error: Exception) -> str:
    """OS and SQLite errors name files and conditions, not row data. Anything else: type only."""
    return str(error)[:200] if isinstance(error, (OSError, sqlite3.Error)) else type(error).__name__


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _link_or_copy(source: Path, target: Path) -> None:
    try:
        os.link(source, target)  # Photos never change after upload, so a link is a safe copy.
    except OSError:
        shutil.copy2(source, target)
    target.chmod(0o600)


def _write_status(dest: Path, **values) -> None:
    path = dest / "status.json"
    try:
        current = json.loads(path.read_text())
    except (OSError, ValueError):
        current = {}
    current.update(values)
    path.write_text(json.dumps(current, indent=1))
    path.chmod(0o600)


def snapshots(dest: Path) -> list[Path]:
    return sorted(p for p in dest.glob("snapshot-*") if p.is_dir() and SNAPSHOT.fullmatch(p.name))


def run(db_path: Path, upload_dir: Path, dest: Path, keep: int = KEEP_DEFAULT,
        now: datetime | None = None) -> Path:
    """Create a snapshot and prune old ones. Raises BackupError (after logging) on failure."""
    now = now or datetime.now()
    stage, partial = "prepare", None
    try:
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest.chmod(0o700)
        if not db_path.is_file():
            raise FileNotFoundError("database file is missing")
        needed = db_path.stat().st_size * 2 + MIN_FREE_BYTES
        if shutil.disk_usage(dest).free < needed:
            raise OSError("not enough free disk space for a backup")
        final = dest / f"snapshot-{now:%Y%m%d-%H%M%S}"
        partial = final.with_name(final.name + ".partial")
        if final.exists():
            raise FileExistsError("a snapshot with this timestamp already exists")
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(mode=0o700)

        stage = "database copy"
        target = partial / "enquiries.db"
        with closing(sqlite3.connect(db_path)) as source, \
                closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
        target.chmod(0o600)
        stage = "database check"
        with closing(sqlite3.connect(target)) as copy:
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("the copy failed the integrity check")
            version = copy.execute("PRAGMA user_version").fetchone()[0]
            names = [row[0] for row in copy.execute("SELECT random_filename FROM enquiry_images")]

        stage = "photo copy"
        photos = partial / "uploads"
        photos.mkdir(mode=0o700)
        copied = missing = 0
        for name in names:
            source_file = upload_dir / name
            if not PHOTO_NAME.fullmatch(name) or not source_file.is_file() or source_file.is_symlink():
                missing += 1
                continue
            _link_or_copy(source_file, photos / name)
            copied += 1
        if missing:
            log.warning("Backup: %d of %d photos referenced by the database are missing on disk",
                        missing, len(names))

        stage = "manifest"
        manifest = {"created": now.isoformat(timespec="seconds"), "schema_version": version,
                    "database": {"file": "enquiries.db", "bytes": target.stat().st_size,
                                 "sha256": _sha256(target)},
                    "photos": {"referenced": len(names), "copied": copied, "missing": missing}}
        (partial / "manifest.json").write_text(json.dumps(manifest, indent=1))
        (partial / "manifest.json").chmod(0o600)
        stage = "finish"
        partial.rename(final)
        pruned = _prune(dest, keep)
        _write_status(dest, last_success=now.isoformat(timespec="seconds"), last_snapshot=final.name,
                      last_photos_missing=missing, last_error=None)
        log.info("Backup OK: %s (database %d bytes, photos %d/%d, pruned %d)", final.name,
                 manifest["database"]["bytes"], copied, len(names), pruned)
        return final
    except Exception as error:
        if partial:
            shutil.rmtree(partial, ignore_errors=True)
        log.error("Backup FAILED at %s: %s", stage, _safe_detail(error))
        try:
            _write_status(dest, last_failure=now.isoformat(timespec="seconds"),
                          last_error=f"{stage}: {type(error).__name__}")
        except Exception:  # The failure is already logged; do not hide it with another error.
            log.error("Backup status file could not be updated")
        raise BackupError(stage, error) from error


def _prune(dest: Path, keep: int) -> int:
    old = snapshots(dest)[:-keep] if keep > 0 else []
    for folder in old:
        shutil.rmtree(folder)
    for stale in dest.glob("snapshot-*.partial"):  # Left by a crashed run.
        shutil.rmtree(stale, ignore_errors=True)
    return len(old)


def check(dest: Path, max_age: timedelta = timedelta(hours=36), now: datetime | None = None) -> str | None:
    """None if the newest snapshot is recent and complete; otherwise what is wrong."""
    now = now or datetime.now()
    found = snapshots(dest) if dest.is_dir() else []
    if not found:
        return "No backup snapshot exists."
    latest = found[-1]
    try:
        manifest = json.loads((latest / "manifest.json").read_text())
        created = datetime.fromisoformat(manifest["created"])
        if _sha256(latest / "enquiries.db") != manifest["database"]["sha256"]:
            return f"{latest.name}: the database copy does not match its checksum."
    except (OSError, ValueError, KeyError):
        return f"{latest.name}: the manifest is missing or unreadable."
    if now - created > max_age:
        return f"The newest backup ({latest.name}) is older than {max_age}."
    return None
