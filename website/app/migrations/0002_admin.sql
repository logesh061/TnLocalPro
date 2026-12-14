-- Private admin dashboard. Only adds tables; existing ones are not altered.
CREATE TABLE admin_users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    session_version INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);
CREATE TABLE admin_login_failures (
    id INTEGER PRIMARY KEY,
    username_key TEXT NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_login_failures ON admin_login_failures (created_at, username_key);

-- No row means the enquiry is New.
CREATE TABLE enquiry_workflow (
    enquiry_id INTEGER PRIMARY KEY REFERENCES customer_enquiries (id),
    status TEXT NOT NULL CHECK (status IN
        ('New','Contacted','Qualified','Assigned','In Progress','Completed','Closed','Rejected')),
    updated_at DATETIME NOT NULL
);
CREATE INDEX ix_workflow_status ON enquiry_workflow (status);

CREATE TABLE enquiry_status_history (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    previous_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    changed_at DATETIME NOT NULL
);
CREATE INDEX ix_status_history ON enquiry_status_history (enquiry_id, id);

CREATE TABLE enquiry_notes (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    body TEXT NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_notes ON enquiry_notes (enquiry_id, id);

CREATE TABLE providers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    mobile_number TEXT NOT NULL UNIQUE,
    district TEXT NOT NULL,
    locality TEXT,
    pincode TEXT,
    does_painting BOOLEAN NOT NULL DEFAULT 0,
    does_plumbing BOOLEAN NOT NULL DEFAULT 0,
    contact_status TEXT NOT NULL CHECK (contact_status IN ('Not tried','Reached','Not reachable')),
    agreement_state TEXT NOT NULL CHECK (agreement_state IN
        ('Not Contacted','Contacted','Interested','Approved','Declined','Inactive')),
    notes TEXT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CHECK (does_painting OR does_plumbing)
);

CREATE TABLE provider_agreement_history (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    previous_state TEXT,
    new_state TEXT NOT NULL,
    evidence TEXT,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    changed_at DATETIME NOT NULL
);

CREATE TABLE enquiry_assignments (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id),
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    consent_id INTEGER NOT NULL REFERENCES enquiry_consents (id),
    status TEXT NOT NULL CHECK (status IN ('Active','Replaced','Cancelled')),
    notes TEXT,
    assigned_by INTEGER NOT NULL REFERENCES admin_users (id),
    assigned_at DATETIME NOT NULL,
    ended_by INTEGER REFERENCES admin_users (id),
    ended_at DATETIME,
    end_reason TEXT
);
CREATE UNIQUE INDEX ux_one_active_assignment ON enquiry_assignments (enquiry_id)
    WHERE status = 'Active';
CREATE INDEX ix_assignments_provider ON enquiry_assignments (provider_id);

-- History is append-only.
CREATE TRIGGER status_history_no_update BEFORE UPDATE ON enquiry_status_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER status_history_no_delete BEFORE DELETE ON enquiry_status_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER agreement_history_no_update BEFORE UPDATE ON provider_agreement_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER agreement_history_no_delete BEFORE DELETE ON provider_agreement_history
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER assignment_no_delete BEFORE DELETE ON enquiry_assignments
BEGIN SELECT RAISE(ABORT, 'assignment history is kept'); END;
