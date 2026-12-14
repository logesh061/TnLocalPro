import pytest

from backend.services.normalize import clean_record, phone_key, text_key
from backend.tests.conftest import record


@pytest.mark.parametrize("raw,expected", [
    ("+91 98765 43210", "+919876543210"), ("098765 43210", "+919876543210"),
    ("9876543210", "+919876543210"), ("9198765432", "+919198765432"),
    ("0422 223 4567", "+914222234567"), ("0421-2201234", "+914212201234"),
    ("04259 222333", "+914259222333"), ("0091 98765 43210", "+919876543210"),
    ("1800 123 4567", "18001234567"), ("12345", None), (None, None),
])
def test_phone_key(raw, expected):
    assert phone_key(raw) == expected


def test_tamil_vowel_signs_are_significant():
    assert text_key("கா") != text_key("கி")


def test_missing_optional_fields():
    data = clean_record({"business_name": "A", "maps_url": "https://www.google.co.in/maps/place/a"})
    assert data["phone_key"] is None and data["rating"] is None


@pytest.mark.parametrize("changes", [
    {"business_name": ""}, {"maps_url": "https://evil.example/maps/x"},
    {"rating": 9}, {"review_count": True}, {"latitude": float("nan")},
])
def test_invalid_records(changes):
    with pytest.raises(ValueError):
        clean_record(record(**changes))


def test_bad_website_is_dropped_not_fatal():
    assert clean_record(record(website="javascript:alert(1)"))["website"] is None
