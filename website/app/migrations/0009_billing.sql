-- Phase 5: pay-per-lead billing with manual UPI reconciliation.
--
-- A lead is billed once, at the moment the customer's approval makes the contact details available to
-- the provider (a lead_distributions row that reached Delivered, with an enquiry_assignments row that
-- the approval created). Nothing is billed for broadcasts, claims, reservations, expiries or refusals.
--
-- Money is stored as whole paise (integers). The price in force when a lead was delivered is stored on
-- its billing record, so changing the price later never alters history. Billing records, payment
-- submissions, disputes and adjustments are never deleted, and billing_events is append-only.
-- Existing data is untouched.

-- One row of settings (the admin edits it; every change is also written to billing_events).
CREATE TABLE billing_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    price_paise INTEGER NOT NULL CHECK (price_paise BETWEEN 100 AND 10000000),
    free_leads INTEGER NOT NULL CHECK (free_leads BETWEEN 0 AND 100),
    upi_id TEXT,
    upi_payee TEXT,
    upi_note TEXT,
    reminder_days INTEGER NOT NULL DEFAULT 7 CHECK (reminder_days BETWEEN 1 AND 365),
    updated_by INTEGER REFERENCES admin_users (id),
    updated_at DATETIME NOT NULL
);
INSERT INTO billing_settings (id, price_paise, free_leads, updated_at)
VALUES (1, 9900, 2, strftime('%Y-%m-%d %H:%M:%f', 'now'));

-- Per provider: how many free leads they were granted, and whether claiming is restricted. Created the
-- first time a provider is billed (or an admin opens it). The free allowance lives here, on the server:
-- signing out or changing device cannot change it.
CREATE TABLE provider_billing_accounts (
    provider_id INTEGER PRIMARY KEY REFERENCES providers (id),
    free_allowance INTEGER NOT NULL CHECK (free_allowance BETWEEN 0 AND 100),
    claim_restricted INTEGER NOT NULL DEFAULT 0 CHECK (claim_restricted IN (0, 1)),
    restricted_reason TEXT,
    restricted_by INTEGER REFERENCES admin_users (id),
    restricted_at DATETIME,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CHECK (claim_restricted = 0 OR (restricted_reason IS NOT NULL AND restricted_by IS NOT NULL
                                    AND restricted_at IS NOT NULL))
);

CREATE TABLE lead_billing_records (
    id INTEGER PRIMARY KEY,
    reference TEXT NOT NULL UNIQUE,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    assignment_id INTEGER NOT NULL UNIQUE REFERENCES enquiry_assignments (id),   -- one charge per assignment
    distribution_id INTEGER NOT NULL REFERENCES lead_distributions (id),
    sequence_no INTEGER NOT NULL CHECK (sequence_no >= 1),                        -- this provider's lead number
    charge_type TEXT NOT NULL CHECK (charge_type IN ('Free', 'Charged')),
    price_paise INTEGER NOT NULL CHECK (price_paise >= 0),                        -- the price in force at delivery
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    payment_status TEXT NOT NULL CHECK (payment_status IN ('Free', 'Unpaid', 'Pending Verification', 'Paid', 'Credited')),
    billed_at DATETIME NOT NULL,
    paid_on DATE,
    paid_at DATETIME,
    credited_at DATETIME,
    updated_at DATETIME NOT NULL,
    UNIQUE (provider_id, sequence_no),
    UNIQUE (provider_id, enquiry_id),                                             -- never billed twice for the same lead
    CHECK ((charge_type = 'Free' AND amount_paise = 0 AND payment_status IN ('Free', 'Credited'))
        OR (charge_type = 'Charged' AND amount_paise > 0 AND amount_paise = price_paise
            AND payment_status IN ('Unpaid', 'Pending Verification', 'Paid', 'Credited'))),
    CHECK ((payment_status = 'Paid') = (paid_at IS NOT NULL AND paid_on IS NOT NULL) OR payment_status = 'Credited'),
    CHECK ((payment_status = 'Credited') = (credited_at IS NOT NULL))
);
CREATE INDEX ix_billing_provider ON lead_billing_records (provider_id, payment_status);
CREATE INDEX ix_billing_billed_at ON lead_billing_records (billed_at);

-- A provider's report of a UPI payment (or an admin recording one received). Pending until an admin
-- checks it against their own bank/UPI records; the provider cannot change the status.
CREATE TABLE payment_submissions (
    id INTEGER PRIMARY KEY,
    reference TEXT NOT NULL UNIQUE,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    source TEXT NOT NULL CHECK (source IN ('Provider', 'Admin')),
    utr TEXT NOT NULL,
    utr_key TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    paid_on DATE,
    note TEXT,
    proof_image BLOB,
    proof_mime TEXT,
    status TEXT NOT NULL CHECK (status IN ('Pending Verification', 'Verified', 'Rejected')),
    submitted_at DATETIME NOT NULL,
    submitted_by_admin INTEGER REFERENCES admin_users (id),
    reviewed_by INTEGER REFERENCES admin_users (id),
    reviewed_at DATETIME,
    reject_reason TEXT,
    verified_paid_on DATE,
    received_paise INTEGER,
    CHECK ((source = 'Admin') = (submitted_by_admin IS NOT NULL)),
    CHECK ((proof_image IS NULL) = (proof_mime IS NULL)),
    CHECK ((status = 'Pending Verification' AND reviewed_at IS NULL AND reviewed_by IS NULL)
        OR (status = 'Verified' AND reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL
            AND verified_paid_on IS NOT NULL AND received_paise = amount_paise)
        OR (status = 'Rejected' AND reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL
            AND reject_reason IS NOT NULL AND length(reject_reason) >= 5))
);
CREATE INDEX ix_payment_provider ON payment_submissions (provider_id, status);
-- The same transaction reference cannot be counted twice (a rejected one may be corrected and resubmitted).
CREATE UNIQUE INDEX ux_payment_utr ON payment_submissions (utr_key) WHERE status != 'Rejected';

CREATE TABLE payment_submission_items (
    submission_id INTEGER NOT NULL REFERENCES payment_submissions (id),
    billing_id INTEGER NOT NULL REFERENCES lead_billing_records (id),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    PRIMARY KEY (submission_id, billing_id)
);
CREATE INDEX ix_payment_items_billing ON payment_submission_items (billing_id);

-- A provider's dispute of one billing record (at most one per record), decided by an admin.
CREATE TABLE billing_disputes (
    id INTEGER PRIMARY KEY,
    billing_id INTEGER NOT NULL UNIQUE REFERENCES lead_billing_records (id),
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    reason TEXT NOT NULL CHECK (reason IN ('not_submitted', 'invalid_contact', 'duplicate', 'incorrect', 'other')),
    details TEXT NOT NULL CHECK (length(details) BETWEEN 10 AND 1000),
    status TEXT NOT NULL CHECK (status IN ('Open', 'Approved', 'Rejected')),
    raised_at DATETIME NOT NULL,
    decided_by INTEGER REFERENCES admin_users (id),
    decided_at DATETIME,
    decision_note TEXT,
    CHECK ((status = 'Open' AND decided_by IS NULL AND decided_at IS NULL)
        OR (status != 'Open' AND decided_by IS NOT NULL AND decided_at IS NOT NULL
            AND decision_note IS NOT NULL AND length(decision_note) >= 5))
);
CREATE INDEX ix_dispute_status ON billing_disputes (status);

-- The credit an approved dispute produced. The original billing record is kept; it is marked Credited.
-- If the provider had already paid, refund_due_paise is what the admin owes back (no wallet, no balance:
-- the admin returns it by UPI and records that here).
CREATE TABLE payment_adjustments (
    id INTEGER PRIMARY KEY,
    billing_id INTEGER NOT NULL UNIQUE REFERENCES lead_billing_records (id),
    dispute_id INTEGER NOT NULL UNIQUE REFERENCES billing_disputes (id),
    kind TEXT NOT NULL CHECK (kind IN ('Credit')),
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    free_lead_restored INTEGER NOT NULL CHECK (free_lead_restored IN (0, 1)),
    refund_due_paise INTEGER NOT NULL CHECK (refund_due_paise >= 0),
    refunded_at DATETIME,
    refunded_by INTEGER REFERENCES admin_users (id),
    refund_reference TEXT,
    reason TEXT NOT NULL,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    created_at DATETIME NOT NULL,
    CHECK ((refunded_at IS NULL) = (refunded_by IS NULL)),
    CHECK (refunded_at IS NULL OR (refund_due_paise > 0 AND refund_reference IS NOT NULL))
);

CREATE TABLE billing_events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    provider_id INTEGER REFERENCES providers (id),
    billing_id INTEGER REFERENCES lead_billing_records (id),
    submission_id INTEGER REFERENCES payment_submissions (id),
    dispute_id INTEGER REFERENCES billing_disputes (id),
    actor TEXT NOT NULL CHECK (actor IN ('provider', 'admin', 'system')),
    admin_id INTEGER REFERENCES admin_users (id),
    summary TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    CHECK ((actor = 'admin') = (admin_id IS NOT NULL))
);
CREATE INDEX ix_billing_events_provider ON billing_events (provider_id, id);
CREATE INDEX ix_billing_events_record ON billing_events (billing_id, id);

-- ---- rules the database enforces whatever the application does ------------------------------------

-- A charge exists only for a lead the customer's approval delivered to this provider.
CREATE TRIGGER billing_needs_delivery BEFORE INSERT ON lead_billing_records
WHEN NOT EXISTS (SELECT 1 FROM enquiry_assignments a
                  JOIN lead_consents c ON c.distribution_id = a.distribution_id AND c.provider_id = a.provider_id
                                      AND c.outcome = 'Approved'
                 WHERE a.id = NEW.assignment_id AND a.enquiry_id = NEW.enquiry_id
                   AND a.provider_id = NEW.provider_id AND a.distribution_id = NEW.distribution_id)
BEGIN SELECT RAISE(ABORT, 'A lead is billed only after the customer approved sharing and it was delivered'); END;

-- Free leads: never more than the provider's allowance (a credited free lead gives its place back);
-- and no charge while free leads remain. The account row must exist first.
CREATE TRIGGER billing_free_limit BEFORE INSERT ON lead_billing_records
WHEN NEW.charge_type = 'Free' AND (SELECT count(*) FROM lead_billing_records
                                    WHERE provider_id = NEW.provider_id AND charge_type = 'Free'
                                      AND payment_status != 'Credited')
                                   >= coalesce((SELECT free_allowance FROM provider_billing_accounts
                                                 WHERE provider_id = NEW.provider_id), -1)
BEGIN SELECT RAISE(ABORT, 'The provider has no free leads left'); END;

CREATE TRIGGER billing_no_early_charge BEFORE INSERT ON lead_billing_records
WHEN NEW.charge_type = 'Charged' AND (SELECT count(*) FROM lead_billing_records
                                       WHERE provider_id = NEW.provider_id AND charge_type = 'Free'
                                         AND payment_status != 'Credited')
                                      < coalesce((SELECT free_allowance FROM provider_billing_accounts
                                                   WHERE provider_id = NEW.provider_id), 1000000)
BEGIN SELECT RAISE(ABORT, 'Free leads are used before any charge'); END;

-- What was billed never changes; only the payment status moves, and only along allowed steps.
CREATE TRIGGER billing_fixed BEFORE UPDATE ON lead_billing_records
WHEN NEW.reference != OLD.reference OR NEW.provider_id != OLD.provider_id OR NEW.enquiry_id != OLD.enquiry_id
  OR NEW.assignment_id != OLD.assignment_id OR NEW.distribution_id != OLD.distribution_id
  OR NEW.sequence_no != OLD.sequence_no OR NEW.charge_type != OLD.charge_type
  OR NEW.price_paise != OLD.price_paise OR NEW.amount_paise != OLD.amount_paise OR NEW.billed_at != OLD.billed_at
BEGIN SELECT RAISE(ABORT, 'A billing record cannot be changed'); END;

CREATE TRIGGER billing_status_steps BEFORE UPDATE OF payment_status ON lead_billing_records
WHEN NEW.payment_status != OLD.payment_status AND NOT (
       (OLD.payment_status = 'Unpaid' AND NEW.payment_status IN ('Pending Verification', 'Paid', 'Credited'))
    OR (OLD.payment_status = 'Pending Verification' AND NEW.payment_status IN ('Unpaid', 'Paid'))
    OR (OLD.payment_status = 'Paid' AND NEW.payment_status = 'Credited')
    OR (OLD.payment_status = 'Free' AND NEW.payment_status = 'Credited'))
BEGIN SELECT RAISE(ABORT, 'That payment status change is not allowed'); END;

CREATE TRIGGER billing_no_delete BEFORE DELETE ON lead_billing_records
BEGIN SELECT RAISE(ABORT, 'Billing records are never deleted'); END;

-- A payment submission is decided once. Its facts never change.
CREATE TRIGGER payment_fixed BEFORE UPDATE ON payment_submissions
WHEN NEW.reference != OLD.reference OR NEW.provider_id != OLD.provider_id OR NEW.source != OLD.source
  OR NEW.utr != OLD.utr OR NEW.utr_key != OLD.utr_key OR NEW.amount_paise != OLD.amount_paise
  OR NEW.submitted_at != OLD.submitted_at OR OLD.status != 'Pending Verification'
  OR coalesce(NEW.proof_mime, '') != coalesce(OLD.proof_mime, '')
BEGIN SELECT RAISE(ABORT, 'A decided payment submission cannot be changed'); END;

CREATE TRIGGER payment_no_delete BEFORE DELETE ON payment_submissions
BEGIN SELECT RAISE(ABORT, 'Payment submissions are never deleted'); END;
CREATE TRIGGER payment_items_no_update BEFORE UPDATE ON payment_submission_items
BEGIN SELECT RAISE(ABORT, 'Payment items cannot be changed'); END;
CREATE TRIGGER payment_items_no_delete BEFORE DELETE ON payment_submission_items
BEGIN SELECT RAISE(ABORT, 'Payment items cannot be removed'); END;

-- A submission can only cover this provider's own, still unpaid charges.
CREATE TRIGGER payment_item_own_charge BEFORE INSERT ON payment_submission_items
WHEN NOT EXISTS (SELECT 1 FROM payment_submissions s JOIN lead_billing_records b ON b.provider_id = s.provider_id
                  WHERE s.id = NEW.submission_id AND b.id = NEW.billing_id AND b.charge_type = 'Charged'
                    AND b.amount_paise = NEW.amount_paise)
BEGIN SELECT RAISE(ABORT, 'A payment can only cover the provider''s own charged leads'); END;

-- Disputes and adjustments: decided once, never deleted.
CREATE TRIGGER dispute_own_record BEFORE INSERT ON billing_disputes
WHEN NOT EXISTS (SELECT 1 FROM lead_billing_records b WHERE b.id = NEW.billing_id AND b.provider_id = NEW.provider_id)
BEGIN SELECT RAISE(ABORT, 'A provider can dispute only their own billing record'); END;
CREATE TRIGGER dispute_fixed BEFORE UPDATE ON billing_disputes
WHEN NEW.billing_id != OLD.billing_id OR NEW.provider_id != OLD.provider_id OR NEW.reason != OLD.reason
  OR NEW.details != OLD.details OR NEW.raised_at != OLD.raised_at OR OLD.status != 'Open'
BEGIN SELECT RAISE(ABORT, 'A decided dispute cannot be changed'); END;
CREATE TRIGGER dispute_no_delete BEFORE DELETE ON billing_disputes
BEGIN SELECT RAISE(ABORT, 'Disputes are never deleted'); END;
CREATE TRIGGER adjustment_fixed BEFORE UPDATE ON payment_adjustments
WHEN NEW.billing_id != OLD.billing_id OR NEW.dispute_id != OLD.dispute_id OR NEW.amount_paise != OLD.amount_paise
  OR NEW.refund_due_paise != OLD.refund_due_paise OR NEW.free_lead_restored != OLD.free_lead_restored
  OR NEW.reason != OLD.reason OR NEW.admin_id != OLD.admin_id OR NEW.created_at != OLD.created_at
  OR OLD.refunded_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'An adjustment cannot be changed'); END;
CREATE TRIGGER adjustment_no_delete BEFORE DELETE ON payment_adjustments
BEGIN SELECT RAISE(ABORT, 'Adjustments are never deleted'); END;

CREATE TRIGGER billing_events_no_update BEFORE UPDATE ON billing_events
BEGIN SELECT RAISE(ABORT, 'Billing history cannot be edited'); END;
CREATE TRIGGER billing_events_no_delete BEFORE DELETE ON billing_events
BEGIN SELECT RAISE(ABORT, 'Billing history cannot be deleted'); END;

-- A provider whose claiming is restricted cannot take a lead (the application checks first; this is the
-- database's own backstop). A reservation already made is not affected by a later restriction.
CREATE TRIGGER lead_reserve_not_restricted BEFORE UPDATE OF state ON lead_distributions
WHEN NEW.state = 'Reserved' AND OLD.state = 'Open' AND EXISTS (
        SELECT 1 FROM provider_billing_accounts b WHERE b.provider_id = NEW.reserved_provider_id AND b.claim_restricted = 1)
BEGIN SELECT RAISE(ABORT, 'This provider is restricted from claiming leads'); END;
