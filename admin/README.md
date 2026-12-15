# Private enquiry admin

Local only (127.0.0.1). Uses the website's `data/enquiries.db` and `data/enquiry_uploads/`; it reads the
dashboard's `data/tnscrap.db` only for backup and restore.

    python3 -m admin.manage create-admin YOURNAME     # password typed at a hidden prompt
    python3 -m admin.manage reset-password YOURNAME   # also signs out existing sessions
    python3 -m admin                                  # http://127.0.0.1:8781
    ADMIN_ENV=development python3 -m admin --no-password   # no login; local development only (refused otherwise)

Tests: `python3 -m pytest admin/tests website/tests`. CSS: `scripts/build-admin-css.sh`.

Rules
- Only submitted enquiries are shown. No row in `enquiry_workflow` means New.
- Assignment needs: a Qualified and fully verified enquiry, an Approved provider of that service who covers
  a place in the enquiry's district. A different exact place needs confirmation. One active assignment per enquiry.
- Approving a provider (or changing an approved provider's mobile) needs a written agreement record.
- Status, agreement and assignment history are kept. Nothing is sent to anyone.
- A new consent wording that permits sharing must be added to
  `SHARING_CONSENT_VERSIONS` in `admin/services.py`, or assignment stays blocked.

Do not expose this app through a proxy or on a network address.

## Provider onboarding (Phase 2)

Providers are added by hand from their real details; nothing is pre-filled or imported. The places a provider
covers are picked from **Coverage** (add a missing place there first).
Four things are kept separate on each provider:

| Fact | Values | Set by |
|---|---|---|
| Onboarding status | Prospect → Contacted → Interested → Verification Pending → Verified → Terms Agreed → Approved (or Rejected) | an admin move, within rules |
| Verification | Not Started / In Progress / Verified (seven checklist items, each with written evidence) | the checklist form |
| Commercial terms | Not Presented / Presented / Accepted / Declined | an explicit admin record: tick, time, evidence |
| Active | yes / no | a pause switch with a reason |

Only an **Approved**, **active** provider can be assigned an enquiry. Approved needs all seven
checks and accepted terms; the database refuses the status otherwise. Editing a profile
withdraws any check it undermines (new mobile, name/address, contact person, coverage) and
steps the status back. Every change is in the provider's activity history.

Pilot terms offered by default: 2 free qualified leads, then ₹99 per lead, paid by UPI after
each paid lead; duplicate or verified-invalid leads handled by the agreed policy; no guarantee
of conversion or enquiry volume. This records what was agreed; it does not bill anyone.

## Lead distribution (Phase 4)

**Leads** shows every enquiry offered to providers: matching providers, who was notified and viewed it, claim
attempts and the winner, the customer's consent request, the one reminder, expiry, messages and the complete history.
Qualifying offers the lead automatically. An admin can start, restart (with a reason) or withdraw a lead, and issue or
revoke a provider's portal key (provider page). The admin cannot claim for a provider or answer for a customer, and
customer contact details never appear on the Leads pages. Assigning by hand replaces an open broadcast but is refused
while a provider holds a reservation. See the main README for the rules and settings.

## Billing (Phase 5)

**Billing** (top menu) has: an overview with revenue (verified payments less refunds) and every provider's free-lead use, billed,
paid and outstanding amounts; all billing records with filters (provider, payment status, date); **Payments to verify**
(verify with the amount received and the date, or reject with a reason; a provider's reference or picture proves nothing
by itself); **Disputes** (approve to credit, or reject, with a reason; record refunds you have returned); and **Price and
UPI settings** (price per paid lead, default free leads, UPI ID and instructions, reminder days; changes are logged).
A provider's billing page also shows whether they have accepted the pricing terms in force (nothing is charged until they
have; you can record their agreement on the provider page, where the figures are filled in from the billing settings), lists
leads delivered before billing started or before acceptance that were not charged, and lets you change their free-lead allowance, restrict or restore claiming (reasons kept),
and record a payment you found without a submission. Assignments you make by hand are never billed. Only an admin can do any of this. Prices are whole rupees. Existing charges that conflict with the start rules appear under **Charges to review** and are never changed automatically. See the main README for the rules.

## Backup & restore

The ZIP holds `enquiries.db`, `tnscrap.db` (if the dashboard has been used), photos, a manifest and checksums.

**Billing and restore:** billing activates when migration `0010` first runs on a database (stored in `billing_settings.billing_started_at`). Restoring a backup made before `0010` upgrades it during the restore, so activation is the restore time and its earlier deliveries are never charged. Restoring a backup that already contains `0010` keeps its original activation time. See *Moving the database to another machine* in the main README.

**Excluded on purpose:** admin password hashes, one-time-code (OTP) hashes, capture-session token hashes,
login-attempt records and secret key files. **The destination computer's admin accounts and passwords remain
unchanged** by a restore. An admin who exists only in the archive cannot sign in until you run
`python3 -m admin.manage reset-password NAME` on the destination. Stop the website and dashboard before restoring.
