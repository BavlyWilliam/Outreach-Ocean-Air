# Ocean Air B2B Sales Platform

An internal platform that finds B2B partners for Ocean Air on the internet (travel agencies, tour operators, DMCs, hotels and resorts, concierge services, corporate travel, event and conference organisers, cruise and shore-excursion operators), researches them, drafts personalised outreach in their language (Spanish, Italian, English, Arabic), routes every message, quotation and discount through human approval, and records every interaction to close partner and bulk deals.

Three markets: **Spanish-speaking** (Amira), **Italy** (System Owner) and the **UAE** (shared), with a consolidated view.

**Approval first:** nothing reaches anyone outside the company without the required human approval, and any edit after approval withdraws it.

## Status

| Phase | Scope | State |
|---|---|---|
| 1. Foundations | Environments, users and roles, one-time codes, login, audit log | Done |
| 2. Catalogue | All destinations, 90+ website tours, Morocco Collection (PDF), Al Khayma restaurant and menu, typed prices | Done |
| 3. Discovery and research | OpenStreetMap (free), Google Search via Gemini, Google Places, CSV; website research with verified evidence; scoring; product matching | Done |
| 4. Outreach and approval | Native drafts in ES/IT/EN/AR, checks, approval centre, Gmail sending, WhatsApp/LinkedIn, 10 email banners | Done |
| 5. Conversations | Every interaction recorded, inbox sync, opt-outs, bounces, follow-ups (max 2) | Done |
| 6. Commercial | Quotations, discount authority (15% / VP), opportunities, bookings | Done |
| 7. Reporting | Pipelines per market and consolidated; funnels by country, language, user, source, channel; revenue | Done |

Runs on a **free** Gemini key (model chain with lite-model fallback) and finds leads for free through **OpenStreetMap** and CSV imports. Optional with billing: Google Search discovery via Gemini, Google Places. Needed before sending: a Gmail OAuth client. See [docs/SETUP-GOOGLE.md](docs/SETUP-GOOGLE.md).

## Quick start (Windows, PowerShell)

```powershell
cd "E:\My Files\Importnat files and shit\AI projects Portofolio\Ocean Air project\Docuemnts\Ocean-air-b2b"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env        # first time only; then open .env in VS Code
python -m app.cli new-secret        # copy the output into TOKEN_PEPPER in .env (first time only)
python -m app.cli init-db           # creates or upgrades data\oceanair_dev.sqlite3
python -m app.cli create-owner      # first time only: email + password
python -m pytest                    # all tests should pass
python -m app.cli register-assets   # the 10 email banners
streamlit run ui/streamlit_app.py   # opens http://localhost:8501
```

## Documentation

* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it fits together, approval matrix, data model, compliance, security
* [docs/PHASE-1.md](docs/PHASE-1.md) access · [docs/PHASE-2.md](docs/PHASE-2.md) catalogue · [docs/PHASES-3-7.md](docs/PHASES-3-7.md) discovery to deals: how to use and verify each part
* [docs/SETUP-GOOGLE.md](docs/SETUP-GOOGLE.md): Gemini search, Places, Gmail
* [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): running it on a server for you and Amira
* [assets/email/manifest.json](assets/email/manifest.json): the email banners and what each is for

## Secrets and data

`.env` (keys, pepper) and `data/` (databases, OAuth tokens in `data/secrets/`) are ignored by Git and must never be committed. `backups/`, `assets/source/` (raw brand photos) and `assets/design/` (editable PhotoCraft files) are ignored too; the finished banners in `assets/email/` are committed. Keep the GitHub repository **private**.
