-- Phase 2: provider onboarding and verification. Adds columns and tables; no provider row is
-- deleted. Three separate facts are kept apart: onboarding_status (where they are in the
-- process), verification (the checklist) and terms_status (the commercial agreement), plus
-- the existing is_active flag. The old agreement_state column stays, mirrored, for history.

ALTER TABLE providers ADD COLUMN contact_person TEXT;
ALTER TABLE providers ADD COLUMN alternate_number TEXT;
ALTER TABLE providers ADD COLUMN business_address TEXT;
ALTER TABLE providers ADD COLUMN website TEXT;
ALTER TABLE providers ADD COLUMN maps_url TEXT;
ALTER TABLE providers ADD COLUMN does_interior BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN does_exterior BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN does_new_house BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN does_repainting BOOLEAN NOT NULL DEFAULT 0;
-- Coverage is not the business address. Palladam is accepted only if someone said so.
ALTER TABLE providers ADD COLUMN accepts_palladam BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN service_area_notes TEXT;
ALTER TABLE providers ADD COLUMN team_type TEXT
    CHECK (team_type IS NULL OR team_type IN ('Own team','Subcontractors','Both'));
ALTER TABLE providers ADD COLUMN accepting_projects BOOLEAN;      -- NULL = not asked yet
ALTER TABLE providers ADD COLUMN availability_notes TEXT;
ALTER TABLE providers ADD COLUMN min_project_value INTEGER
    CHECK (min_project_value IS NULL OR min_project_value >= 0);
ALTER TABLE providers ADD COLUMN max_project_value INTEGER
    CHECK (max_project_value IS NULL OR max_project_value >= 0);
ALTER TABLE providers ADD COLUMN follow_up_on DATE;
ALTER TABLE providers ADD COLUMN rejection_reason TEXT;

ALTER TABLE providers ADD COLUMN onboarding_status TEXT NOT NULL DEFAULT 'Prospect'
    CHECK (onboarding_status IN ('Prospect','Contacted','Interested','Verification Pending',
                                 'Verified','Terms Agreed','Approved','Rejected'));
ALTER TABLE providers ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'Not Started'
    CHECK (verification_status IN ('Not Started','In Progress','Verified'));
ALTER TABLE providers ADD COLUMN verified_by INTEGER REFERENCES admin_users (id);
ALTER TABLE providers ADD COLUMN verified_at DATETIME;
ALTER TABLE providers ADD COLUMN verification_notes TEXT;
ALTER TABLE providers ADD COLUMN terms_status TEXT NOT NULL DEFAULT 'Not Presented'
    CHECK (terms_status IN ('Not Presented','Presented','Accepted','Declined'));
ALTER TABLE providers ADD COLUMN terms_accepted_at DATETIME;

-- Existing providers carry over what was actually recorded. Nothing becomes Verified or
-- Terms Accepted by migration: a provider who was Approved under the old single-field rule
-- is put back to Verification Pending and must be verified and have terms recorded.
UPDATE providers SET onboarding_status = CASE agreement_state
    WHEN 'Not Contacted' THEN 'Prospect'
    WHEN 'Contacted' THEN 'Contacted'
    WHEN 'Interested' THEN 'Interested'
    WHEN 'Approved' THEN 'Verification Pending'
    WHEN 'Declined' THEN 'Rejected'
    ELSE 'Prospect' END;

CREATE TABLE provider_localities (
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    locality TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (provider_id, locality)
);
CREATE INDEX ix_provider_localities ON provider_localities (locality);

-- One row per checklist item per provider. A ticked item needs written evidence.
CREATE TABLE provider_checks (
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    item TEXT NOT NULL CHECK (item IN ('identity','phone','house_painting','capabilities',
                                       'palladam','accepting','contact_person')),
    done BOOLEAN NOT NULL,
    evidence TEXT,
    checked_by INTEGER NOT NULL REFERENCES admin_users (id),
    checked_at DATETIME NOT NULL,
    PRIMARY KEY (provider_id, item),
    CHECK (done = 0 OR coalesce(length(trim(evidence)), 0) >= 5)
);

-- Commercial agreement records. Append-only: a change is a new row.
CREATE TABLE provider_agreements (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    action TEXT NOT NULL CHECK (action IN ('Presented','Accepted','Declined')),
    terms_version TEXT NOT NULL,
    pricing_model TEXT NOT NULL,
    free_leads INTEGER NOT NULL CHECK (free_leads >= 0),
    price_rupees INTEGER NOT NULL CHECK (price_rupees >= 0),
    payment_method TEXT NOT NULL,
    dispute_policy TEXT NOT NULL,
    agreed_at DATETIME,
    evidence TEXT,
    notes TEXT,
    recorded_by INTEGER NOT NULL REFERENCES admin_users (id),
    recorded_at DATETIME NOT NULL,
    CHECK (action != 'Accepted' OR (agreed_at IS NOT NULL AND coalesce(length(trim(evidence)), 0) >= 10))
);
CREATE INDEX ix_provider_agreements ON provider_agreements (provider_id, id);

-- Everything that changes about a provider, in one timeline. Append-only.
CREATE TABLE provider_events (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_provider_events ON provider_events (provider_id, id);

CREATE TRIGGER agreements_no_update BEFORE UPDATE ON provider_agreements
BEGIN SELECT RAISE(ABORT, 'agreement records are append-only'); END;
CREATE TRIGGER agreements_no_delete BEFORE DELETE ON provider_agreements
BEGIN SELECT RAISE(ABORT, 'agreement records are append-only'); END;
CREATE TRIGGER events_no_update BEFORE UPDATE ON provider_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON provider_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;

-- The database itself refuses an onboarding status its facts do not support, however the
-- row is written: no Verified/Terms Agreed/Approved without the matching verification
-- and accepted terms, and no "Verified" without all seven checklist items done.
CREATE TRIGGER providers_status_facts_insert BEFORE INSERT ON providers
WHEN (NEW.onboarding_status IN ('Verified','Terms Agreed','Approved') AND NEW.verification_status != 'Verified')
  OR (NEW.onboarding_status IN ('Terms Agreed','Approved') AND NEW.terms_status != 'Accepted')
BEGIN SELECT RAISE(ABORT, 'onboarding status needs its verification and accepted terms'); END;
CREATE TRIGGER providers_status_facts_update
BEFORE UPDATE OF onboarding_status, verification_status, terms_status ON providers
WHEN (NEW.onboarding_status IN ('Verified','Terms Agreed','Approved') AND NEW.verification_status != 'Verified')
  OR (NEW.onboarding_status IN ('Terms Agreed','Approved') AND NEW.terms_status != 'Accepted')
BEGIN SELECT RAISE(ABORT, 'onboarding status needs its verification and accepted terms'); END;
CREATE TRIGGER providers_verified_needs_checks BEFORE UPDATE OF verification_status ON providers
WHEN NEW.verification_status = 'Verified' AND
     (SELECT count(*) FROM provider_checks WHERE provider_id = NEW.id AND done = 1) < 7
BEGIN SELECT RAISE(ABORT, 'verification needs all seven checklist items'); END;

-- Only an Approved provider can be given a new active assignment (Rejected, unverified and
-- still-onboarding providers cannot receive leads).
CREATE TRIGGER assignment_provider_approved BEFORE INSERT ON enquiry_assignments
WHEN NEW.status = 'Active'
 AND (SELECT onboarding_status FROM providers WHERE id = NEW.provider_id) != 'Approved'
BEGIN SELECT RAISE(ABORT, 'provider is not approved'); END;

CREATE INDEX ix_providers_onboarding ON providers (onboarding_status);
CREATE INDEX ix_providers_verification ON providers (verification_status);
CREATE INDEX ix_providers_terms ON providers (terms_status);
CREATE INDEX ix_providers_follow_up ON providers (follow_up_on);
