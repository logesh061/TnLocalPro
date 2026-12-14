# TnLocalPro
Local Google Maps business lead collection for Coimbatore and Tiruppur districts.

**Status: Phase 6 (dashboard).** No capture or dashboard yet.

## Run
    pip install -r requirements.txt
    cp .env.example .env        # optional
    python3 -m backend.app.initdb   # create or upgrade data/tnscrap.db
    python3 -m backend.seed         # backup, then add missing seed data (safe to re-run)
    python3 -m backend.app          # http://127.0.0.1:8765/api/v1/health
    python3 -m pytest -q
    node --test tests/js/*.test.js

Extension: chrome://extensions > Developer mode > Load unpacked > `extension/`.
Start Flask, open the TnLocalPro popup, choose a search and click **Start capture**. Scroll Maps
yourself, then submit from the popup. The extension expects port 8765 (`extension/api.js`).

Dashboard: http://127.0.0.1:8765/ (Capture, Campaigns, Leads, Manage). Styles are Tailwind, compiled to
`dashboard/static/css/app.css`; after changing dashboard classes run `scripts/build-css.sh`. After updating, restart Flask, reload the extension, then the page.

End-to-end test (Chromium snap, real samples; own port 8766 and temporary database):
`node --experimental-websocket tests/e2e/run.js`
Keep this folder where it is: an unpacked extension's ID (and its drafts) depends on the path.

## Phases
- [x] 1 Structure and architecture (docs/ARCHITECTURE.md)
- [x] 2 SQLite and Flask API
- [x] 3 Locations and services
- [x] 4 India-compatible extraction
- [x] 5 Extension integration
- [ ] 6 (built; live check pending) Dashboard
- [ ] 7 Dedupe and lead verification
- [ ] 8 Export and end-to-end tests

## Seed data
`backend/seed/seed.json` lists districts, locations (grouped for readability only), services and
search phrases. Re-running adds only items never seeded before; your renames and deactivations
stay. Backups accumulate in `data/backups/`. The place list is a starting point, not an official
gazetteer: correct it through the API (dashboard screens come in Phase 6).
