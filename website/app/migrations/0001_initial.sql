-- Customer enquiries. Entirely separate from the TnScrap business database.
CREATE TABLE customer_enquiries (
    id INTEGER PRIMARY KEY,
    reference_number TEXT UNIQUE,
    submission_token TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','submitted')),
    full_name TEXT NOT NULL,
    mobile_number TEXT NOT NULL,
    district TEXT NOT NULL,
    location TEXT NOT NULL,
    location_is_other BOOLEAN NOT NULL DEFAULT 0,
    area TEXT NOT NULL,
    pincode TEXT NOT NULL,
    service_category TEXT NOT NULL CHECK (service_category IN ('painting','plumbing')),
    work_type TEXT NOT NULL,
    description TEXT NOT NULL,
    preferred_date TEXT NOT NULL,
    property_type TEXT NOT NULL CHECK (property_type IN ('house','apartment','commercial')),
    language TEXT NOT NULL CHECK (language IN ('en','ta')),
    campaign_source TEXT,
    campaign_medium TEXT,
    campaign_name TEXT,
    campaign_content TEXT,
    fbclid TEXT,
    submitted_at DATETIME,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    CHECK (status = 'draft' OR (reference_number IS NOT NULL AND submitted_at IS NOT NULL))
);
CREATE INDEX ix_enquiries_status_created ON customer_enquiries (status, created_at);

CREATE TABLE enquiry_images (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL REFERENCES customer_enquiries (id) ON DELETE CASCADE,
    random_filename TEXT NOT NULL UNIQUE,
    original_filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_enquiry_images_enquiry ON enquiry_images (enquiry_id);

CREATE TABLE enquiry_otp_verifications (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER REFERENCES customer_enquiries (id) ON DELETE SET NULL,
    mobile_number TEXT NOT NULL,
    ip_hash TEXT NOT NULL,
    hashed_code TEXT NOT NULL,
    expires_at DATETIME NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    verified_at DATETIME,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_otp_mobile ON enquiry_otp_verifications (mobile_number, created_at);
CREATE INDEX ix_otp_ip ON enquiry_otp_verifications (ip_hash, created_at);
CREATE INDEX ix_otp_created ON enquiry_otp_verifications (created_at);
CREATE INDEX ix_otp_enquiry ON enquiry_otp_verifications (enquiry_id);

CREATE TABLE enquiry_consents (
    id INTEGER PRIMARY KEY,
    enquiry_id INTEGER NOT NULL UNIQUE REFERENCES customer_enquiries (id) ON DELETE CASCADE,
    consent_text TEXT NOT NULL,
    consent_version TEXT NOT NULL,
    language TEXT NOT NULL,
    consent_timestamp DATETIME NOT NULL
);

-- Per-IP limit on saving drafts (and their uploads). IPs are stored hashed.
CREATE TABLE rate_events (
    id INTEGER PRIMARY KEY,
    key_hash TEXT NOT NULL,
    created_at DATETIME NOT NULL
);
CREATE INDEX ix_rate_events ON rate_events (key_hash, created_at);
