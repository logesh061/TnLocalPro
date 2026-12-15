"""Server-side validation. Returns cleaned values and {field: translation key} errors."""
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

from website.app.services.catalog import OTHER, PROPERTY_TYPES

IST = timezone(timedelta(hours=5, minutes=30))
MAX_DAYS_AHEAD = 90
FIELDS = ("full_name", "mobile_number", "district", "location", "location_other", "area",
          "pincode", "service_category", "work_type", "description", "preferred_date",
          "property_type")


def today() -> date:
    return datetime.now(IST).date()


def clean_text(value: str, multiline: bool = False) -> str:
    """Normalise and drop control/format characters (also protects terminal output)."""
    value = unicodedata.normalize("NFC", value or "").replace("\r\n", "\n")
    keep = []
    for char in value:
        if char in "\n\t":
            keep.append(char if multiline else " ")
        elif char in "‌‍" or not unicodedata.category(char).startswith("C"):
            keep.append(char)
    value = "".join(keep)
    return value.strip() if multiline else " ".join(value.split())


def normalize_mobile(value: str) -> str | None:
    digits = re.sub(r"[\s\-().]", "", value or "")
    match = re.fullmatch(r"(?:\+91|91|0)?([6-9][0-9]{9})", digits)
    return "+91" + match.group(1) if match else None


def _length(errors, values, key, low, high):
    if not values[key]:
        errors[key] = "error.required"
    elif not low <= len(values[key]) <= high:
        errors[key] = f"error.{key}"


def validate_enquiry(form, catalog: dict) -> tuple[dict, dict]:
    values = {key: clean_text(form.get(key, ""), multiline=key == "description")
              for key in FIELDS}
    errors = {}
    _length(errors, values, "full_name", 2, 80)
    _length(errors, values, "area", 2, 120)
    _length(errors, values, "description", 10, 2000)

    mobile = normalize_mobile(values["mobile_number"])
    if mobile:
        values["mobile_number"] = mobile
    else:
        errors["mobile_number"] = "error.mobile"
    if not re.fullmatch(r"[1-9][0-9]{5}", values["pincode"]):
        errors["pincode"] = "error.pincode"

    localities = catalog["districts"].get(values["district"])
    if localities is None:
        errors["district"] = "error.choose"
    values["location_is_other"] = values["location"] == OTHER
    if values["location_is_other"]:
        if not 2 <= len(values["location_other"]) <= 120:
            errors["location_other"] = "error.location_other"
    else:
        values["location_other"] = ""
        if values["location"] not in (localities or []):
            errors["location"] = "error.choose"
        else:  # Where PIN codes are configured for this place, the PIN must be one of them.
            allowed = catalog.get("pincodes", {}).get((values["district"], values["location"].lower()))
            if allowed and values["pincode"] not in allowed:
                errors["pincode"] = "error.pincode_area"

    work_types = catalog["work_types"].get(values["service_category"])
    if work_types is None:
        errors["service_category"] = "error.choose"
    if values["work_type"] not in (work_types or []):
        errors["work_type"] = "error.choose"
    if values["property_type"] not in PROPERTY_TYPES:
        errors["property_type"] = "error.choose"

    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", values["preferred_date"]):
            raise ValueError
        chosen = date.fromisoformat(values["preferred_date"])
        if not today() <= chosen <= today() + timedelta(days=MAX_DAYS_AHEAD):
            errors["preferred_date"] = "error.date"
    except ValueError:
        errors["preferred_date"] = "error.date"
    return values, errors
