"""English and Tamil strings."""
import json

from flask import current_app, session

from website.config import WEBSITE_ROOT

LANGUAGES = ("en", "ta")


def load() -> dict:
    return {code: json.loads((WEBSITE_ROOT / "i18n" / f"{code}.json").read_text(encoding="utf-8"))
            for code in LANGUAGES}


def current_language() -> str:
    lang = session.get("lang")
    return lang if lang in LANGUAGES else "en"


def translate(key: str, lang: str, **values) -> str:
    tables = current_app.extensions["i18n"]
    text = tables[lang].get(key) or tables["en"].get(key)
    if text is None:  # A district or service an admin added: show its own name.
        prefix, _, rest = key.partition(".")
        text = rest if prefix == "district" else rest.replace("_", " ").title() if prefix == "service" else key
    return text.format(**values) if values else text
