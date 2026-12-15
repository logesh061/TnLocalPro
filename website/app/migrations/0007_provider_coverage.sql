-- Provider coverage uses the configured districts and places, not a Palladam flag or free text.
-- No provider is deleted. Listed places are linked to the configured place of the same name (in
-- the provider's own district first, otherwise only if the name is unique). A listed name that
-- matches nothing is kept in the provider's service area notes.

CREATE TABLE provider_coverage (
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    location_id INTEGER NOT NULL REFERENCES locations (id),
    PRIMARY KEY (provider_id, location_id)
);
CREATE INDEX ix_provider_coverage_location ON provider_coverage (location_id);

INSERT OR IGNORE INTO provider_coverage (provider_id, location_id)
SELECT p.provider_id, l.id FROM provider_localities p
JOIN providers v ON v.id = p.provider_id
JOIN districts d ON d.name = v.district
JOIN locations l ON l.district_id = d.id AND l.name = p.locality;

INSERT OR IGNORE INTO provider_coverage (provider_id, location_id)
SELECT p.provider_id, l.id FROM provider_localities p
JOIN locations l ON l.name = p.locality
WHERE (SELECT count(*) FROM locations x WHERE x.name = p.locality) = 1;

-- "Accepts Palladam projects" becomes ordinary coverage of Palladam.
INSERT OR IGNORE INTO provider_coverage (provider_id, location_id)
SELECT v.id, l.id FROM providers v JOIN locations l ON l.code = 'TPR-palladam'
WHERE v.accepts_palladam = 1;

UPDATE providers SET service_area_notes =
    coalesce(service_area_notes || char(10), '') || 'Places listed before coverage was configured: ' ||
    (SELECT group_concat(p.locality, ', ') FROM provider_localities p
      WHERE p.provider_id = providers.id AND NOT EXISTS (
            SELECT 1 FROM provider_coverage c JOIN locations l ON l.id = c.location_id
             WHERE c.provider_id = p.provider_id AND l.name = p.locality))
WHERE EXISTS (SELECT 1 FROM provider_localities p
      WHERE p.provider_id = providers.id AND NOT EXISTS (
            SELECT 1 FROM provider_coverage c JOIN locations l ON l.id = c.location_id
             WHERE c.provider_id = p.provider_id AND l.name = p.locality));

DROP TRIGGER locations_no_delete;
DROP TRIGGER locations_no_rename;   -- Coverage now points at the record, so a rename is safe.
DROP TABLE provider_localities;
CREATE TRIGGER locations_no_delete BEFORE DELETE ON locations
WHEN EXISTS (SELECT 1 FROM customer_enquiries WHERE location_id = OLD.id)
  OR EXISTS (SELECT 1 FROM provider_coverage WHERE location_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'this location is used by enquiries or providers: deactivate it instead'); END;

-- The "Palladam coverage" checklist item becomes "service coverage"; ticks and evidence stay.
DROP TRIGGER providers_verified_needs_checks;
CREATE TABLE provider_checks_new (
    provider_id INTEGER NOT NULL REFERENCES providers (id),
    item TEXT NOT NULL CHECK (item IN ('identity','phone','house_painting','capabilities',
                                       'coverage','accepting','contact_person')),
    done BOOLEAN NOT NULL,
    evidence TEXT,
    checked_by INTEGER NOT NULL REFERENCES admin_users (id),
    checked_at DATETIME NOT NULL,
    PRIMARY KEY (provider_id, item),
    CHECK (done = 0 OR coalesce(length(trim(evidence)), 0) >= 5)
);
INSERT INTO provider_checks_new
SELECT provider_id, CASE item WHEN 'palladam' THEN 'coverage' ELSE item END,
       done, evidence, checked_by, checked_at FROM provider_checks;
DROP TABLE provider_checks;
ALTER TABLE provider_checks_new RENAME TO provider_checks;
CREATE TRIGGER providers_verified_needs_checks BEFORE UPDATE OF verification_status ON providers
WHEN NEW.verification_status = 'Verified' AND
     (SELECT count(*) FROM provider_checks WHERE provider_id = NEW.id AND done = 1) < 7
BEGIN SELECT RAISE(ABORT, 'verification needs all seven checklist items'); END;

ALTER TABLE providers DROP COLUMN accepts_palladam;
