import re

import pytest

from backend.app.config import PROJECT_ROOT
from backend.tests.conftest import BASE, record

PAGES = ["/", "/campaigns", "/leads", "/manage"]


@pytest.mark.parametrize("path", PAGES)
def test_pages_are_local_and_locked_down(app, path):
    client = app.test_client()
    response = client.get(path, base_url=BASE)
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Frame-Options"] == "DENY"
    html = response.get_data(as_text=True)
    assert not re.search(r"(src|href)=\"(https?:)?//", html)  # nothing from elsewhere
    assert not re.search(r"<script(?![^>]*\ssrc=)|\sstyle=|\son\w+=", html)  # nothing inline
    for asset in re.findall(r"(?:src|href)=\"(/static/[^\"]+)\"", html):
        assert client.get(asset, base_url=BASE).status_code == 200, asset


def test_localhost_is_sent_to_the_bridge_origin(app):
    response = app.test_client().get("/leads", base_url="http://localhost:8765")
    assert response.status_code == 302
    assert response.headers["Location"] == "http://127.0.0.1:8765/leads"


def test_scripts_never_build_html_from_data():
    for script in (PROJECT_ROOT / "dashboard/static/js").glob("*.js"):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(",
                             script.read_text()), script.name


def test_location_status_order_and_old_fields(api):
    c = api.catalog()
    others = [api.call("POST", "/locations", {"name": n, "district_id": c["district"]["id"]})
              for n in ("Annur", "Sulur", "Valparai")]

    def finish(location, status):
        session = api.capture({**c, "location": location})
        if status != "capturing":
            api.call("POST", f"/capture-sessions/{session['id']}/finish",
                     {"status": status, "reached_end": status == "completed"},
                     headers=session["auth"], expect=200)

    finish(c["location"], "completed")
    finish(c["location"], "capturing")  # completed still wins
    finish(others[0], "incomplete")
    finish(others[1], "incomplete")
    finish(others[1], "capturing")      # capturing beats paused
    campaign = api.call("GET", "/stats")["campaigns"][0]
    assert {x["name"]: x["status"] for x in campaign["location_status"]} == {
        "Pollachi": "completed", "Annur": "paused", "Sulur": "capturing", "Valparai": "pending"}
    assert len(campaign["completed_locations"]) == 1 and len(campaign["pending_locations"]) == 3


def test_deactivating_keeps_history_and_leads(api):
    c = api.catalog()
    api.upload(api.capture(c), [record()])
    api.call("PATCH", f"/locations/{c['location']['id']}", {"active": False}, expect=200)
    api.call("PATCH", f"/services/{c['service']['id']}", {"active": False}, expect=200)
    assert api.call("GET", "/leads")["total"] == 1
    assert len(api.call("GET", "/capture-sessions")) == 1
    assert api.call("GET", "/stats")["overall"]["unique_businesses"] == 1
