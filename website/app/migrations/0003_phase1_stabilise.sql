-- Phase 1 stabilisation. Adds only; no rows are deleted and no existing values are rewritten,
-- except the new is_active flag, which is derived from a legacy 'Inactive' agreement state.

-- 1. Provider "active" is its own fact, separate from the agreement state.
ALTER TABLE providers ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1;
UPDATE providers SET is_active = 0 WHERE agreement_state = 'Inactive';

CREATE TABLE provider_activity_history (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    previous_active BOOLEAN NOT NULL,
    new_active BOOLEAN NOT NULL,
    reason TEXT,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    changed_at DATETIME NOT NULL
);
CREATE INDEX ix_activity_history ON provider_activity_history (provider_id, id);
CREATE TRIGGER activity_history_no_update BEFORE UPDATE ON provider_activity_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER activity_history_no_delete BEFORE DELETE ON provider_activity_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;

-- 2. Provider data: the database refuses a blank name or a malformed mobile number, however
-- the row is written. (Rebuilding the table to add CHECKs would risk existing rows.)
CREATE TRIGGER providers_valid_insert BEFORE INSERT ON providers
WHEN length(trim(NEW.name)) < 2
  OR NEW.mobile_number NOT GLOB '+91[6-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
BEGIN SELECT RAISE(ABORT, 'provider needs a name and a +91 mobile number'); END;
CREATE TRIGGER providers_valid_update BEFORE UPDATE OF name, mobile_number ON providers
WHEN length(trim(NEW.name)) < 2
  OR NEW.mobile_number NOT GLOB '+91[6-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
BEGIN SELECT RAISE(ABORT, 'provider needs a name and a +91 mobile number'); END;

-- 3. An enquiry that is Rejected, Closed or Completed cannot get a new active assignment,
-- and an inactive provider cannot be assigned. (The one-active-assignment unique index is in 0002.)
CREATE TRIGGER assignment_enquiry_open BEFORE INSERT ON enquiry_assignments
WHEN NEW.status = 'Active' AND EXISTS (
    SELECT 1 FROM enquiry_workflow WHERE enquiry_id = NEW.enquiry_id
      AND status IN ('Rejected', 'Closed', 'Completed'))
BEGIN SELECT RAISE(ABORT, 'enquiry is closed to new assignments'); END;
CREATE TRIGGER assignment_provider_active BEFORE INSERT ON enquiry_assignments
WHEN NEW.status = 'Active' AND (SELECT is_active FROM providers WHERE id = NEW.provider_id) = 0
BEGIN SELECT RAISE(ABORT, 'provider is inactive'); END;

-- 4. Duplicate-enquiry lookups: same mobile and service, recently submitted.
CREATE INDEX ix_enquiries_duplicate ON customer_enquiries
    (mobile_number, service_category, submitted_at);
