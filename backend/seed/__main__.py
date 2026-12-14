"""Back up, migrate and seed the database: python3 -m backend.seed"""
from sqlalchemy.orm import Session

from backend.app.config import load_settings
from backend.seed.seeder import seed
from backend.services.db import backup, make_engine, migrate


path = load_settings().db_path
if path.exists():
    print(f"Backup: {backup(path)}")
migrate(path)
engine = make_engine(path)
with Session(engine) as db:
    db.connection(execution_options={"immediate": True})
    added = seed(db)
    db.commit()
print("Added:", ", ".join(f"{count} {kind}" for kind, count in added.items()))
