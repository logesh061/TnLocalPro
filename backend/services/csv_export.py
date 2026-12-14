"""CSV export of providers. Cells are protected against spreadsheet formula injection."""
import csv
import io
import re

COLUMNS = [
    ("Business name", "business_name"), ("Category", "category"), ("Phones", "phones"),
    ("Website", "website"), ("Business address", "business_address"),
    ("Palladam", "in_local_area"), ("Possible duplicate", "possible_duplicate"),
    ("Service relevance", "service_relevance"), ("Verification status", "verification_status"),
    ("Onboarding status", "onboarding_status"), ("Contact priority", "contact_priority"),
    ("Last contacted", "last_contacted_on"), ("Internal notes", "notes"),
    ("Rating", "rating"), ("Review count", "review_count"), ("Sponsored", "is_sponsored"),
    ("Business location verified", "location_verified"), ("Searched district", "search_district"),
    ("Searched location", "search_location"), ("Service", "service"),
    ("Collection status", "status"), ("Google Maps URL", "maps_url"), ("Place ID", "place_id"),
    ("Latitude", "business_latitude"), ("Longitude", "business_longitude"), ("Lead ID", "id"),
]
_NUMBER = re.compile(r"[+-]?[\d\s().-]+")  # phone numbers and plain numbers stay as they are


def safe(value) -> str:
    """Text for one cell. A leading = + - @ (or tab/CR) would run as a formula in Excel/Sheets."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    text = str(value)
    if text[:1] in ("=", "@", "\t", "\r") or (text[:1] in "+-" and not _NUMBER.fullmatch(text)):
        return "'" + text
    return text


def rows(views):
    """Yield CSV text: a header line, then one line per provider view (dicts from _view)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([label for label, _ in COLUMNS])
    for view in views:
        view = {**view, "phones": "; ".join(view["phones"] or ([view["phone"]] if view["phone"] else []))}
        writer.writerow([safe(view.get(key)) for _, key in COLUMNS])
        yield out.getvalue()
        out.seek(0)
        out.truncate()
