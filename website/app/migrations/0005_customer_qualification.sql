-- Phase 3: customer enquiry verification and qualification.
-- Existing enquiries, consents, assignments and history are preserved. The status table is
-- rebuilt only to allow two more statuses ('Unable to Reach', 'On Hold'); its rows are copied.

-- 1. Facts recorded when the customer submits. Old rows get the OTP time from the verification
-- record where one still exists; otherwise it stays empty and is never guessed.
ALTER TABLE customer_enquiries ADD COLUMN otp_verified_at DATETIME;
ALTER TABLE customer_enquiries ADD COLUMN confirmed_new_job BOOLEAN NOT NULL DEFAULT 0;
UPDATE customer_enquiries SET otp_verified_at = (
    SELECT max(v.verified_at) FROM enquiry_otp_verifications v
    WHERE v.enquiry_id = customer_enquiries.id AND v.mobile_number = customer_enquiries.mobile_number
      AND v.verified_at IS NOT NULL)
WHERE status = 'submitted';
ALTER TABLE enquiry_consents ADD COLUMN source TEXT NOT NULL DEFAULT 'website_form';
-- A recorded consent is never edited: the wording, version and time are evidence.
CREATE TRIGGER consent_no_update BEFORE UPDATE ON enquiry_consents
BEGIN SELECT RAISE(ABORT, 'a recorded consent cannot be changed'); END;

-- 2. Workflow status table: two new statuses, a reason, a follow-up date, who qualified.
DROP TRIGGER assignment_enquiry_open;
DROP INDEX ix_workflow_status;
ALTER TABLE enquiry_workflow RENAME TO enquiry_workflow_old;
CREATE TABLE enquiry_workflow (
    enquiry_id INTEGER PRIMARY KEY REFERENCES customer_enquiries (id),
    status TEXT NOT NULL CHECK (status IN ('New','Contacted','Qualified','Assigned','In Progress',
        'Completed','Closed','Rejected','Unable to Reach','On Hold')),
    reason TEXT,
    follow_up_on DATE,
    qualified_by INTEGER REFERENCES admin_users (id),
    qualified_at DATETIME,
    updated_at DATETIME NOT NULL
);
INSERT INTO enquiry_workflow (enquiry_id, status, updated_at)
    SELECT enquiry_id, status, updated_at FROM enquiry_workflow_old;
DROP TABLE enquiry_workflow_old;
CREATE INDEX ix_workflow_status ON enquiry_workflow (status);
CREATE INDEX ix_workflow_follow_up ON enquiry_workflow (follow_up_on);

-- 3. Checklist (the five items a person confirms; OTP and consent are read from records).
CREATE TABLE enquiry_checks (
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    item TEXT NOT NULL CHECK (item IN ('genuine','service','location','project','willing')),
    done BOOLEAN NOT NULL,
    evidence TEXT,
    checked_by INTEGER NOT NULL REFERENCES admin_users (id),
    checked_at DATETIME NOT NULL,
    PRIMARY KEY (enquiry_id, item),
    CHECK (done = 0 OR coalesce(length(trim(evidence)), 0) >= 5)
);

CREATE TABLE enquiry_project (
    enquiry_id INTEGER PRIMARY KEY REFERENCES customer_enquiries (id),
    painting_type TEXT CHECK (painting_type IS NULL OR painting_type IN ('Interior','Exterior','Both')),
    property_type TEXT CHECK (property_type IS NULL OR property_type IN ('house','apartment','commercial')),
    work_kind TEXT CHECK (work_kind IS NULL OR work_kind IN ('New painting','Repainting')),
    approx_size_sqft INTEGER CHECK (approx_size_sqft IS NULL OR approx_size_sqft > 0),
    rooms INTEGER CHECK (rooms IS NULL OR rooms > 0),
    floors INTEGER CHECK (floors IS NULL OR floors > 0),
    expected_start DATE,
    confirmed_locality TEXT,
    confirmed_pincode TEXT,
    additional_requirements TEXT,
    reviewed_by INTEGER REFERENCES admin_users (id),
    reviewed_at DATETIME,
    updated_at DATETIME NOT NULL
);

-- 4. Contact attempts, duplicate reviews, consent withdrawals, history. All append-only.
CREATE TABLE enquiry_contacts (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    attempted_at DATETIME NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('Phone call','WhatsApp message','SMS','Other')),
    outcome TEXT NOT NULL CHECK (outcome IN ('Customer confirmed requirement','Customer not interested',
        'Customer requested callback','Customer unavailable','Invalid number','Customer cancelled requirement')),
    notes TEXT,
    next_follow_up_on DATE,
    recorded_by INTEGER NOT NULL REFERENCES admin_users (id),
    recorded_at DATETIME NOT NULL
);
CREATE INDEX ix_enquiry_contacts ON enquiry_contacts (enquiry_id, id);

CREATE TABLE enquiry_duplicate_reviews (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    duplicate_of_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    decision TEXT NOT NULL CHECK (decision IN ('Different job','Same job')),
    reason TEXT NOT NULL CHECK (length(trim(reason)) >= 10),
    reviewed_by INTEGER NOT NULL REFERENCES admin_users (id),
    reviewed_at DATETIME NOT NULL
);
CREATE INDEX ix_duplicate_reviews ON enquiry_duplicate_reviews (enquiry_id, duplicate_of_id, id);

-- Admins can record that a customer withdrew consent; nobody can record consent for a customer.
CREATE TABLE enquiry_consent_events (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    consent_id INTEGER NOT NULL REFERENCES enquiry_consents (id),
    event TEXT NOT NULL CHECK (event IN ('Withdrawn')),
    reason TEXT NOT NULL CHECK (length(trim(reason)) >= 10),
    recorded_by INTEGER NOT NULL REFERENCES admin_users (id),
    recorded_at DATETIME NOT NULL
);
CREATE INDEX ix_consent_events ON enquiry_consent_events (enquiry_id);

CREATE TABLE enquiry_events (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    previous_value TEXT,
    new_value TEXT,
    reason TEXT,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_enquiry_events ON enquiry_events (enquiry_id, id);

CREATE TRIGGER contacts_no_update BEFORE UPDATE ON enquiry_contacts
BEGIN SELECT RAISE(ABORT, 'contact history is append-only'); END;
CREATE TRIGGER contacts_no_delete BEFORE DELETE ON enquiry_contacts
BEGIN SELECT RAISE(ABORT, 'contact history is append-only'); END;
CREATE TRIGGER duplicate_reviews_no_update BEFORE UPDATE ON enquiry_duplicate_reviews
BEGIN SELECT RAISE(ABORT, 'duplicate reviews are append-only'); END;
CREATE TRIGGER duplicate_reviews_no_delete BEFORE DELETE ON enquiry_duplicate_reviews
BEGIN SELECT RAISE(ABORT, 'duplicate reviews are append-only'); END;
CREATE TRIGGER consent_events_no_update BEFORE UPDATE ON enquiry_consent_events
BEGIN SELECT RAISE(ABORT, 'consent history is append-only'); END;
CREATE TRIGGER consent_events_no_delete BEFORE DELETE ON enquiry_consent_events
BEGIN SELECT RAISE(ABORT, 'consent history is append-only'); END;
CREATE TRIGGER enquiry_events_no_update BEFORE UPDATE ON enquiry_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER enquiry_events_no_delete BEFORE DELETE ON enquiry_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;

-- 5. Other submissions that look like the same job: same mobile, service and district, same PIN
-- or locality, within 24 hours before, and still open. (The rule the website applies at submit.)
CREATE VIEW enquiry_possible_duplicates AS
SELECT e.id AS enquiry_id, o.id AS earlier_id
FROM customer_enquiries e
JOIN customer_enquiries o
  ON o.id != e.id AND o.status = 'submitted' AND e.status = 'submitted'
 AND o.mobile_number = e.mobile_number AND o.service_category = e.service_category
 AND o.district = e.district AND (o.pincode = e.pincode OR lower(o.location) = lower(e.location))
 AND (o.submitted_at < e.submitted_at OR (o.submitted_at = e.submitted_at AND o.id < e.id))
 AND julianday(o.submitted_at) > julianday(e.submitted_at) - 1.0
LEFT JOIN enquiry_workflow w ON w.enquiry_id = o.id
WHERE coalesce(w.status, 'New') NOT IN ('Rejected', 'Closed');

-- 6. The database refuses "Qualified" unless every rule holds, however the row is written.
CREATE TRIGGER workflow_qualified_insert BEFORE INSERT ON enquiry_workflow
WHEN NEW.status = 'Qualified' AND (
  (SELECT otp_verified_at FROM customer_enquiries WHERE id = NEW.enquiry_id) IS NULL
  OR (SELECT count(*) FROM enquiry_checks WHERE enquiry_id = NEW.enquiry_id AND done = 1) < 5
  OR NOT EXISTS (SELECT 1 FROM enquiry_consents c WHERE c.enquiry_id = NEW.enquiry_id
                 AND c.consent_text NOT LIKE '%YOUR BRAND NAME%' AND c.consent_text NOT LIKE '%{%')
  OR EXISTS (SELECT 1 FROM enquiry_consent_events WHERE enquiry_id = NEW.enquiry_id AND event = 'Withdrawn')
  OR NOT EXISTS (SELECT 1 FROM enquiry_project WHERE enquiry_id = NEW.enquiry_id
                 AND painting_type IS NOT NULL AND work_kind IS NOT NULL AND reviewed_at IS NOT NULL)
  OR coalesce((SELECT outcome FROM enquiry_contacts WHERE enquiry_id = NEW.enquiry_id
               AND outcome IN ('Customer confirmed requirement', 'Customer not interested',
                               'Customer cancelled requirement')
               ORDER BY id DESC LIMIT 1), '') != 'Customer confirmed requirement'
  OR EXISTS (SELECT 1 FROM enquiry_possible_duplicates d WHERE d.enquiry_id = NEW.enquiry_id
             AND coalesce((SELECT decision FROM enquiry_duplicate_reviews r WHERE r.enquiry_id = d.enquiry_id
                           AND r.duplicate_of_id = d.earlier_id ORDER BY r.id DESC LIMIT 1), '') != 'Different job'))
BEGIN SELECT RAISE(ABORT, 'the enquiry does not meet the qualification rules'); END;
CREATE TRIGGER workflow_qualified_update BEFORE UPDATE OF status ON enquiry_workflow
WHEN NEW.status = 'Qualified' AND OLD.status != 'Qualified' AND (
  (SELECT otp_verified_at FROM customer_enquiries WHERE id = NEW.enquiry_id) IS NULL
  OR (SELECT count(*) FROM enquiry_checks WHERE enquiry_id = NEW.enquiry_id AND done = 1) < 5
  OR NOT EXISTS (SELECT 1 FROM enquiry_consents c WHERE c.enquiry_id = NEW.enquiry_id
                 AND c.consent_text NOT LIKE '%YOUR BRAND NAME%' AND c.consent_text NOT LIKE '%{%')
  OR EXISTS (SELECT 1 FROM enquiry_consent_events WHERE enquiry_id = NEW.enquiry_id AND event = 'Withdrawn')
  OR NOT EXISTS (SELECT 1 FROM enquiry_project WHERE enquiry_id = NEW.enquiry_id
                 AND painting_type IS NOT NULL AND work_kind IS NOT NULL AND reviewed_at IS NOT NULL)
  OR coalesce((SELECT outcome FROM enquiry_contacts WHERE enquiry_id = NEW.enquiry_id
               AND outcome IN ('Customer confirmed requirement', 'Customer not interested',
                               'Customer cancelled requirement')
               ORDER BY id DESC LIMIT 1), '') != 'Customer confirmed requirement'
  OR EXISTS (SELECT 1 FROM enquiry_possible_duplicates d WHERE d.enquiry_id = NEW.enquiry_id
             AND coalesce((SELECT decision FROM enquiry_duplicate_reviews r WHERE r.enquiry_id = d.enquiry_id
                           AND r.duplicate_of_id = d.earlier_id ORDER BY r.id DESC LIMIT 1), '') != 'Different job'))
BEGIN SELECT RAISE(ABORT, 'the enquiry does not meet the qualification rules'); END;

-- 7. Only a Qualified enquiry can be given to a provider (reassignment of one already given
-- stays possible). Rejected, Closed, Completed and unqualified enquiries are refused.
CREATE TRIGGER assignment_enquiry_open BEFORE INSERT ON enquiry_assignments
WHEN NEW.status = 'Active' AND coalesce(
    (SELECT status FROM enquiry_workflow WHERE enquiry_id = NEW.enquiry_id), 'New')
    NOT IN ('Qualified', 'Assigned', 'In Progress')
BEGIN SELECT RAISE(ABORT, 'only a qualified enquiry can be assigned'); END;

CREATE INDEX ix_enquiries_otp ON customer_enquiries (otp_verified_at);
