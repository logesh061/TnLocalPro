import pytest

from backend.app.config import Settings
from backend.app.factory import create_app

BASE = "http://127.0.0.1:8765"
HEADERS = {"X-TnScrap-Client": "test"}


class Api:
    def __init__(self, client):
        self.client = client

    def call(self, method, path, json=None, headers=None, expect=None):
        response = self.client.open("/api/v1" + path, method=method, base_url=BASE, json=json,
                                    headers={**HEADERS, **(headers or {})})
        if expect:
            assert response.status_code == expect, response.get_data(as_text=True)
        return response.get_json()

    def catalog(self, district="Coimbatore", location="Pollachi", service="Painting Services",
                phrase="Painters"):
        d = self.call("POST", "/districts", {"name": district}, expect=201)
        loc = self.call("POST", "/locations", {"name": location, "district_id": d["id"]}, expect=201)
        s = self.call("POST", "/services", {"name": service}, expect=201)
        p = self.call("POST", "/search-phrases", {"phrase": phrase, "service_id": s["id"]}, expect=201)
        return {"district": d, "location": loc, "service": s, "phrase": p}

    def capture(self, c):
        session = self.call("POST", "/capture-sessions", {
            "location_id": c["location"]["id"], "search_phrase_id": c["phrase"]["id"]}, expect=201)
        session["auth"] = {"Authorization": "Bearer " + session["token"]}
        return session

    def upload(self, session, records, key="batch-0001", expect=200):
        return self.call("POST", f"/capture-sessions/{session['id']}/batches",
                         {"idempotency_key": key, "records": records},
                         headers=session["auth"], expect=expect)


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(8765, tmp_path / "t.db", "INFO"))


@pytest.fixture
def api(app):
    return Api(app.test_client())


def record(**changes):
    return {"business_name": "Sri Murugan Painters", "phone_raw": "+91 98765 43210",
            "address": "12, Avinashi Rd, Peelamedu", "place_id": "ChIJtest1",
            "maps_url": "https://www.google.com/maps/place/test", **changes}
