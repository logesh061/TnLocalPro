"""Consent versions and their exact wording.

A stored consent is only trusted for sharing details with a provider when its text is the
frozen wording of its version, with a real brand name filled in. To change the wording, add a
new version here and keep the old one: old consents stay valid for what they actually said.
"""
import re

CURRENT_VERSION = "2026-12-v1"
WORDINGS = {
    "2026-12-v1": {
        "en": "I agree that {brand} may share my name, mobile number, property location, enquiry "
              "details and photos with a service provider matched to this enquiry, so that they "
              "can contact me about it.",
        "ta": "இந்த விசாரணைக்குப் பொருத்தப்படும் சேவை வழங்குநர் என்னைத் தொடர்பு கொள்ள, என் பெயர், "
              "கைபேசி எண், சொத்து இருக்கும் இடம், விசாரணை விவரங்கள் மற்றும் படங்களை {brand} "
              "அவருடன் பகிர ஒப்புக்கொள்கிறேன்.",
    },
}
# A brand containing any of these is a template value, not a business name.
PLACEHOLDER_MARKERS = ("your brand", "brand name", "to be configured", "placeholder", "lorem",
                       "{", "}", "[", "]", "<", ">", "xxx", "todo", "tbd")
_PATTERNS = {(version, lang): re.compile(
    "(?s)" + re.escape(text).replace(re.escape("{brand}"), "(?P<brand>.+?)") + "$")
    for version, langs in WORDINGS.items() for lang, text in langs.items()}


def problem(text: str | None, version: str | None, language: str | None) -> str | None:
    """Why this consent cannot cover sharing details with a provider, or None if it can."""
    if version not in WORDINGS:
        return f"The recorded consent version ({version}) is not known to cover sharing details."
    pattern = _PATTERNS.get((version, language))
    match = pattern.fullmatch(text or "") if pattern else None
    if not match:
        return "The recorded consent wording does not match the approved wording for its version."
    brand = match["brand"].strip()
    if len(brand) < 2 or any(mark in brand.casefold() for mark in PLACEHOLDER_MARKERS):
        return ('The recorded consent still contains placeholder wording (the brand name was '
                f'"{brand[:40]}"). It was not given for a real business.')
    return None
