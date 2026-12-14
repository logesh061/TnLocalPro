"""Districts, localities and work types, loaded from catalog.json (no database access)."""
import json

from website.config import WEBSITE_ROOT

OTHER = "__other__"
PROPERTY_TYPES = ("house", "apartment", "commercial")


def load() -> dict:
    return json.loads((WEBSITE_ROOT / "catalog.json").read_text(encoding="utf-8"))
