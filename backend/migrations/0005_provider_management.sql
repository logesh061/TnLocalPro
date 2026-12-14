-- Provider management fields on leads. Existing rows get neutral defaults; nothing is inferred.
-- Internal notes reuse leads.notes. Scraped data (businesses, phones, sightings) is not touched.
ALTER TABLE leads ADD COLUMN service_relevance VARCHAR(20) NOT NULL DEFAULT 'Uncertain'
    CHECK (service_relevance IN ('Painting Contractor','Related Business','Paint Shop','Unrelated','Uncertain'));
ALTER TABLE leads ADD COLUMN verification_status VARCHAR(12) NOT NULL DEFAULT 'Not Verified'
    CHECK (verification_status IN ('Not Verified','Verified','Rejected'));
ALTER TABLE leads ADD COLUMN onboarding_status VARCHAR(14) NOT NULL DEFAULT 'Not Contacted'
    CHECK (onboarding_status IN ('Not Contacted','Contacted','Interested','Approved'));
ALTER TABLE leads ADD COLUMN contact_priority VARCHAR(6) NOT NULL DEFAULT 'Medium'
    CHECK (contact_priority IN ('High','Medium','Low'));
ALTER TABLE leads ADD COLUMN last_contacted_on DATE;
-- Carry over only what a person already decided through the old status field.
UPDATE leads SET verification_status = status WHERE status IN ('Verified','Rejected');
CREATE INDEX ix_leads_service_relevance ON leads (service_relevance);
CREATE INDEX ix_leads_verification_status ON leads (verification_status);
CREATE INDEX ix_leads_onboarding_status ON leads (onboarding_status);
