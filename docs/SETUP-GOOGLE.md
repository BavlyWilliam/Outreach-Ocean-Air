# Google setup: Gemini search, Places, Gmail

All three live in one Google Cloud project. Use a project owned by Ocean Air for production.

## 0. Running on the free tier (current setup)

Everything except Google Search discovery and Places works on a free Gemini key:

* Each Gemini model has its own small daily allowance. The app uses a **chain**: drafting tries `GEMINI_MODEL` first; catalogue import, research and reply classification start on `GEMINI_LIGHT_MODEL`; both fall back along `GEMINI_FALLBACK_MODELS` when a model is out of quota or overloaded. `llm_calls.model` records which model answered.
* When every model in the chain is out of quota, jobs stop with a clear message (no endless retries). Allowances reset daily (midnight US Pacific time). Re-run the job the next day: imports skip what is done.
* Research keeps working without AI: emails, phones, social links and language come from code; only the summary needs the AI.
* Discovery: use **Overture Maps** and **OpenStreetMap** (both free) and **CSV** imports. The two Google discovery sources are billed and stay **off** until you enable them in `.env` (see docs/DISCOVERY.md for limits and costs).

## 1. Gemini with Google Search grounding (lead discovery, needs billing)

The key in `.env` works for normal Gemini calls (catalogue import, research, drafting), but Google Search grounding answered **429 quota exceeded**: grounded search needs a key on a project with **billing enabled**.

1. https://aistudio.google.com → *Get API key* → choose (or create) the Google Cloud project. A free key cannot search with the normal models any more (see *Cost* below): grounded search needs billing, unless the Gemini Live trial shows a Live model can do it.
2. Put the key in `.env` as `GEMINI_API_KEY`, and switch the source on: `DISCOVERY_GEMINI_SEARCH_ENABLED=true`.
3. Check: `python -m app.cli discovery-status` should say *Ready* for Google Search via Gemini.
4. Test: `python -m app.cli discover --source gemini --type tour_operator --location Madrid --language es --limit 5`

Cost (Google's pricing and models pages, checked 2026-12-20): on the free tier, Gemini 3 Flash-Lite models cannot search (their free quota for it is 0), and Gemini 2.5 Flash and Flash-Lite, which could, are now closed to new API users ("no longer available to new users", seen on this project's key 2026-12-20). Google lists Google Search as supported on the free tier of the Live model `gemini-3.1-flash-live-preview`; `scripts/live_search_check.py` tests that on your key. On a paid project Gemini 3 models include 5,000 grounded prompts a month, then $14 per 1,000 search queries (one prompt can run several). The app tries the models in `GEMINI_SEARCH_MODELS` in order and moves on when one is at its limit, so with no billing every model is refused (quota 0) and the source rests until 08:00 UTC; a model Google has retired for the key rests for 30 days. The app's limits (`DISCOVERY_GEMINI_DAILY_LIMIT`, `DISCOVERY_GEMINI_MONTHLY_QUERY_LIMIT`, default 10 a day and 4,000 a month) keep you inside the free allowance; raising the monthly limit above it is your decision to pay. A 429 "quota" answer pauses the source until 08:00 UTC instead of retrying. Also set a budget alert on the project.

**Not recommended for finding leads:** the "Grounding with Google Search" section of the Gemini API terms forbids collecting its links by automated means and using them to choose pages to crawl (see docs/DISCOVERY.md).

## 2. Places API (New)

**Not recommended.** Google's terms forbid saving business names and addresses outside its services, which is what this app does with Places results (docs/DISCOVERY.md, *Google's terms for Places*). Use Overture Maps instead: free, no key, no card. The steps below are for the case that Google or Ocean Air's legal adviser clears it.

**Use a separate Google Cloud project for Places**, not the one your Gemini key belongs to. Places needs a billing account; linking one to the Gemini key's project moves that project to the Gemini *paid* tier (Google requires a prepaid credit), and drafting and research would then be billed too. Billing is linked per project, so a Places-only project leaves the Gemini key on the free tier.

1. https://console.cloud.google.com → new project (e.g. `oceanair-places`) → link the billing account → *APIs & Services* → *Enable APIs* → **Places API (New)**.
2. *Credentials* → *Create credentials* → *API key* → *Restrict key* → API restrictions: Places API (New) only.
3. `.env`: `GOOGLE_PLACES_API_KEY=...` and `DISCOVERY_PLACES_ENABLED=true`.
4. Test: `python -m app.cli discover --source places --type travel_agency --location Milano --language it --region IT --limit 10`

Cost: each search is one Text Search request asking for the website field, which Google bills as *Text Search Enterprise*: 1,000 free a month, then $35 per 1,000 (pricing page, 2026-12-05). The app asks for one page only (at most 20 results) and its limits (`DISCOVERY_PLACES_DAILY_LIMIT` 20, `DISCOVERY_PLACES_MONTHLY_LIMIT` 900) stay under the free allowance. Also set Google's own cap, which holds even if the key is used outside the app: *Places API (New) → Quotas → Text Search requests per day* = **30** (30 × 31 = 930, under the 1,000 free). A budget alert only sends an email; it does not stop charges.

What the app does: it keeps the place id permanently and clears the search snippet after 30 days, but the name, website, city and phone stay on the company (`python -m app.cli purge-places` clears older data; schedule it weekly).

## 3. Gmail (sending and reply tracking)

Each seller connects **their own** mailbox; the admin does not need one. Your current setup (docs/SETUP-LOCAL.md): the Italian seller account uses `m.desouki150@gmail.com`, Amira's account uses `amira.ayman@oceanairtravels.com` (Ocean Air runs on Google Workspace, so the Gmail API works for it).

1. Console → *Enable APIs* → **Gmail API**.
2. *OAuth consent screen* (Google Auth Platform → Audience): user type **External**, publishing status **Testing**, and add **both** seller addresses as test users. *Internal* would allow only @oceanairtravels.com accounts, which shuts out the gmail.com seller.
3. Scopes: `https://www.googleapis.com/auth/gmail.compose` and `https://www.googleapis.com/auth/gmail.readonly`. Compose is needed to create Gmail drafts; the app does not call Gmail's send method. Because the app requests a new scope, reconnect any mailbox that was authorized before this change.
4. *Credentials* → *Create credentials* → *OAuth client ID* → **Desktop app** → download the JSON.
5. Save it as `data/secrets/gmail_client_secret.json` (the folder is ignored by Git).
6. For each seller: `python -m app.cli gmail-connect` → log in with **that seller's app email and password** → your browser opens → choose **the same Google account** → allow. The app refuses a different Google account (it deletes that token and tells you), so the Italian emails can't end up in Amira's mailbox or the reverse. The token is saved as `data/secrets/gmail_token_user<ID>.json`.
7. Keep `OUTBOUND_MODE=test` and `TEST_EMAIL_ADDRESS=bavlywilliamwork@gmail.com` while testing: each Gmail draft is addressed to the admin, with the real recipient shown in the subject. The seller reviews and sends it from Gmail.

**Every 7 days:** Google ends the connections of an External app in *Testing* after 7 days. The app then says "Your Gmail connection has expired"; run step 6 again for that seller. Publishing the app removes the limit, but Gmail's scopes then need Google's verification.

**If Google says the app is blocked:** a Google Workspace admin can block any OAuth app for company accounts. Ask Ocean Air's Workspace admin to allow it (Admin console → Security → API controls → App access control).

**Going live** (only with your explicit decision): set `APP_ENV=prod` and `OUTBOUND_MODE=live`. The app refuses `live` in any other environment. `prod` uses its own, empty database (`data/oceanair_prod.sqlite3`), so users, catalogue and leads are set up there again. Live mode puts the real prospect's address in the Gmail draft; the seller still reviews and sends it.
