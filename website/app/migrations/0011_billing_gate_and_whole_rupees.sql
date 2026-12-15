-- Phase 5 corrections, part 2. Only adds database rules; no data is changed or reclassified.
--
-- 1. billing_started_at never changes once set. It is the billing start point of this database: a restore
--    of a backup that already has it keeps it.
-- 2. Prices are whole rupees. (Stored in paise as before; new prices and acceptances must be a multiple of 100.)
-- 3. The terms gate on claiming is enforced by the database in the same statement that reserves the lead, so
--    two claims made at once cannot both get past it. A provider whose free leads are used up (counting the
--    leads they currently hold a reservation for) cannot reserve another unless they have accepted the terms
--    in force.

CREATE TRIGGER billing_started_fixed BEFORE UPDATE OF billing_started_at ON billing_settings
WHEN OLD.billing_started_at IS NOT NULL AND NEW.billing_started_at IS NOT OLD.billing_started_at
BEGIN SELECT RAISE(ABORT, 'The billing start time cannot be changed'); END;

CREATE TRIGGER billing_price_whole_rupees BEFORE UPDATE OF price_paise ON billing_settings
WHEN NEW.price_paise % 100 != 0
BEGIN SELECT RAISE(ABORT, 'The price must be a whole number of rupees'); END;

CREATE TRIGGER terms_acceptance_whole_rupees BEFORE INSERT ON billing_terms_acceptances
WHEN NEW.price_paise % 100 != 0
BEGIN SELECT RAISE(ABORT, 'The price must be a whole number of rupees'); END;

CREATE TRIGGER lead_reserve_terms_gate BEFORE UPDATE OF state ON lead_distributions
WHEN NEW.state = 'Reserved' AND OLD.state = 'Open'
 AND (SELECT count(*) FROM lead_billing_records b WHERE b.provider_id = NEW.reserved_provider_id
                                                    AND b.charge_type = 'Free' AND b.payment_status != 'Credited')
   + (SELECT count(*) FROM lead_distributions d WHERE d.reserved_provider_id = NEW.reserved_provider_id
                                                  AND d.state = 'Reserved' AND d.id != NEW.id)
     >= coalesce((SELECT free_allowance FROM provider_billing_accounts WHERE provider_id = NEW.reserved_provider_id),
                 (SELECT free_leads FROM billing_settings WHERE id = 1))
 AND NOT EXISTS (SELECT 1 FROM billing_terms_acceptances t
                  WHERE t.provider_id = NEW.reserved_provider_id
                    AND t.price_paise = (SELECT price_paise FROM billing_settings WHERE id = 1)
                    AND t.free_leads = (SELECT free_leads FROM billing_settings WHERE id = 1))
 AND NOT EXISTS (SELECT 1 FROM provider_agreements g
                  WHERE g.provider_id = NEW.reserved_provider_id AND g.action = 'Accepted'
                    AND g.id = (SELECT max(h.id) FROM provider_agreements h
                                 WHERE h.provider_id = NEW.reserved_provider_id AND h.action IN ('Accepted', 'Declined'))
                    AND g.price_rupees * 100 = (SELECT price_paise FROM billing_settings WHERE id = 1)
                    AND g.free_leads = (SELECT free_leads FROM billing_settings WHERE id = 1))
BEGIN SELECT RAISE(ABORT, 'Free leads are used up and the pricing terms have not been accepted'); END;
