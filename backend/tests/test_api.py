import sqlite3
from concurrent.futures import ThreadPoolExecutor

from backend.models import Base
from backend.services.db import migrate
from backend.tests.conftest import BASE, Api, record


def test_migration_matches_models_and_is_repeatable(tmp_path):
    path = tmp_path / "m.db"
    assert migrate(path) == migrate(path) == 5
    conn = sqlite3.connect(path)
    for table in Base.metadata.sorted_tables:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table.name})")}
        assert columns == set(table.columns.keys()), table.name


def test_write_without_client_header_is_blocked(app):
    response = app.test_client().post("/api/v1/districts", base_url=BASE, json={"name": "X"})
    assert response.status_code == 403


def test_catalog_validation_and_conflicts(api):
    c = api.catalog()
    api.call("POST", "/districts", {"name": "coimbatore"}, expect=409)
    api.call("POST", "/districts", {"name": "  "}, expect=400)
    api.call("POST", "/locations", {"name": "X", "district_id": 999}, expect=404)
    api.call("PATCH", f"/locations/{c['location']['id']}", {"active": False}, expect=200)
    api.call("POST", "/capture-sessions", {"location_id": c["location"]["id"],
             "search_phrase_id": c["phrase"]["id"]}, expect=404)


def test_capture_flow(api):
    c = api.catalog()
    session = api.capture(c)
    assert session["search_query"] == "Painters in Pollachi, Coimbatore District, Tamil Nadu, India"
    assert "%20in%20Pollachi%2C" in session["maps_url"]
    receipt = api.upload(session, [record(), {"business_name": "broken"}])
    assert receipt["saved_count"] == 1 and receipt["rejected"][0]["index"] == 1
    assert api.upload(session, [record(), {"business_name": "broken"}]) == receipt  # retry
    api.upload(session, [record(place_id="other")], expect=409)
    finish = f"/capture-sessions/{session['id']}/finish"
    api.call("POST", finish, {"status": "completed"}, headers=session["auth"], expect=400)
    for _ in range(2):  # idempotent
        api.call("POST", finish, {"status": "completed", "reached_end": True},
                 headers=session["auth"], expect=200)
    api.upload(session, [record()], key="batch-0002", expect=409)
    campaign = api.call("GET", "/stats")["campaigns"][0]
    assert campaign["unique_businesses"] == campaign["with_phone"] == 1
    assert campaign["with_website"] == 0 and not campaign["pending_locations"]


def test_token_required(api):
    session = api.capture(api.catalog())
    session["auth"] = {"Authorization": "Bearer wrong"}
    api.upload(session, [record()], expect=401)


def test_dedupe_rules(api):
    session = api.capture(api.catalog())
    receipt = api.upload(session, [
        record(),
        record(),                                      # same Place ID
        record(place_id=None),                         # same phone and name
        record(place_id="ChIJbranch"),                 # different ID: a separate listing
        record(place_id=None, business_name="Totally Different Traders", address=None),
        record(place_id=None, phone_raw=None, address=None, business_name="No Id Co"),
        record(place_id=None, phone_raw=None, address=None, business_name="No Id Co"),
    ])
    assert [a["duplicate"] for a in receipt["accepted"]] == [False, True, True, False, False, False, True]
    check = api.call("POST", "/duplicates/check", {"record": record()}, expect=200)
    assert check["matched_by"] == "place_id"


def test_one_business_in_two_services_and_lead_status(api):
    painting = api.catalog()
    api.upload(api.capture(painting), [record()])
    plumbing = dict(painting)
    plumbing["service"] = api.call("POST", "/services", {"name": "Plumbing Services"})
    plumbing["phrase"] = api.call("POST", "/search-phrases",
                                  {"phrase": "Plumbers", "service_id": plumbing["service"]["id"]})
    api.upload(api.capture(plumbing), [record()])
    leads = api.call("GET", "/leads")["items"]
    assert len(leads) == 2 and {x["status"] for x in leads} == {"New"}
    api.call("PATCH", f"/leads/{leads[0]['id']}", {"status": "Qualified"}, expect=200)
    api.call("PATCH", f"/leads/{leads[0]['id']}", {"status": "Great"}, expect=400)
    assert api.call("GET", "/leads?status=New")["total"] == 1
    assert api.call("GET", f"/leads?search_location_id={painting['location']['id']}")["total"] == 2
    assert api.call("GET", "/leads?search_location_id=999")["total"] == 0
    assert api.call("GET", "/leads?q=%25")["total"] == 0
    assert api.call("GET", "/stats")["overall"]["unique_businesses"] == 1
    api.call("GET", "/leads?page=abc", expect=400)


def test_parallel_uploads_do_not_duplicate(app, api):
    c = api.catalog()
    sessions = [api.capture(c) for _ in range(8)]
    no_ids = record(place_id=None)  # No unique constraint to fall back on.
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda s: Api(app.test_client()).upload(s, [no_ids]), sessions))
    assert api.call("GET", "/stats")["overall"]["unique_businesses"] == 1
