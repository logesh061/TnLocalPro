"""Insert seed rows once. Existing rows are never updated, reactivated or recreated.

Every seeded item is remembered in seed_entries, so renaming or deactivating a row
does not make the next run add the old name again.
"""
import json
from pathlib import Path

from sqlalchemy import select

from backend.models import District, Location, SearchPhrase, SeedEntry, Service
from backend.services.normalize import text_key

SEED_FILE = Path(__file__).with_name("seed.json")
STATE = "Tamil Nadu"


def _ensure(db, added, kind, key, model, field, name, **scope):
    """Return the row for one seed item, or None if it was seeded and then removed."""
    entry = db.get(SeedEntry, key)
    if entry:
        return db.get(model, entry.row_id)
    siblings = db.scalars(select(model).filter_by(**scope))
    row = next((r for r in siblings if text_key(getattr(r, field)) == text_key(name)), None)
    if row is None:
        row = model(**{field: name}, **scope)
        db.add(row)
        db.flush()
        added[kind] += 1
    db.add(SeedEntry(key=key, row_id=row.id))
    db.flush()
    return row


def seed(db, data: dict | None = None) -> dict:
    """Seed inside the caller's transaction; returns how many rows were inserted."""
    data = data or json.loads(SEED_FILE.read_text(encoding="utf-8"))
    added = {"districts": 0, "locations": 0, "services": 0, "search_phrases": 0}
    for name, groups in data["districts"].items():
        district_key = f"district:{text_key(name)}"
        district = _ensure(db, added, "districts", district_key, District, "name", name,
                           state=STATE)
        if district is None:
            continue
        for names in groups.values():
            for location in names:
                _ensure(db, added, "locations", f"location:{text_key(name)}/{text_key(location)}",
                        Location, "name", location, district_id=district.id)
    for name, phrases in data["services"].items():
        service = _ensure(db, added, "services", f"service:{text_key(name)}",
                          Service, "name", name)
        if service is None:
            continue
        for phrase in phrases:
            _ensure(db, added, "search_phrases", f"phrase:{text_key(name)}/{text_key(phrase)}",
                    SearchPhrase, "phrase", phrase, service_id=service.id)
    return added
