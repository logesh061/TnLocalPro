# Google Maps extraction

Verified on two real pages (`lang="en-IN"`, search "Painting contractors in Gandhipuram,
Coimbatore", December 2026): 10 result cards and 1 business panel. Google can change this
markup at any time.

## Results cards
| Field | Selector |
|---|---|
| List / card | `div[role="feed"]` / `div.Nv2PK` (also `role="article"`) |
| Link (Maps URL) | `a.hfpxzc` |
| Name | `.qBF1Pd`, else the link's `aria-label` |
| Rating / reviews | `.MW4etd` / `.UY7F9` |
| Phone | `.UsdlK` |
| Website | `a[data-value="Website"]` |
| Category and street | leaf `div.W4Efsd` without rating, phone or hours, split on `·` |

## Business panel
Everything is scoped to the `[role="main"]` containing `h1.DUwDvf`, because the results list
stays on the page.

| Field | Selector |
|---|---|
| Name | `h1.DUwDvf` |
| Address | `[data-item-id="address"]` `aria-label` |
| Phone | `[data-item-id^="phone:tel:"]` |
| Website | `a[data-item-id="authority"]` |
| Category | `button.DkEaL` |
| Rating / reviews | `div.F7nice` star and review `aria-label`s |

## Sponsored listings
A card is sponsored if it has `h1[aria-label="Sponsored"]`, a `Why this ad?` button or an
`/aclk` link. Ad redirects are never stored as websites and never followed. The business panel
gives no answer (`is_sponsored: null`). Seen: one ad. Non-English labels are unverified.

## Missing values and fallback
Missing fields are null. If the place URL lacks the Place ID or pin, they are taken from a list
link with the same Feature ID. With no Feature ID nothing is borrowed, and the server
deduplicates by phone and name/address instead. `@lat,lng` is never used.

## From the card URL
Feature ID `!1s0x…:0x…`, Place ID `!19sChIJ…`, coordinates `!3d…!4d…`. `@lat,lng,zoom` is ignored.

## Results
| Field | Cards (of 10) | Panel |
|---|---|---|
| Name, phone, rating, reviews, category | 10 | yes |
| Place ID, feature ID, coordinates, Maps URL | 10 | from the URL |
| Website | 7 (2 have none; 1 sponsored has only an ad redirect, not followed) | yes |
| Address | 10, **street fragment only** | full, with PIN |

A fuller address (with a PIN, or containing the old text) replaces a card fragment on the server.

## Not verified
- One live address-bar URL was checked: it has the Feature ID and pin, but **no Place ID**
  (no `!19s`), and its `@` viewport differs from the pin. The Place ID then comes from a list
  link with the same Feature ID, or stays null when no list is on the page.
- One search, one business panel. Not seen: multiple phones, no rating, no phone, Tamil or
  other interface languages, plumbing listings, `google.co.in`, single-result searches.
- Selectors such as `.Nv2PK` are generated class names and the likeliest to break.
- The extension does not call this parser yet (Phase 5).

## Samples
Local only, in `samples/`. They were saved from a signed-in browser, so they contain account
details. Delete or protect them accordingly. Google's Maps terms restrict scraping and storing
listing data, and India's DPDP Act may apply to personal phone numbers.
