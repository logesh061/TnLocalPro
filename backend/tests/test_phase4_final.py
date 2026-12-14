import shutil
import sqlite3

import pytest

from backend.services import db as database
from backend.services.normalize import clean_record
from backend.tests.conftest import record


@pytest.mark.parametrize("website", [
    "https://www.google.com/aclk?sa=l", "https://www.google.co.in/url?q=x",
    "https://www.googleadservices.com/pagead/aclk", "https://ad.doubleclick.net/x",
])
def test_ad_redirects_are_not_websites(website):
    assert clean_record(record(website=website))["website"] is None


def test_real_websites_are_kept():
    for site in ("https://example.in/aclk", "https://sites.google.com/view/painter"):
        assert clean_record(record(website=site))["website"] == site


def test_sponsored_flag_and_filters(api):
    session = api.capture(api.catalog())
    api.upload(session, [
        record(is_sponsored=True),
        record(is_sponsored=None),  # profile view must not erase the answer
        record(place_id="ChIJorganic", business_name="B", phone_raw=None, is_sponsored=False),
        record(place_id="ChIJunknown", business_name="C", phone_raw=None),
    ])
    items = api.call("GET", "/leads")["items"]
    assert [x["is_sponsored"] for x in items] == [True, False, None]
    assert api.call("GET", "/leads?sponsored=true")["total"] == 1
    assert api.call("GET", "/leads?sponsored=false")["total"] == 2
    api.call("GET", "/leads?sponsored=yes", expect=400)
    api.upload(session, [record(is_sponsored="yes")], key="batch-0002")
    assert len(api.call("GET", "/leads")["items"]) == 3


def test_search_location_is_not_business_location(api):
    session = api.capture(api.catalog(location="Gandhipuram"))
    api.upload(session, [record(address=None, latitude=10.67, longitude=77.02)])
    lead = api.call("GET", "/leads")["items"][0]
    assert lead["search_location"] == "Gandhipuram" and lead["business_address"] is None
    assert lead["business_latitude"] == 10.67 and lead["location_verified"] is False
    assert "location" not in lead
    path = f"/leads/{lead['id']}"
    assert api.call("PATCH", path, {"location_verified": True}, expect=200)["location_verified"]
    api.call("PATCH", path, {"location_verified": "yes"}, expect=400)
    api.upload(session, [record(address=None)], key="batch-0002")  # nothing changed
    assert api.call("GET", "/leads?location_verified=true")["total"] == 1
    api.upload(session, [record(address="1, New Road 641012")], key="batch-0003")
    assert api.call("GET", "/leads?location_verified=true")["total"] == 0


def test_cannot_verify_a_missing_location(api):
    api.upload(api.capture(api.catalog()), [record(address=None)])
    lead = api.call("GET", "/leads")["items"][0]
    api.call("PATCH", f"/leads/{lead['id']}", {"location_verified": True}, expect=409)


def test_upgrade_from_v3_keeps_rows(tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    for script in sorted(database.MIGRATIONS.glob("000[123]_*.sql")):
        shutil.copy(script, old)
    path, real = tmp_path / "u.db", database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", old)
    assert database.migrate(path) == 3
    with sqlite3.connect(path) as conn:
        conn.execute("insert into businesses (name,name_key,address,latitude,longitude,maps_url,"
                     "created_at,updated_at) values ('A','a','Road',11,77,'u','x','x')")
    monkeypatch.setattr(database, "MIGRATIONS", real)
    assert database.migrate(path) == 5
    conn = sqlite3.connect(path)
    assert conn.execute("select business_address, business_latitude, business_longitude, "
                        "location_verified from businesses").fetchall() == [("Road", 11, 77, 0)]
    assert conn.execute("pragma foreign_key_check").fetchall() == []
    backup = next((tmp_path / "backups").glob("*.db"))
    assert sqlite3.connect(backup).execute("select address from businesses").fetchall() == [("Road",)]
