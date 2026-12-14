"""Provider management: filters, sorting, paging, updates, persistence, duplicates, migration."""
import shutil
import sqlite3
from datetime import date, timedelta

import pytest

from backend.app.config import Settings
from backend.app.factory import create_app
from backend.services import db as database
from backend.tests.conftest import Api, record

ROWS = [
    # name, phone, address, website
    ("Alpha Painters", "98765 43210", "1 Main Rd, Palladam", "https://alpha.example"),
    ("Beta Colours", "98765 43211", "2 Mill Rd, Tiruppur", None),
    ("Gamma Paints", None, "3 Bazaar St, Palladam", "https://gamma.example"),
    ("Delta Works", "98765 43213", None, None),
    ("Delta Works", "98765 43214", None, None),          # same name, address missing: duplicate
    ("Epsilon Decor", "98765 43211", "9 Far Rd, Avinashi", None),  # shares phone with Beta
    ("Chain Paints", "98765 43216", "10 North Rd", None),
    ("Chain Paints", "98765 43217", "11 South Rd", None),  # branch: different address, unique
]


@pytest.fixture
def seeded(api):
    c = api.catalog()
    session = api.capture(c)
    api.upload(session, [
        record(business_name=n, phone_raw=p, address=a, website=w, place_id=f"id{i}",
               maps_url=f"https://www.google.com/maps/place/{i}", rating=5 - i * 0.5, review_count=i * 10)
        for i, (n, p, a, w) in enumerate(ROWS)])
    return api


def names(api, query=""):
    return [x["business_name"] for x in api.call("GET", "/leads?page_size=200&" + query, expect=200)["items"]]


def lead_id(api, name, nth=0):
    return [x["id"] for x in api.call("GET", "/leads?page_size=200")["items"]
            if x["business_name"] == name][nth]


def test_defaults_do_not_invent_data(seeded):
    items = seeded.call("GET", "/leads?page_size=200")["items"]
    assert len(items) == len(ROWS)
    assert {(x["service_relevance"], x["verification_status"], x["onboarding_status"],
             x["contact_priority"], x["last_contacted_on"]) for x in items} == {
        ("Uncertain", "Not Verified", "Not Contacted", "Medium", None)}


def test_filters_individually_and_combined(seeded):
    assert names(seeded, "has_phone=false") == ["Gamma Paints"]
    assert len(names(seeded, "has_phone=true")) == 7
    assert names(seeded, "has_website=true") == ["Alpha Painters", "Gamma Paints"]
    assert names(seeded, "location=Palladam") == ["Alpha Painters", "Gamma Paints"]
    assert len(names(seeded, "location=Other")) == 6
    assert sorted(names(seeded, "duplicate=Possible+Duplicate")) == [
        "Beta Colours", "Delta Works", "Delta Works", "Epsilon Decor"]
    assert "Chain Paints" in names(seeded, "duplicate=Unique")
    assert names(seeded, "location=Palladam&has_website=true&has_phone=true") == ["Alpha Painters"]
    assert names(seeded, "location=Palladam&has_phone=false") == ["Gamma Paints"]
    assert names(seeded, "duplicate=Possible+Duplicate&has_website=false&location=Other&q=delta") == [
        "Delta Works", "Delta Works"]
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Alpha Painters')}",
                {"service_relevance": "Painting Contractor", "verification_status": "Verified",
                 "onboarding_status": "Interested"}, expect=200)
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Gamma Paints')}",
                {"service_relevance": "Paint Shop", "onboarding_status": "Interested"}, expect=200)
    assert names(seeded, "onboarding=Interested&location=Palladam") == ["Alpha Painters", "Gamma Paints"]
    assert names(seeded, "onboarding=Interested&relevance=Painting+Contractor&verification=Verified"
                 "&has_phone=true&has_website=true&location=Palladam&duplicate=Unique") == ["Alpha Painters"]
    assert names(seeded, "relevance=Paint+Shop&verification=Verified") == []
    assert names(seeded, "q=98765+43210") == ["Alpha Painters"]
    assert names(seeded, "q=bazaar") == ["Gamma Paints"]


def test_invalid_filter_values_rejected(seeded):
    for query in ("relevance=Bogus", "has_phone=maybe", "location=Mars", "duplicate=x",
                  "verification=x", "onboarding=x", "sort=password", "order=sideways"):
        seeded.call("GET", "/leads?" + query, expect=400)


def test_sorting_and_pagination(seeded):
    assert names(seeded, "sort=name")[:3] == ["Alpha Painters", "Beta Colours", "Chain Paints"]
    assert names(seeded, "sort=name&order=desc")[0] == "Gamma Paints"
    assert names(seeded, "sort=rating&order=desc")[0] == "Alpha Painters"
    assert names(seeded, "sort=reviews&order=asc")[0] == "Alpha Painters"
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Beta Colours')}", {"contact_priority": "High"})
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Gamma Paints')}", {"contact_priority": "Low"})
    assert names(seeded, "sort=priority")[0] == "Beta Colours"
    assert names(seeded, "sort=priority&order=desc")[0] == "Gamma Paints"
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Beta Colours')}", {"last_contacted_on": "2026-01-02"})
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Alpha Painters')}", {"last_contacted_on": "2026-03-04"})
    for order, first in (("asc", "Beta Colours"), ("desc", "Alpha Painters")):  # unset always last
        got = names(seeded, f"sort=last_contacted&order={order}")
        assert got[0] == first and got[2:] and set(got[2:]) == set(names(seeded)) - {"Alpha Painters", "Beta Colours"}
    # Pages are disjoint, complete and stable even with ties.
    seen = []
    for page in (1, 2, 3):
        data = seeded.call("GET", f"/leads?sort=relevance&page={page}&page_size=3")
        assert data["total"] == len(ROWS)
        seen += [x["id"] for x in data["items"]]
    assert len(seen) == len(set(seen)) == len(ROWS)
    page2 = seeded.call("GET", "/leads?page=2&page_size=3&sort=name")["items"]
    assert [x["business_name"] for x in page2] == names(seeded, "sort=name")[3:6]
    assert seeded.call("GET", "/leads?page=99&page_size=3")["items"] == []


def test_update_validation_and_persistence_across_restart(tmp_path):
    settings = Settings(8765, tmp_path / "t.db", "INFO")
    api = Api(create_app(settings).test_client())
    c = api.catalog()
    api.upload(api.capture(c), [record()])
    ident = api.call("GET", "/leads")["items"][0]["id"]
    path = f"/leads/{ident}"
    good = {"service_relevance": "Painting Contractor", "verification_status": "Rejected",
            "onboarding_status": "Contacted", "contact_priority": "High",
            "last_contacted_on": date.today().isoformat(), "notes": "Called, call back Monday"}
    got = api.call("PATCH", path, good, expect=200)
    assert {k: got[k] for k in good} == good
    for bad in ({"service_relevance": "Plumber"}, {"verification_status": "Maybe"},
                {"onboarding_status": "Signed"}, {"contact_priority": "Urgent"},
                {"last_contacted_on": "31/12/2026"}, {"last_contacted_on": 5},
                {"last_contacted_on": (date.today() + timedelta(days=1)).isoformat()},
                {"business_name": "Hacked"}, {"notes": "x" * 2001}):
        api.call("PATCH", path, bad, expect=400)
    # A "refresh" is a fresh app and connection on the same database file.
    again = Api(create_app(settings).test_client())
    reloaded = again.call("GET", path.replace("/leads/", "/leads?page_size=1&q="))  # list still works
    item = again.call("GET", "/leads")["items"][0]
    assert {k: item[k] for k in good} == good
    assert reloaded["total"] == 1
    again.call("PATCH", path, {"last_contacted_on": None}, expect=200)
    assert again.call("GET", "/leads")["items"][0]["last_contacted_on"] is None
    # Scraped details are untouched by management edits.
    assert item["business_name"] == "Sri Murugan Painters" and item["phone"] == "+91 98765 43210"


def test_summary_counts(seeded):
    seeded.call("PATCH", f"/leads/{lead_id(seeded, 'Alpha Painters')}",
                {"service_relevance": "Painting Contractor", "verification_status": "Verified",
                 "onboarding_status": "Interested"})
    s = seeded.call("GET", "/leads/summary", expect=200)
    assert s == {"total": 8, "with_phone": 7, "without_phone": 1, "possible_duplicates": 4,
                 "relevant_painting_contractors": 1, "verified": 1, "interested": 1}


def test_duplicate_review_lists_reasons_and_changes_nothing(seeded):
    beta = lead_id(seeded, "Beta Colours")
    matches = seeded.call("GET", f"/leads/{beta}/duplicates", expect=200)["items"]
    assert [m["business_name"] for m in matches] == ["Epsilon Decor"]
    assert "Same phone number" in matches[0]["reasons"][0]
    delta = seeded.call("GET", f"/leads/{lead_id(seeded, 'Delta Works')}/duplicates")["items"]
    assert [m["business_name"] for m in delta] == ["Delta Works"]
    assert seeded.call("GET", f"/leads/{lead_id(seeded, 'Chain Paints')}/duplicates")["items"] == []
    seeded.call("GET", "/leads/99999/duplicates", expect=404)
    assert seeded.call("GET", "/leads")["total"] == len(ROWS)


def test_migration_keeps_existing_rows_and_defaults(tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    for script in sorted(database.MIGRATIONS.glob("000[1-4]_*.sql")):
        shutil.copy(script, old)
    path, real = tmp_path / "u.db", database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", old)
    assert database.migrate(path) == 4
    with sqlite3.connect(path) as conn:
        conn.executescript("""
        insert into districts values (1,'TN','Coimbatore',1,'x','x');
        insert into services values (1,'Painting',1,'x','x');
        insert into locations values (1,1,'Pollachi',1,'x','x');
        insert into service_search_phrases values (1,1,'p',1,'x','x');
        insert into campaigns values (1,1,1,'x','x');
        insert into capture_sessions values ('s',1,1,1,'q','u','h','completed',1,null,'x','x');
        insert into businesses (id,name,name_key,maps_url,created_at,updated_at) values
            (1,'A','a','u','x','x'),(2,'B','b','u','x','x'),(3,'C','c','u','x','x');
        insert into leads (business_id,service_id,first_session_id,status,notes,created_at,updated_at)
            values (1,1,'s','New','keep me','x','x'),(2,1,'s','Verified',null,'x','x'),
                   (3,1,'s','Rejected',null,'x','x');""")
    monkeypatch.setattr(database, "MIGRATIONS", real)
    assert database.migrate(path) == 5
    with sqlite3.connect(path) as conn:
        rows = conn.execute("select status, notes, verification_status, service_relevance, "
                            "onboarding_status, contact_priority, last_contacted_on "
                            "from leads order by id").fetchall()
        assert conn.execute("select count(*) from businesses").fetchone() == (3,)
    assert rows == [("New", "keep me", "Not Verified", "Uncertain", "Not Contacted", "Medium", None),
                    ("Verified", None, "Verified", "Uncertain", "Not Contacted", "Medium", None),
                    ("Rejected", None, "Rejected", "Uncertain", "Not Contacted", "Medium", None)]
    with sqlite3.connect(path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("update leads set onboarding_status='Signed'")


def test_csv_export_follows_filters_and_sort_and_ignores_paging(seeded):
    import csv as csvlib
    import io

    def export(query=""):
        response = seeded.client.get("/api/v1/leads/export.csv?" + query, base_url="http://127.0.0.1:8765")
        assert response.status_code == 200
        assert response.mimetype == "text/csv"
        assert response.headers["Content-Disposition"].startswith('attachment; filename="providers-')
        text = response.get_data(as_text=True)
        assert text.startswith("\ufeff")
        return list(csvlib.DictReader(io.StringIO(text[1:])))

    everything = export()
    assert len(everything) == len(ROWS)
    assert export("page=2&page_size=3") == everything  # paging is ignored
    assert [r["Business name"] for r in export("location=Palladam&has_website=true&sort=name&order=desc")] == [
        "Gamma Paints", "Alpha Painters"]
    dup = export("duplicate=Possible+Duplicate")
    assert len(dup) == 4 and {r["Possible duplicate"] for r in dup} == {"Yes"}
    first = everything[0]
    assert first["Service relevance"] == "Uncertain" and first["Phones"] == "98765 43210"
    seeded.call("GET", "/leads/export.csv?relevance=Bogus", expect=400)


def test_csv_export_neutralises_formulas_but_keeps_phone_numbers(api):
    import csv as csvlib
    import io

    from backend.services.csv_export import safe

    assert [safe(v) for v in ("=1+1", "@SUM(A1)", "+cmd|x", "-2+3x", "\tx", "+919876543210", "-5", "plain", None, True)] == [
        "'=1+1", "'@SUM(A1)", "'+cmd|x", "'-2+3x", "'\tx", "+919876543210", "-5", "plain", "", "Yes"]
    c = api.catalog()
    api.upload(api.capture(c), [record(business_name="=HYPERLINK(\"http://evil\")")])
    text = api.client.get("/api/v1/leads/export.csv", base_url="http://127.0.0.1:8765").get_data(as_text=True)
    row = list(csvlib.DictReader(io.StringIO(text[1:])))[0]
    assert row["Business name"].startswith("'=")
