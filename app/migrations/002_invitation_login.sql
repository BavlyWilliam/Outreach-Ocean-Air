-- 002_invitation_login.sql
-- Login changes from "email + password + token every time" to
-- "email + password", with the owner-issued token used once:
--   * activation: a new user sets their own password with it
--   * password_reset: the owner lets a user choose a new password
-- A used, revoked or expired token can never be used again.

ALTER TABLE access_tokens ADD COLUMN purpose TEXT NOT NULL DEFAULT 'activation'
    CHECK (purpose IN ('activation', 'password_reset'));
ALTER TABLE access_tokens ADD COLUMN used_at TEXT;

-- Tokens issued before this change were already used to log in.
UPDATE access_tokens SET used_at = COALESCE(last_used_at, created_at) WHERE used_at IS NULL;

-- Sessions no longer belong to a token. Existing sessions are simply ended.
DROP TABLE sessions;
CREATE TABLE sessions (
    id            INTEGER PRIMARY KEY,
    session_hash  TEXT NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    revoked_at    TEXT
);
CREATE INDEX sessions_user ON sessions(user_id);
