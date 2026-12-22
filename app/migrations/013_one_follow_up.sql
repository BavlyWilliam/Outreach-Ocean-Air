-- One personalised follow-up per first email (owner decision 2026-12-22). Its text is written together with
-- the first email and approved with it; the app sends it a few business days later if nobody replied
-- (app/followups.py). Before this, up to two follow-ups were drafted and approved separately.
ALTER TABLE messages ADD COLUMN follow_up_body TEXT;
ALTER TABLE message_versions ADD COLUMN follow_up_body TEXT;
UPDATE follow_ups SET status = 'cancelled', cancel_reason = 'planned before follow-ups were approved with the first email'
 WHERE status = 'scheduled';
