-- Track unsent Gmail drafts so manual Gmail sending can be reconciled to the CRM.
ALTER TABLE messages ADD COLUMN gmail_draft_id TEXT;
ALTER TABLE messages ADD COLUMN gmail_owner_user_id INTEGER REFERENCES users(id);
ALTER TABLE messages ADD COLUMN rfc822_message_id TEXT;
