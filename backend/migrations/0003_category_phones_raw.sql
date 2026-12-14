-- Business category, multiple phone numbers, and the record exactly as captured.
ALTER TABLE businesses ADD COLUMN category VARCHAR(120);
ALTER TABLE session_businesses ADD COLUMN raw_record TEXT;
CREATE TABLE business_phones (
    business_id INTEGER NOT NULL,
    number VARCHAR(40) NOT NULL,
    phone_raw VARCHAR(40) NOT NULL,
    phone_key VARCHAR(15),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (business_id, number),
    FOREIGN KEY(business_id) REFERENCES businesses (id)
);
CREATE INDEX ix_business_phones_phone_key ON business_phones (phone_key);
INSERT INTO business_phones
    SELECT id, COALESCE(phone_key, phone_raw), phone_raw, phone_key, created_at, updated_at
    FROM businesses WHERE phone_raw IS NOT NULL;
