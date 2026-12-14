"""A business page without a Place ID must still match the record from the results list."""
from backend.tests.conftest import record


def test_feature_id_matches_when_place_id_is_unavailable(api):
    session = api.capture(api.catalog())
    receipt = api.upload(session, [
        record(feature_id="0x1:0x2"),
        record(place_id=None, feature_id="0x1:0x2", phone_raw=None, address=None),
    ])
    assert receipt["accepted"][1]["matched_by"] == "feature_id"
