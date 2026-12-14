import copy
import json

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.models import District, Location, SearchPhrase, SeedEntry, Service
from backend.seed.seeder import SEED_FILE, seed
from backend.services.normalize import text_key

DATA = json.loads(SEED_FILE.read_text(encoding="utf-8"))
MODELS = (District, Location, Service, SearchPhrase)


def run(app, data=None):
    with Session(app.extensions["engine"]) as db:
        added = seed(db, data)
        db.commit()
        return added


def snapshot(app):
    with Session(app.extensions["engine"]) as db:
        return {m.__name__: sorted(
            tuple(str(getattr(r, c.name)) for c in m.__table__.columns)
            for r in db.scalars(select(m))) for m in MODELS}


def test_seed_file_has_no_duplicates():
    for groups in DATA["districts"].values():
        keys = [text_key(n) for names in groups.values() for n in names]
        assert len(keys) == len(set(keys))
    for phrases in DATA["services"].values():
        assert len(phrases) >= 4 and len(phrases) == len({text_key(p) for p in phrases})


def test_rerun_changes_nothing(app):
    first = run(app)
    before = snapshot(app)
    assert all(first.values())
    assert not any(run(app).values())
    assert snapshot(app) == before


@pytest.mark.parametrize("district,town", [
    ("Coimbatore", "Pollachi"), ("Coimbatore", "Mettupalayam"), ("Coimbatore", "Sulur"),
    ("Coimbatore", "Annur"), ("Coimbatore", "Kinathukadavu"), ("Tiruppur", "Palladam"),
    ("Tiruppur", "Avinashi"), ("Tiruppur", "Kangeyam"), ("Tiruppur", "Dharapuram"),
    ("Tiruppur", "Udumalpet"), ("Tiruppur", "Mangalam"),
])
def test_town_belongs_to_its_district(app, district, town):
    run(app)
    with Session(app.extensions["engine"]) as db:
        names = db.scalars(select(District.name).join(Location, Location.district_id == District.id)
                           .where(Location.name == town)).all()
    assert names == [district]


def test_foreign_keys_and_counts(app):
    run(app)
    with Session(app.extensions["engine"]) as db:
        assert db.execute(text("PRAGMA foreign_key_check")).all() == []
        for district_name, groups in DATA["districts"].items():
            count = db.scalar(select(func.count(Location.id)).join(District)
                              .where(District.name == district_name))
            assert count == sum(map(len, groups.values()))
        total = sum(db.scalar(select(func.count()).select_from(m)) for m in MODELS)
        assert db.scalar(select(func.count()).select_from(SeedEntry)) == total


def test_manual_edits_survive_reseeding(app, api):
    run(app)
    district = api.call("GET", "/districts")[0]
    locations = api.call("GET", f"/locations?district_id={district['id']}")
    renamed, disabled = locations[0], locations[1]
    api.call("PATCH", f"/locations/{renamed['id']}", {"name": "My Own Name"}, expect=200)
    api.call("PATCH", f"/locations/{disabled['id']}", {"active": False}, expect=200)
    api.call("PATCH", f"/districts/{district['id']}", {"name": "Kovai"}, expect=200)
    service = api.call("GET", "/services")[0]
    api.call("PATCH", f"/services/{service['id']}", {"name": "Painting Work"}, expect=200)
    phrase = api.call("GET", f"/search-phrases?service_id={service['id']}")[0]
    api.call("PATCH", f"/search-phrases/{phrase['id']}", {"active": False}, expect=200)
    before = snapshot(app)
    assert not any(run(app).values())
    assert snapshot(app) == before


def test_existing_rows_are_adopted_not_duplicated(app, api):
    district = api.call("POST", "/districts", {"name": "coimbatore"}, expect=201)
    mine = api.call("POST", "/locations", {"name": "R.S. Puram", "district_id": district["id"]},
                    expect=201)
    api.call("PATCH", f"/locations/{mine['id']}", {"active": False}, expect=200)
    run(app)
    rows = [x for x in api.call("GET", f"/locations?district_id={district['id']}")
            if text_key(x["name"]) == "rspuram"]
    assert rows == [{**mine, "active": False}]
    assert len(api.call("GET", "/districts")) == 2


def test_new_seed_items_are_added_later(app):
    run(app)
    data = copy.deepcopy(DATA)
    data["districts"]["Tiruppur"]["localities"].append("Brand New Nagar")
    assert run(app, data) == {"districts": 0, "locations": 1, "services": 0, "search_phrases": 0}


def test_api_rejects_near_duplicates(app, api):
    run(app)
    district = next(d for d in api.call("GET", "/districts") if d["name"] == "Coimbatore")
    api.call("POST", "/locations", {"name": "R. S. Puram", "district_id": district["id"]}, expect=409)
    service = api.call("GET", "/services")[0]
    api.call("POST", "/search-phrases", {"phrase": " painters! ", "service_id": service["id"]},
             expect=409)
    api.call("POST", "/locations", {"name": "...", "district_id": district["id"]}, expect=400)
