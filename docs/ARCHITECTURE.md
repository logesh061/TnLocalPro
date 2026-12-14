# TnLocalPro architecture

## Components
    popup.js --> background.js (starts captures; no dashboard needed)
    dashboard (Flask pages) <-postMessage-> dashboard-bridge.js --> background.js
    Google Maps tab --> content.js + maps-parser.js --> background.js (drafts in chrome.storage)
    background.js --HTTP, 127.0.0.1--> Flask: routes -> services -> models --> data/tnscrap.db

- routes: HTTP parsing, validation, status codes. No business rules.
- services: campaigns, ingestion, dedupe, lead status, CSV export.
- models: SQLAlchemy tables and constraints.

## Capture flow
1. In the popup, pick district, search location, service and phrase; Flask creates a session.
2. The extension pairs a new Maps tab and opens the search.
3. You scroll and open listings; observed ones are saved to a draft in chrome.storage.
4. "Submit now" sends batches of 50 with an idempotency key; unacknowledged batches are retried
   unchanged. Nothing is submitted automatically.
5. "Submit and mark completed" needs the reached-end checkbox. "Pause" finishes as incomplete.

Draft status: capturing, paused, finishing (completion sent, no answer yet: retry), completed.
Drafts are removed only by "Discard".

## Dashboard bridge
Only on `http://127.0.0.1:8765/`. Page sends `{source:'tnscrap-dashboard', messageId, action}`;
reply is `{source:'tnscrap-extension', messageId, ok, result|error|code}`.

| action | input | result |
|---|---|---|
| PING | | version |
| START | requestId, location_id, search_phrase_id | state done/failed, captureId, error |
| REQUEST_STATUS | requestId | same, or state none |
| RESUME | captureId | reopens the search |
| CAPTURES | | id, status, counts, observing, warning |

A requestId is recorded before anything happens; repeats return the first result. The bridge
cannot submit, complete, discard or read records or tokens.

## Data model (Phase 2)
districts 1-n locations; services 1-n service_search_phrases;
campaigns = district + service;
capture_sessions = campaign + location + search phrase (stores the exact query);
businesses (place_id, feature_id, normalised phone/name/address, original Maps URL);
leads = unique business + service, status New / Verified / Qualified / Rejected;
session_businesses (which session found which business) and
upload_batches (safe retries) are added to the eight required tables.

## Dedupe order
Place ID, then feature ID, then phone plus similar name or address, then name plus
address. A shared phone alone never merges two records.

## Security
- Binds 127.0.0.1 only; Host header allowlist (done).
- Writes need the X-TnScrap-Client header and no CORS is granted, which blocks other websites;
  uploads and finish also need the per-session token (done). Local programs are trusted.
- CSV cells are protected against formula injection (Phase 8).
- No remote backend. Dashboard CSS is compiled Tailwind, served locally (no CDN).

## Rules
Manual scrolling only. No locations or categories hardcoded in extraction.
Contractor Vault is reference only.
