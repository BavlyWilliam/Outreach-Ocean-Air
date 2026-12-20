-- Brazil and Portuguese (owner decision 2026-12-20).
--
-- Brazilian partners get Portuguese emails with a full English translation under the
-- Portuguese text (app/language.py TRANSLATED_INTO). Brazil is a market of its own, so it
-- has its own pipeline view and report line, and its partners must sell trips abroad
-- (config/scoring.yaml), like the Spanish-speaking and Italian markets.
--
-- Portuguese gets the same default seller as Spanish (Brazil is part of the Latin American
-- pipeline; on the live database every language is Amira's). Their leads are assigned to
-- that seller, emails go out from that seller's mailbox, and that seller may approve
-- Brazilian first-contact emails without prices, as for her other languages. Change it in
-- Settings > Language owners.
INSERT OR IGNORE INTO languages (code, name) VALUES ('pt', 'Portuguese');
INSERT OR IGNORE INTO markets (code, name, default_language_code) VALUES ('BR', 'Brazil', 'pt');
INSERT OR IGNORE INTO countries (iso2, name, market_code) VALUES ('BR', 'Brazil', 'BR');
UPDATE countries SET market_code = 'BR' WHERE iso2 = 'BR' AND market_code IS NULL;
INSERT OR IGNORE INTO language_owners (language_code, user_id)
 VALUES ('pt', (SELECT user_id FROM language_owners WHERE language_code = 'es'));

INSERT INTO terminology (language_code, term_en, approved_term, note) VALUES
 ('pt', 'desert safari', 'safári no deserto', ''),
 ('pt', 'multi-day tour', 'roteiro de vários dias', ''),
 ('pt', 'net rates', 'tarifas líquidas', 'Only in messages approved by the owner'),
 ('pt', 'tour operator', 'operadora de turismo', ''),
 ('pt', 'shore excursion', 'excursão em terra', '');
