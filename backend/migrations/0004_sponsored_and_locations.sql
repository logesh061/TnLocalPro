-- Separate where we searched from where the business is; record sponsored sightings.
ALTER TABLE capture_sessions RENAME COLUMN location_id TO search_location_id;
ALTER TABLE businesses RENAME COLUMN address TO business_address;
ALTER TABLE businesses RENAME COLUMN latitude TO business_latitude;
ALTER TABLE businesses RENAME COLUMN longitude TO business_longitude;
ALTER TABLE businesses ADD COLUMN location_verified BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE session_businesses ADD COLUMN is_sponsored BOOLEAN;
DROP INDEX ix_capture_sessions_location_id;
CREATE INDEX ix_capture_sessions_search_location_id ON capture_sessions (search_location_id);
