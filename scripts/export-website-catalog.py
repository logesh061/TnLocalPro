"""Copies district and locality NAMES from TnLocalPro into website/catalog.json.

Run by hand after changing locations in the dashboard: python3 scripts/export-website-catalog.py
Reads tnscrap.db read-only and touches no business data. Work types in the file are kept.
"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "website" / "catalog.json"

catalog = json.loads(TARGET.read_text())
with closing(sqlite3.connect(f"file:{ROOT / 'data' / 'tnscrap.db'}?mode=ro", uri=True)) as db:
    rows = db.execute(
        "SELECT d.name, l.name FROM locations l JOIN districts d ON d.id = l.district_id "
        "WHERE l.active AND d.active AND d.name IN ('Coimbatore', 'Tiruppur') "
        "ORDER BY d.name, l.name COLLATE NOCASE").fetchall()
catalog["districts"] = {}
for district, location in rows:
    catalog["districts"].setdefault(district, []).append(location)
TARGET.write_text(json.dumps(catalog, indent=1, ensure_ascii=False) + "\n")
print({name: len(items) for name, items in catalog["districts"].items()})
