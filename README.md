# TnLocalPro

A hyperlocal home-services lead platform for Tamil Nadu. The first pilot is **house painting in
Palladam** (Tiruppur district), with plumbing also in the catalogue.

It has three parts that run side by side on your own computer:

| Part | What it does | Folder | Port |
|---|---|---|---|
| **Provider dashboard** | Collects local businesses from Google Maps (with a Chrome extension), then lets you filter, classify, verify, track onboarding and export them | `backend/`, `dashboard/`, `extension/` | 8765 |
| **Customer website** | Customers describe their job in English or Tamil, verify their mobile with an OTP, give consent and submit an enquiry | `website/` | 8780 |
| **Private admin** | You review enquiries, manage providers, and manually assign an enquiry to an approved provider | `admin/` | 8781 |

Everything binds to `127.0.0.1` only. Nothing here is exposed to the internet.

## Status (please read)

This is a working local build, **not yet ready for real customers**.

- Built and tested: scraping and provider management, the customer enquiry journey, admin enquiry
  and provider screens, and manual assignment with a consent check.
- Not built: sending leads to providers, provider accept or reject, disputes, billing and
  payments, and reports.
- Blocking a public launch: no real SMS provider (the OTP is shown on screen in development),
  no deployment setup, placeholder brand and legal text, and no duplicate-enquiry rule.

## Quick start

Requires Python 3.10+ and Node 18+ (Node is only for the JS tests). Chrome is needed for the extension.

```bash
pip install -r requirements.txt -r website/requirements.txt
cp .env.example .env                 # optional
python3 -m backend.app.initdb        # create or upgrade data/tnscrap.db
python3 -m backend.seed              # districts, locations, services (safe to re-run)
```

Start the servers with the helper script:

```bash
scripts/start          # provider dashboard only   -> http://127.0.0.1:8765
scripts/start all      # dashboard + website + admin
```

Press Ctrl-C to stop. Logs go to `logs/`. To type just `start` from anywhere:
`ln -s "$PWD/scripts/start" ~/.local/bin/start`.

Or start each one yourself:

```bash
python3 -m backend.app                              # dashboard   :8765
WEBSITE_ENV=development python3 -m website          # website     :8780
python3 -m admin                                    # admin       :8781
```

### Admin login

```bash
python3 -m admin.manage create-admin YOURNAME       # password is typed at a hidden prompt
python3 -m admin                                    # then sign in at http://127.0.0.1:8781
```

> **Warning:** `scripts/start all` starts the admin with `--no-password`, so **anyone using the
> computer can read and change customer enquiries**. That is fine on a private laptop and not
> acceptable anywhere shared. Remove `--no-password` from `scripts/start` to require a login.

## Provider dashboard

Open http://127.0.0.1:8765/ for Capture, Campaigns, **Providers** and Manage.

- **Capture:** load the extension (`chrome://extensions`, Developer mode, Load unpacked, choose
  `extension/`), pick a search in the popup, scroll Google Maps yourself, then submit. Capture is
  manual only. The extension expects port 8765.
- **Providers:** search by name, phone or address; filter by service relevance, phone, website,
  location (Palladam or other), duplicate status, verification, onboarding and contact priority;
  sort, page, edit management fields and notes, review possible duplicates, and **Export CSV**
  (follows the current filters).
- Possible duplicates are only flagged for review. Nothing is merged or deleted automatically.
- Verification is never invented: every provider starts as *Not Verified* and relevance as *Uncertain*.
- Keep this folder where it is. An unpacked extension's ID, and its saved drafts, depend on the path.

## Customer website

Visit http://127.0.0.1:8780. In development the OTP is shown on the verify page and no SMS is sent.
A real SMS provider must be added in `website/app/services/otp.py` before production, and
`website/.env.example` lists the production settings. Production also refuses to start until the
brand and contact placeholders are replaced (`WEBSITE_BRAND_NAME` and friends).

Local helpers: `python3 -m website.manage list-enquiries`, `show-enquiry REFERENCE`, `purge-drafts`.

## Data and privacy

Data lives in `data/` and is **never committed** (`.gitignore` excludes it):

- `data/tnscrap.db`: scraped businesses and provider management.
- `data/enquiries.db`: customer enquiries, consent, providers and assignments. It contains personal data.
- `data/enquiry_uploads/`: customer photos. `data/backups/`: copies made before every upgrade.
- `data/*_secret`: local development keys.

The website and admin refuse to open `tnscrap.db`, and the dashboard never reads `enquiries.db`.
Only a backup before a schema upgrade is automatic. Copy `data/` somewhere safe yourself.

## Tests

```bash
python3 -m pytest -q                       # backend, website and admin (189 tests)
node --test tests/js/*.test.js             # extension and bridge (40 tests)
node --experimental-websocket tests/e2e/run.js   # browser end-to-end, needs snap Chromium
```

Tests use temporary databases and never touch `data/`.

## Styles

Tailwind is compiled to static CSS, which is committed, so a fresh clone runs without a build step.
After changing classes run `scripts/build-css.sh` (dashboard), `scripts/build-website-css.sh` or
`scripts/build-admin-css.sh`. These expect a local Tailwind 3 install; point `TAILWIND=` at
`tailwindcss/lib/cli.js` if yours is elsewhere.

## Project layout

```
backend/     Flask API, models, services, migrations and seed data for the dashboard
dashboard/   Dashboard templates, scripts and styles
extension/   Chrome extension (Google Maps capture)
website/     Customer website (own database, migrations, English and Tamil text)
admin/       Private admin dashboard
docs/        ARCHITECTURE.md, API.md, MAPS-EXTRACTION.md
scripts/     start, CSS builds, catalogue export
tests/       JS and end-to-end tests (Python tests sit beside each app)
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/API.md](docs/API.md).

## Notes

- The seeded place list is a starting point, not an official gazetteer. Correct it in the dashboard.
- Scraped listings are public business details. Customer enquiries are personal data and are
  shared with a provider only after the customer's recorded consent.
