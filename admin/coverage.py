"""Districts, localities, PIN codes and services, managed by admins (no code change needed).

Rules: nothing in use is ever deleted (the database refuses it); an admin switches records off
instead. A district or place customers can choose is one that is active, in an active district.
Public identifiers are the text `code` values, which stay the same on every computer.
"""
import re

from sqlalchemy import text

from admin.errors import RuleError
from website.app.models import utcnow
from website.app.services.validation import clean_text

KINDS = ("city", "town", "locality")
PIN = re.compile(r"[1-9][0-9]{5}")


def log(db, kind: str, summary: str, admin) -> None:
    db.execute(text("INSERT INTO coverage_events (kind, summary, admin_id, created_at) "
                    "VALUES (:k, :s, :a, :t)"), {"k": kind, "s": summary, "a": admin.id, "t": utcnow()})


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")[:60]


def parse_pins(raw: str) -> list[str]:
    found = []
    for part in re.split(r"[,\s;]+", (raw or "").strip()):
        if not part:
            continue
        if not PIN.fullmatch(part):
            raise RuleError(f'"{part}" is not a valid 6-digit PIN code.')
        if part not in found:
            found.append(part)
    if len(found) > 30:
        raise RuleError("A place can have at most 30 PIN codes.")
    return found


def _name(raw: str, what: str, low=2, high=80) -> str:
    value = clean_text(raw)
    if not low <= len(value) <= high:
        raise RuleError(f"{what} must be {low}-{high} characters.")
    return value


# ---- reading ------------------------------------------------------------------------------

def districts(db) -> list:
    return db.execute(text(
        "SELECT d.*, (SELECT count(*) FROM locations l WHERE l.district_id = d.id) AS places, "
        "(SELECT count(*) FROM locations l WHERE l.district_id = d.id AND l.active = 1) AS active_places, "
        "(SELECT count(*) FROM customer_enquiries e WHERE e.district_id = d.id) AS enquiries "
        "FROM districts d ORDER BY d.active DESC, d.name")).mappings().all()


def district(db, code: str):
    return db.execute(text("SELECT * FROM districts WHERE code = :c"), {"c": code}).mappings().first()


def locations(db, district_id: int) -> list:
    rows = db.execute(text(
        "SELECT l.*, (SELECT count(*) FROM customer_enquiries e WHERE e.location_id = l.id) AS enquiries, "
        "(SELECT count(*) FROM provider_coverage p WHERE p.location_id = l.id) AS providers "
        "FROM locations l WHERE l.district_id = :d ORDER BY l.active DESC, l.name"), {"d": district_id}).mappings().all()
    pins = {}
    for ident, pin in db.execute(text(
            "SELECT p.location_id, p.pincode FROM location_pincodes p JOIN locations l ON l.id = p.location_id "
            "WHERE l.district_id = :d ORDER BY p.pincode"), {"d": district_id}):
        pins.setdefault(ident, []).append(pin)
    return [{**row, "pins": pins.get(row["id"], [])} for row in rows]


def location(db, code: str):
    return db.execute(text("SELECT l.*, d.code AS district_code, d.name AS district_name FROM locations l "
                           "JOIN districts d ON d.id = l.district_id WHERE l.code = :c"), {"c": code}).mappings().first()


def services(db) -> list:
    rows = db.execute(text(
        "SELECT s.*, (SELECT count(*) FROM customer_enquiries e WHERE e.service_category = s.code) AS enquiries "
        "FROM services s ORDER BY s.active DESC, s.id")).mappings().all()
    return [{**row, "work_types": db.execute(text(
        "SELECT * FROM service_work_types WHERE service_id = :i ORDER BY id"), {"i": row["id"]}).mappings().all()}
        for row in rows]


def all_district_names(db) -> list[str]:
    return [n for n, in db.execute(text("SELECT name FROM districts ORDER BY name"))]


def provider_catalog(db) -> dict:
    """District -> every configured place, for provider coverage. Includes places customers cannot
    choose right now (a provider may still work there); they are marked."""
    out = {name: [] for name, in db.execute(text("SELECT name FROM districts ORDER BY active DESC, name"))}
    for district, code, name, active in db.execute(text(
            "SELECT d.name, l.code, l.name, l.active AND d.active FROM locations l "
            "JOIN districts d ON d.id = l.district_id ORDER BY l.name")):
        out[district].append({"code": code, "name": name, "active": bool(active)})
    return out


# ---- districts ----------------------------------------------------------------------------

def add_district(db, form, admin) -> None:
    name = _name(form.get("name", ""), "The district name")
    code = clean_text(form.get("code", "")).upper()
    state = _name(form.get("state", "") or "Tamil Nadu", "The state")
    if not re.fullmatch(r"[A-Z][A-Z0-9]{1,7}", code):
        raise RuleError("The district code must be 2-8 capital letters or digits, starting with a letter (e.g. CBE).")
    if db.scalar(text("SELECT 1 FROM districts WHERE code = :c OR name = :n"), {"c": code, "n": name}):
        raise RuleError("A district with that name or code already exists.")
    now = utcnow()
    db.execute(text("INSERT INTO districts (code, name, state, active, created_at, updated_at) "
                    "VALUES (:c, :n, :s, 0, :t, :t)"), {"c": code, "n": name, "s": state, "t": now})
    log(db, "district", f"Added district {name} ({code}), switched off until you add places and activate it", admin)


def edit_district(db, row, form, admin) -> None:
    name = _name(form.get("name", ""), "The district name")
    state = _name(form.get("state", "") or "Tamil Nadu", "The state")
    if db.scalar(text("SELECT 1 FROM districts WHERE name = :n AND id != :i"), {"n": name, "i": row["id"]}):
        raise RuleError("Another district already has that name.")
    if name.casefold() != row["name"].casefold() and db.scalar(text(
            "SELECT 1 FROM customer_enquiries WHERE district_id = :i"), {"i": row["id"]}):
        raise RuleError("Enquiries already use this district name. Add a new district instead of renaming it.")
    db.execute(text("UPDATE districts SET name = :n, state = :s, updated_at = :t WHERE id = :i"),
               {"n": name, "s": state, "t": utcnow(), "i": row["id"]})
    log(db, "district", f"Edited district {row['code']}: {row['name']} → {name}", admin)


def set_district_active(db, row, form, admin) -> None:
    wanted = form.get("active") == "yes"
    if wanted and not db.scalar(text("SELECT 1 FROM locations WHERE district_id = :i AND active = 1"), {"i": row["id"]}):
        raise RuleError("Switch on at least one place in this district first.")
    db.execute(text("UPDATE districts SET active = :a, updated_at = :t WHERE id = :i"),
               {"a": int(wanted), "t": utcnow(), "i": row["id"]})
    log(db, "district", f"{'Activated' if wanted else 'Deactivated'} district {row['name']}", admin)


# ---- locations ----------------------------------------------------------------------------

def add_location(db, district_row, form, admin) -> None:
    name = _name(form.get("name", ""), "The place name", high=120)
    kind = form.get("kind", "locality")
    if kind not in KINDS:
        raise RuleError("Choose city, town or locality.")
    pins = parse_pins(form.get("pincodes", ""))
    if db.scalar(text("SELECT 1 FROM locations WHERE district_id = :d AND name = :n"),
                 {"d": district_row["id"], "n": name}):
        raise RuleError(f"{district_row['name']} already has a place called {name}.")
    base = f"{district_row['code']}-{slug(name)}"
    code, n = base, 1
    while db.scalar(text("SELECT 1 FROM locations WHERE code = :c"), {"c": code}):
        n += 1
        code = f"{base}-{n}"
    now = utcnow()
    result = db.execute(text("INSERT INTO locations (code, district_id, name, kind, active, created_at, updated_at) "
                             "VALUES (:c, :d, :n, :k, :a, :t, :t)"),
                        {"c": code, "d": district_row["id"], "n": name, "k": kind,
                         "a": int(form.get("active") == "yes"), "t": now})
    for pin in pins:
        db.execute(text("INSERT INTO location_pincodes (location_id, pincode) VALUES (:l, :p)"),
                   {"l": result.lastrowid, "p": pin})
    log(db, "location", f"Added {kind} {name} ({code}) to {district_row['name']}", admin)


def edit_location(db, row, form, admin) -> None:
    name = _name(form.get("name", ""), "The place name", high=120)
    kind = form.get("kind", row["kind"])
    if kind not in KINDS:
        raise RuleError("Choose city, town or locality.")
    pins = parse_pins(form.get("pincodes", ""))
    if db.scalar(text("SELECT 1 FROM locations WHERE district_id = :d AND name = :n AND id != :i"),
                 {"d": row["district_id"], "n": name, "i": row["id"]}):
        raise RuleError("That district already has a place with this name.")
    db.execute(text("UPDATE locations SET name = :n, kind = :k, updated_at = :t WHERE id = :i"),
               {"n": name, "k": kind, "t": utcnow(), "i": row["id"]})
    db.execute(text("DELETE FROM location_pincodes WHERE location_id = :i"), {"i": row["id"]})
    for pin in pins:
        db.execute(text("INSERT INTO location_pincodes (location_id, pincode) VALUES (:l, :p)"),
                   {"l": row["id"], "p": pin})
    log(db, "location", f"Edited {row['code']}: {row['name']} → {name}; PIN codes: {', '.join(pins) or 'none (any PIN)'}", admin)


def set_location_active(db, row, form, admin) -> None:
    wanted = form.get("active") == "yes"
    db.execute(text("UPDATE locations SET active = :a, updated_at = :t WHERE id = :i"),
               {"a": int(wanted), "t": utcnow(), "i": row["id"]})
    log(db, "location", f"{'Activated' if wanted else 'Deactivated'} {row['name']} ({row['district_name']})", admin)


# ---- services -----------------------------------------------------------------------------

def _service(db, code):
    row = db.execute(text("SELECT * FROM services WHERE code = :c"), {"c": code}).mappings().first()
    if row is None:
        raise RuleError("That service does not exist.")
    return row


def parse_work_types(raw: str) -> list[tuple[str, str]]:
    """One per line or comma-separated: `code` or `code: Display name`."""
    found = []
    for part in re.split(r"[\n,]+", raw or ""):
        part = part.strip()
        if not part:
            continue
        code, _, label = part.partition(":")
        code = code.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", code):
            raise RuleError(f'Work type "{code}": use lower-case letters, digits and underscores (2-40).')
        found.append((code, clean_text(label) or code.replace("_", " ").capitalize()))
    if len({c for c, _ in found}) != len(found):
        raise RuleError("A work type is listed twice.")
    return found


def add_service(db, form, admin) -> None:
    code = clean_text(form.get("code", "")).lower()
    name = _name(form.get("name", ""), "The service name")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", code):
        raise RuleError("The service code must be lower-case letters, digits and underscores (2-40), e.g. electrical.")
    work_types = parse_work_types(form.get("work_types", ""))
    if not work_types:
        raise RuleError("Add at least one work type (customers choose one on the form).")
    if db.scalar(text("SELECT 1 FROM services WHERE code = :c"), {"c": code}):
        raise RuleError("A service with that code already exists.")
    result = db.execute(text("INSERT INTO services (code, name, active, created_at, updated_at) VALUES (:c, :n, 0, :t, :t)"),
                        {"c": code, "n": name, "t": utcnow()})
    for wt, label in work_types:
        db.execute(text("INSERT INTO service_work_types (service_id, code, name, active) VALUES (:s, :c, :n, 1)"),
                   {"s": result.lastrowid, "c": wt, "n": label})
    log(db, "service", f"Added service {name} ({code}), switched off until you activate it", admin)


def set_service_active(db, code, form, admin) -> None:
    row = _service(db, code)
    wanted = form.get("active") == "yes"
    if wanted and form.get("confirm") != "yes":
        raise RuleError("Tick the box to confirm customers may now send enquiries for this service.")
    if wanted and not db.scalar(text("SELECT 1 FROM service_work_types WHERE service_id = :i AND active = 1"), {"i": row["id"]}):
        raise RuleError("Switch on at least one work type first.")
    db.execute(text("UPDATE services SET active = :a, updated_at = :t WHERE id = :i"),
               {"a": int(wanted), "t": utcnow(), "i": row["id"]})
    log(db, "service", f"{'Activated' if wanted else 'Deactivated'} service {row['name']}", admin)


def add_work_type(db, code, form, admin) -> None:
    row = _service(db, code)
    added = parse_work_types(form.get("work_types", ""))
    if not added:
        raise RuleError("Enter a work type.")
    for wt, label in added:
        if db.scalar(text("SELECT 1 FROM service_work_types WHERE service_id = :i AND code = :c"), {"i": row["id"], "c": wt}):
            raise RuleError(f'"{wt}" already exists for {row["name"]}.')
        db.execute(text("INSERT INTO service_work_types (service_id, code, name, active) VALUES (:s, :c, :n, 1)"),
                   {"s": row["id"], "c": wt, "n": label})
    log(db, "service", f"Added work type(s) {', '.join(c for c, _ in added)} to {row['name']}", admin)


def set_work_type_active(db, code, work_type, form, admin) -> None:
    row = _service(db, code)
    wanted = form.get("active") == "yes"
    found = db.execute(text("SELECT id FROM service_work_types WHERE service_id = :i AND code = :c"),
                       {"i": row["id"], "c": work_type}).first()
    if found is None:
        raise RuleError("That work type does not exist.")
    db.execute(text("UPDATE service_work_types SET active = :a WHERE id = :i"), {"a": int(wanted), "i": found[0]})
    log(db, "service", f"{'Activated' if wanted else 'Deactivated'} work type {work_type} of {row['name']}", admin)


def recent_events(db, limit=15) -> list:
    return db.execute(text("SELECT e.*, u.username FROM coverage_events e JOIN admin_users u ON u.id = e.admin_id "
                           "ORDER BY e.id DESC LIMIT :n"), {"n": limit}).mappings().all()
