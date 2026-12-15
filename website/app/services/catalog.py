"""Districts, localities and work types, loaded from catalog.json (no database access)."""
import json

from website.config import WEBSITE_ROOT

OTHER = "__other__"
PROPERTY_TYPES = ("house", "apartment", "commercial")


def load() -> dict:
    return json.loads((WEBSITE_ROOT / "catalog.json").read_text(encoding="utf-8"))


def configured(db) -> dict:
    """What customers may choose right now, read from the database on every call so an admin
    change takes effect at once. Only active services, work types, districts and locations.
    `pincodes` maps (district, lower-case location) to the PIN codes configured for it; a
    location with none configured accepts any valid PIN."""
    from sqlalchemy import text
    districts = {name: [] for name, in db.execute(text(
        "SELECT name FROM districts WHERE active = 1 ORDER BY name"))}
    pincodes = {}
    for district, name, ident in db.execute(text(
            "SELECT d.name, l.name, l.id FROM locations l JOIN districts d ON d.id = l.district_id "
            "WHERE l.active = 1 AND d.active = 1 ORDER BY l.name")):
        districts[district].append(name)
        pincodes[(district, name.lower())] = {p for p, in db.execute(text(
            "SELECT pincode FROM location_pincodes WHERE location_id = :i"), {"i": ident})}
    work_types, services = {}, {}
    for ident, code, name in db.execute(text("SELECT id, code, name FROM services WHERE active = 1 ORDER BY id")):
        services[code] = name
        work_types[code] = [c for c, in db.execute(text(
            "SELECT code FROM service_work_types WHERE service_id = :i AND active = 1 ORDER BY id"), {"i": ident})]
    return {"districts": districts, "work_types": work_types, "services": services, "pincodes": pincodes}
