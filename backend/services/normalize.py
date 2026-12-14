"""Validation of captured records and matching keys."""
import re
import unicodedata
from urllib.parse import urlsplit

MAPS_HOSTS = {"www.google.com", "www.google.co.in"}


def text_key(value: str | None) -> str:
    """Casefolded letters, marks and digits. Marks are kept so Tamil vowel signs survive."""
    folded = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(c for c in folded if unicodedata.category(c)[0] in "LMN")


def phone_key(value: str | None) -> str | None:
    """Indian number as +91XXXXXXXXXX (toll-free 1800/1860 kept bare), else None."""
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if re.fullmatch(r"1(800|860)\d{6,7}", digits):
        return digits
    for prefix in ("0091", "91", "0"):
        if digits.startswith(prefix) and len(digits) - len(prefix) == 10:
            digits = digits[len(prefix):]
            break
    return "+91" + digits if re.fullmatch(r"[2-9]\d{9}", digits) else None


def _string(record, key, limit):
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{key} is longer than {limit} characters")
    return value or None


def _number(record, key, low, high, integer=False):
    value = record.get(key)
    if value is None:
        return None
    kinds = int if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, kinds) or not low <= value <= high:
        raise ValueError(f"{key} must be a number between {low} and {high}")
    return value


FIELDS = {"place_id", "feature_id", "business_name", "phone_raw", "phones", "website", "address",
          "maps_url", "rating", "review_count", "latitude", "longitude", "category", "source", "is_sponsored"}
AD_HOSTS = ("googleadservices.com", "doubleclick.net", "googlesyndication.com")


def _is_ad_redirect(url) -> bool:
    host = (url.hostname or "").lower()
    if any(host == ad or host.endswith("." + ad) for ad in AD_HOSTS):
        return True
    return bool(re.search(r"(^|\.)google\.[a-z.]+$", host)) and url.path in ("/aclk", "/url")


def _phones(record) -> list[tuple[str, str | None]]:
    """(raw, key) pairs, primary first, without repeats."""
    extra = record.get("phones")
    if extra is None:
        extra = []
    if not isinstance(extra, list) or len(extra) > 5:
        raise ValueError("phones must be a list of up to 5 numbers")
    found = {}
    for value in [record.get("phone_raw"), *extra]:
        raw = _string({"phone": value}, "phone", 40)
        if raw:
            found.setdefault(phone_key(raw) or raw, (raw, phone_key(raw)))
    return list(found.values())


def clean_record(record) -> dict:
    """Return validated Business fields or raise ValueError."""
    if not isinstance(record, dict):
        raise ValueError("record must be an object")
    name = _string(record, "business_name", 250)
    if not name or not text_key(name):
        raise ValueError("business_name is required")
    maps_url = _string(record, "maps_url", 4000)
    parts = urlsplit(maps_url or "")
    if parts.scheme != "https" or parts.netloc not in MAPS_HOSTS or not parts.path.startswith("/maps/"):
        raise ValueError("maps_url must be a Google Maps https URL")
    website = _string(record, "website", 2000)
    if website:
        site = urlsplit(website)
        if site.scheme not in ("http", "https") or not site.netloc or _is_ad_redirect(site):
            website = None  # A bad optional link must not cost us the lead.
    phones = _phones(record)
    sponsored = record.get("is_sponsored")
    if sponsored is not None and not isinstance(sponsored, bool):
        raise ValueError("is_sponsored must be true or false")
    phone, key = phones[0] if phones else (None, None)
    address = _string(record, "address", 1000)
    return {
        "place_id": _string(record, "place_id", 200),
        "feature_id": _string(record, "feature_id", 100),
        "name": name, "name_key": text_key(name),
        "phone_raw": phone, "phone_key": key, "phones": phones,
        "category": _string(record, "category", 120),
        "website": website,
        "address": address, "address_key": text_key(address) or None,
        "maps_url": maps_url,
        "is_sponsored": sponsored,
        "rating": _number(record, "rating", 0, 5),
        "review_count": _number(record, "review_count", 0, 10_000_000, integer=True),
        "latitude": _number(record, "latitude", -90, 90),
        "longitude": _number(record, "longitude", -180, 180),
    }
