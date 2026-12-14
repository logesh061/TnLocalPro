# Customer website

Separate Flask app with its own database. It never opens `data/tnscrap.db` and imports nothing
from `backend/`.

## Run locally (from the project folder)

    python3 -m pip install -r website/requirements.txt
    WEBSITE_ENV=development python3 -m website      # http://127.0.0.1:8780
    # or copy website/.env.example to website/.env and run: python3 -m website

Without `WEBSITE_ENV=development` the app assumes production and refuses to start.
In development the OTP is shown on the verify page; no SMS is sent.

## Enquiries (local shell only)

    python3 -m website.manage list-enquiries
    python3 -m website.manage show-enquiry HS-XXXXXXXX
    python3 -m website.manage purge-drafts

## Tests and maintenance

    python3 -m pytest website/tests
    python3 scripts/export-website-catalog.py   # after changing locations in the dashboard
    scripts/build-website-css.sh                # after changing classes in templates

Brand and contact details: `website/config.py` or the `WEBSITE_*` variables.

## Data

- `data/enquiries.db`, `data/enquiry_uploads/`, `data/website_secret`: private, never share.
- A backup is written to `data/backups/` before any schema upgrade. Migrations do not back up
  uploaded photos.
- Unfinished drafts older than 24 hours are removed at startup and when new drafts are saved.

## Required before production

1. Hosting, domain, HTTPS and a production WSGI server running `website.app:create_app()`.
2. A real SMS provider: implement `send()` and register it in `app/services/otp.PROVIDERS`.
   Indian SMS delivery needs DLT registration with an approved sender ID and message template.
3. `WEBSITE_SECRET_KEY`, `WEBSITE_ALLOWED_HOSTS`, `WEBSITE_TRUSTED_PROXIES`, brand and contacts.
4. Reverse proxy request-size (16 MB) and rate limits.
5. Legal review of privacy, terms and consent text; a retention period and deletion process.
6. Native-speaker review of `i18n/ta.json`.
7. Encrypted backups of the database and photos, and monitoring of disk space.
