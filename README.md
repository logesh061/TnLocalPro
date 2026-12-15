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
- Phase 4 built and covered by automated tests (lead matching, broadcast, first-come claiming, customer consent,
  contact sharing). Not yet checked in a real browser or with a real SMS/WhatsApp service.
- Phase 5 (pay-per-lead billing, manual UPI payments, disputes) is built and was covered by automated tests; its later
  corrections (billing activation, historical deliveries, explicit acceptance of the terms) are **not yet tested**. Not
  yet checked in a real browser. Nothing is charged through any payment service; payments are reported by providers and verified
  by an admin by hand.
- Not built: payment gateways, wallets, subscriptions, GST invoices, automatic collection, and reports beyond Billing.
- Messages are not wired to a real SMS/WhatsApp service yet (see Lead distribution).
- Blocking a public launch: **provider sign-in is by an admin-issued key, and must become OTP sign-in (a one-time code
  sent to the provider's registered mobile) before launch**; no real SMS provider (the OTP is shown on screen in development),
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
> acceptable anywhere shared. Remove `--no-password` from `scripts/start` to require a login. The admin refuses `--no-password` unless `ADMIN_ENV=development` (the default is `production`), and in that mode rejects any request that arrives through a proxy.
>
> **Backups:** `python3 -m website.backup` snapshots the customer database and photos; see [docs/OPERATIONS.md](docs/OPERATIONS.md) for the schedule and restore steps.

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

## Customer verification (admin, Phase 3)

A website enquiry is **Verification Pending** until an admin contacts the customer. Stored statuses are unchanged
(`New` shows as Verification Pending, `Contacted` as Contacting Customer), plus `Unable to Reach` and `On Hold`.
It becomes **Qualified** only when every rule holds, checked in the service layer and again by database triggers:

- the mobile number was OTP verified (read from the record, never ticked by hand, and not enough alone);
- the five checklist items (genuine painting need, service supported, location in the supported area, project details
  collected, willing to talk to a painter) are confirmed with evidence, by a named admin;
- project details are saved and reviewed; the last decisive contact outcome is "Customer confirmed requirement";
- the stored consent is the exact frozen wording with no placeholder brand and has not been withdrawn
  (an admin can record a withdrawal, never create or edit consent);
- any possible duplicate (same mobile, service and place within 24 hours) has a recorded "Different job" review.

If a fact later becomes invalid, the enquiry drops out of Qualified with a history entry. The supported area is the
set of active districts and places under **Coverage** (see below).

## Lead distribution (Phase 4)

When an admin qualifies an enquiry it is **offered to every matching provider at once**. First come, first served:

1. **Matching** (read from the database, nothing hard-coded): provider Approved, verification complete, terms Accepted,
   active, accepting projects, offers the service (`does_<service>` column), and covers at least one configured place
   in the enquiry's district. No eligible provider means state *No matching provider*: the enquiry stays visible
   under **Leads** and is retried automatically.
2. **Broadcast**: one recipient row per provider, one queued message each. Providers see only the service, district,
   locality, work type, project details (phone numbers, e-mails and links in free text are removed), size and
   preferred start. Never the name, number, street, PIN code or photos.
3. **Claim**: a provider signs in to the provider page (`/provider` on the website) and claims. The claim is one
   conditional database statement on the lead's single row (`Open` to `Reserved`), so exactly one provider wins. The
   others see *Already claimed*.
4. **Customer consent**: the customer gets a private link and chooses: share with this provider; not this provider
   (the enquiry may be offered to another); or share with nobody. The wording shown and the answer are stored with
   the provider's identity and time. Nothing is shared before *yes*.
5. **One reminder, then expiry**: after `WEBSITE_LEAD_REMINDER_MINUTES` (30) exactly one reminder is sent; after
   `WEBSITE_LEAD_EXPIRY_MINUTES` (120) the reservation expires, that provider loses access, and the lead goes to the
   others who have not had a turn. No charge exists in this phase. Timings are fixed on each reservation when it is
   made.
6. **Delivery**: on *yes* the enquiry becomes **Assigned** (an ordinary Active assignment, recorded by the system
   user), the provider sees the customer's name, mobile and address area, and each look is logged. Cancelling the
   assignment ends that access.
7. A provider who declines before the customer agrees (or gives up a reservation) releases the lead. A customer
   *share with nobody* stops distribution (an admin can start it again with a reason).

Admin: **Leads** lists every distribution (open, reserved, delivered, no matching provider, stopped, withdrawn); a
lead's page shows who was offered it, claims, consent requests, reminder and expiry times, messages and the full
history. Admins can start, restart or withdraw a lead and issue or revoke provider portal keys, but cannot claim for a
provider or answer for a customer. Manual assignment still works: it replaces an open broadcast, and is refused while a
provider holds a reservation (withdraw first).

**Provider sign-in**: an admin issues a key on the provider's page (shown once, stored as a hash); the provider signs in
with their registered mobile number and the key. A new key or *Revoke* ends old sessions. (Provider OTP sign-in is a
requirement before production launch; see Status and Billing.)

**Worker**: a thread in the website process (`WEBSITE_LEAD_WORKER=off` to disable) runs every
`WEBSITE_LEAD_TICK_SECONDS` (60): reminders, expiries, retries, queued messages. Lead pages also settle the lead they
show, and `python3 -m website.tick` runs one pass for cron. Every step is a compare-and-set, so running it twice is safe.
The admin Leads page shows when it last ran.

**Messages**: register a sender in `website/app/services/messaging.py` and set `WEBSITE_MESSAGING_PROVIDER`
(`development` only logs them) and `WEBSITE_PUBLIC_URL` (the address in the customer's link). With no sender, providers
see leads when they sign in but **no customer can be asked, so reservations expire**. Customer numbers and links are
never stored in the message queue.

## Billing (Phase 5)

Pay per lead, no subscription, no registration fee, no wallet, nothing recurring.

- **What is billable**: a lead is billed exactly once, at the moment the customer's *yes* makes the contact details
  available to the provider (the Phase 4 delivery). Broadcasts, claims, reservations, expiries, refusals, losing a claim
  and duplicate or unqualified enquiries are never billed. A customer who later does not book does not cancel a
  delivered lead: a lead is an opportunity, not a booking.
- **Billing starts at activation, and nothing earlier is ever charged.** Activation is the moment database migration
  `0010` first runs on a database (the first start of the program after upgrading). That moment is stored once in
  `billing_settings.billing_started_at` and the database refuses any later change to it (*Billing > Price and UPI
  settings* shows it). A lead delivered before then (Phase 4 deliveries) is "historical": at start-up each provider's
  earliest ones count towards their free leads, any others are recorded as valid but *not charged*, and none is ever
  charged later. Only deliveries after activation can cost money.
- **Moving the database to another machine (restore).** Restore replaces the databases entirely.
  - A backup made **before** migration `0010` (schema version below 10) is upgraded on a staged copy during the
    restore, so activation is the time of the restore. Its deliveries count as historical: they use up free leads but
    are never charged.
  - A backup that **already contains** `0010` keeps its original `billing_started_at`; restore never resets it, so
    nothing delivered before the original activation becomes chargeable and charges already made stay as they were.
  - A backup from a newer program than the one installed is refused and nothing is changed.
  - The current working database (`data/enquiries.db`) was at schema version 4 with no providers, assignments or billing
    data when this was written, so activation happens the first time the updated apps start on it. Before upgrading any
    other database, check *Billing* for existing records.
- **Existing charges are never rewritten.** If a database already holds a charge that conflicts with these rules (for
  a lead delivered before activation, or billed before the provider had accepted the pricing terms), nothing is
  deleted, credited or reclassified automatically. The charge is listed under **Charges to review** on the admin Billing
  page and the provider's billing page, for an admin to decide.
- **A price that is not a whole rupee is corrected by an admin, never rounded.** If a database holds one (for example
  ₹149.50), *Price and UPI settings* asks the admin to type the corrected whole-rupee price and a reason. The change is
  recorded in the settings history (previous price, new price, reason, admin, time). Providers who accepted the old
  figure must accept the corrected terms on their Billing page; until they do, they cannot claim paid leads once their
  free leads are used up. Existing records, payments and deliveries keep the price they were billed at.
- **Prices are whole rupees only** (₹1 to ₹100,000; default ₹99), in the admin settings, the provider's acceptance and
  every charge. They are stored as paise internally, but the database refuses a price that is not a whole rupee.
- **Manual admin assignments are never billed.** An assignment an admin makes by hand has no customer approval behind it,
  so it creates no billing record, does not use a free lead, and nothing refers to it as delivered.
- **Terms must be accepted before anyone is charged.** A provider is charged only if they have accepted the pricing
  terms in force (the free-lead number and the price in *Price and UPI settings*): either they accept on their
  *Billing* page (the exact wording and figures are stored with the time), or their latest recorded agreement
  (*Commercial agreement* on the provider page, now filled in from the billing settings) is an acceptance of exactly
  those figures. A provider whose free leads are used up (counting leads they currently hold reserved) and who has not
  accepted cannot claim another lead until they do. The rule is enforced inside the same database statement that
  reserves the lead, so two simultaneous claims cannot get past it. If a lead still reached delivery without a valid
  acceptance, it is recorded as valid but not charged, and never charged later.
  Changing the price or free-lead number means every provider must accept again before their next charge. The
  database refuses a charge without a matching acceptance.
- **Free leads**: each provider's first `free_leads` (default 2) delivered leads are free, then the price (default
  ₹99, set under *Billing > Price and UPI settings*). Counted on the server per provider, so signing out or changing
  device changes nothing. The price in force is stored on every record, so later price changes never alter history.
  An admin can change one provider's allowance (reason required; recorded) and it affects only later leads. A
  credited free lead gives its place back.
- **One charge per lead**: database rules allow one record per assignment and per provider and enquiry, make the free
  leads go first, refuse a charge for anything not delivered after consent, and fix a record's amount for ever. Money
  is stored as whole paise. If recording the charge fails at delivery, the customer's approval and the provider's
  access stand and the background worker bills it on its next pass.
- **Paying (manual UPI)**: the provider's *Billing* page shows what is due and the UPI ID, payee and instructions the admin set. The provider
  ticks the leads they paid for and enters the UPI transaction reference (optionally a screenshot, stored as a small
  re-encoded picture in the database). The leads show *Pending Verification*. The admin checks their own UPI or bank
  records under *Billing > Payments to verify* and either **verifies** (enters the amount received, which must match,
  and the date; the leads become *Paid*) or **rejects** with a reason (the leads are *Unpaid* again). A reference or
  picture never marks anything Paid. A reference can be used once. An admin can also record a payment that arrived
  without a submission.
- **Disputes**: a provider can report one billed lead (never submitted, invalid contact details, duplicate, submitted
  incorrectly, other) with details. An admin approves or rejects with a reason. Approval keeps the record, marks it
  *Credited*, and it can never be billed again. If the provider had already paid, the amount to return is shown and the
  admin records the UPI refund reference once sent (there is no balance or wallet). One dispute per lead.
- **Restrictions**: an unpaid balance only shows a clear notice and, after `reminder days` (default 7), a reminder.
  Nothing is blocked automatically. An admin can restrict a provider from *claiming new leads* (reason required) and
  restore them later; a lead they already hold is not affected.
- **Revenue** on the Billing page counts verified payments (by the date paid) less refunds returned. Billed and
  outstanding amounts are shown separately and are never counted as revenue.
- **Privacy and security**: a provider only ever reads or changes their own billing (another provider's record, payment or
  picture is a *not found*); they cannot change a status, price or free-lead count. Every change is appended to
  `billing_events` (the database refuses edits and deletes). Provider sign-in is still by an
  admin-issued key (Phase 4). **OTP sign-in is a requirement before production launch**: a key is acceptable for a
  small, admin-supervised pilot, not for real providers handling money.

## Districts, places and services (admin)

Coverage is data, not code. In the admin choose **Coverage** to add districts, cities/towns/localities and their
PIN codes (providers' covered places are picked from the same list), and to switch each on or off; **Services** adds services and work types. A customer can only choose a
place that is switched on in a district that is switched on, and a service that is switched on. Nothing in use is
deleted (the database refuses it): switch it off instead. Starting data is all of Coimbatore plus Palladam in
Tiruppur, with House Painting the only active service (Plumbing exists but is off). Enquiries keep the place the
customer chose; the new `district_id`/`location_id` only link to the configured record. Records are identified by
text codes (`CBE`, `CBE-peelamedu`), which are the same on every computer.

## Moving the data between computers (admin: Backup)

**Backup** in the admin exports one ZIP and restores one. The ZIP holds:

- `database/enquiries.db`: enquiries, consent, providers, assignments, history, coverage and services;
- `database/tnscrap.db`: the dashboard's scraped businesses and leads (when the dashboard has been used);
- the customer photos, a manifest and SHA-256 checksums.

**Deliberately not in the ZIP:**

| Left out | What this means after a restore |
|---|---|
| Admin password hashes | **This computer's admin accounts and passwords stay unchanged.** An admin who exists only in the ZIP has no password until you set one (`python3 -m admin.manage`). |
| One-time-code (OTP) hashes | The record that an enquiry was OTP verified is kept; the codes themselves are not. |
| Provider portal key hashes | Providers cannot sign in to the portal until you issue new keys on this computer. |
| Payment proof pictures and UPI details | **They are included** (they are in the database). Proofs are small re-encoded pictures providers attached to a payment: treat the ZIP as private. |
| Capture-session token hashes | A scraping capture that was unfinished on the other computer has to be started again. |
| Login-attempt records and secret key files | Each computer keeps its own. |

Restoring *replaces* both databases and the photos (nothing is merged). If the ZIP has no `tnscrap.db`, yours is
kept. The ZIP is checked first (structure, checksums, schema, integrity, photo references), your current data is
kept in `data/backups/pre-restore-<time>/`, and any failure puts it back. Stop the website and dashboard before
restoring; a restore is refused while something is writing. All admins are signed out afterwards. Set
`TNLOCALPRO_DATA_DIR` to put `data/` elsewhere (`TNSCRAP_DB_PATH` still overrides the dashboard database).
The ZIP holds contact details: keep it private and delete it when done.

## Data and privacy

Data lives in `data/` and is **never committed** (`.gitignore` excludes it):

- `data/tnscrap.db`: scraped businesses and provider management.
- `data/enquiries.db`: customer enquiries, consent, providers and assignments. It contains personal data.
- `data/enquiry_uploads/`: customer photos. `data/backups/`: copies made before every upgrade.
- `data/*_secret`: local development keys.

The website never opens `tnscrap.db`, the admin opens it only to back it up or restore it, and the dashboard never
reads `enquiries.db`.
Only a backup before a schema upgrade is automatic. Copy `data/` somewhere safe yourself.

## Tests

```bash
python3 -m pytest -q                       # backend, website and admin (769 tests)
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
