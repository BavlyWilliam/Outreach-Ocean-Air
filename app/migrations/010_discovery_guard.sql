-- 010_discovery_guard.sql
-- Protects API quotas and costs for lead discovery, and keeps fuller evidence.
--
-- discovery_usage:  requests and billable units per source per UTC day (daily and
--                   monthly limits are checked against it before every request).
-- discovery_pauses: a source that answered "quota used up", "rate limited" or
--                   "billing needed" is paused until the given time, so the app
--                   never keeps retrying an exhausted quota. The owner can clear it.
-- discovery_cache:  OpenStreetMap answers only (free public servers, ODbL, internal
--                   use). Google Search grounding results may not be cached under
--                   Google's terms, and Places content is limited to 30 days, so
--                   neither is cached: identical billed searches are refused instead.

CREATE TABLE discovery_usage (
    source          TEXT NOT NULL,
    day             TEXT NOT NULL,                 -- UTC date, YYYY-MM-DD
    requests        INTEGER NOT NULL DEFAULT 0,    -- requests sent to the provider
    units           INTEGER NOT NULL DEFAULT 0,    -- billable units (Places requests, Google searches)
    last_request_at TEXT,
    PRIMARY KEY (source, day)
);

CREATE TABLE discovery_pauses (
    source       TEXT PRIMARY KEY,
    paused_until TEXT NOT NULL,
    reason       TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE discovery_cache (
    cache_key    TEXT PRIMARY KEY,
    source       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

ALTER TABLE discovery_runs ADD COLUMN params_key TEXT;
ALTER TABLE discovery_runs ADD COLUMN units INTEGER NOT NULL DEFAULT 0;
ALTER TABLE discovery_runs ADD COLUMN from_cache INTEGER NOT NULL DEFAULT 0 CHECK (from_cache IN (0, 1));
CREATE INDEX discovery_runs_params ON discovery_runs(params_key);

-- Every sighting of a company keeps all its source URLs and whether it was new then.
ALTER TABLE company_sources ADD COLUMN is_new INTEGER CHECK (is_new IN (0, 1));
ALTER TABLE company_sources ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '[]';
CREATE INDEX company_sources_run ON company_sources(run_id);
