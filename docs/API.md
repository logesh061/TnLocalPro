# TnLocalPro API (base: http://127.0.0.1:8765/api/v1)

All writes need a JSON body and the header `X-TnScrap-Client: <any value>`.
Uploads and finish also need `Authorization: Bearer <session token>`.
Errors are `{"error", "detail"}`: 400 invalid, 401 token, 403 host/header, 404, 409 conflict, 422 bad single record.

| Method and path | Body / query | Notes |
|---|---|---|
| GET /health | | |
| GET, POST /districts; PATCH /districts/{id} | name, active | rows are deactivated, not deleted |
| GET, POST /locations; PATCH /locations/{id} | name, district_id | `?district_id=` |
| GET, POST /services; PATCH /services/{id} | name, active | |
| GET, POST /search-phrases; PATCH /search-phrases/{id} | phrase, service_id | `?service_id=` |
| GET, POST /campaigns | district_id, service_id | also created by the first capture |
| POST /capture-sessions | location_id, search_phrase_id | returns token once, search_query, maps_url |
| GET /capture-sessions | `?campaign_id=&limit=` | history |
| POST /capture-sessions/{id}/batches | idempotency_key (8-80), records (1-50) | per-record accepted/rejected |
| POST /capture-sessions/{id}/records | idempotency_key, record | single record |
| POST /capture-sessions/{id}/finish | status completed/incomplete, reached_end | completed needs reached_end true |
| POST /duplicates/check | record | duplicate, matched_by, business_id |
| GET /leads | district_id, search_location_id, service_id, campaign_id, status, sponsored, location_verified, q, relevance, verification, onboarding, priority, has_phone, has_website (true/false), location (Palladam/Other), duplicate (Unique/Possible Duplicate), sort (id, name, rating, reviews, relevance, verification, onboarding, priority, last_contacted), order (asc/desc), page, page_size | Filters combine. Missing values sort last. |
| GET /leads/summary | | Counts over all leads: total, with_phone, without_phone, possible_duplicates, relevant_painting_contractors, verified, interested |
| GET /leads/{id}/duplicates | | Other businesses sharing a normalised phone, or the same name with a non-conflicting address, with reasons. Review only; nothing is merged. |
| PATCH /leads/{id} | status (New, Verified, Qualified, Rejected), notes, location_verified, service_relevance, verification_status, onboarding_status, contact_priority, last_contacted_on (ISO date, not future, or null) | notes are the internal notes |
| GET /stats | | overall and per campaign |

CSV export arrives in Phase 8.

## Record
`business_name` and `maps_url` (https google.com / google.co.in /maps/) are required.
Optional: `place_id`, `feature_id`, `phone_raw`, `website`, `address`, `rating` (0-5),
`review_count`, `latitude`, `longitude`, `category`, `phones` (up to 5; `phone_raw` is primary).
The record is kept as captured per session; other fields are listed back as `unmapped_fields`.

## Search location and business location
`search_district` / `search_location` say where the search was run. `business_address`,
`business_latitude`, `business_longitude` describe the business, and may be elsewhere.
`location_verified` is set by a person and cleared if the address or coordinates change.
Input records still use `address`, `latitude`, `longitude`; `is_sponsored` is optional.
`is_sponsored` in output: true, false, or null (never observable).
