-- 007_more_destinations.sql
-- Destinations found on oceanairtravels.com during the 2026-12-01 import:
-- Split (Croatia) and Sarajevo (Bosnia and Herzegovina, "Balkan crossroads" tour).

INSERT OR IGNORE INTO destination_regions (code, name, sort_order) VALUES ('balkans', 'Balkans', 8);
INSERT OR IGNORE INTO countries (iso2, name, market_code) VALUES ('BA', 'Bosnia and Herzegovina', NULL);
UPDATE countries SET region_code = 'balkans' WHERE iso2 = 'BA';
INSERT OR IGNORE INTO destinations (slug, name, country_iso2) VALUES
 ('split', 'Split', 'HR'),
 ('sarajevo', 'Sarajevo', 'BA');
