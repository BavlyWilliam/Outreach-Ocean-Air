-- 008_research_fit.sql
-- Two facts from website research that decide fit, learnt from the first real run:
--   is_travel_business: an airline, a visa office or a real-estate agency is not a partner.
--   sells_outbound:     Spanish/Italian partners must sell trips ABROAD to their own customers;
--                       a Madrid bike-tour company selling Madrid to visitors cannot resell Dubai.
ALTER TABLE company_research ADD COLUMN is_travel_business INTEGER CHECK (is_travel_business IN (0, 1));
ALTER TABLE company_research ADD COLUMN sells_outbound INTEGER CHECK (sells_outbound IN (0, 1));
