-- Initial schema.

CREATE TABLE businesses (
    id INTEGER NOT NULL, 
    place_id VARCHAR(200), 
    feature_id VARCHAR(100), 
    name VARCHAR(250) NOT NULL, 
    name_key VARCHAR(250) NOT NULL, 
    phone_raw VARCHAR(40), 
    phone_key VARCHAR(15), 
    website TEXT, 
    address TEXT, 
    address_key TEXT, 
    maps_url TEXT NOT NULL, 
    rating FLOAT, 
    review_count INTEGER, 
    latitude FLOAT, 
    longitude FLOAT, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (place_id), 
    UNIQUE (feature_id)
);

CREATE INDEX ix_businesses_maps_url ON businesses (maps_url);

CREATE INDEX ix_businesses_name_key ON businesses (name_key);

CREATE INDEX ix_businesses_phone_key ON businesses (phone_key);

CREATE TABLE districts (
    id INTEGER NOT NULL, 
    state VARCHAR(80) NOT NULL, 
    name VARCHAR(80) COLLATE "NOCASE" NOT NULL, 
    active BOOLEAN NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (state, name)
);

CREATE TABLE services (
    id INTEGER NOT NULL, 
    name VARCHAR(120) COLLATE "NOCASE" NOT NULL, 
    active BOOLEAN NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (name)
);

CREATE TABLE campaigns (
    id INTEGER NOT NULL, 
    district_id INTEGER NOT NULL, 
    service_id INTEGER NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (district_id, service_id), 
    FOREIGN KEY(district_id) REFERENCES districts (id), 
    FOREIGN KEY(service_id) REFERENCES services (id)
);

CREATE INDEX ix_campaigns_service_id ON campaigns (service_id);

CREATE TABLE locations (
    id INTEGER NOT NULL, 
    district_id INTEGER NOT NULL, 
    name VARCHAR(120) COLLATE "NOCASE" NOT NULL, 
    active BOOLEAN NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (district_id, name), 
    FOREIGN KEY(district_id) REFERENCES districts (id)
);

CREATE INDEX ix_locations_district_id ON locations (district_id);

CREATE TABLE service_search_phrases (
    id INTEGER NOT NULL, 
    service_id INTEGER NOT NULL, 
    phrase VARCHAR(150) COLLATE "NOCASE" NOT NULL, 
    active BOOLEAN NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (service_id, phrase), 
    FOREIGN KEY(service_id) REFERENCES services (id)
);

CREATE INDEX ix_service_search_phrases_service_id ON service_search_phrases (service_id);

CREATE TABLE capture_sessions (
    id VARCHAR(36) NOT NULL, 
    campaign_id INTEGER NOT NULL, 
    location_id INTEGER NOT NULL, 
    search_phrase_id INTEGER NOT NULL, 
    search_query TEXT NOT NULL, 
    maps_url TEXT NOT NULL, 
    token_hash VARCHAR(64) NOT NULL, 
    status VARCHAR(12) NOT NULL, 
    reached_end BOOLEAN NOT NULL, 
    completed_at DATETIME, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    CHECK (status IN ('capturing','completed','incomplete')), 
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id), 
    FOREIGN KEY(location_id) REFERENCES locations (id), 
    FOREIGN KEY(search_phrase_id) REFERENCES service_search_phrases (id)
);

CREATE INDEX ix_capture_sessions_campaign_id ON capture_sessions (campaign_id);

CREATE INDEX ix_capture_sessions_location_id ON capture_sessions (location_id);

CREATE TABLE leads (
    id INTEGER NOT NULL, 
    business_id INTEGER NOT NULL, 
    service_id INTEGER NOT NULL, 
    first_session_id VARCHAR(36) NOT NULL, 
    status VARCHAR(10) NOT NULL, 
    notes TEXT, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (business_id, service_id), 
    CHECK (status IN ('New','Verified','Qualified','Rejected')), 
    FOREIGN KEY(business_id) REFERENCES businesses (id), 
    FOREIGN KEY(service_id) REFERENCES services (id), 
    FOREIGN KEY(first_session_id) REFERENCES capture_sessions (id)
);

CREATE INDEX ix_leads_first_session_id ON leads (first_session_id);

CREATE INDEX ix_leads_service_id ON leads (service_id);

CREATE INDEX ix_leads_status ON leads (status);

CREATE TABLE session_businesses (
    session_id VARCHAR(36) NOT NULL, 
    business_id INTEGER NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (session_id, business_id), 
    FOREIGN KEY(session_id) REFERENCES capture_sessions (id), 
    FOREIGN KEY(business_id) REFERENCES businesses (id)
);

CREATE INDEX ix_session_businesses_business_id ON session_businesses (business_id);

CREATE TABLE upload_batches (
    session_id VARCHAR(36) NOT NULL, 
    idempotency_key VARCHAR(80) NOT NULL, 
    payload_hash VARCHAR(64) NOT NULL, 
    receipt TEXT NOT NULL, 
    created_at DATETIME NOT NULL, 
    updated_at DATETIME NOT NULL, 
    PRIMARY KEY (session_id, idempotency_key), 
    FOREIGN KEY(session_id) REFERENCES capture_sessions (id)
);
