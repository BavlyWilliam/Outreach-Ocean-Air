-- 003_catalogue.sql
-- Phase 2: what Ocean Air sells.
--   destinations -> products (experiences, multi-day tours, dining, packages)
--   restaurants  -> menu categories -> menu items
--   product_prices keeps public, internal reference and partner prices apart.
-- Everything imported starts as 'draft'. Only approved items may be used in
-- outreach. Editing an approved item sends it back to draft (enforced in
-- app/catalogue.py).

INSERT OR IGNORE INTO countries (iso2, name, market_code) VALUES
 ('EG', 'Egypt', NULL), ('MA', 'Morocco', NULL), ('HR', 'Croatia', NULL),
 ('OM', 'Oman', NULL), ('QA', 'Qatar', NULL), ('SA', 'Saudi Arabia', NULL);

CREATE TABLE destinations (
    id            INTEGER PRIMARY KEY,
    slug          TEXT NOT NULL UNIQUE,          -- dubai, cairo, marrakech
    name          TEXT NOT NULL,
    country_iso2  TEXT NOT NULL REFERENCES countries(iso2),
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE product_categories (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE products (
    id               INTEGER PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN ('experience', 'multiday', 'dining', 'package')),
    slug             TEXT NOT NULL UNIQUE,
    title            TEXT NOT NULL,
    destination_id   INTEGER NOT NULL REFERENCES destinations(id),
    category_code    TEXT REFERENCES product_categories(code),
    duration_text    TEXT,                       -- "7h", "5 days, 4 nights"
    duration_days    INTEGER CHECK (duration_days IS NULL OR duration_days > 0),
    summary          TEXT NOT NULL DEFAULT '',
    best_for         TEXT NOT NULL DEFAULT '',
    starts_in        TEXT,
    ends_in          TEXT,
    highlights_json  TEXT NOT NULL DEFAULT '[]',
    itinerary_json   TEXT NOT NULL DEFAULT '[]',  -- [{"day_or_time": "...", "title": "...", "details": "..."}]
    included_json    TEXT NOT NULL DEFAULT '[]',
    excluded_json    TEXT NOT NULL DEFAULT '[]',
    notes_json       TEXT NOT NULL DEFAULT '[]',  -- caveats, e.g. "lodging confirmed at booking"
    languages_json   TEXT NOT NULL DEFAULT '[]',
    cancellation     TEXT,
    website_url      TEXT,                       -- English page; other languages derived
    source_type      TEXT NOT NULL CHECK (source_type IN ('website', 'pdf', 'manual')),
    source_ref       TEXT NOT NULL,              -- URL, or "file name, page N"
    status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'archived')),
    reviewed_by      INTEGER REFERENCES users(id),
    reviewed_at      TEXT,
    created_by       INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    CHECK (status != 'approved' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
);
CREATE INDEX products_destination ON products(destination_id, status);

-- Packages and bundles (e.g. Dubai heritage tour + Al Khayma dinner).
CREATE TABLE product_components (
    package_id     INTEGER NOT NULL REFERENCES products(id),
    component_id   INTEGER NOT NULL REFERENCES products(id),
    sort_order     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (package_id, component_id),
    CHECK (package_id != component_id)
);

-- Prices. Amounts are integers in minor units (fils, cents) to avoid rounding errors.
--   public    = what anyone sees on the website or menu
--   reference = internal list price used as the base for B2B negotiation
--   partner   = negotiated for one partner company only
CREATE TABLE product_prices (
    id                  INTEGER PRIMARY KEY,
    product_id          INTEGER NOT NULL REFERENCES products(id),
    price_type          TEXT NOT NULL CHECK (price_type IN ('public', 'reference', 'partner')),
    amount_minor        INTEGER NOT NULL CHECK (amount_minor >= 0),
    currency            TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    unit                TEXT NOT NULL DEFAULT 'per_person'
                        CHECK (unit IN ('per_person', 'per_adult', 'per_child', 'per_group',
                                        'per_vehicle', 'per_item')),
    partner_company_id  INTEGER REFERENCES companies(id),
    valid_from          TEXT,
    valid_to            TEXT,
    source_ref          TEXT NOT NULL,
    notes               TEXT NOT NULL DEFAULT '',
    created_by          INTEGER REFERENCES users(id),
    created_at          TEXT NOT NULL,
    -- a partner price always names its partner; other prices never do
    CHECK ((price_type = 'partner') = (partner_company_id IS NOT NULL)),
    CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from)
);
CREATE INDEX product_prices_product ON product_prices(product_id, price_type);

CREATE TABLE restaurants (
    id              INTEGER PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    destination_id  INTEGER NOT NULL REFERENCES destinations(id),
    address         TEXT,
    description     TEXT NOT NULL DEFAULT '',
    experience      TEXT NOT NULL DEFAULT '',   -- what dining there is like
    website_url     TEXT,
    menu_url        TEXT,
    booking_info    TEXT,                       -- only from an authorised source
    source_ref      TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'archived')),
    reviewed_by     INTEGER REFERENCES users(id),
    reviewed_at     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE menu_categories (
    id             INTEGER PRIMARY KEY,
    restaurant_id  INTEGER NOT NULL REFERENCES restaurants(id),
    name           TEXT NOT NULL,
    sort_order     INTEGER NOT NULL DEFAULT 0,
    UNIQUE (restaurant_id, name)
);

CREATE TABLE menu_items (
    id                    INTEGER PRIMARY KEY,
    category_id           INTEGER NOT NULL REFERENCES menu_categories(id),
    name                  TEXT NOT NULL,
    description           TEXT NOT NULL DEFAULT '',
    public_price_minor    INTEGER CHECK (public_price_minor IS NULL OR public_price_minor >= 0),
    currency              TEXT CHECK (currency IS NULL OR length(currency) = 3),
    dietary_json          TEXT NOT NULL DEFAULT '[]',   -- e.g. ["vegetarian"]
    dietary_verified      INTEGER NOT NULL DEFAULT 0 CHECK (dietary_verified IN (0, 1)),
    sort_order            INTEGER NOT NULL DEFAULT 0,
    UNIQUE (category_id, name)
);

INSERT INTO product_categories (code, name) VALUES
 ('desert', 'Desert safari and camps'), ('city_tour', 'City tours'),
 ('cultural', 'Culture and heritage'), ('water', 'Sea and water activities'),
 ('adventure', 'Adventure and outdoor'), ('dining', 'Dining experiences'),
 ('cooking_class', 'Cooking classes'), ('artisan', 'Artisan and craft tours'),
 ('multiday', 'Multi-day itineraries'), ('transfer', 'Transfers'), ('other', 'Other');

INSERT INTO destinations (slug, name, country_iso2) VALUES
 ('dubai', 'Dubai', 'AE'), ('abu-dhabi', 'Abu Dhabi', 'AE'), ('fujairah', 'Fujairah', 'AE'),
 ('cairo', 'Cairo', 'EG'), ('giza', 'Giza', 'EG'), ('luxor', 'Luxor', 'EG'),
 ('hurghada', 'Hurghada', 'EG'), ('sharm-el-sheikh', 'Sharm El Sheikh', 'EG'),
 ('alexandria', 'Alexandria', 'EG'),
 ('marrakech', 'Marrakech', 'MA'), ('morocco', 'Morocco (multi-city)', 'MA'),
 ('dubrovnik', 'Dubrovnik', 'HR'), ('muscat', 'Muscat', 'OM'), ('doha', 'Doha', 'QA');

-- Every AI call is logged for cost tracking and debugging (no secrets, no full prompts).
CREATE TABLE llm_calls (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    purpose         TEXT NOT NULL,              -- e.g. catalogue.extract_product
    model           TEXT NOT NULL,
    input_chars     INTEGER NOT NULL,
    input_tokens    INTEGER,
    output_tokens   INTEGER,
    status          TEXT NOT NULL CHECK (status IN ('ok', 'invalid_output', 'error')),
    error           TEXT,
    source_ref      TEXT
);
