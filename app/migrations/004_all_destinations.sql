-- 004_all_destinations.sql
-- Every destination Ocean Air sells, from oceanairtravels.com (scanned 2026-12-01),
-- the Morocco Collection 2026-27 PDF and alkhayma.com.
--   Website: UAE (Dubai, Abu Dhabi, Fujairah, Al Ain), Qatar (Doha), Egypt (Cairo,
--   Giza, Alexandria, Luxor, Aswan, Hurghada, Sharm El Sheikh, Siwa, Bahariya),
--   Croatia (Dubrovnik), Oman, Saudi Arabia.
--   Morocco PDF: Marrakech, Fes, Chefchaouen, Essaouira, Merzouga (Sahara).
-- Saudi Arabia appears in the website menu but has no published tours yet;
-- its destinations are added when tours exist.

INSERT OR IGNORE INTO destinations (slug, name, country_iso2) VALUES
 ('al-ain', 'Al Ain', 'AE'),
 ('aswan', 'Aswan', 'EG'),
 ('siwa', 'Siwa Oasis', 'EG'),
 ('bahariya', 'Bahariya Oasis', 'EG'),
 ('fes', 'Fes', 'MA'),
 ('chefchaouen', 'Chefchaouen', 'MA'),
 ('essaouira', 'Essaouira', 'MA'),
 ('merzouga', 'Merzouga (Sahara)', 'MA');

-- Region groups for reporting and creative assets ("all destinations").
CREATE TABLE destination_regions (
    code        TEXT PRIMARY KEY,      -- uae, egypt, morocco, croatia, oman, qatar, saudi
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0
);
INSERT INTO destination_regions (code, name, sort_order) VALUES
 ('uae', 'United Arab Emirates', 1), ('egypt', 'Egypt', 2), ('morocco', 'Morocco', 3),
 ('croatia', 'Croatia', 4), ('oman', 'Oman', 5), ('qatar', 'Qatar', 6),
 ('saudi', 'Saudi Arabia', 7);

ALTER TABLE countries ADD COLUMN region_code TEXT REFERENCES destination_regions(code);
UPDATE countries SET region_code = 'uae' WHERE iso2 = 'AE';
UPDATE countries SET region_code = 'egypt' WHERE iso2 = 'EG';
UPDATE countries SET region_code = 'morocco' WHERE iso2 = 'MA';
UPDATE countries SET region_code = 'croatia' WHERE iso2 = 'HR';
UPDATE countries SET region_code = 'oman' WHERE iso2 = 'OM';
UPDATE countries SET region_code = 'qatar' WHERE iso2 = 'QA';
UPDATE countries SET region_code = 'saudi' WHERE iso2 = 'SA';
