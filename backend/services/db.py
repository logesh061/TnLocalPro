"""SQLite engine and versioned migrations (PRAGMA user_version)."""
import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, event

log = logging.getLogger(__name__)
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def backup(db_path: Path) -> Path:
    folder = db_path.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"{db_path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    with closing(sqlite3.connect(db_path)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    target.chmod(0o600)
    return target


def migrate(db_path: Path) -> int:
    """Apply pending NNNN_*.sql files, each atomically. Returns the schema version."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        scripts = sorted(MIGRATIONS.glob("[0-9]*.sql"))
        if version and int(scripts[-1].name.split("_")[0]) > version:
            log.info("Backup before upgrade: %s", backup(db_path))
        for script in scripts:
            number = int(script.name.split("_")[0])
            if number <= version:
                continue
            conn.executescript(
                f"BEGIN;\n{script.read_text()}\nPRAGMA user_version={number};\nCOMMIT;")
            version = number
            log.info("Applied migration %s", script.name)
    db_path.chmod(0o600)
    return version


def make_engine(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}")

    @event.listens_for(engine, "connect")
    def on_connect(connection, _record):
        connection.isolation_level = None  # We issue BEGIN ourselves (savepoints work).
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")

    @event.listens_for(engine, "begin")
    def on_begin(connection):
        # Writers lock up front so two uploads cannot both insert the same business.
        immediate = connection.get_execution_options().get("immediate")
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    return engine
