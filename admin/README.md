# Private enquiry admin

Local only (127.0.0.1). Uses the website's `data/enquiries.db` and `data/enquiry_uploads/`.

    python3 -m admin.manage create-admin YOURNAME     # password typed at a hidden prompt
    python3 -m admin.manage reset-password YOURNAME   # also signs out existing sessions
    python3 -m admin                                  # http://127.0.0.1:8781
    python3 -m admin --no-password                    # no login; changes are logged as local-operator

Tests: `python3 -m pytest admin/tests website/tests`. CSS: `scripts/build-admin-css.sh`.

Rules
- Only submitted enquiries are shown. No row in `enquiry_workflow` means New.
- Assignment needs: recorded sharing consent, an Approved provider, matching service and district.
  A different locality/PIN needs confirmation. One active assignment per enquiry.
- Approving a provider (or changing an approved provider's mobile) needs a written agreement record.
- Status, agreement and assignment history are kept. Nothing is sent to anyone.
- A new consent wording that permits sharing must be added to
  `SHARING_CONSENT_VERSIONS` in `admin/services.py`, or assignment stays blocked.

Do not expose this app through a proxy or on a network address.
