"""Real samples -> parser (headless Chrome) -> API -> database. Skipped without samples."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    not (shutil.which("node") and shutil.which("google-chrome")
         and list((ROOT / "samples").glob("coimbatore-*.html*"))),
    reason="real samples, Node or Chrome not available")


@pytest.fixture(scope="module")
def extracted():
    run = subprocess.run(["node", str(ROOT / "tests/js/extract.js")], check=True,
                         capture_output=True, text=True, timeout=180)
    return json.loads(run.stdout)


@pytest.mark.parametrize("profile_first", [False, True])
def test_cards_and_profile_are_stored_once_with_full_address(api, extracted, profile_first):
    session = api.capture(api.catalog(location="Gandhipuram"))
    batches = [extracted["results"], [extracted["profile"]]]
    if profile_first:
        batches.reverse()
    for number, records in enumerate(batches):
        receipt = api.upload(session, records, key=f"real-batch-{number}")
        assert receipt["rejected"] == []
    leads = api.call("GET", "/leads?page_size=200")["items"]
    assert len(leads) == 10
    assert all(x["phone_normalized"].startswith("+91") and x["status"] == "New" for x in leads)
    ads = api.call("GET", "/leads?sponsored=true")["items"]
    assert [x["business_name"] for x in ads] == ["Ragu Water Leakage Services"]
    assert api.call("GET", "/leads?sponsored=false")["total"] == 9
    aadhi = next(x for x in leads if x["business_name"] == "Aadhis Painting Contractors")
    assert aadhi["business_address"].endswith("Tamil Nadu 641012")
    assert aadhi["phone"] == "076394 48880" and aadhi["phone_normalized"] == "+917639448880"
