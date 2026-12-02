-- requires: foreign_keys_off
-- 006_openstreetmap_source.sql
-- Adds OpenStreetMap as a free discovery source (no API key, no billing).
-- SQLite cannot change a CHECK in place, so discovery_runs is rebuilt with the
-- official procedure: foreign keys off (the runner does this for files marked
-- "requires: foreign_keys_off"), new table, copy, drop, rename, then the runner
-- checks foreign-key integrity before switching enforcement back on.

CREATE TABLE discovery_runs_new (
    id                  INTEGER PRIMARY KEY,
    source              TEXT NOT NULL CHECK (source IN ('gemini_search', 'google_places', 'openstreetmap',
                                                        'manual', 'csv')),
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
    finished_at         TEXT
);
INSERT INTO discovery_runs_new SELECT * FROM discovery_runs;
DROP TABLE discovery_runs;
ALTER TABLE discovery_runs_new RENAME TO discovery_runs;
