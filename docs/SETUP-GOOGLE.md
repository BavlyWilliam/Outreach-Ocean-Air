# Google setup: Gemini search, Places, Gmail

All three live in one Google Cloud project. Use a project owned by Ocean Air for production.

## 0. Running on the free tier (current setup)

Everything except Google Search discovery and Places works on a free Gemini key:

* Each Gemini model has its own small daily allowance. The app uses a **chain**: drafting tries `GEMINI_MODEL` first; catalogue import, research and reply classification start on `GEMINI_LIGHT_MODEL`; both fall back along `GEMINI_FALLBACK_MODELS` when a model is out of quota or overloaded. `llm_calls.model` records which model answered.
* When every model in the chain is out of quota, jobs stop with a clear message (no endless retries). Allowances reset daily (midnight US Pacific time). Re-run the job the next day: imports skip what is done.
* Research keeps working without AI: emails, phones, social links and language come from code; only the summary needs the AI.
* Discovery: use **OpenStreetMap** (free) and **CSV** imports.

## 1. Gemini with Google Search grounding (lead discovery, needs billing)

The key in `.env` works for normal Gemini calls (catalogue import, research, drafting), but Google Search grounding answered **429 quota exceeded**: grounded search needs a key on a project with **billing enabled**.

1. https://aistudio.google.com → *Get API key* → choose (or create) the Google Cloud project → *Set up billing*.
2. Put the key in `.env` as `GEMINI_API_KEY`.
3. Test: `python -m app.cli discover --source gemini --type tour_operator --location Madrid --language es`

Google charges per grounded search beyond the free allowance; see the Gemini API pricing page. Each search is one run in the app.

## 2. Places API (New)

1. https://console.cloud.google.com → *APIs & Services* → *Enable APIs* → **Places API (New)**.
2. *Credentials* → *Create credentials* → *API key* → *Restrict key* → API restrictions: Places API (New) only.
3. `.env`: `GOOGLE_PLACES_API_KEY=...`
4. Test: `python -m app.cli discover --source places --type travel_agency --location Milano --language it --region IT`

Terms: the app keeps the place id permanently and other Places data for 30 days only (`python -m app.cli purge-places` clears older data; schedule it weekly).

## 3. Gmail (sending and reply tracking)

Testing uses **your own Gmail**; production uses the **Ocean Air Google Workspace** mailboxes.

1. Console → *Enable APIs* → **Gmail API**.
2. *OAuth consent screen*: for testing choose *External*, add your Gmail address as a test user. For production on Google Workspace choose *Internal* (only company accounts can connect).
3. Scopes: `https://www.googleapis.com/auth/gmail.send` and `https://www.googleapis.com/auth/gmail.readonly` (nothing else; the app never deletes or modifies mail).
4. *Credentials* → *Create credentials* → *OAuth client ID* → **Desktop app** → download the JSON.
5. Save it as `data/secrets/gmail_client_secret.json` (the folder is ignored by Git).
6. `python -m app.cli gmail-connect` → log in with your app email and password → your browser opens → choose your Gmail → allow. The token is saved as `data/secrets/gmail_token_user<ID>.json`.
7. Keep `OUTBOUND_MODE=test` and `TEST_EMAIL_ADDRESS=<your address>` while testing: every email goes to you, with the real recipient shown in the subject.

Amira connects her own company mailbox the same way, logged in as herself, on the machine that runs the app. Each person sends from their own mailbox.

**Going live** (only with your explicit decision): on the production server set `APP_ENV=prod` and `OUTBOUND_MODE=live`. The app refuses `live` in any other environment.
