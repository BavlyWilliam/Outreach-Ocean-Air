-- 001_foundations.sql
-- Phase 1: people, access, audit, markets, and the first business tables.
-- Conventions:
--   * Timestamps are UTC ISO-8601 text, e.g. 2026-11-29T19:45:00Z.
--   * Lookup values (roles, languages, markets) live in their own tables, so
--     adding a language or market is an INSERT, not a code change.
--   * Secrets (passwords, tokens, session ids) are stored only as hashes.

-------------------------------------------------------------------------------
-- Reference data
-------------------------------------------------------------------------------
CREATE TABLE roles (
    code        TEXT PRIMARY KEY,            -- owner, sales_manager, vp, sales_agent, viewer
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE languages (
    code      TEXT PRIMARY KEY,              -- ISO 639-1: en, es, it, ar
    name      TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE markets (
    code                  TEXT PRIMARY KEY,  -- ES_LATAM, IT, UAE
    name                  TEXT NOT NULL,
    default_language_code TEXT REFERENCES languages(code),
    default_owner_user_id INTEGER REFERENCES users(id),  -- NULL = shared pipeline
    is_active             INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE countries (
    iso2        TEXT PRIMARY KEY CHECK (length(iso2) = 2),
    name        TEXT NOT NULL,
    market_code TEXT REFERENCES markets(code)   -- country -> market; NOT language
);

-------------------------------------------------------------------------------
-- Users, access tokens, sessions
-------------------------------------------------------------------------------
CREATE TABLE users (
    id                  INTEGER PRIMARY KEY,
    email               TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name           TEXT NOT NULL,
    role_code           TEXT NOT NULL REFERENCES roles(code),
    password_hash       TEXT NOT NULL,
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    failed_login_count  INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- Exactly one owner can exist.
CREATE UNIQUE INDEX one_owner ON users(role_code) WHERE role_code = 'owner';

CREATE TABLE access_tokens (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    token_hash    TEXT NOT NULL UNIQUE,      -- HMAC-SHA256(pepper, token); the token itself is never stored
    token_prefix  TEXT NOT NULL,             -- first 8 chars, so a person can tell tokens apart
    scopes_json   TEXT NOT NULL,             -- JSON list of permissions this token allows
    label         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    created_by    INTEGER NOT NULL REFERENCES users(id),
    expires_at    TEXT NOT NULL,
    revoked_at    TEXT,
    revoked_by    INTEGER REFERENCES users(id),
    last_used_at  TEXT,
    CHECK (expires_at > created_at)
);
CREATE INDEX access_tokens_user ON access_tokens(user_id);

CREATE TABLE sessions (
    id            INTEGER PRIMARY KEY,
    session_hash  TEXT NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    token_id      INTEGER NOT NULL REFERENCES access_tokens(id),
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    revoked_at    TEXT
);

-------------------------------------------------------------------------------
-- Audit log: append-only. Triggers refuse UPDATE and DELETE.
-------------------------------------------------------------------------------
CREATE TABLE audit_log (
    id             INTEGER PRIMARY KEY,
    occurred_at    TEXT NOT NULL,
    environment    TEXT NOT NULL,
    actor_user_id  INTEGER REFERENCES users(id),   -- NULL = system or anonymous
    action         TEXT NOT NULL,                  -- e.g. auth.login_failed, token.issued
    entity_type    TEXT,
    entity_id      TEXT,
    details_json   TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_log_actor ON audit_log(actor_user_id, occurred_at);
CREATE INDEX audit_log_entity ON audit_log(entity_type, entity_id);

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-------------------------------------------------------------------------------
-- Prospects: companies and the people at them
-------------------------------------------------------------------------------
CREATE TABLE company_types (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE companies (
    id                     INTEGER PRIMARY KEY,
    name                   TEXT NOT NULL,
    website                TEXT,
    domain                 TEXT UNIQUE,              -- normalised: lowercase, no scheme, no www
    company_type_code      TEXT REFERENCES company_types(code),
    country_iso2           TEXT REFERENCES countries(iso2),  -- where they are
    market_code            TEXT REFERENCES markets(code),
    preferred_language     TEXT REFERENCES languages(code),  -- how they want to be addressed
    language_source        TEXT NOT NULL DEFAULT 'unknown'
                           CHECK (language_source IN ('unknown', 'detected', 'manual')),
    assigned_user_id       INTEGER REFERENCES users(id),
    status                 TEXT NOT NULL DEFAULT 'new'
                           CHECK (status IN ('new', 'researching', 'qualified', 'contacted',
                                             'replied', 'negotiating', 'partner',
                                             'not_fit', 'do_not_contact')),
    destinations_of_interest TEXT NOT NULL DEFAULT '[]', -- JSON list, e.g. ["Dubai","Cairo","Morocco"]
    lead_source            TEXT NOT NULL DEFAULT 'manual',
    source_url             TEXT,                       -- where we found them
    notes                  TEXT NOT NULL DEFAULT '',
    created_by             INTEGER REFERENCES users(id),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE INDEX companies_market ON companies(market_code, status);
CREATE INDEX companies_assigned ON companies(assigned_user_id, status);

CREATE TABLE contacts (
    id                  INTEGER PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id),
    full_name           TEXT,
    job_title           TEXT,
    email               TEXT UNIQUE COLLATE NOCASE,
    phone_e164          TEXT,                         -- +971..., +39..., for WhatsApp
    linkedin_url        TEXT,
    preferred_language  TEXT REFERENCES languages(code),
    is_generic_address  INTEGER NOT NULL DEFAULT 0 CHECK (is_generic_address IN (0, 1)),
    source_url          TEXT,                         -- where this contact detail was published
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX contacts_company ON contacts(company_id);

-- Permanent do-not-contact list, checked before drafting and before sending.
CREATE TABLE suppression (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('email', 'domain', 'phone')),
    value       TEXT NOT NULL COLLATE NOCASE,
    reason      TEXT NOT NULL CHECK (reason IN ('opt_out', 'bounce', 'complaint', 'manual')),
    created_by  INTEGER REFERENCES users(id),
    created_at  TEXT NOT NULL,
    UNIQUE (kind, value)
);

-------------------------------------------------------------------------------
-- Seed data
-------------------------------------------------------------------------------
INSERT INTO roles (code, name, description) VALUES
 ('owner',         'System Owner',   'Full control. Only role that can manage users and tokens.'),
 ('sales_manager', 'Sales Manager',  'Prepares outreach, approves messages, approves discounts up to 15%.'),
 ('vp',            'VP',             'Approves discounts above 15% and special arrangements.'),
 ('sales_agent',   'Sales Agent',    'Prepares leads, research and drafts. Cannot approve.'),
 ('viewer',        'Viewer',         'Read-only access to dashboards.');

INSERT INTO languages (code, name) VALUES
 ('en', 'English'), ('es', 'Spanish'), ('it', 'Italian'), ('ar', 'Arabic');

INSERT INTO markets (code, name, default_language_code) VALUES
 ('ES_LATAM', 'Spanish-speaking markets', 'es'),
 ('IT',       'Italy',                    'it'),
 ('UAE',      'United Arab Emirates',     'en');

INSERT INTO countries (iso2, name, market_code) VALUES
 ('ES', 'Spain', 'ES_LATAM'), ('MX', 'Mexico', 'ES_LATAM'), ('AR', 'Argentina', 'ES_LATAM'),
 ('CO', 'Colombia', 'ES_LATAM'), ('CL', 'Chile', 'ES_LATAM'), ('PE', 'Peru', 'ES_LATAM'),
 ('EC', 'Ecuador', 'ES_LATAM'), ('UY', 'Uruguay', 'ES_LATAM'), ('PA', 'Panama', 'ES_LATAM'),
 ('CR', 'Costa Rica', 'ES_LATAM'), ('DO', 'Dominican Republic', 'ES_LATAM'),
 ('GT', 'Guatemala', 'ES_LATAM'), ('VE', 'Venezuela', 'ES_LATAM'), ('BO', 'Bolivia', 'ES_LATAM'),
 ('PY', 'Paraguay', 'ES_LATAM'),
 ('IT', 'Italy', 'IT'), ('SM', 'San Marino', 'IT'),
 ('AE', 'United Arab Emirates', 'UAE');

INSERT INTO company_types (code, name) VALUES
 ('travel_agency',      'Travel agency'),
 ('tour_operator',      'Tour operator'),
 ('dmc',                'Destination management company'),
 ('hotel_resort',       'Hotel or resort'),
 ('concierge',          'Concierge service'),
 ('corporate_travel',   'Corporate travel company'),
 ('events_mice',        'Event and conference organiser'),
 ('cruise_shore',       'Cruise or shore-excursion operator'),
 ('other',              'Other');
