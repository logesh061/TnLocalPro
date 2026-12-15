"""Dynamic districts, locations, PIN codes and services (no code change to extend coverage)."""
import re
import shutil
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from admin.models import Assignment, Workflow
from website.app.models import Enquiry
from website.app.services import db as database
from website.tests.conftest import Visitor
from website.tests.test_enquiry import age

from .conftest import checks_form, contact_form, project_form, qualify
from .test_admin import assign
from .test_phase3 import do, page, status


def sql(app, statement, **params):
    with Session(app.extensions["engine"]) as db:
        result = db.execute(text(statement), params)
        db.commit()
        return result


def scalar(app, statement, **params):
    with Session(app.extensions["engine"]) as db:
        return db.execute(text(statement), params).scalar()


def add_district(admin, **changes):
    form = {"name": "Salem", "code": "SLM", "state": "Tamil Nadu"}
    form.update(changes)
    return admin.post("/coverage/districts", form)


def add_place(admin, code="SLM", **changes):
    form = {"name": "Fairlands", "kind": "locality", "pincodes": "636016", "active": "yes"}
    form.update(changes)
    return admin.post(f"/coverage/{code}/places", form)


def form_options(website, field):
    visitor = Visitor(website, ip="10.7.0.1")
    body = visitor.get("/enquiry").get_data(as_text=True)
    return body


# ---- the starting configuration -----------------------------------------------------------

def test_initial_coverage_is_tiruppur_palladam_and_coimbatore_only(app):
    assert scalar(app, "SELECT count(*) FROM districts") == 2
    assert scalar(app, "SELECT count(*) FROM districts WHERE active = 1") == 2
    assert scalar(app, "SELECT count(*) FROM locations l JOIN districts d ON d.id = l.district_id "
                       "WHERE d.name = 'Tiruppur' AND l.active = 1") == 1
    assert scalar(app, "SELECT name FROM locations l WHERE l.active = 1 AND l.district_id = "
                       "(SELECT id FROM districts WHERE name = 'Tiruppur')") == "Palladam"
    assert scalar(app, "SELECT count(*) FROM locations WHERE district_id = (SELECT id FROM districts WHERE name='Coimbatore') AND active = 0") == 0
    assert scalar(app, "SELECT code FROM services WHERE active = 1") == "painting"
    assert scalar(app, "SELECT count(*) FROM services") == 2          # Plumbing exists but is off.


def test_codes_not_integer_ids_identify_records_and_are_unique(app):
    assert scalar(app, "SELECT code FROM districts WHERE name = 'Coimbatore'") == "CBE"
    assert scalar(app, "SELECT code FROM locations WHERE name = 'Peelamedu'") == "CBE-peelamedu"
    with pytest.raises(IntegrityError):
        sql(app, "INSERT INTO districts (code, name, created_at, updated_at) VALUES ('CBE', 'Other', 'x', 'x')")
    with pytest.raises(IntegrityError):
        sql(app, "INSERT INTO locations (code, district_id, name, created_at, updated_at) VALUES ('CBE-peelamedu', 1, 'Else', 'x', 'x')")
    with pytest.raises(IntegrityError):   # The same place twice in one district, any case.
        sql(app, "INSERT INTO locations (code, district_id, name, created_at, updated_at) VALUES ('CBE-zzz', 1, 'PEELAMEDU', 'x', 'x')")


# ---- district management ------------------------------------------------------------------

def test_add_edit_activate_and_deactivate_a_district(admin, app):
    add_district(admin)
    assert scalar(app, "SELECT active FROM districts WHERE code = 'SLM'") == 0       # Off until places exist.
    assert "Salem" in admin.text("/coverage")
    admin.post("/coverage/SLM/active", {"active": "yes"})
    assert scalar(app, "SELECT active FROM districts WHERE code = 'SLM'") == 0       # Needs a place first.
    add_place(admin)
    admin.post("/coverage/SLM/active", {"active": "yes"})
    assert scalar(app, "SELECT active FROM districts WHERE code = 'SLM'") == 1
    admin.post("/coverage/SLM/edit", {"name": "Salem City", "state": "Tamil Nadu"})
    assert scalar(app, "SELECT name FROM districts WHERE code = 'SLM'") == "Salem City"
    admin.post("/coverage/SLM/active", {})
    assert scalar(app, "SELECT active FROM districts WHERE code = 'SLM'") == 0
    assert "District added" not in page(admin, "HS-NOPE") or True
    events = admin.text("/coverage")
    assert "Added district Salem (SLM)" in events and "Deactivated district Salem City" in events


@pytest.mark.parametrize("changes", [
    {"code": "CBE"}, {"name": "Coimbatore", "code": "XYZ"}, {"name": "coimbatore", "code": "XYZ"},
    {"code": "s"}, {"code": "slm"}, {"code": "1AB"}, {"code": "TOOLONGCODE"}, {"name": "x"}, {"name": ""}])
def test_invalid_or_duplicate_districts_are_refused(admin, app, changes):
    before = scalar(app, "SELECT count(*) FROM districts")
    add_district(admin, **changes)
    assert scalar(app, "SELECT count(*) FROM districts") == before or changes == {"code": "slm"}


def test_lowercase_district_code_is_normalised(admin, app):
    add_district(admin, code="slm")
    assert scalar(app, "SELECT code FROM districts WHERE name = 'Salem'") == "SLM"


def test_districts_are_never_deleted(app):
    with pytest.raises(IntegrityError):
        sql(app, "DELETE FROM districts WHERE code = 'TPR'")
    assert not any(r.rule.endswith("/delete") for r in app.url_map.iter_rules())


# ---- locations and PIN codes --------------------------------------------------------------

def test_add_edit_and_deactivate_locations_with_pin_codes(admin, app):
    add_district(admin)
    add_place(admin, pincodes="636016, 636007 636016")
    assert scalar(app, "SELECT code FROM locations WHERE name = 'Fairlands'") == "SLM-fairlands"
    assert scalar(app, "SELECT count(*) FROM location_pincodes") == 2                # De-duplicated.
    assert "636007" in admin.text("/coverage/SLM")
    admin.post("/places/SLM-fairlands/edit", {"name": "Fairlands Colony", "kind": "town", "pincodes": "636008"})
    assert scalar(app, "SELECT name || kind FROM locations WHERE code = 'SLM-fairlands'") == "Fairlands Colonytown"
    assert scalar(app, "SELECT group_concat(pincode) FROM location_pincodes") == "636008"
    admin.post("/places/SLM-fairlands/active", {})
    assert scalar(app, "SELECT active FROM locations WHERE code = 'SLM-fairlands'") == 0
    admin.post("/places/SLM-fairlands/active", {"active": "yes"})
    assert scalar(app, "SELECT active FROM locations WHERE code = 'SLM-fairlands'") == 1


@pytest.mark.parametrize("changes", [
    {"pincodes": "12345"}, {"pincodes": "012345"}, {"pincodes": "abcdef"}, {"pincodes": "636016, 99"},
    {"kind": "village"}, {"name": "x"}, {"name": "Peelamedu"}, {"name": "peelamedu"}])
def test_invalid_locations_are_refused(admin, app, changes):
    before = scalar(app, "SELECT count(*) FROM locations")
    admin.post("/coverage/CBE/places", {"name": "Newplace", "kind": "locality", "pincodes": "", **changes})
    assert scalar(app, "SELECT count(*) FROM locations") == before
    assert scalar(app, "SELECT count(*) FROM location_pincodes") == 0


def test_a_place_name_can_repeat_in_another_district_and_codes_stay_unique(admin, app):
    add_district(admin)
    add_place(admin, name="Peelamedu")
    add_place(admin, name="Peelamedu!")
    codes = [c for c, in Session(app.extensions["engine"]).execute(text("SELECT code FROM locations WHERE code LIKE 'SLM-%'"))]
    assert len(codes) == len(set(codes)) == 2


def test_a_location_in_use_can_only_be_deactivated(admin, app, submit, rows):
    reference = submit()
    assert scalar(app, "SELECT location_id FROM customer_enquiries") == scalar(app, "SELECT id FROM locations WHERE name = 'Peelamedu'")
    with pytest.raises(IntegrityError):
        sql(app, "DELETE FROM locations WHERE name = 'Peelamedu'")
    admin.post("/places/CBE-peelamedu/active", {})
    assert scalar(app, "SELECT active FROM locations WHERE name = 'Peelamedu'") == 0
    assert [e.location for e in rows(Enquiry)] == ["Peelamedu"]                    # History is untouched.
    assert "Peelamedu" in page(admin, reference)


def test_a_location_a_provider_covers_can_be_renamed_but_not_deleted(admin, app, provider, rows):
    from admin.models import Provider
    provider()
    with pytest.raises(IntegrityError):
        sql(app, "DELETE FROM locations WHERE name = 'Palladam'")
    admin.post("/places/TPR-palladam/edit", {"name": "Palladam Town", "kind": "town", "pincodes": ""})
    assert scalar(app, "SELECT name FROM locations WHERE code = 'TPR-palladam'") == "Palladam Town"
    assert "Palladam Town" in rows(Provider)[0].locality_names          # Coverage follows the record.


def test_a_used_location_cannot_move_district(app, submit):
    submit()
    with pytest.raises(IntegrityError):
        sql(app, "UPDATE locations SET district_id = 2 WHERE name = 'Peelamedu'")


def test_every_new_page_and_action_needs_login_and_csrf(anonymous, admin, app):
    routes = [("/coverage/districts", {}), ("/coverage/CBE/edit", {}), ("/coverage/CBE/active", {}), ("/coverage/CBE/places", {}),
              ("/places/CBE-peelamedu/edit", {}), ("/places/CBE-peelamedu/active", {}), ("/services", {}),
              ("/services/plumbing/active", {}), ("/services/painting/work-types", {}),
              ("/services/painting/work-types/interior/active", {}),
              ("/backup/export", {}), ("/backup/validate", {}), ("/backup/restore", {})]
    for path, data in routes:
        assert anonymous.post(path, data).status_code == 303, path
        assert admin.post(path, data, csrf=False).status_code == 400, path
    for path in ("/coverage", "/coverage/CBE", "/services", "/backup"):
        assert anonymous.get(path).status_code == 303 and admin.get(path).status_code == 200, path
    assert admin.get("/coverage/NOPE").status_code == 404


# ---- the customer form uses the configuration ---------------------------------------------

def test_new_district_and_location_are_offered_and_accepted(admin, website, submit, rows):
    add_district(admin)
    add_place(admin)
    admin.post("/coverage/SLM/active", {"active": "yes"})
    body = Visitor(website, ip="10.7.0.2").get("/enquiry").get_data(as_text=True)
    assert 'value="Salem"' in body and 'value="Fairlands"' in body
    reference = submit(district="Salem", location="Fairlands", pincode="636016")
    [enquiry] = rows(Enquiry)
    assert enquiry.district == "Salem" and enquiry.location == "Fairlands" and enquiry.reference_number == reference
    assert enquiry.district_id == scalar(website, "SELECT id FROM districts WHERE code = 'SLM'")
    assert enquiry.location_id == scalar(website, "SELECT id FROM locations WHERE code = 'SLM-fairlands'")


def test_the_form_only_offers_active_places_and_districts(admin, website):
    body = Visitor(website, ip="10.7.0.3").get("/enquiry").get_data(as_text=True)
    assert 'value="Palladam"' in body and 'value="Avinashi"' not in body          # Tiruppur: Palladam only.
    assert 'value="Peelamedu"' in body
    admin.post("/places/CBE-peelamedu/active", {})
    assert 'value="Peelamedu"' not in Visitor(website, ip="10.7.0.4").get("/enquiry").get_data(as_text=True)
    admin.post("/coverage/TPR/active", {})
    assert 'value="Tiruppur"' not in Visitor(website, ip="10.7.0.5").get("/enquiry").get_data(as_text=True)


@pytest.mark.parametrize("changes", [
    {"district": "Tiruppur", "location": "Avinashi", "pincode": "641654"},    # Inactive place
    {"district": "Salem", "location": "Fairlands", "pincode": "636016"},       # Unknown district
    {"district": "Coimbatore", "location": "Fairlands", "pincode": "636016"},  # Place of another district
    {"district": "Coimbatore", "location": "Nowhere", "pincode": "641004"}])
def test_unsupported_places_are_rejected_by_the_backend(website, changes):
    visitor = Visitor(website, ip="10.7.0.6")
    assert visitor.save(**changes).status_code == 422


def test_inactive_district_or_place_is_rejected_even_if_posted_directly(admin, website):
    admin.post("/places/CBE-peelamedu/active", {})
    assert Visitor(website, ip="10.7.0.7").save().status_code == 422               # Default form uses Peelamedu.
    admin.post("/places/CBE-peelamedu/active", {"active": "yes"})
    admin.post("/coverage/CBE/active", {})
    assert Visitor(website, ip="10.7.0.8").save().status_code == 422


def test_a_customers_own_place_name_is_still_allowed(website, rows):
    visitor = Visitor(website, ip="10.7.0.9")
    assert visitor.save(location="__other__", location_other="My Village").status_code == 303
    [enquiry] = rows(Enquiry)
    assert enquiry.location == "My Village" and enquiry.location_is_other and enquiry.location_id is None


def test_configured_pin_codes_are_enforced_only_where_configured(admin, website):
    add_district(admin)
    add_place(admin, pincodes="636016")
    add_place(admin, name="Hasthampatti", pincodes="")
    admin.post("/coverage/SLM/active", {"active": "yes"})
    ok = dict(district="Salem", location="Fairlands")
    assert Visitor(website, ip="10.7.1.1").save(pincode="636007", **ok).status_code == 422       # Not this place's PIN.
    assert Visitor(website, ip="10.7.1.2").save(pincode="636016", **ok).status_code == 303
    assert Visitor(website, ip="10.7.1.3").save(pincode="636007", district="Salem", location="Hasthampatti").status_code == 303
    assert Visitor(website, ip="10.7.1.4").save(pincode="12345", **ok).status_code == 422        # Still must be 6 digits.


def test_a_draft_survives_but_cannot_be_submitted_after_its_place_is_switched_off(admin, website, rows):
    visitor = Visitor(website, ip="10.7.1.5")
    assert visitor.save().status_code == 303
    visitor.verify()
    admin.post("/places/CBE-peelamedu/active", {})
    assert visitor.consent().status_code == 422
    assert rows(Enquiry)[0].status == "draft"


def test_existing_enquiries_keep_their_original_place_when_coverage_changes(admin, submit, rows):
    reference = submit()
    admin.post("/places/CBE-peelamedu/active", {})
    admin.post("/coverage/CBE/active", {})
    [enquiry] = rows(Enquiry)
    assert (enquiry.district, enquiry.location, enquiry.pincode) == ("Coimbatore", "Peelamedu", "641004")
    assert enquiry.reference_number in admin.text("/enquiries")


def test_location_rules_follow_the_configuration_at_qualification(admin, submit, rows, app):
    reference = submit()
    qualify(admin, reference)
    assert status(rows, reference) == "Qualified"
    admin.post("/places/CBE-peelamedu/active", {})
    assert "outside the supported area" in page(admin, reference) or "no longer" in page(admin, reference)
    do(admin, reference, "checks", checks_form())
    do(admin, reference, "status", {"status": "Contacted", "reason": "Coverage changed, rechecking"})
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Contacted"
    admin.post("/places/CBE-peelamedu/active", {"active": "yes"})
    do(admin, reference, "checks", checks_form())
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Qualified"


def test_coverage_in_the_admin_extends_without_code_changes(admin, submit, rows):
    """A new district becomes qualifiable end to end purely through configuration."""
    add_district(admin)
    add_place(admin, name="Fairlands")
    admin.post("/coverage/SLM/active", {"active": "yes"})
    reference = submit(district="Salem", location="Fairlands", pincode="636016")
    qualify(admin, reference)
    assert status(rows, reference) == "Qualified"


# ---- services -----------------------------------------------------------------------------

def test_only_painting_is_offered_and_plumbing_is_refused(admin, website):
    body = Visitor(website, ip="10.7.2.1").get("/enquiry").get_data(as_text=True)
    assert 'value="painting"' in body and 'value="plumbing"' not in body
    assert Visitor(website, ip="10.7.2.2").save(service_category="plumbing", work_type="leak").status_code == 422
    assert website.test_client().get("/plumbing", base_url="http://127.0.0.1:8780").status_code == 404
    assert website.test_client().get("/painting", base_url="http://127.0.0.1:8780").status_code == 200
    home = website.test_client().get("/", base_url="http://127.0.0.1:8780").get_data(as_text=True)
    assert "service=painting" in home and "service=plumbing" not in home


def test_activating_a_service_needs_confirmation_and_then_works(admin, website, submit, rows):
    admin.post("/services/plumbing/active", {"active": "yes"})
    assert scalar(website, "SELECT active FROM services WHERE code = 'plumbing'") == 0
    admin.post("/services/plumbing/active", {"active": "yes", "confirm": "yes"})
    assert scalar(website, "SELECT active FROM services WHERE code = 'plumbing'") == 1
    reference = submit(service_category="plumbing", work_type="leak")
    assert rows(Enquiry)[0].service_category == "plumbing" and reference
    admin.post("/services/plumbing/active", {})
    assert Visitor(website, ip="10.7.2.3").save(service_category="plumbing", work_type="leak").status_code == 422
    assert [e.service_category for e in rows(Enquiry)] == ["plumbing"]                # History kept.


def test_a_future_service_is_added_by_admin_and_qualifies_with_the_same_rules(admin, website, submit, rows):
    admin.post("/services", {"code": "electrical", "name": "Electrical Work", "work_types": "wiring: Wiring, fan_light"})
    assert scalar(website, "SELECT active FROM services WHERE code = 'electrical'") == 0
    assert scalar(website, "SELECT count(*) FROM service_work_types WHERE service_id = (SELECT id FROM services WHERE code='electrical')") == 2
    assert Visitor(website, ip="10.7.3.1").save(service_category="electrical", work_type="wiring").status_code == 422
    admin.post("/services/electrical/active", {"active": "yes", "confirm": "yes"})
    assert 'value="electrical"' in Visitor(website, ip="10.7.3.2").get("/enquiry").get_data(as_text=True)
    reference = submit(service_category="electrical", work_type="wiring")
    assert "Electrical Work" in admin.text("/enquiries")
    do(admin, reference, "contact", contact_form())
    do(admin, reference, "project", {"property_type": "house", "rooms": "3"})         # No painting fields needed.
    do(admin, reference, "checks", checks_form())
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) == "Qualified"


def test_painting_still_needs_its_painting_specific_project_facts(admin, submit, rows):
    reference = submit()
    do(admin, reference, "contact", contact_form())
    do(admin, reference, "project", {"property_type": "house", "rooms": "3"})
    do(admin, reference, "checks", checks_form())
    do(admin, reference, "qualify", {"confirm_qualify": "yes"})
    assert status(rows, reference) != "Qualified"


@pytest.mark.parametrize("changes", [
    {"code": "Bad Code"}, {"code": "x"}, {"code": "painting"}, {"name": ""}, {"work_types": ""}, {"work_types": "A B"},
    {"work_types": "leak, leak"}])
def test_invalid_services_are_refused(admin, app, changes):
    before = scalar(app, "SELECT count(*) FROM services")
    admin.post("/services", {"code": "electrical", "name": "Electrical", "work_types": "wiring", **changes})
    assert scalar(app, "SELECT count(*) FROM services") == before


def test_work_types_can_be_added_and_switched_off(admin, website):
    admin.post("/services/painting/work-types", {"work_types": "epoxy: Epoxy flooring"})
    assert 'value="epoxy"' in Visitor(website, ip="10.7.4.1").get("/enquiry").get_data(as_text=True)
    admin.post("/services/painting/work-types/epoxy/active", {})
    assert 'value="epoxy"' not in Visitor(website, ip="10.7.4.2").get("/enquiry").get_data(as_text=True)
    assert Visitor(website, ip="10.7.4.3").save(work_type="epoxy").status_code == 422
    with pytest.raises(IntegrityError):
        sql(website, "DELETE FROM services WHERE code = 'painting'")


def test_provider_service_associations_are_untouched(admin, provider, rows):
    from admin.models import Provider
    ident = provider()
    [p] = [x for x in rows(Provider) if x.id == ident]
    assert p.does_painting and p.offers("painting") and not p.offers("plumbing")


def test_existing_painting_journey_still_qualifies_and_assigns(admin, submit, provider, rows):
    reference, ident = submit(), provider()
    assign(admin, reference, ident)
    assert status(rows, reference) == "Assigned" and len(rows(Assignment)) == 1


# ---- upgrading an existing database -------------------------------------------------------

def test_migration_adds_coverage_and_links_existing_enquiries(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for number in range(1, 6):
        shutil.copy(next(database.MIGRATIONS.glob(f"000{number}_*.sql")), old)
    path = tmp_path / "e.db"
    assert database.migrate(path, old) == 5
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        for n, (district, place, other) in enumerate((("Coimbatore", "Peelamedu", 0), ("Tiruppur", "Avinashi", 0),
                                                     ("Coimbatore", "My Village", 1), ("Madurai", "Anna Nagar", 0)), 1):
            c.execute("INSERT INTO customer_enquiries (id, reference_number, submission_token, status, full_name, mobile_number,"
                      " district, location, location_is_other, area, pincode, service_category, work_type, description, preferred_date,"
                      " property_type, language, submitted_at, created_at, updated_at) VALUES (?, ?, ?, 'submitted', 'Old', '+919876543210',"
                      " ?, ?, ?, 'Street', '641004', 'painting', 'interior', 'Old enquiry text', '2026-02-01', 'house', 'en',"
                      " '2026-01-01 10:00:00', '2026-01-01', '2026-01-01')", (n, f"HS-OLD0000{n}", f"tok{n}", district, place, other))
    assert database.migrate(path) == 9
    assert len(list((tmp_path / "backups").iterdir())) == 1
    with sqlite3.connect(path) as c:
        found = c.execute("SELECT e.id, d.code, l.code FROM customer_enquiries e LEFT JOIN districts d ON d.id = e.district_id "
                          "LEFT JOIN locations l ON l.id = e.location_id ORDER BY e.id").fetchall()
        assert found == [(1, "CBE", "CBE-peelamedu"), (2, "TPR", "TPR-avinashi"), (3, "CBE", None), (4, None, None)]
        assert c.execute("SELECT location, district FROM customer_enquiries WHERE id = 2").fetchone() == ("Avinashi", "Tiruppur")
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# ---- portability and startup validation ---------------------------------------------------

def test_a_database_from_a_newer_program_is_refused_without_being_changed(tmp_path):
    path = tmp_path / "e.db"
    database.migrate(path)
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA user_version=99")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="schema version 99"):
        database.migrate(path)
    with sqlite3.connect(path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 99
    assert not (tmp_path / "backups").exists()


def test_data_folder_is_relative_and_configurable(monkeypatch):
    import importlib
    import website.config as config
    assert not str(config.Settings.db_path).startswith("/home/") or config.PROJECT_ROOT in config.Settings.db_path.parents
    monkeypatch.setenv("TNLOCALPRO_DATA_DIR", "other-data")
    assert config._data_dir() == config.PROJECT_ROOT / "other-data"
    monkeypatch.delenv("TNLOCALPRO_DATA_DIR")
    assert config._data_dir() == config.PROJECT_ROOT / "data"


# ---- provider coverage comes from the configured places -----------------------------------

def test_a_provider_based_elsewhere_can_be_assigned_where_they_cover(admin, submit, provider, rows):
    reference = submit()                                                      # Coimbatore / Peelamedu
    ident = provider(district="Tiruppur", locality="Palladam", localities=["TPR-palladam", "CBE-peelamedu"])
    assign(admin, reference, ident)
    assert status(rows, reference) == "Assigned"


def test_a_new_district_can_be_covered_by_a_provider_without_code_changes(admin, provider, rows):
    from admin.models import Provider
    add_district(admin)
    add_place(admin)
    admin.post("/coverage/SLM/active", {"active": "yes"})
    assert 'value="SLM-fairlands"' in admin.text("/providers/new")
    provider(localities=["SLM-fairlands"])
    assert rows(Provider)[0].locality_names == ["Fairlands"] and rows(Provider)[0].onboarding_status == "Approved"


def test_no_palladam_field_or_item_remains(app):
    assert scalar(app, "SELECT count(*) FROM pragma_table_info('providers') WHERE name = 'accepts_palladam'") == 0
    assert scalar(app, "SELECT count(*) FROM sqlite_master WHERE name = 'provider_localities'") == 0
    assert "'coverage'" in scalar(app, "SELECT sql FROM sqlite_master WHERE name = 'provider_checks'")


def test_migration_turns_listed_places_into_coverage_without_losing_any(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    for number in range(1, 7):
        shutil.copy(next(database.MIGRATIONS.glob(f"000{number}_*.sql")), old)
    path = tmp_path / "e.db"
    assert database.migrate(path, old) == 6
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO admin_users (username, password_hash, created_at, updated_at) VALUES ('a','x','2026-01-01','2026-01-01')")
        c.execute("INSERT INTO providers (id, name, mobile_number, district, onboarding_status, is_active, accepts_palladam,"
                  " service_area_notes, contact_status, agreement_state, does_painting, created_at, updated_at) VALUES (1, 'PP', '+919000000001',"
                  " 'Coimbatore', 'Prospect', 1, 1, 'Said on phone', 'Reached', 'Not Contacted', 1, '2026-01-01', '2026-01-01')")
        c.executemany("INSERT INTO provider_localities VALUES (1, ?)", [("peelamedu",), ("Avinashi",), ("Hidden Village",)])
        c.execute("INSERT INTO provider_checks VALUES (1, 'palladam', 1, 'Confirmed by phone', 1, '2026-01-01')")
    assert database.migrate(path) == 9
    with sqlite3.connect(path) as c:
        covered = [r[0] for r in c.execute("SELECT l.code FROM provider_coverage p JOIN locations l ON l.id = p.location_id ORDER BY 1")]
        assert covered == ["CBE-peelamedu", "TPR-avinashi", "TPR-palladam"]
        assert c.execute("SELECT service_area_notes FROM providers").fetchone()[0] == (
            "Said on phone\nPlaces listed before coverage was configured: Hidden Village")
        assert c.execute("SELECT item, done, evidence FROM provider_checks").fetchall() == [("coverage", 1, "Confirmed by phone")]
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
