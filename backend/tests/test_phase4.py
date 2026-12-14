import json
import shutil
import sqlite3

import pytest

from backend.services import db as database
from backend.services.normalize import clean_record, phone_key
from backend.tests.conftest import record


@pytest.mark.parametrize("raw,key", [
    ("+91 98765 43210", "+919876543210"), ("98765 43210", "+919876543210"),
    ("098765 43210", "+919876543210"), ("+91-9876543210", "+919876543210"),
    ("0422 223 4567", "+914222234567"), ("+91 422 2234567", "+914222234567"),
    ("0421-2201234", "+914212201234"), ("1800-425-1234", "18004251234"),
])
def test_phone_formats_normalise_and_keep_original(raw, key):
    data = clean_record(record(phone_raw=raw))
    assert (data["phone_raw"], data["phone_key"]) == (raw, key) and phone_key(raw) == key


@pytest.mark.parametrize("address", [
    "12, Avinashi Road, Coimbatore", "No. 5, Cross Cut Road, Gandhipuram",
    "12/4 Gandhi Nagar, Tiruppur", "4/14, Maruthi Nivas, Peelamedu",
])
def test_address_preserved(address):
    assert clean_record(record(address=address))["address"] == address


@pytest.mark.parametrize("changes", [{"phones": "98765"}, {"phones": [1]}, {"phones": ["1"] * 6}])
def test_bad_phone_lists(changes):
    with pytest.raises(ValueError):
        clean_record(record(**changes))


def test_all_fields_stored_and_missing_ones_stay_null(app, api):
    session = api.capture(api.catalog())
    receipt = api.upload(session, [
        record(feature_id="0x1:0x2", latitude=11.01, longitude=76.95, category="Painter",
               rating=4.5, review_count=12, phones=["0422 223 4567"], opening_hours="9-6"),
        {"business_name": "Bare", "maps_url": "https://www.google.com/maps/place/bare"},
    ])
    assert receipt["accepted"][0]["unmapped_fields"] == ["opening_hours"]
    full, bare = api.call("GET", "/leads")["items"]
    assert full["phones"] == ["+91 98765 43210", "0422 223 4567"]
    assert (full["category"], full["feature_id"], full["business_latitude"]) == ("Painter", "0x1:0x2", 11.01)
    assert full["status"] == "New"
    assert all(bare[k] is None for k in ("phone", "website", "business_address", "category", "business_latitude"))
    conn = sqlite3.connect(app.config["SETTINGS"].db_path)
    kept = [json.loads(r[0]) for r in conn.execute("select raw_record from session_businesses")]
    assert any(r.get("opening_hours") == "9-6" for r in kept)


def test_duplicate_found_by_secondary_number_but_shared_number_alone_does_not_merge(api):
    session = api.capture(api.catalog())
    receipt = api.upload(session, [
        record(place_id=None, phones=["0422 223 4567"]),
        record(place_id=None, phone_raw="04222234567", address=None),
        record(place_id=None, phone_raw="04222234567", address=None,
               business_name="Kovai Water Works"),
    ])
    assert [a["duplicate"] for a in receipt["accepted"]] == [False, True, False]


def test_upgrade_keeps_data_and_backs_up(tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    for name in ("0001_initial.sql", "0002_seed_entries.sql"):
        shutil.copy(database.MIGRATIONS / name, old)
    path = tmp_path / "u.db"
    real = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", old)
    assert database.migrate(path) == 2
    with sqlite3.connect(path) as conn:
        conn.execute("insert into businesses (name,name_key,phone_raw,phone_key,maps_url,"
                     "created_at,updated_at) values ('A','a','98765 43210','+919876543210',"
                     "'u','2026-01-01','2026-01-01')")
    monkeypatch.setattr(database, "MIGRATIONS", real)
    assert database.migrate(path) == 5
    conn = sqlite3.connect(path)
    assert conn.execute("select name, category from businesses").fetchall() == [("A", None)]
    assert conn.execute("select phone_key from business_phones").fetchall() == [("+919876543210",)]
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1
