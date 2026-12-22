# Phases 3 to 7: from finding partners to closing deals

Built 2026-12-01. Every phase is covered by automated tests (`tests/test_platform.py`, `tests/test_ui_smoke.py`); no test touches the internet.

| Phase | What it adds | Main files | Tables |
|---|---|---|---|
| 3 · Discovery and research | Google Search (Gemini) and Places discovery, CSV import, website research, scoring, product matching | `discovery.py`, `research.py`, `scoring.py`, `matching.py`, `config/scoring.yaml` | `discovery_runs`, `company_sources`, `social_profiles`, `research_pages`, `company_research`, `product_matches` |
| 4 · Outreach and approval | Drafts in ES/IT/EN/AR, checks, approval centre, Gmail Drafts for manual review and sending, WhatsApp/LinkedIn manual sending, creative assets | `drafting.py`, `messages.py`, `approvals.py`, `mail.py`, `assets.py` | `messages`, `message_versions`, `approval_events`, `message_assets`, `creative_assets`, `terminology` |
| 5 · Conversations | Every interaction recorded, inbox sync, opt-outs, bounces, follow-ups | `leads.py` (interactions), `inbox.py` | `interactions`, `follow_ups`, `suppression` |
| 6 · Commercial | Quotations, discount authority, opportunities (bulk deals), bookings | `pricing.py`, `deals.py` | `quotes`, `quote_lines`, `discount_requests`, `opportunities`, `bookings` |
| 7 · Reporting and operations | Market pipelines, funnels, revenue, backups | `reports.py`, `backup.py` | (reads everything) |

## First run after updating

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.cli init-db             # applies 004 (all destinations) and 005 (sales platform)
python -m pytest                      # everything passes
python -m app.cli register-assets     # the 10 email banners, as drafts
streamlit run ui/streamlit_app.py
```

Then in the app (as owner): **Creative assets** → approve the banners you want to use. **Catalogue** → approve the products you want offered (only approved products are ever mentioned). **Settings → Language owners**: Spanish = Amira, Italian = you, English and Arabic = shared pool (set automatically if Amira's account existed when you ran `init-db`).

## Phase 3: find and understand partners

Sources, limits, costs and example searches: **docs/DISCOVERY.md**. Discovery only finds *candidates*; research verifies them, and a discovered company cannot get a first-contact message before research has read its website.

0. **Lead discovery → Overture Maps (free), start here**: no key, no billing. Type, city and country; the likeliest fits come first, and the same search again gives the next ones. The first search of a city takes up to a minute.
0. **Lead discovery → OpenStreetMap (free)**: no key, no billing. Travel agencies, tour operators and 4-5 star hotels that OpenStreetMap lists with a website, by city (use the local name: *Madrid, Barcelona, Ciudad de México, Bogotá, Milano, Roma, Dubai*) plus a country code so same-named cities elsewhere are skipped. Published emails and phones come with the source link. Data © OpenStreetMap contributors (ODbL): use it internally, credit it, never publish the lead list. Quality is mixed (it includes online agencies and small shops); research and scoring sort them.
1. **Lead discovery → Google Search via Gemini** *(billed; off until `DISCOVERY_GEMINI_SEARCH_ENABLED=true`)*: e.g. *tour_operator · Madrid · Spanish*. The search runs in the prospect's language ("turoperador Madrid Dubái, Egipto o Marruecos"). Results are stored as companies, de-duplicated by website, with the pages they were found on and any public LinkedIn/Instagram links (unverified). OTAs, directories and social profiles as "websites" are skipped.
2. **Google Places** *(billed; needs a billing account and `DISCOVERY_PLACES_ENABLED=true`)*: *travel_agency · Milano · Italian · IT* finds agencies with websites.
3. **Import CSV**: exhibitor lists from FITUR (Madrid), BIT (Milan), TTG (Rimini), ATM (Dubai), association members, or contacts you collected on LinkedIn by hand. Columns: `name, website, country_iso2, city, company_type, email, phone, language, contact_name, job_title, linkedin, instagram, facebook, source_url`.
4. **Companies → Research**: reads up to 5 pages of each company's own website: published emails (own-domain, generic like info@ first, at most 4; never form placeholders or Italian PEC certified-mail addresses), phone, social links, language (visible words beat a wrong `lang` tag). If the listed page is gone, the homepage is used. Sites that block automated reading (403, robots.txt) are left for a person. The AI writes a short profile with quotes; quotes that are not on the page are dropped and counted. Then the **score** (breakdown visible) and **matched approved products** (with reasons). Fit gates (in `config/scoring.yaml`): not a travel business (airline, visa office, real estate) → not fit; in the Spanish-speaking and Italian markets the partner must sell trips abroad or already sell one of our regions (a Madrid bike-tour company selling Madrid to visitors cannot resell Dubai). UAE partners have no such gate: they sell our experiences to visitors.

Command line equivalents:
```powershell
python -m app.cli discovery-status
python -m app.cli discover --source overture --type travel_agency --location Roma --country IT --language it
python -m app.cli discover --source osm --type tour_operator --location Madrid --country ES --language es --market ES_LATAM
python -m app.cli discover --source gemini --type tour_operator --location "Ciudad de México" --language es --market ES_LATAM
python -m app.cli discover --source places --type travel_agency --location Milano --language it --region IT
python -m app.cli import-leads fitur_2027.csv --label "FITUR 2027"
python -m app.cli research --pending 10
```

**Check:** the same search twice adds no duplicates (a repeated Google search is refused unless forced; a repeated OpenStreetMap search comes from the cache); a company whose website is Spanish gets language *es*, an Italian one *it*; each lands with that language's owner (today Amira has them all), never with the System Owner. Country and language stay separate (an Italian-speaking DMC in Dubai is UAE market, Italian language).

## Phase 4: outreach with approval

1. Company page → **Draft outreach**: contact, channel (email, WhatsApp, LinkedIn), language. With AI: native, personalised, only approved products; without AI: native templates. Banners in the right language are suggested automatically (approved ones only).
2. **Outreach → My drafts**: edit (every save is a new version), choose the recipient and banners, then **Submit for approval**, or **Approve → Gmail Drafts** / **Approve and send** if you may approve it. Failing checks (red) block submission: wrong language, prices in an AI draft, reviews/awards/partnership claims, missing contact, suppressed address, WhatsApp without opt-in, second first-contact to the same company. Warnings (yellow) do not block but deserve a look: promotional claims ("guarantee", "exclusive", "the best"), a Spanish question without its opening "¿". The checks run again when you submit, so an address suppressed after drafting is caught there. AI drafts only say what a partner already sells when code finds that destination on the partner's own website; read every draft before submitting, as the free-tier lite model still makes small slips (a typo, mixing "Lei" and "voi").
3. **Approval centre**: Amira sees and approves first-contact emails without prices in her languages. Everything else waits for you; the reason is shown.
4. **Outbox → Create Gmail draft** (in test mode it is addressed to `TEST_EMAIL_ADDRESS` and shows the real recipient in the subject). Open the linked Gmail draft, review it, and send it from Gmail. Return to Ocean Air and press **Check Gmail**: the app records what was sent, starts reply tracking, and cancels what was deleted in Gmail. WhatsApp: *Open in WhatsApp* then *I sent it*. LinkedIn: copy, send from your own account, *I sent it*.

**Check:** edit an approved message → it is a draft again (v2) and cannot be placed in Gmail until re-approved. The app verifies the sent copy by its Message-ID when reconciling. Sending happens in Gmail, so Gmail's own sending limits apply; the app cannot block a user from sending directly in Gmail.

## Phase 5: conversations

* **Check inbox for replies** (or `python -m app.cli sync-inbox`): each reply becomes an inbound interaction. Rules first: bounce, opt-out ("baja", "cancellami", "unsubscribe", "إلغاء الاشتراك"), out-of-office, not interested. An opt-out or bounce suppresses the address immediately and cancels follow-ups. Other replies are classified by the AI with a confidence; you can correct any label.
* **One follow-up**, automatic: written and approved with the first email, sent from the seller's Gmail 3 business days later (`FOLLOWUP_BUSINESS_DAYS`, 0 = none) if nobody replied. The app checks every 30 minutes while it is open; `python -m app.cli followups` does one check without it. *Outreach → Follow-ups and inbox* lists what is planned, with **Do not send it**.
* Company page → **Timeline**: every email in and out, WhatsApp, LinkedIn, call, meeting and note. Record calls and meetings there.

## Phase 6: quotations, discounts, bulk deals

1. Add an internal **reference price** to the product (Catalogue → prices). Public website and menu prices are never used for B2B quotes.
2. **Deals and quotations → New quotation**: product, quantity, unit price. If the price is below the reference, the discount % is calculated and a discount request is raised (reason required).
3. **Discount approvals**: up to and including 15 % → Amira (Operational Manager), never her own requests. Above 15 % → VP (create a VP user when Ocean Air names one). You have no discount authority.
4. **Submit** the quotation (refused while discounts are pending) → you **approve** it → **Draft the quotation email** (commercial: only you approve it) → send. Editing an approved quotation withdraws its approval and its discounts.
5. **Opportunities** track bulk deals (e.g. "Egypt group series 2027, 10 groups a year") through prospecting → won/lost (lost needs a reason). **Bookings** record confirmed business for revenue reporting.

## Phase 7: reporting and operations

* **Dashboard**: what waits for you, then pipeline and funnel for Consolidated, Spanish-speaking, Italy, UAE.
* **Sales analytics**: by market, country, language, assigned user, lead source; by channel; revenue and bookings; AI usage. Every rate shows its counts.
* `python -m app.cli report --by language`, `python -m app.cli backup`, `python -m app.cli purge-places`.

## What needs your accounts (not done by me)

| Item | Why | Guide |
|---|---|---|
| `DISCOVERY_GEMINI_SEARCH_ENABLED=true` (billing optional) | Needs billing (Gemini 2.5 is closed to new users; Gemini 3 has no free search); the app tries `GEMINI_SEARCH_MODELS` in order | docs/SETUP-GOOGLE.md, docs/DISCOVERY.md |
| Places API key (optional) + `DISCOVERY_PLACES_ENABLED=true` | Places discovery needs a billing account; Google's terms do not allow saving its results; Overture Maps is the free alternative | docs/SETUP-GOOGLE.md, docs/DISCOVERY.md |
| Gmail OAuth client + `gmail-connect` | Sending and reply sync from your mailbox | docs/SETUP-GOOGLE.md |
| Legal check of email outreach rules per country | Spain, Italy, UAE, Latin America differ | ARCHITECTURE.md, Compliance |
