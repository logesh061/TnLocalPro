-- Phase 4: provider matching, broadcast, first-come claiming, customer consent before contact
-- details are shared. Existing data is untouched. One column is added to enquiry_assignments.
--
-- One lead_distributions row per enquiry holds its state. Claiming is a single conditional UPDATE
-- of that row (Open -> Reserved), so two providers can never both win. The customer's answer and
-- the timeouts live in lead_consents (at most one open row per distribution). Everything that
-- happened is in lead_events, which is append-only.

-- The actor for automatic changes (assigning after consent, expiring). The '@' makes it
-- impossible to create as a normal admin, and '!' is never a valid password hash: nobody signs in.
-- (The system actor is created on first use by the application, not here, so existing admin ids do not move.)

CREATE TABLE lead_distributions (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL UNIQUE REFERENCES customer_enquiries (id),
    state TEXT NOT NULL CHECK (state IN
        ('Open', 'Reserved', 'Delivered', 'Awaiting Provider', 'Stopped', 'Withdrawn')),
    round INTEGER NOT NULL DEFAULT 1,
    reserved_provider_id INTEGER REFERENCES providers (id),
    claimed_at DATETIME,
    current_consent_id INTEGER,
    state_reason TEXT,
    started_by INTEGER NOT NULL REFERENCES admin_users (id),
    started_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CHECK (state != 'Reserved' OR (reserved_provider_id IS NOT NULL AND current_consent_id IS NOT NULL)),
    CHECK (state != 'Delivered' OR reserved_provider_id IS NOT NULL),
    CHECK (state NOT IN ('Open', 'Awaiting Provider') OR reserved_provider_id IS NULL)
);
CREATE INDEX ix_lead_distributions_state ON lead_distributions (state);

CREATE TABLE lead_recipients (
    id INTEGER PRIMARY KEY,
    distribution_id INTEGER NOT NULL REFERENCES lead_distributions (id),
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    status TEXT NOT NULL CHECK (status IN ('Notified', 'Viewed', 'Waiting for Customer Consent',
        'Consent Rejected', 'Reservation Expired', 'Lost to Another Provider', 'Assigned',
        'Contacted Customer', 'Rejected by Provider', 'Lead Closed')),
    notified_at DATETIME,
    viewed_at DATETIME,
    claimed_at DATETIME,
    decided_at DATETIME,
    contact_shared_at DATETIME,
    contacted_at DATETIME,
    status_changed_at DATETIME NOT NULL,
    UNIQUE (distribution_id, provider_id)
);
-- Never two providers holding the same lead.
CREATE UNIQUE INDEX ux_lead_one_holder ON lead_recipients (distribution_id)
    WHERE status IN ('Waiting for Customer Consent', 'Assigned', 'Contacted Customer');
CREATE INDEX ix_lead_recipients_provider ON lead_recipients (provider_id, status);

-- One row per reservation. The wording the customer saw is kept with their answer.
CREATE TABLE lead_consents (
    id INTEGER PRIMARY KEY,
    distribution_id INTEGER NOT NULL REFERENCES lead_distributions (id),
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    nonce TEXT NOT NULL,
    requested_at DATETIME NOT NULL,
    reminder_due_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    reminder_sent_at DATETIME,
    outcome TEXT CHECK (outcome IS NULL OR outcome IN ('Approved', 'Declined', 'Declined and Stopped',
        'Expired', 'Released by Provider', 'Withdrawn')),
    decided_at DATETIME,
    decided_ip_hash TEXT,
    consent_text TEXT,
    consent_language TEXT,
    CHECK (reminder_due_at < expires_at),
    CHECK ((outcome IS NULL) = (decided_at IS NULL)),
    CHECK (outcome NOT IN ('Approved', 'Declined', 'Declined and Stopped')
           OR (consent_text IS NOT NULL AND consent_language IS NOT NULL))
);
CREATE UNIQUE INDEX ux_lead_one_open_consent ON lead_consents (distribution_id) WHERE outcome IS NULL;
CREATE INDEX ix_lead_consents_open ON lead_consents (outcome, expires_at);

CREATE TABLE lead_events (
    id INTEGER PRIMARY KEY,
    distribution_id INTEGER NOT NULL REFERENCES lead_distributions (id),
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    provider_id INTEGER REFERENCES providers (id),
    kind TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor IN ('provider', 'customer', 'system', 'admin')),
    admin_id INTEGER REFERENCES admin_users (id),
    summary TEXT NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_lead_events ON lead_events (distribution_id, id);
CREATE INDEX ix_lead_events_provider ON lead_events (provider_id, id);

-- Messages to providers and customers. The text is composed when it is sent, so a customer's
-- number and the private link are never stored here.
CREATE TABLE outbox_messages (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lead_available', 'lead_assigned', 'consent_request',
                                       'consent_reminder')),
    to_kind TEXT NOT NULL CHECK (to_kind IN ('provider', 'customer')),
    provider_id INTEGER REFERENCES providers (id),
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    distribution_id INTEGER NOT NULL REFERENCES lead_distributions (id),
    consent_id INTEGER REFERENCES lead_consents (id),
    status TEXT NOT NULL CHECK (status IN ('Pending', 'Sent', 'Failed', 'Portal only')),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at DATETIME NOT NULL,
    sent_at DATETIME
);
CREATE INDEX ix_outbox_status ON outbox_messages (status, id);
-- One request and at most ONE reminder per reservation, enforced by the database.
CREATE UNIQUE INDEX ux_outbox_consent_once ON outbox_messages (consent_id, kind)
    WHERE kind IN ('consent_request', 'consent_reminder');

-- How a provider signs in to see leads: a key issued by an admin, stored only as a hash.
CREATE TABLE provider_access (
    provider_id INTEGER PRIMARY KEY REFERENCES providers (id),
    key_hash TEXT NOT NULL,
    key_hint TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1,
    issued_by INTEGER NOT NULL REFERENCES admin_users (id),
    issued_at DATETIME NOT NULL,
    revoked_at DATETIME,
    last_login_at DATETIME
);

-- The background worker records that it ran, so the admin can see if it has stopped.
CREATE TABLE lead_scheduler (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_run_at DATETIME NOT NULL
);

ALTER TABLE enquiry_assignments ADD COLUMN distribution_id INTEGER REFERENCES lead_distributions (id);

-- ---- rules the database enforces however a row is written ------------------------------------

-- A lead is reserved only from Open, and only for a provider who is eligible right now.
CREATE TRIGGER lead_reserve_rules BEFORE UPDATE OF state ON lead_distributions
WHEN NEW.state = 'Reserved' AND (OLD.state != 'Open' OR NOT EXISTS (
    SELECT 1 FROM providers p WHERE p.id = NEW.reserved_provider_id AND p.onboarding_status = 'Approved'
      AND p.verification_status = 'Verified' AND p.terms_status = 'Accepted' AND p.is_active = 1))
BEGIN SELECT RAISE(ABORT, 'a lead can be reserved only from Open, for an eligible provider'); END;

-- Contact details move to a provider only after the customer approved sharing with that provider.
CREATE TRIGGER lead_deliver_rules BEFORE UPDATE OF state ON lead_distributions
WHEN NEW.state = 'Delivered' AND (OLD.state != 'Reserved' OR NOT EXISTS (
    SELECT 1 FROM lead_consents c WHERE c.id = NEW.current_consent_id AND c.outcome = 'Approved'
      AND c.provider_id = NEW.reserved_provider_id AND c.distribution_id = NEW.id))
BEGIN SELECT RAISE(ABORT, 'contact details need the customer''s approval for this provider'); END;

CREATE TRIGGER lead_assignment_needs_consent BEFORE INSERT ON enquiry_assignments
WHEN NEW.distribution_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM lead_consents c WHERE c.distribution_id = NEW.distribution_id
      AND c.provider_id = NEW.provider_id AND c.outcome = 'Approved' AND c.enquiry_id = NEW.enquiry_id)
BEGIN SELECT RAISE(ABORT, 'the customer has not approved sharing with this provider'); END;

-- An answer is final; the customer cannot approve after the reservation ran out; the reminder is
-- sent once and the reservation's facts never change.
CREATE TRIGGER lead_consents_final BEFORE UPDATE ON lead_consents
WHEN OLD.outcome IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a consent answer is final'); END;
CREATE TRIGGER lead_consents_fixed BEFORE UPDATE ON lead_consents
WHEN NEW.enquiry_id != OLD.enquiry_id OR NEW.provider_id != OLD.provider_id
  OR NEW.distribution_id != OLD.distribution_id OR NEW.nonce != OLD.nonce
  OR NEW.requested_at != OLD.requested_at OR NEW.expires_at != OLD.expires_at
  OR NEW.reminder_due_at != OLD.reminder_due_at
  OR (OLD.reminder_sent_at IS NOT NULL AND NEW.reminder_sent_at IS NOT OLD.reminder_sent_at)
BEGIN SELECT RAISE(ABORT, 'a reservation''s facts cannot change'); END;
CREATE TRIGGER lead_consents_not_late BEFORE UPDATE OF outcome ON lead_consents
WHEN NEW.outcome = 'Approved' AND NEW.decided_at > OLD.expires_at
BEGIN SELECT RAISE(ABORT, 'the reservation has expired'); END;
CREATE TRIGGER lead_consents_no_delete BEFORE DELETE ON lead_consents
BEGIN SELECT RAISE(ABORT, 'consent history is kept'); END;

CREATE TRIGGER lead_events_no_update BEFORE UPDATE ON lead_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER lead_events_no_delete BEFORE DELETE ON lead_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER lead_distributions_no_delete BEFORE DELETE ON lead_distributions
BEGIN SELECT RAISE(ABORT, 'distribution history is kept'); END;
CREATE TRIGGER lead_recipients_no_delete BEFORE DELETE ON lead_recipients
BEGIN SELECT RAISE(ABORT, 'distribution history is kept'); END;
