"""SQLite engine, versioned migrations (PRAGMA user_version) and backups."""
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


def migrate(db_path: Path, folder: Path = MIGRATIONS) -> int:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        db_path.chmod(0o600)
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        scripts = sorted(folder.glob("[0-9]*.sql"))
        newest = int(scripts[-1].name.split("_")[0]) if scripts else 0
        if version > newest:  # E.g. a database restored from a newer copy of the program.
            raise RuntimeError(
                f"The database is at schema version {version} but this copy of TnLocalPro only knows "
                f"up to {newest}. Update the program on this computer; the database was not changed.")
        if version and int(scripts[-1].name.split("_")[0]) > version:
            log.info("Backup before upgrade: %s", backup(db_path))
        for script in scripts:
            number = int(script.name.split("_")[0])
            if number > version:
                conn.executescript(
                    f"BEGIN;\n{script.read_text()}\nPRAGMA user_version={number};\nCOMMIT;")
                version = number
                if "writable_schema" in script.read_text():
                    # Tell every other connection the stored schema changed, then prove it is sound.
                    current = conn.execute("PRAGMA schema_version").fetchone()[0]
                    conn.execute(f"PRAGMA schema_version={current + 1}")
                    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError(f"Migration {script.name} left the database inconsistent; "
                                           "restore the backup taken before the upgrade.")
    return version


def make_engine(db_path: Path):
    # hide_parameters keeps customer details out of exception messages and logs.
    engine = create_engine(f"sqlite:///{db_path}", hide_parameters=True)

    @event.listens_for(engine, "connect")
    def on_connect(connection, _record):
        connection.isolation_level = None  # We issue BEGIN ourselves.
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA secure_delete=ON")

    @event.listens_for(engine, "begin")
    def on_begin(connection):
        immediate = connection.get_execution_options().get("immediate")
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    return engine
