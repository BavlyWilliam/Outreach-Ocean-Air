-- Safety switches and email-domain checks (2026-12-06).
--
-- app_flags: small owner-controlled switches. The first one is 'outreach_paused':
-- while it is set, nothing can be placed in Gmail or opened in WhatsApp
-- (app/outreach_control.py). Anyone who can send may pull it; only the owner
-- releases it.
CREATE TABLE app_flags (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    updated_by INTEGER REFERENCES users(id),
    updated_at TEXT NOT NULL
);

-- Does the contact's email domain accept mail? Checked with a DNS lookup of its
-- mail servers (MX records) only: no connection to the mail server, no test email.
--   ok        the domain has mail servers (or an address record that receives mail)
--   no_mail   the domain says it accepts no email (null MX) or has no mail servers
--   no_domain the domain does not exist
--   unknown   the lookup failed (offline, timeout): not a reason to block
ALTER TABLE contacts ADD COLUMN mx_status TEXT
    CHECK (mx_status IS NULL OR mx_status IN ('ok', 'no_mail', 'no_domain', 'unknown'));
ALTER TABLE contacts ADD COLUMN mx_checked_at TEXT;

-- Sales agents may now place their own approved emails in their own Gmail
-- (approval is still required; app/rbac.py).
UPDATE roles SET description = 'Prepares leads, research and drafts; places approved messages in their own Gmail. Cannot approve.'
 WHERE code = 'sales_agent';
