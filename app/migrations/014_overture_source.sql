-- requires: foreign_keys_off
-- 014_overture_source.sql
-- Adds Overture Maps as a free discovery source (no API key, no billing).
-- SQLite cannot change a CHECK in place, so discovery_runs is rebuilt the same way as in
-- 006_openstreetmap_source.sql. Every run keeps its id, so company_sources.run_id still points to it.

CREATE TABLE discovery_runs_new (
    id                  INTEGER PRIMARY KEY,
    source              TEXT NOT NULL CHECK (source IN ('gemini_search', 'google_places', 'openstreetmap',
                                                        'overture', 'manual', 'csv')),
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
    search_entry_point  TEXT,
    started_by          INTEGER REFERENCES users(id),
    started_at          TEXT NOT NULL,
    finished_at         TEXT,
    params_key          TEXT,
    units               INTEGER NOT NULL DEFAULT 0,
    from_cache          INTEGER NOT NULL DEFAULT 0 CHECK (from_cache IN (0, 1))
);
INSERT INTO discovery_runs_new (id, source, query, market_code, language_code, company_type_code, location, status,
                                found, created, duplicates, skipped, error, search_entry_point, started_by,
                                started_at, finished_at, params_key, units, from_cache)
SELECT id, source, query, market_code, language_code, company_type_code, location, status,
       found, created, duplicates, skipped, error, search_entry_point, started_by,
       started_at, finished_at, params_key, units, from_cache
FROM discovery_runs;
DROP TABLE discovery_runs;
ALTER TABLE discovery_runs_new RENAME TO discovery_runs;
CREATE INDEX discovery_runs_params ON discovery_runs(params_key);
