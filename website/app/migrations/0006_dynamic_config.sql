-- Phase 3b: districts, localities, PIN codes and services become data, not code.
-- Public identifiers are text codes (unique, portable between computers); integer ids stay internal.

CREATE TABLE districts (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE CHECK (code GLOB '[A-Z][A-Z0-9]*' AND length(code) BETWEEN 2 AND 8),
    name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(name)) BETWEEN 2 AND 80),
    state TEXT NOT NULL DEFAULT 'Tamil Nadu' CHECK (length(trim(state)) >= 2),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE TABLE locations (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE CHECK (length(code) BETWEEN 4 AND 80),
    district_id INTEGER NOT NULL REFERENCES districts (id),
    name TEXT NOT NULL COLLATE NOCASE CHECK (length(trim(name)) BETWEEN 2 AND 120),
    kind TEXT NOT NULL DEFAULT 'locality' CHECK (kind IN ('city', 'town', 'locality')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    UNIQUE (district_id, name)
);
CREATE INDEX ix_locations_district ON locations (district_id, active);

CREATE TABLE location_pincodes (
    location_id INTEGER NOT NULL REFERENCES locations (id),
    pincode TEXT NOT NULL CHECK (pincode GLOB '[1-9][0-9][0-9][0-9][0-9][0-9]'),
    PRIMARY KEY (location_id, pincode)
);

CREATE TABLE services (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE CHECK (code GLOB '[a-z][a-z0-9_]*' AND length(code) BETWEEN 2 AND 40),
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 2 AND 80),
    active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE TABLE service_work_types (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services (id),
    code TEXT NOT NULL CHECK (code GLOB '[a-z][a-z0-9_]*' AND length(code) BETWEEN 2 AND 40),
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 2 AND 80),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    UNIQUE (service_id, code)
);

-- Enquiries keep their own copy of the district and place the customer chose (history never
-- changes). These ids only add a protected link to the configured record, when there is one.
ALTER TABLE customer_enquiries ADD COLUMN district_id INTEGER REFERENCES districts (id);
ALTER TABLE customer_enquiries ADD COLUMN location_id INTEGER REFERENCES locations (id);

-- The service column was limited to the two services of version 1. Services are data now, so the
-- list is replaced by a plain sanity check. SQLite cannot drop a CHECK with ALTER TABLE; the
-- documented way is editing the stored table definition (the data is not touched).
PRAGMA writable_schema = ON;
UPDATE sqlite_master
   SET sql = replace(sql, 'CHECK (service_category IN (''painting'',''plumbing''))',
                          'CHECK (length(trim(service_category)) >= 2)')
 WHERE type = 'table' AND name = 'customer_enquiries';
PRAGMA writable_schema = OFF;

-- Records in use are deactivated, never deleted.
CREATE TRIGGER districts_no_delete BEFORE DELETE ON districts
BEGIN SELECT RAISE(ABORT, 'districts are deactivated, not deleted'); END;
CREATE TRIGGER locations_no_delete BEFORE DELETE ON locations
WHEN EXISTS (SELECT 1 FROM customer_enquiries WHERE location_id = OLD.id)
  OR EXISTS (SELECT 1 FROM provider_localities WHERE locality = OLD.name)
BEGIN SELECT RAISE(ABORT, 'this location is used by enquiries or providers: deactivate it instead'); END;
CREATE TRIGGER locations_no_rename BEFORE UPDATE OF name ON locations
WHEN NEW.name != OLD.name AND EXISTS (SELECT 1 FROM provider_localities WHERE locality = OLD.name)
BEGIN SELECT RAISE(ABORT, 'providers list this location: add the new name and deactivate this one'); END;
CREATE TRIGGER services_no_delete BEFORE DELETE ON services
BEGIN SELECT RAISE(ABORT, 'services are deactivated, not deleted'); END;
CREATE TRIGGER work_types_no_delete BEFORE DELETE ON service_work_types
WHEN EXISTS (SELECT 1 FROM customer_enquiries e JOIN services s ON s.id = OLD.service_id
             WHERE e.service_category = s.code AND e.work_type = OLD.code)
BEGIN SELECT RAISE(ABORT, 'this work type is used by enquiries: deactivate it instead'); END;
CREATE TRIGGER locations_district_match BEFORE UPDATE OF district_id ON locations
WHEN NEW.district_id != OLD.district_id AND EXISTS (SELECT 1 FROM customer_enquiries WHERE location_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'a location used by enquiries cannot move to another district'); END;

-- Starting data: what the website offered before. Pilot coverage: all of Coimbatore, and only
-- Palladam in Tiruppur. Everything else is inactive until an admin switches it on.

INSERT INTO districts (code, name, state, active, created_at, updated_at) VALUES ('CBE', 'Coimbatore', 'Tamil Nadu', 1, datetime('now'), datetime('now'));
INSERT INTO locations (code, district_id, name, kind, active, created_at, updated_at) VALUES
('CBE-alanthurai', (SELECT id FROM districts WHERE code='CBE'), 'Alanthurai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-anaimalai', (SELECT id FROM districts WHERE code='CBE'), 'Anaimalai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-annur', (SELECT id FROM districts WHERE code='CBE'), 'Annur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-chettipalayam', (SELECT id FROM districts WHERE code='CBE'), 'Chettipalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-coimbatore', (SELECT id FROM districts WHERE code='CBE'), 'Coimbatore', 'city', 1, datetime('now'), datetime('now')),
('CBE-dhaliyur', (SELECT id FROM districts WHERE code='CBE'), 'Dhaliyur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-ettimadai', (SELECT id FROM districts WHERE code='CBE'), 'Ettimadai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-ganapathy', (SELECT id FROM districts WHERE code='CBE'), 'Ganapathy', 'locality', 1, datetime('now'), datetime('now')),
('CBE-gandhipuram', (SELECT id FROM districts WHERE code='CBE'), 'Gandhipuram', 'locality', 1, datetime('now'), datetime('now')),
('CBE-gudalur', (SELECT id FROM districts WHERE code='CBE'), 'Gudalur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-idikarai', (SELECT id FROM districts WHERE code='CBE'), 'Idikarai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-irugur', (SELECT id FROM districts WHERE code='CBE'), 'Irugur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kalapatti', (SELECT id FROM districts WHERE code='CBE'), 'Kalapatti', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kannampalayam', (SELECT id FROM districts WHERE code='CBE'), 'Kannampalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-karamadai', (SELECT id FROM districts WHERE code='CBE'), 'Karamadai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-karumathampatti', (SELECT id FROM districts WHERE code='CBE'), 'Karumathampatti', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kavundampalayam', (SELECT id FROM districts WHERE code='CBE'), 'Kavundampalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kinathukadavu', (SELECT id FROM districts WHERE code='CBE'), 'Kinathukadavu', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kottur', (SELECT id FROM districts WHERE code='CBE'), 'Kottur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kovilpalayam', (SELECT id FROM districts WHERE code='CBE'), 'Kovilpalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kuniyamuthur', (SELECT id FROM districts WHERE code='CBE'), 'Kuniyamuthur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-kurichi', (SELECT id FROM districts WHERE code='CBE'), 'Kurichi', 'locality', 1, datetime('now'), datetime('now')),
('CBE-madukkarai', (SELECT id FROM districts WHERE code='CBE'), 'Madukkarai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-mettupalayam', (SELECT id FROM districts WHERE code='CBE'), 'Mettupalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-negamam', (SELECT id FROM districts WHERE code='CBE'), 'Negamam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-ondipudur', (SELECT id FROM districts WHERE code='CBE'), 'Ondipudur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-othakalmandapam', (SELECT id FROM districts WHERE code='CBE'), 'Othakalmandapam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-pallapalayam', (SELECT id FROM districts WHERE code='CBE'), 'Pallapalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-peelamedu', (SELECT id FROM districts WHERE code='CBE'), 'Peelamedu', 'locality', 1, datetime('now'), datetime('now')),
('CBE-periyanaickenpalayam', (SELECT id FROM districts WHERE code='CBE'), 'Periyanaickenpalayam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-perur', (SELECT id FROM districts WHERE code='CBE'), 'Perur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-podanur', (SELECT id FROM districts WHERE code='CBE'), 'Podanur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-pollachi', (SELECT id FROM districts WHERE code='CBE'), 'Pollachi', 'locality', 1, datetime('now'), datetime('now')),
('CBE-pooluvapatti', (SELECT id FROM districts WHERE code='CBE'), 'Pooluvapatti', 'locality', 1, datetime('now'), datetime('now')),
('CBE-race-course', (SELECT id FROM districts WHERE code='CBE'), 'Race Course', 'locality', 1, datetime('now'), datetime('now')),
('CBE-ramanathapuram', (SELECT id FROM districts WHERE code='CBE'), 'Ramanathapuram', 'locality', 1, datetime('now'), datetime('now')),
('CBE-rs-puram', (SELECT id FROM districts WHERE code='CBE'), 'RS Puram', 'locality', 1, datetime('now'), datetime('now')),
('CBE-saibaba-colony', (SELECT id FROM districts WHERE code='CBE'), 'Saibaba Colony', 'locality', 1, datetime('now'), datetime('now')),
('CBE-samathur', (SELECT id FROM districts WHERE code='CBE'), 'Samathur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-saravanampatti', (SELECT id FROM districts WHERE code='CBE'), 'Saravanampatti', 'locality', 1, datetime('now'), datetime('now')),
('CBE-sarcarsamakulam', (SELECT id FROM districts WHERE code='CBE'), 'Sarcarsamakulam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-singanallur', (SELECT id FROM districts WHERE code='CBE'), 'Singanallur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-sirumugai', (SELECT id FROM districts WHERE code='CBE'), 'Sirumugai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-somanur', (SELECT id FROM districts WHERE code='CBE'), 'Somanur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-sulur', (SELECT id FROM districts WHERE code='CBE'), 'Sulur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-sundarapuram', (SELECT id FROM districts WHERE code='CBE'), 'Sundarapuram', 'locality', 1, datetime('now'), datetime('now')),
('CBE-thondamuthur', (SELECT id FROM districts WHERE code='CBE'), 'Thondamuthur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-thudiyalur', (SELECT id FROM districts WHERE code='CBE'), 'Thudiyalur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-town-hall', (SELECT id FROM districts WHERE code='CBE'), 'Town Hall', 'locality', 1, datetime('now'), datetime('now')),
('CBE-ukkadam', (SELECT id FROM districts WHERE code='CBE'), 'Ukkadam', 'locality', 1, datetime('now'), datetime('now')),
('CBE-vadavalli', (SELECT id FROM districts WHERE code='CBE'), 'Vadavalli', 'locality', 1, datetime('now'), datetime('now')),
('CBE-valparai', (SELECT id FROM districts WHERE code='CBE'), 'Valparai', 'locality', 1, datetime('now'), datetime('now')),
('CBE-vedapatti', (SELECT id FROM districts WHERE code='CBE'), 'Vedapatti', 'locality', 1, datetime('now'), datetime('now')),
('CBE-vellalore', (SELECT id FROM districts WHERE code='CBE'), 'Vellalore', 'locality', 1, datetime('now'), datetime('now')),
('CBE-vettaikaranpudur', (SELECT id FROM districts WHERE code='CBE'), 'Vettaikaranpudur', 'locality', 1, datetime('now'), datetime('now')),
('CBE-zamin-uthukuli', (SELECT id FROM districts WHERE code='CBE'), 'Zamin Uthukuli', 'locality', 1, datetime('now'), datetime('now'));
INSERT INTO districts (code, name, state, active, created_at, updated_at) VALUES ('TPR', 'Tiruppur', 'Tamil Nadu', 1, datetime('now'), datetime('now'));
INSERT INTO locations (code, district_id, name, kind, active, created_at, updated_at) VALUES
('TPR-andipalayam', (SELECT id FROM districts WHERE code='TPR'), 'Andipalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-anupparpalayam', (SELECT id FROM districts WHERE code='TPR'), 'Anupparpalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-avinashi', (SELECT id FROM districts WHERE code='TPR'), 'Avinashi', 'locality', 0, datetime('now'), datetime('now')),
('TPR-chinnakkampalayam', (SELECT id FROM districts WHERE code='TPR'), 'Chinnakkampalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-dhali', (SELECT id FROM districts WHERE code='TPR'), 'Dhali', 'locality', 0, datetime('now'), datetime('now')),
('TPR-dharapuram', (SELECT id FROM districts WHERE code='TPR'), 'Dharapuram', 'locality', 0, datetime('now'), datetime('now')),
('TPR-gudimangalam', (SELECT id FROM districts WHERE code='TPR'), 'Gudimangalam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-iduvampalayam', (SELECT id FROM districts WHERE code='TPR'), 'Iduvampalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-kangeyam', (SELECT id FROM districts WHERE code='TPR'), 'Kangeyam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-kaniyur', (SELECT id FROM districts WHERE code='TPR'), 'Kaniyur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-komaralingam', (SELECT id FROM districts WHERE code='TPR'), 'Komaralingam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-kundadam', (SELECT id FROM districts WHERE code='TPR'), 'Kundadam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-kunnathur', (SELECT id FROM districts WHERE code='TPR'), 'Kunnathur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-madathukulam', (SELECT id FROM districts WHERE code='TPR'), 'Madathukulam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-mangalam', (SELECT id FROM districts WHERE code='TPR'), 'Mangalam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-mannarai', (SELECT id FROM districts WHERE code='TPR'), 'Mannarai', 'locality', 0, datetime('now'), datetime('now')),
('TPR-mulanur', (SELECT id FROM districts WHERE code='TPR'), 'Mulanur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-muruganpalayam', (SELECT id FROM districts WHERE code='TPR'), 'Muruganpalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-muthanampalayam', (SELECT id FROM districts WHERE code='TPR'), 'Muthanampalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-nallur', (SELECT id FROM districts WHERE code='TPR'), 'Nallur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-palladam', (SELECT id FROM districts WHERE code='TPR'), 'Palladam', 'locality', 1, datetime('now'), datetime('now')),
('TPR-perumanallur', (SELECT id FROM districts WHERE code='TPR'), 'Perumanallur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-pongalur', (SELECT id FROM districts WHERE code='TPR'), 'Pongalur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-sevur', (SELECT id FROM districts WHERE code='TPR'), 'Sevur', 'locality', 0, datetime('now'), datetime('now')),
('TPR-thirumuruganpoondi', (SELECT id FROM districts WHERE code='TPR'), 'Thirumuruganpoondi', 'locality', 0, datetime('now'), datetime('now')),
('TPR-tiruppur', (SELECT id FROM districts WHERE code='TPR'), 'Tiruppur', 'city', 0, datetime('now'), datetime('now')),
('TPR-udumalpet', (SELECT id FROM districts WHERE code='TPR'), 'Udumalpet', 'locality', 0, datetime('now'), datetime('now')),
('TPR-uthukuli', (SELECT id FROM districts WHERE code='TPR'), 'Uthukuli', 'locality', 0, datetime('now'), datetime('now')),
('TPR-veerapandi', (SELECT id FROM districts WHERE code='TPR'), 'Veerapandi', 'locality', 0, datetime('now'), datetime('now')),
('TPR-velampalayam', (SELECT id FROM districts WHERE code='TPR'), 'Velampalayam', 'locality', 0, datetime('now'), datetime('now')),
('TPR-vellakoil', (SELECT id FROM districts WHERE code='TPR'), 'Vellakoil', 'locality', 0, datetime('now'), datetime('now'));
INSERT INTO services (code, name, active, created_at, updated_at) VALUES ('painting', 'House Painting', 1, datetime('now'), datetime('now'));
INSERT INTO service_work_types (service_id, code, name, active) VALUES
((SELECT id FROM services WHERE code='painting'), 'interior', 'Interior', 1),
((SELECT id FROM services WHERE code='painting'), 'exterior', 'Exterior', 1),
((SELECT id FROM services WHERE code='painting'), 'repainting', 'Repainting', 1),
((SELECT id FROM services WHERE code='painting'), 'texture', 'Texture', 1),
((SELECT id FROM services WHERE code='painting'), 'waterproofing', 'Waterproofing', 1),
((SELECT id FROM services WHERE code='painting'), 'wood_metal', 'Wood metal', 1),
((SELECT id FROM services WHERE code='painting'), 'commercial_painting', 'Commercial painting', 1),
((SELECT id FROM services WHERE code='painting'), 'painting_other', 'Painting other', 1);
INSERT INTO services (code, name, active, created_at, updated_at) VALUES ('plumbing', 'Plumbing', 0, datetime('now'), datetime('now'));
INSERT INTO service_work_types (service_id, code, name, active) VALUES
((SELECT id FROM services WHERE code='plumbing'), 'leak', 'Leak', 1),
((SELECT id FROM services WHERE code='plumbing'), 'fixtures', 'Fixtures', 1),
((SELECT id FROM services WHERE code='plumbing'), 'bathroom', 'Bathroom', 1),
((SELECT id FROM services WHERE code='plumbing'), 'kitchen', 'Kitchen', 1),
((SELECT id FROM services WHERE code='plumbing'), 'blockage', 'Blockage', 1),
((SELECT id FROM services WHERE code='plumbing'), 'tank_motor', 'Tank motor', 1),
((SELECT id FROM services WHERE code='plumbing'), 'pipeline', 'Pipeline', 1),
((SELECT id FROM services WHERE code='plumbing'), 'plumbing_other', 'Plumbing other', 1);

UPDATE customer_enquiries SET district_id = (SELECT id FROM districts WHERE name = customer_enquiries.district);
UPDATE customer_enquiries SET location_id = (
    SELECT l.id FROM locations l WHERE l.district_id = customer_enquiries.district_id
    AND l.name = customer_enquiries.location AND customer_enquiries.location_is_other = 0);
CREATE INDEX ix_enquiries_location ON customer_enquiries (location_id);


-- ---- Phase 3 corrections ------------------------------------------------------------------
-- 1. A possible duplicate now blocks BOTH enquiries until an admin reviews the pair, and a
--    "Same job" decision blocks both. Rejecting or closing either one dissolves the pair.
-- 2. One definition of "eligible", used by the Qualified triggers and by the assignment trigger,
--    so a legacy Qualified/Assigned row cannot be given to a provider without the evidence.
DROP TRIGGER workflow_qualified_insert;
DROP TRIGGER workflow_qualified_update;
DROP TRIGGER assignment_enquiry_open;
DROP VIEW enquiry_possible_duplicates;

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
LEFT JOIN enquiry_workflow wl ON wl.enquiry_id = e.id
WHERE coalesce(w.status, 'New') NOT IN ('Rejected', 'Closed')
  AND coalesce(wl.status, 'New') NOT IN ('Rejected', 'Closed');

CREATE VIEW enquiry_duplicate_pairs AS
SELECT enquiry_id, earlier_id AS other_id FROM enquiry_possible_duplicates
UNION ALL
SELECT earlier_id, enquiry_id FROM enquiry_possible_duplicates;

CREATE VIEW enquiry_eligibility AS
SELECT e.id AS enquiry_id,
  CASE WHEN e.status = 'submitted'
   AND e.otp_verified_at IS NOT NULL
   AND (SELECT count(*) FROM enquiry_checks k WHERE k.enquiry_id = e.id AND k.done = 1) >= 5
   AND EXISTS (SELECT 1 FROM enquiry_consents c WHERE c.enquiry_id = e.id
               AND c.consent_text NOT LIKE '%YOUR BRAND NAME%' AND c.consent_text NOT LIKE '%{%')
   AND NOT EXISTS (SELECT 1 FROM enquiry_consent_events x WHERE x.enquiry_id = e.id AND x.event = 'Withdrawn')
   AND EXISTS (SELECT 1 FROM enquiry_project p WHERE p.enquiry_id = e.id AND p.reviewed_at IS NOT NULL
               AND (e.service_category != 'painting' OR (p.painting_type IS NOT NULL AND p.work_kind IS NOT NULL)))
   AND coalesce((SELECT outcome FROM enquiry_contacts t WHERE t.enquiry_id = e.id
                 AND t.outcome IN ('Customer confirmed requirement', 'Customer not interested',
                                   'Customer cancelled requirement')
                 ORDER BY t.id DESC LIMIT 1), '') = 'Customer confirmed requirement'
   AND NOT EXISTS (
        SELECT 1 FROM enquiry_duplicate_pairs d WHERE d.enquiry_id = e.id
        AND coalesce((SELECT r.decision FROM enquiry_duplicate_reviews r
                      WHERE (r.enquiry_id = d.enquiry_id AND r.duplicate_of_id = d.other_id)
                         OR (r.enquiry_id = d.other_id AND r.duplicate_of_id = d.enquiry_id)
                      ORDER BY r.id DESC LIMIT 1), '') != 'Different job')
  THEN 1 ELSE 0 END AS eligible
FROM customer_enquiries e;

CREATE TRIGGER workflow_qualified_insert BEFORE INSERT ON enquiry_workflow
WHEN NEW.status = 'Qualified'
 AND coalesce((SELECT eligible FROM enquiry_eligibility WHERE enquiry_id = NEW.enquiry_id), 0) != 1
BEGIN SELECT RAISE(ABORT, 'the enquiry does not meet the qualification rules'); END;
CREATE TRIGGER workflow_qualified_update BEFORE UPDATE OF status ON enquiry_workflow
WHEN NEW.status = 'Qualified' AND OLD.status != 'Qualified'
 AND coalesce((SELECT eligible FROM enquiry_eligibility WHERE enquiry_id = NEW.enquiry_id), 0) != 1
BEGIN SELECT RAISE(ABORT, 'the enquiry does not meet the qualification rules'); END;

-- Every new active assignment (including a reassignment) needs a qualifying status AND the
-- evidence, so a legacy "Qualified" or "Assigned" status alone is never enough.
CREATE TRIGGER assignment_enquiry_open BEFORE INSERT ON enquiry_assignments
WHEN NEW.status = 'Active' AND (
    coalesce((SELECT status FROM enquiry_workflow WHERE enquiry_id = NEW.enquiry_id), 'New')
        NOT IN ('Qualified', 'Assigned', 'In Progress')
    OR coalesce((SELECT eligible FROM enquiry_eligibility WHERE enquiry_id = NEW.enquiry_id), 0) != 1)
BEGIN SELECT RAISE(ABORT, 'only a qualified and fully verified enquiry can be assigned'); END;

-- Who changed coverage or services, and what. Append-only.
CREATE TABLE coverage_events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    admin_id INTEGER NOT NULL REFERENCES admin_users (id),
    created_at DATETIME NOT NULL
);
CREATE TRIGGER coverage_events_no_update BEFORE UPDATE ON coverage_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER coverage_events_no_delete BEFORE DELETE ON coverage_events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
