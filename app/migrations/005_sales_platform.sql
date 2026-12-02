-- 005_sales_platform.sql
-- Phases 3-7: discovery, research, scoring, matching, outreach with approvals,
-- every interaction, follow-ups, quotes, discounts, opportunities, bookings,
-- creative assets. Owner decisions recorded 2026-12-01:
--   * Amira (sales_manager) approves first-contact EMAILS in the languages she
--     owns (Spanish). Anything with prices or commercial terms needs the owner.
--   * Amira is the Operational Manager: approves discounts up to and including
--     15%, never her own requests. Above 15% waits for a VP account.
--   * Production mail is Google Workspace (Gmail API).
--   * Lead discovery: Gemini + Google Search grounding, Google Places API.

-------------------------------------------------------------------------------
-- Language ownership (default assignment). NULL user = shared pool.
-------------------------------------------------------------------------------
CREATE TABLE language_owners (
    language_code TEXT PRIMARY KEY REFERENCES languages(code),
    user_id       INTEGER REFERENCES users(id)
);
INSERT INTO language_owners (language_code, user_id) VALUES
 ('es', (SELECT id FROM users WHERE role_code = 'sales_manager' ORDER BY id LIMIT 1)),
 ('it', (SELECT id FROM users WHERE role_code = 'owner')),
 ('en', NULL), ('ar', NULL);

ALTER TABLE users ADD COLUMN job_title TEXT NOT NULL DEFAULT 'B2B Partnerships';

-------------------------------------------------------------------------------
-- Companies: research and scoring fields
-------------------------------------------------------------------------------
ALTER TABLE companies ADD COLUMN city TEXT;
ALTER TABLE companies ADD COLUMN phone TEXT;
ALTER TABLE companies ADD COLUMN description TEXT NOT NULL DEFAULT '';
ALTER TABLE companies ADD COLUMN target_customers TEXT NOT NULL DEFAULT '';
ALTER TABLE companies ADD COLUMN size_hint TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE companies ADD COLUMN score INTEGER;
ALTER TABLE companies ADD COLUMN score_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE companies ADD COLUMN research_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE companies ADD COLUMN researched_at TEXT;
ALTER TABLE companies ADD COLUMN google_place_id TEXT;

ALTER TABLE contacts ADD COLUMN whatsapp_opt_in INTEGER NOT NULL DEFAULT 0;
ALTER TABLE contacts ADD COLUMN notes TEXT NOT NULL DEFAULT '';

-------------------------------------------------------------------------------
-- Discovery
-------------------------------------------------------------------------------
CREATE TABLE discovery_runs (
    id                  INTEGER PRIMARY KEY,
    source              TEXT NOT NULL CHECK (source IN ('gemini_search', 'google_places', 'manual', 'csv')),
    query               TEXT NOT NULL,
    market_code         TEXT REFERENCES markets(code),
    language_code       TEXT REFERENCES languages(code),
    company_type_code   TEXT REFERENCES company_types(code),
    location            TEXT,
    status              TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed')),
    found               INTEGER NOT NULL DEFAULT 0,
    created             INTEGER NOT NULL DEFAULT 0,
    duplicates          INTEGER NOT NULL DEFAULT 0,
    skipped             INTEGER NOT NULL DEFAULT 0,
    error               TEXT,
    search_entry_point  TEXT,          -- Google Search suggestions HTML (must be shown with grounded results)
    started_by          INTEGER REFERENCES users(id),
    started_at          TEXT NOT NULL,
    finished_at         TEXT
);

-- Where each company was found. Google Places fields other than the place id
-- are temporary (expires_at) under the Google Maps Platform terms.
CREATE TABLE company_sources (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    run_id      INTEGER REFERENCES discovery_runs(id),
    source      TEXT NOT NULL,
    source_url  TEXT,
    snippet     TEXT NOT NULL DEFAULT '',
    place_id    TEXT,
    found_at    TEXT NOT NULL,
    expires_at  TEXT
);
CREATE INDEX company_sources_company ON company_sources(company_id);

-- Public social profile LINKS only. The platforms themselves are never fetched.
CREATE TABLE social_profiles (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    platform    TEXT NOT NULL CHECK (platform IN ('linkedin', 'instagram', 'facebook', 'tiktok', 'youtube', 'x')),
    url         TEXT NOT NULL,
    found_via   TEXT NOT NULL CHECK (found_via IN ('website', 'search', 'manual')),
    verified    INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    created_at  TEXT NOT NULL,
    UNIQUE (company_id, url)
);

-------------------------------------------------------------------------------
-- Research
-------------------------------------------------------------------------------
CREATE TABLE research_pages (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    url         TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    text_hash   TEXT NOT NULL,
    text        TEXT NOT NULL,
    UNIQUE (company_id, url)
);

CREATE TABLE company_research (
    id                     INTEGER PRIMARY KEY,
    company_id             INTEGER NOT NULL REFERENCES companies(id),
    created_at             TEXT NOT NULL,
    model                  TEXT NOT NULL,
    business_type          TEXT,
    summary                TEXT NOT NULL DEFAULT '',
    target_customers       TEXT NOT NULL DEFAULT '',
    destinations_sold_json TEXT NOT NULL DEFAULT '[]',
    regions_json           TEXT NOT NULL DEFAULT '[]',   -- Ocean Air regions they already sell
    languages_json         TEXT NOT NULL DEFAULT '[]',
    size_hint              TEXT NOT NULL DEFAULT 'unknown',
    evidence_json          TEXT NOT NULL DEFAULT '[]',   -- only quotes verified against the page text
    dropped_evidence       INTEGER NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'accepted', 'rejected')),
    reviewed_by            INTEGER REFERENCES users(id),
    reviewed_at            TEXT
);
CREATE INDEX company_research_company ON company_research(company_id);

CREATE TABLE product_matches (
    company_id    INTEGER NOT NULL REFERENCES companies(id),
    product_id    INTEGER NOT NULL REFERENCES products(id),
    score         INTEGER NOT NULL,
    reasons_json  TEXT NOT NULL DEFAULT '[]',
    computed_at   TEXT NOT NULL,
    PRIMARY KEY (company_id, product_id)
);

-------------------------------------------------------------------------------
-- Creative assets, templates, approved terminology
-------------------------------------------------------------------------------
CREATE TABLE creative_assets (
    id                 INTEGER PRIMARY KEY,
    slug               TEXT NOT NULL UNIQUE,
    title              TEXT NOT NULL,
    file_path          TEXT NOT NULL,             -- relative to the project folder
    language_code      TEXT REFERENCES languages(code),   -- NULL = language-neutral
    market_code        TEXT REFERENCES markets(code),
    destinations_json  TEXT NOT NULL DEFAULT '[]',
    width              INTEGER,
    height             INTEGER,
    alt_text           TEXT NOT NULL DEFAULT '',
    notes              TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'archived')),
    reviewed_by        INTEGER REFERENCES users(id),
    reviewed_at        TEXT,
    created_at         TEXT NOT NULL,
    CHECK (status != 'approved' OR reviewed_by IS NOT NULL)
);

CREATE TABLE message_templates (
    id             INTEGER PRIMARY KEY,
    language_code  TEXT NOT NULL REFERENCES languages(code),
    channel        TEXT NOT NULL CHECK (channel IN ('email', 'whatsapp', 'linkedin')),
    kind           TEXT NOT NULL,
    name           TEXT NOT NULL,
    subject        TEXT,
    body           TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'approved' CHECK (status IN ('draft', 'approved')),
    created_at     TEXT NOT NULL,
    UNIQUE (language_code, channel, kind, name)
);

CREATE TABLE terminology (
    id             INTEGER PRIMARY KEY,
    language_code  TEXT NOT NULL REFERENCES languages(code),
    term_en        TEXT NOT NULL,
    approved_term  TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    UNIQUE (language_code, term_en)
);

-------------------------------------------------------------------------------
-- Messages (email, WhatsApp, LinkedIn) with versions and approvals
-------------------------------------------------------------------------------
CREATE TABLE messages (
    id                    INTEGER PRIMARY KEY,
    company_id            INTEGER NOT NULL REFERENCES companies(id),
    contact_id            INTEGER REFERENCES contacts(id),
    channel               TEXT NOT NULL CHECK (channel IN ('email', 'whatsapp', 'linkedin')),
    kind                  TEXT NOT NULL CHECK (kind IN ('first_contact', 'follow_up', 'reply', 'quote',
                                                        'booking_confirmation', 'other')),
    language_code         TEXT NOT NULL REFERENCES languages(code),
    subject               TEXT,
    body                  TEXT NOT NULL,
    version               INTEGER NOT NULL DEFAULT 1,
    has_commercial_terms  INTEGER NOT NULL DEFAULT 0 CHECK (has_commercial_terms IN (0, 1)),
    quote_id              INTEGER REFERENCES quotes(id),
    follow_up_of          INTEGER REFERENCES messages(id),
    follow_up_step        INTEGER CHECK (follow_up_step IS NULL OR follow_up_step IN (1, 2)),
    status                TEXT NOT NULL DEFAULT 'draft'
                          CHECK (status IN ('draft', 'submitted', 'approved', 'changes_requested',
                                            'rejected', 'sending', 'sent', 'failed', 'cancelled')),
    ai_generated          INTEGER NOT NULL DEFAULT 0 CHECK (ai_generated IN (0, 1)),
    checks_json           TEXT NOT NULL DEFAULT '[]',
    created_by            INTEGER REFERENCES users(id),
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    submitted_by          INTEGER REFERENCES users(id),
    submitted_at          TEXT,
    approved_version      INTEGER,
    approved_hash         TEXT,
    approved_by           INTEGER REFERENCES users(id),
    approved_at           TEXT,
    sent_by               INTEGER REFERENCES users(id),
    sent_at               TEXT,
    sent_to               TEXT,
    sent_from             TEXT,
    external_id           TEXT,
    thread_id             TEXT,
    send_error            TEXT,
    -- nothing can be approved, sent or sending without a recorded approval
    CHECK (status NOT IN ('approved', 'sending', 'sent')
           OR (approved_by IS NOT NULL AND approved_hash IS NOT NULL AND approved_at IS NOT NULL))
);
CREATE INDEX messages_company ON messages(company_id);
CREATE INDEX messages_status ON messages(status);

CREATE TABLE message_versions (
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    version     INTEGER NOT NULL,
    subject     TEXT,
    body        TEXT NOT NULL,
    edited_by   INTEGER REFERENCES users(id),
    edited_at   TEXT NOT NULL,
    PRIMARY KEY (message_id, version)
);

CREATE TABLE message_assets (
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    asset_id    INTEGER NOT NULL REFERENCES creative_assets(id),
    PRIMARY KEY (message_id, asset_id)
);

CREATE TABLE message_products (
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    product_id  INTEGER NOT NULL REFERENCES products(id),
    PRIMARY KEY (message_id, product_id)
);

-- Every approval step for messages, quotes, discounts and assets.
CREATE TABLE approval_events (
    id              INTEGER PRIMARY KEY,
    entity_type     TEXT NOT NULL CHECK (entity_type IN ('message', 'quote', 'discount', 'asset')),
    entity_id       INTEGER NOT NULL,
    entity_version  INTEGER,
    content_hash    TEXT,
    action          TEXT NOT NULL CHECK (action IN ('submitted', 'approved', 'rejected', 'changes_requested',
                                                    'invalidated', 'executed', 'execution_failed')),
    actor_user_id   INTEGER REFERENCES users(id),
    comment         TEXT NOT NULL DEFAULT '',
    occurred_at     TEXT NOT NULL
);
CREATE INDEX approval_events_entity ON approval_events(entity_type, entity_id);
CREATE TRIGGER approval_events_no_update BEFORE UPDATE ON approval_events
BEGIN SELECT RAISE(ABORT, 'approval_events is append-only'); END;
CREATE TRIGGER approval_events_no_delete BEFORE DELETE ON approval_events
BEGIN SELECT RAISE(ABORT, 'approval_events is append-only'); END;

-------------------------------------------------------------------------------
-- Every interaction: emails in and out, WhatsApp, LinkedIn, calls, meetings, notes
-------------------------------------------------------------------------------
CREATE TABLE interactions (
    id              INTEGER PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id),
    contact_id      INTEGER REFERENCES contacts(id),
    message_id      INTEGER REFERENCES messages(id),
    channel         TEXT NOT NULL CHECK (channel IN ('email', 'whatsapp', 'linkedin', 'phone', 'meeting',
                                                     'note', 'system')),
    direction       TEXT NOT NULL CHECK (direction IN ('outbound', 'inbound', 'internal')),
    language_code   TEXT REFERENCES languages(code),
    subject         TEXT,
    body            TEXT NOT NULL DEFAULT '',
    occurred_at     TEXT NOT NULL,
    recorded_by     INTEGER REFERENCES users(id),
    external_id     TEXT UNIQUE,
    thread_id       TEXT,
    from_address    TEXT,
    classification  TEXT CHECK (classification IS NULL OR classification IN
                    ('interested', 'info_request', 'not_interested', 'out_of_office', 'unsubscribe',
                     'bounce', 'other', 'unclassified')),
    classified_by   TEXT CHECK (classified_by IS NULL OR classified_by IN ('rule', 'ai', 'human')),
    confidence      REAL,
    meta_json       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX interactions_company ON interactions(company_id, occurred_at);
CREATE INDEX interactions_thread ON interactions(thread_id);

CREATE TABLE follow_ups (
    id                INTEGER PRIMARY KEY,
    message_id        INTEGER NOT NULL REFERENCES messages(id),
    step              INTEGER NOT NULL CHECK (step IN (1, 2)),   -- never more than two
    due_at            TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'scheduled'
                      CHECK (status IN ('scheduled', 'drafted', 'cancelled', 'done')),
    draft_message_id  INTEGER REFERENCES messages(id),
    cancel_reason     TEXT,
    created_at        TEXT NOT NULL,
    UNIQUE (message_id, step)
);

-------------------------------------------------------------------------------
-- Opportunities, quotes, discounts, bookings
-------------------------------------------------------------------------------
CREATE TABLE opportunities (
    id                   INTEGER PRIMARY KEY,
    company_id           INTEGER NOT NULL REFERENCES companies(id),
    title                TEXT NOT NULL,
    stage                TEXT NOT NULL DEFAULT 'prospecting'
                         CHECK (stage IN ('prospecting', 'qualified', 'proposal', 'negotiation', 'won', 'lost')),
    estimated_value_minor INTEGER CHECK (estimated_value_minor IS NULL OR estimated_value_minor >= 0),
    currency             TEXT CHECK (currency IS NULL OR length(currency) = 3),
    expected_volume      TEXT NOT NULL DEFAULT '',     -- e.g. "40 groups a year"
    owner_user_id        INTEGER REFERENCES users(id),
    lost_reason          TEXT,
    created_by           INTEGER REFERENCES users(id),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    closed_at            TEXT
);

CREATE TABLE quotes (
    id              INTEGER PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id),
    contact_id      INTEGER REFERENCES contacts(id),
    opportunity_id  INTEGER REFERENCES opportunities(id),
    language_code   TEXT NOT NULL REFERENCES languages(code),
    currency        TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    valid_until     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'submitted', 'approved', 'changes_requested', 'rejected',
                                      'sent', 'accepted', 'declined', 'expired')),
    version         INTEGER NOT NULL DEFAULT 1,
    notes           TEXT NOT NULL DEFAULT '',
    total_minor     INTEGER NOT NULL DEFAULT 0,
    created_by      INTEGER REFERENCES users(id),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    approved_hash   TEXT,
    approved_by     INTEGER REFERENCES users(id),
    approved_at     TEXT,
    CHECK (status NOT IN ('approved', 'sent', 'accepted') OR approved_by IS NOT NULL)
);

CREATE TABLE quote_lines (
    id                     INTEGER PRIMARY KEY,
    quote_id               INTEGER NOT NULL REFERENCES quotes(id),
    product_id             INTEGER REFERENCES products(id),
    description            TEXT NOT NULL,
    quantity               INTEGER NOT NULL CHECK (quantity > 0),
    unit                   TEXT NOT NULL DEFAULT 'per_person',
    reference_price_minor  INTEGER CHECK (reference_price_minor IS NULL OR reference_price_minor >= 0),
    unit_price_minor       INTEGER NOT NULL CHECK (unit_price_minor >= 0),
    discount_bp            INTEGER NOT NULL DEFAULT 0 CHECK (discount_bp BETWEEN 0 AND 10000),
    line_total_minor       INTEGER NOT NULL CHECK (line_total_minor >= 0),
    sort_order             INTEGER NOT NULL DEFAULT 0
);

-- Discount authority is enforced in app/pricing.py AND here: no self-approval,
-- and every approved request names its approver and time.
CREATE TABLE discount_requests (
    id                     INTEGER PRIMARY KEY,
    quote_id               INTEGER NOT NULL REFERENCES quotes(id),
    quote_line_id          INTEGER NOT NULL REFERENCES quote_lines(id),
    company_id             INTEGER NOT NULL REFERENCES companies(id),
    product_id             INTEGER REFERENCES products(id),
    currency               TEXT NOT NULL,
    reference_price_minor  INTEGER NOT NULL CHECK (reference_price_minor > 0),
    partner_price_minor    INTEGER NOT NULL CHECK (partner_price_minor >= 0),
    discount_bp            INTEGER NOT NULL CHECK (discount_bp BETWEEN 1 AND 10000),  -- 1500 = 15.00%
    final_price_minor      INTEGER NOT NULL,
    reason                 TEXT NOT NULL CHECK (length(trim(reason)) >= 5),
    required_level         TEXT NOT NULL CHECK (required_level IN ('standard', 'high')),
    status                 TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'approved', 'rejected', 'invalidated')),
    requested_by           INTEGER NOT NULL REFERENCES users(id),
    requested_at           TEXT NOT NULL,
    approver_id            INTEGER REFERENCES users(id),
    approved_at            TEXT,
    decision_comment       TEXT NOT NULL DEFAULT '',
    valid_until            TEXT NOT NULL,
    CHECK (required_level = CASE WHEN discount_bp <= 1500 THEN 'standard' ELSE 'high' END),
    CHECK (approver_id IS NULL OR approver_id != requested_by),
    CHECK (status != 'approved' OR (approver_id IS NOT NULL AND approved_at IS NOT NULL))
);

CREATE TABLE bookings (
    id                INTEGER PRIMARY KEY,
    company_id        INTEGER NOT NULL REFERENCES companies(id),
    opportunity_id    INTEGER REFERENCES opportunities(id),
    quote_id          INTEGER REFERENCES quotes(id),
    product_id        INTEGER REFERENCES products(id),
    travel_date       TEXT,
    pax               INTEGER CHECK (pax IS NULL OR pax > 0),
    amount_minor      INTEGER NOT NULL CHECK (amount_minor >= 0),
    currency          TEXT NOT NULL CHECK (length(currency) = 3),
    status            TEXT NOT NULL DEFAULT 'requested' CHECK (status IN ('requested', 'confirmed', 'cancelled')),
    reference         TEXT,
    notes             TEXT NOT NULL DEFAULT '',
    recorded_by       INTEGER REFERENCES users(id),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

-------------------------------------------------------------------------------
-- Seed: approved terminology for outreach (owner can edit in the app)
-------------------------------------------------------------------------------
INSERT INTO terminology (language_code, term_en, approved_term, note) VALUES
 ('es', 'desert safari', 'safari por el desierto', ''),
 ('es', 'multi-day tour', 'circuito de varios días', ''),
 ('es', 'net rates', 'tarifas netas', 'Only in messages approved by the owner'),
 ('es', 'tour operator', 'turoperador', 'Also accepted: tour operador'),
 ('es', 'shore excursion', 'excursión en tierra', ''),
 ('it', 'desert safari', 'safari nel deserto', ''),
 ('it', 'multi-day tour', 'tour di più giorni', ''),
 ('it', 'net rates', 'tariffe nette', 'Only in messages approved by the owner'),
 ('it', 'tour operator', 'tour operator', ''),
 ('it', 'shore excursion', 'escursione a terra', ''),
 ('ar', 'desert safari', 'رحلة سفاري صحراوية', ''),
 ('ar', 'multi-day tour', 'جولة لعدة أيام', '');
