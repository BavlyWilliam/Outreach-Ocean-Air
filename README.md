# Ocean Air B2B Sales Platform

An internal platform that finds B2B partners for Ocean Air on the internet (travel agencies, tour operators, DMCs, hotels and resorts, concierge services, corporate travel, event and conference organisers, cruise and shore-excursion operators), researches them, drafts personalised outreach in their language (Spanish, Italian, English, Arabic), routes every message, quotation and discount through human approval, and records every interaction to close partner and bulk deals.

Three markets: **Spanish-speaking**, **Italy** and the **UAE**, with a consolidated view. The System Owner approves and controls. Each email goes out from the mailbox of the seller its lead is assigned to; since going live (2026-12-20) every language is assigned to Amira, so every email goes out from her Ocean Air mailbox, signed by her. The System Owner approves and never appears as a sender. Who is who on your laptop: [docs/SETUP-LOCAL.md](docs/SETUP-LOCAL.md).

**Approval first:** nothing reaches anyone outside the company without the required human approval, and any edit after approval withdraws it.

## Status

| Phase | Scope | State |
|---|---|---|
| 1. Foundations | Environments, users and roles, email + password login (owner sets passwords), audit log | Done |
| 2. Catalogue | All destinations, 90+ website tours, Morocco Collection (PDF), Al Khayma restaurant and menu, typed prices | Done |
| 3. Discovery and research | Overture Maps and OpenStreetMap (free), Google Search via Gemini and Google Places (both billed, opt-in, with quota and cost limits), CSV; website research with verified evidence; scoring; product matching | Done |
| 4. Outreach and approval | Native drafts in ES/IT/EN/AR, checks, approval centre, Gmail Drafts for manual review and sending, WhatsApp/LinkedIn, 10 email banners | Done |
| 5. Conversations | Every interaction recorded, inbox sync, opt-outs, bounces, one automatic follow-up | Done |
| 6. Commercial | Quotations, discount authority (15% / VP), opportunities, bookings | Done |
| 7. Reporting | Pipelines per market and consolidated; funnels by country, language, user, source, channel; revenue | Done |
| 8. Daily use and safety | *Today* page per person, one switch that stops all outreach, one mailbox per seller, template-leftover and outside-link checks, email-domain check (DNS only), lead export with the reason each fits | Done |
| 9. Interface polish | Ocean Air theme (brand blue, navy menu, logo), grouped menu with icons and a count on *Today*, one page header everywhere, primary / secondary / danger buttons, cards, readable tables, branded login | Done |
| 10. Going live | *Approve → Gmail Drafts* or *Approve and send* (owner, confirm box) on every email, and *Approve all → Gmail Drafts* / *Approve all and send* for the whole queue (daily limit per mailbox, a pause between sends, stop switch still wins); go-live clean-up ([TEST] drafts unlinked, missing banners added, Qatar out of destination lists); no website line under the signature by default; prod can keep the current database (`DATABASE_PATH`) | Done |
| 11. Faster prospecting | Companies sorted by compatibility score, with each one's first-contact status, hiding those already written to; tick several and *Create drafts*, or *Research and draft* leads found by search in one click; first emails lead with tailor-made flexibility; lead search tries several Gemini models in order (`GEMINI_SEARCH_MODELS`) and skips one that has reached its limit; Qatar offered as a desert-safari option only | Done |
| 12. Quota care | Catalogue reading by Gemini off by default (`CATALOGUE_AI_IMPORT`); catalogues come in as reviewed JSON files (`import-file`). Gemini 2.5 dropped from the search models (Google closed them to new users) and a quota of 0 recognised in Google's full answer. Trial scripts try Google's Live models by name on real lead searches in a throwaway database (`scripts/live_search_check.py`, `scripts/live_leads_trial.py`) | Done |
| 13. Brazil | Portuguese as a fifth outreach language and Brazil as its own market: every Brazilian email is Portuguese with the full English translation under it (line *— English version —*), the opt-out line in both languages, checks that block an email without its translation; Portuguese reply rules, search terms and quotations; Portuguese takes the Spanish seller as owner | Done |
| 14. Banners | Doha out of the Spanish and Italian headers and the destinations grid (Qatar: desert safari tile); 22 banners in Spanish, Italian, English and Portuguese, made in PhotoCraft; each email gets its language's header plus a banner that fits the partner, with the partner's name on every banner; *Replace Gmail drafts* puts new banners into emails already waiting in Gmail | Done |
| 15. One sender, no repeats | The sender is always the lead's seller, never the System Owner; *Approve → Gmail Drafts* and *Approve and send* on every draft, in *My drafts* and on the company page; tick one company to research, draft and approve it in place; a company is never written to twice (same website, name or address, emails recorded by hand, and in live mode the seller's Gmail Sent); **Check Gmail** records what was sent or deleted in Gmail; first emails go to the general or sales address, not to accounts or support; an overloaded Gemini model is passed over at once | Done |
| 16. One automatic follow-up | One personalised reminder per company, written with the first email, approved with it in the same click, and sent by the app from the seller's Gmail 3 business days later (`FOLLOWUP_BUSINESS_DAYS`) in the same conversation. Gmail is read first: a reply, opt-out, bounce or a second email written by hand cancels it. A company that has not replied never gets a third email | Done |
| 17. Finding emails, choosing companies | Research also reads the contact, legal, about and privacy pages when no email was found, keeps addresses on the company's other domain, and names the page when a site hides its address from programs; *Find missing emails* for companies already researched (no AI); *not_fit* companies written to only on request; the partner's name beside the logo on the banners, in the headline typeface | Done |
| 18. Emails for one company alone | The AI writes from the company's own website and real tour details, and every statement about the company is checked against that website; the seller introduces herself as Operations Director in an approved sentence; wording shared with other emails is measured and rewritten; a filter in every column header of the Companies list and one box that ticks all companies shown; one seller for every language gets every new lead | Done |

Runs on a **free** Gemini key (model chain with lite-model fallback) and finds leads for free through **Overture Maps**, **OpenStreetMap** and CSV imports. Built but off, and best left off because Google's terms do not allow collecting leads with them: Google Search discovery via Gemini, Google Places (see [docs/DISCOVERY.md](docs/DISCOVERY.md)). Needed before sending: a Gmail OAuth client. See [docs/SETUP-GOOGLE.md](docs/SETUP-GOOGLE.md).

## Quick start (Windows, PowerShell)

```powershell
cd "E:\My Files\Importnat files and shit\AI projects Portofolio\Ocean Air project\Docuemnts\Ocean-air-b2b"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python -m app.cli new-secret        # first time only: paste the output after TOKEN_PEPPER= in .env
# .env is the only settings file. Also fill in GEMINI_API_KEY and TEST_EMAIL_ADDRESS there.
python -m app.cli init-db           # creates or upgrades data\oceanair_dev.sqlite3
python -m app.cli create-owner      # first time only: email + password
python -m pytest                    # all tests should pass (395)
python -m app.cli register-assets   # the 10 email banners
streamlit run ui/streamlit_app.py   # opens http://localhost:8501
```

## Documentation

* [docs/SETUP-LOCAL.md](docs/SETUP-LOCAL.md): your setup now: accounts, mailboxes, and the going-live steps
* [docs/WORKFLOW.md](docs/WORKFLOW.md): the whole workflow in plain words, step by step, with a diagram
* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it fits together, approval matrix, data model, compliance, security
* [docs/DISCOVERY.md](docs/DISCOVERY.md): lead search sources, what each needs and costs, quota protection, example searches
* [docs/PHASE-1.md](docs/PHASE-1.md) access · [docs/PHASE-2.md](docs/PHASE-2.md) catalogue · [docs/PHASES-3-7.md](docs/PHASES-3-7.md) discovery to deals: how to use and verify each part
* [docs/SETUP-GOOGLE.md](docs/SETUP-GOOGLE.md): Gemini search, Places, Gmail
* [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): running it on a server for you and Amira
* [assets/email/manifest.json](assets/email/manifest.json): the email banners and what each is for

## Secrets and data

`.env` (keys, pepper) and `data/` (databases, OAuth tokens in `data/secrets/`) are ignored by Git and must never be committed. `backups/`, `assets/source/` (raw brand photos) and `assets/design/` (editable PhotoCraft files) are ignored too; the finished banners in `assets/email/` are committed. Keep the GitHub repository **private**.
