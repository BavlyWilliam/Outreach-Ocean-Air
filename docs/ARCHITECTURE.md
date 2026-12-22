# Architecture

## What the platform does

Finds B2B partners on the internet (travel agencies, tour operators, DMCs, hotels, concierge, corporate travel, events/MICE, cruise operators) in three markets: **Spanish-speaking**, **Italy** and the **UAE**. It researches each company on its own website, scores the fit, matches Ocean Air's approved products to it, drafts personalised outreach in the partner's language, and routes every message, quotation and discount through human approval. Every email, reply, WhatsApp, LinkedIn message, call, meeting and note is recorded.

```mermaid
flowchart LR
    subgraph FIND["1 · Find"]
        V["Overture Maps (free)<br/>agencies, operators by city"]
        O["OpenStreetMap (free)<br/>agencies, operators, hotels by city"]
        G["Google Search via Gemini<br/>(grounded, in ES / IT / EN / AR)"]
        P["Google Places API"]
        CSV["CSV: trade fairs,<br/>associations, LinkedIn by hand"]
    end
    subgraph KNOW["2 · Understand"]
        R["Research their own website<br/>(code: emails, phones, social links,<br/>language · AI: summary, checked quotes)"]
        S["Score (rules in config/scoring.yaml)"]
        M["Match approved products"]
    end
    subgraph TALK["3 · Talk"]
        D["Draft in their language<br/>(AI or native templates)"]
        C["Code checks"]
        A{{"Human approval"}}
        X["Send: Gmail API ·<br/>WhatsApp / LinkedIn by a person"]
    end
    subgraph DEAL["4 · Close"]
        I["Inbox sync: replies,<br/>opt-outs, bounces"]
        F["One follow-up, automatic,<br/>approved with the first email"]
        Q["Quotation + discounts<br/>(15% / VP rule)"]
        B["Opportunities · bookings · revenue"]
    end
    V & O & G & P & CSV --> R --> S --> M --> D --> C --> A --> X --> I
    I -- "no reply" --> F --> X
    I --> Q --> A
    Q --> B
    DB[("SQLite<br/>(PostgreSQL later)")]
    R & S & D & A & X & I & Q & B -.-> DB
```

## Shape of the code

```
ui/ (Streamlit)  ─┐
                  ├─►  app/ services  ──►  SQLite  (one file per environment: dev, test, prod)
app/cli.py ───────┘        │
                           ├─► Gemini (model chain: main for drafting, lite for routine jobs; every call in llm_calls)
                           ├─► Overture Maps public files (free discovery; permissive licences; cached 30 days)
                           ├─► OpenStreetMap Overpass API (free discovery; ODbL, internal use; cached 7 days)
                           ├─► Google Places API (opt-in, billed; place id kept; other fields 30 days)
                           ├─► company websites (robots.txt, 1.5 s apart, https only)
                           └─► Gmail API (create drafts + read-only sync, per-user OAuth token in data/secrets/)
```

**All rules live in Python services**, never in the UI or in AI prompts. The UI and CLI only call services; every service checks permissions and writes the audit log. Several rules are also database constraints (no approved message without an approver; no self-approved discount; one follow-up per first email; append-only audit and approval logs).

| Module | Responsibility |
|---|---|
| `app/config.py` | Settings from `.env`; refuses a weak pepper; refuses `OUTBOUND_MODE=live` outside prod |
| `app/db.py`, `app/migrations/*.sql` | Connection, transactions, numbered migrations |
| `app/auth.py`, `app/security.py`, `app/rbac.py` | Users, passwords, sessions, permissions per role |
| `app/audit.py` | Append-only audit log |
| `app/catalogue.py`, `app/importers/` | Products, restaurants, menus, typed prices (public / reference / partner) |
| `app/leads.py` | Companies, dedupe by domain, which records are the same company, the seller of a lead (`seller_for`, never the System Owner), the best contact for a first email, contacts, social links, suppression, language-based assignment (and moving a language's untouched work to a new owner), email-domain check (DNS only), CSV export with the reason each lead fits, **interactions** |
| `app/language.py` | Language detection, opt-out lines, writing guidance, reply rules, commercial-term and claim detection |
| `app/overture.py` + `config/cities.tsv` | Overture Maps: finds the city, reads its part of the public files, one company per website, likeliest fits first |
| `app/discovery.py` | Overture Maps and OpenStreetMap (free), Gemini grounded search, Google Places, CSV import: candidates with evidence; never reads candidate sites or sends |
| `app/discovery_guard.py` + `config/discovery.yaml` | Quotas and costs: billed sources opt-in, daily/monthly limits, pacing, one search per source, pauses on 429/403, OSM cache, repeat guard; excluded domains |
| `app/research.py` | Website research with verified evidence; finding the published email address (contact, legal, about and privacy pages; addresses hidden from programs are reported, never decoded) |
| `app/scoring.py` + `config/scoring.yaml` | Deterministic score and gates |
| `app/matching.py` | Approved products for this partner, with reasons |
| `app/drafting.py` | AI or template drafts in the partner's language |
| `app/messages.py`, `app/approvals.py` | Draft → submit → approve/reject/changes → execute → result; content hash; checks (incl. template leftovers, outside links, dead email domains); the assigned seller places the Gmail draft from their own mailbox |
| `app/outreach_control.py` | The "stop all outreach" switch: anyone who can send stops it, only the owner resumes; every send path checks it |
| `app/today.py`, `ui/today_page.py` | *Today*: what is waiting for each person and where to act |
| `ui/theme.py`, `.streamlit/config.toml`, `assets/brand/` | Look and feel only (see *Interface conventions* below): theme colours, menu, page header, button roles, logo |
| `app/mail.py` | Gmail provider, fake provider, HTML email with inline banners |
| `ui/draft_panel.py` | One draft on screen: recipient, preview, checks, save, submit, approve, approve and send; used by *Outreach* and *Companies* |
| `ui/company_table.py` | The Companies list: filter and sort in every column header, one box that ticks all companies shown. The browser filters; Python gets company ids and checks them against the companies the person may see. Text from websites goes in as text, never as HTML |
| `app/inbox.py` | Reply sync (each mailbox reads only the threads it sent), rule-first classification, opt-outs |
| `app/followups.py` | The one automatic follow-up: background check while the app is open, reads Gmail first, sends what is due |
| `app/business_days.py` | Monday to Friday without the fixed public holidays |
| `app/pricing.py` | Quotations, discount requests and authority |
| `app/deals.py` | Opportunities (bulk deals) and bookings |
| `app/assets.py` | Creative asset registry and approval |
| `app/reports.py` | Funnels and revenue by market, country, language, user, source, channel |
| `app/backup.py` | Online SQLite backups |

## Interface conventions

Presentation only: nothing below changes a rule or a permission.

* **Theme** in `.streamlit/config.toml`: Ocean Air blue `#0097CA` (from the logo) as the accent, navy `#0B2540` menu. Streamlit reads it when the app is started from the project folder. Logos in `assets/brand/` (committed; `assets/source/` is not).
* **Menu**: still one sidebar radio (key `nav`) whose options are the page labels in `ui/streamlit_app.PAGES`. `theme.NAV` gives each label its group (Workspace, Sales, Products, Insights, Admin) and icon; a new page needs an entry there (a test checks it). Group labels are placed by position, so they follow the role's menu.
* **Page header**: every page starts with `theme.page_header(title, one-line purpose, chips)`; sections inside a page use `theme.section(...)`.
* **Buttons**: `type="primary"` (filled blue) for the main action of a card or form, at most one per group; default (outlined) for the rest; destructive actions (reject, cancel, archive, deactivate, suppress, stop) get a key starting with `theme.DANGER` and show in red. Icons are Material Symbols (`icon=":material/check:"`), not emoji.
* **Tables**: always through `ui.common.table()` or `pretty_df()`: readable column names, `YYYY-MM-DD HH:MM` (UTC) times, "—" for empty text. Display only; the data is unchanged.
* **Today**: each section is a card with its count and an *Open <page>* button that switches the menu (`theme.open_page_button`).

## Approval matrix (owner decisions, 2026-12-01)

| Action | Who may approve | Enforced in |
|---|---|---|
| First-contact **email** in Spanish, no prices or terms, together with its follow-up | Amira (sales manager, owns Spanish) or System Owner | `approvals.message_approval_refusal` |
| Any message in Italian, WhatsApp, LinkedIn, reply | System Owner (or a VP) | same |
| Any message with prices, rates, discounts, a quote or a booking confirmation | System Owner (or a VP) | same + `language.is_commercial` |
| Discount up to and including 15 % | Operational Manager = Amira; never her own request | `pricing.decide_discount` + DB CHECK |
| Discount above 15 % | VP only (none yet: requests wait) | same |
| Issue a quotation | System Owner (or a VP) | `pricing.approve_quote` |
| Catalogue item, creative asset for outreach | System Owner | `catalogue`, `assets` |
| Users, passwords, roles | System Owner only | `auth` |

The System Owner is the technical administrator and has **no discount authority**. The AI approves nothing. **Any edit after approval withdraws the approval** (content hash), for messages and quotations.

## Data model (main tables)

* Access: `users`, `roles`, `access_tokens` (one-time codes: unused since 2026-12-08, kept for history), `sessions`, `audit_log`
* Markets and languages: `languages`, `markets`, `countries` (country → market, never language), `language_owners`
* Catalogue: `destinations`, `destination_regions`, `products`, `product_components`, `product_prices`, `restaurants`, `menu_categories`, `menu_items`
* Leads: `companies` (country and preferred language are separate fields), `contacts`, `social_profiles`, `company_sources` (every sighting: source URLs, reason, new or known), `discovery_runs`, `discovery_usage`, `discovery_pauses`, `discovery_cache`, `research_pages`, `company_research`, `product_matches`, `suppression`
* Outreach: `messages`, `message_versions`, `message_assets`, `message_products`, `approval_events` (append-only), `interactions`, `follow_ups`, `message_templates`, `terminology`, `creative_assets`
* Commercial: `opportunities`, `quotes`, `quote_lines`, `discount_requests`, `bookings`
* AI: `llm_calls` (purpose, tokens, outcome; no secrets)

Amounts are integers in minor units (fils, cents). Timestamps are UTC ISO-8601 text.

## Multilingual

English is the internal language. Outreach languages: **Spanish, Italian, English, Arabic**. The preferred language is detected from the company's website (`lang` attribute and words) and can be corrected by hand; a manual choice is never overridden. Messages stay in the conversation's language: the follow-up is in the first email's language and conversation. Drafts are written natively from per-language guidance and approved terminology, and a code check rejects text that is not in the message's language. Adding a language = a row in `languages` plus its stop words, opt-out line and guidance in `app/language.py`.

## Compliance by design

| Topic | What the system does |
|---|---|
| Social media | LinkedIn, Instagram, Facebook, TikTok, X are **never fetched** (`web.NEVER_FETCH`). Public profile links are recorded from search results or the company's own website and verified by a person. LinkedIn messages are sent by a person from their own account |
| OpenStreetMap | Data © OpenStreetMap contributors under ODbL: used internally, credited in the app, the lead list is never published; Overpass queried politely with an identified user agent |
| Overture Maps | Open data under CDLA Permissive 2.0, Apache 2.0 or CC0: may be stored and used commercially. Credited in the app and on each lead |
| Google Places | Off, and best left off: Google's terms forbid saving business names and addresses, and the app would keep the name, website, city and phone (docs/DISCOVERY.md) |
| Google Search grounding | Opt-in and billed. Search suggestions are stored and shown with the results, as Google requires; grounded results are never cached. Google's terms restrict collecting grounded links into a database and crawling them: review before production use (docs/DISCOVERY.md) |
| API quotas and costs | Billed discovery sources off by default; daily and monthly limits (monthly below Google's free allowance); one search per source at a time; 429/403 pause the source, never retried (`discovery_guard.py`) |
| Websites | robots.txt respected (an unreadable robots.txt, 5xx or timeout, means not allowed), polite pacing, https only, identified user agent |
| WhatsApp Business | First message only with the contact's recorded opt-in; sent by a person |
| Email | Opt-out line in the partner's language on every email; opt-outs and bounces suppress immediately and permanently; one first contact per company, then one follow-up; no third email until the company replies (`messages.two_email_limit`). The app cannot prevent an email written directly in Gmail, but it reads Gmail before each first email and follow-up. |
| Personal data | Prefer published generic addresses; every address keeps its source URL; minimal data |
| AI | Untrusted text wrapped and labelled; structured outputs validated; quotes verified; no prices, reviews, availability, partnerships or confirmations in AI drafts |

Email marketing law differs by country (Spain's LSSI, Italy's privacy code, GDPR, UAE PDPL, Latin American laws). The platform supports a cautious practice (one-to-one, relevant, published business addresses, easy opt-out) but **is not legal advice**: confirm the approach with Ocean Air's legal adviser before live sending.

## Security

| Concern | Approach |
|---|---|
| Login | Email (the username) + password. The System Owner sets each user's password and resets forgotten ones; no invitation codes (owner decision 2026-12-08). Passwords stored as scrypt hashes; 5 wrong attempts lock the account for 15 minutes |
| Passwords | scrypt, per-user salt |
| Sessions | Random, stored hashed, expire, re-checked each request; deactivation ends them at once |
| Brute force | 5 failures lock the account for 15 minutes |
| Secrets | `.env` and `data/secrets/` (OAuth tokens) are ignored by Git |
| Least privilege | Gmail scopes: `gmail.compose` + `gmail.readonly`; the app creates drafts and the person sends in Gmail |
| Environments | `dev`, `test`, `prod` use separate databases; live sending only in `prod` |
| Audit | `audit_log` and `approval_events` refuse UPDATE and DELETE |
| Backups | `python -m app.cli backup` (online, keeps 30); schedule daily in production |
| HTTPS | Behind a reverse proxy in production (see DEPLOYMENT.md) |

## Moving to PostgreSQL later

SQL is standard and all access goes through `app/db.py`. The SQLite-specific pieces are the migration runner (`executescript`), `INSERT OR IGNORE` and `printf` in a few queries; these are the places to adapt.
