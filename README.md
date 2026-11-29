# Ocean Air B2B Sales Platform

An internal tool that helps Ocean Air find B2B partners (travel agencies, tour operators, DMCs, hotels, corporate travel and event companies) whose clients travel to Ocean Air destinations (Dubai and the UAE, Cairo and Egypt, Morocco and more). It researches each company, drafts tailored outreach in the partner's language (Spanish, Italian, English, Arabic), routes every message and discount through human approval, and records everything in a database.

**Approval first:** nothing is sent to anyone outside the company without a human approving it.

## Status

| Phase | Scope | State |
|---|---|---|
| 1. Foundations | Config per environment, SQLite schema, users and roles, one-time invitation codes, login, audit log | **Done** |
| 2. Catalogue | Tours, destinations, Al Khayma restaurant and menu, price types | In progress |
| 3. Lead discovery and research | Search, company websites, scoring by destination fit | Planned |
| 4. Drafting and approval | Tailored email, WhatsApp and LinkedIn drafts; approval centre; Gmail test sending | Planned |
| 5. Quotations and discounts | Partner pricing, 15% / VP rule enforced in code | Planned |

## Quick start (Windows, PowerShell)

```powershell
cd "E:\My Files\Importnat files and shit\AI projects Portofolio\Ocean Air project\Docuemnts\Ocean-air-b2b"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env        # then open .env in VS Code
python -m app.cli new-secret        # copy the output into TOKEN_PEPPER in .env
python -m app.cli init-db           # creates data\oceanair_dev.sqlite3
python -m app.cli create-owner      # you, once: email + password
python -m pytest                    # all tests should pass
streamlit run ui/streamlit_app.py   # opens http://localhost:8501
```

Full walkthrough and what to check: [docs/PHASE-1.md](docs/PHASE-1.md). Design overview: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Secrets

`.env` holds secrets and is ignored by Git. Never commit it. `.env.example` shows which settings exist without any values. Databases in `data/` are ignored too, because they hold business and contact data.
