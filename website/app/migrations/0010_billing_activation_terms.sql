-- Phase 5 corrections: when billing started, which earlier deliveries are never charged, and explicit
-- acceptance of the pricing terms before anyone is charged. Existing data is untouched (columns and
-- tables are added; nothing is rewritten).
--
-- 1. Activation. billing_started_at is the moment this migration ran. A lead delivered before it is
--    "historical": it can use up one of the provider's free leads, but it is never charged.
-- 2. billing_skipped lists every delivered lead that was deliberately not charged, and why, so it is
--    never looked at again and an admin can see it. (It also makes a historical lead that counted as
--    free point to its billing record.)
-- 3. billing_terms_acceptances: a provider's own acceptance of the exact terms (price and free leads),
--    given on the provider page. A provider's earlier recorded agreement (Phase 2) counts too, but only
--    if its figures equal the terms now in force. The database refuses a charge without one of them.

ALTER TABLE billing_settings ADD COLUMN billing_started_at DATETIME;
UPDATE billing_settings SET billing_started_at = strftime('%Y-%m-%d %H:%M:%f', 'now') WHERE id = 1;

CREATE TABLE billing_terms_acceptances (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    price_paise INTEGER NOT NULL CHECK (price_paise > 0),
    free_leads INTEGER NOT NULL CHECK (free_leads BETWEEN 0 AND 100),
    wording TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('Provider portal')),
    ip_hash TEXT,
    accepted_at DATETIME NOT NULL
);
CREATE INDEX ix_terms_acceptances ON billing_terms_acceptances (provider_id, id);
CREATE TRIGGER terms_acceptances_no_update BEFORE UPDATE ON billing_terms_acceptances
BEGIN SELECT RAISE(ABORT, 'An acceptance of terms cannot be changed'); END;
CREATE TRIGGER terms_acceptances_no_delete BEFORE DELETE ON billing_terms_acceptances
BEGIN SELECT RAISE(ABORT, 'An acceptance of terms cannot be deleted'); END;

CREATE TABLE billing_skipped (
    assignment_id INTEGER PRIMARY KEY REFERENCES enquiry_assignments (id),
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    reason TEXT NOT NULL CHECK (reason IN ('Before billing started: counted as free',
                                           'Before billing started: not charged',
                                           'Terms not accepted: not charged')),
    billing_id INTEGER REFERENCES lead_billing_records (id),
    decided_at DATETIME NOT NULL,
    CHECK ((reason = 'Before billing started: counted as free') = (billing_id IS NOT NULL))
);
CREATE INDEX ix_billing_skipped_provider ON billing_skipped (provider_id);
CREATE TRIGGER billing_skipped_no_update BEFORE UPDATE ON billing_skipped
BEGIN SELECT RAISE(ABORT, 'This record cannot be changed'); END;
CREATE TRIGGER billing_skipped_no_delete BEFORE DELETE ON billing_skipped
BEGIN SELECT RAISE(ABORT, 'This record cannot be deleted'); END;

-- No charge for a lead delivered before billing started, whatever the application does.
CREATE TRIGGER billing_charge_after_start BEFORE INSERT ON lead_billing_records
WHEN NEW.charge_type = 'Charged' AND coalesce((SELECT assigned_at FROM enquiry_assignments WHERE id = NEW.assignment_id), '')
                                     < coalesce((SELECT billing_started_at FROM billing_settings WHERE id = 1), '')
BEGIN SELECT RAISE(ABORT, 'A lead delivered before billing started is never charged'); END;

-- No charge unless the provider accepted the terms now in force: their own acceptance of exactly these
-- figures, or their latest recorded agreement (it must be an acceptance, with the same price and free leads).
CREATE TRIGGER billing_charge_needs_terms BEFORE INSERT ON lead_billing_records
WHEN NEW.charge_type = 'Charged'
 AND NOT EXISTS (SELECT 1 FROM billing_terms_acceptances t
                  WHERE t.provider_id = NEW.provider_id AND t.price_paise = NEW.price_paise
                    AND t.free_leads = (SELECT free_leads FROM billing_settings WHERE id = 1))
 AND NOT EXISTS (SELECT 1 FROM provider_agreements g
                  WHERE g.provider_id = NEW.provider_id AND g.action = 'Accepted'
                    AND g.id = (SELECT max(h.id) FROM provider_agreements h
                                 WHERE h.provider_id = NEW.provider_id AND h.action IN ('Accepted', 'Declined'))
                    AND g.price_rupees * 100 = NEW.price_paise
                    AND g.free_leads = (SELECT free_leads FROM billing_settings WHERE id = 1))
BEGIN SELECT RAISE(ABORT, 'A provider is charged only after accepting the pricing terms in force'); END;
