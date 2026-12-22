# Your setup: three accounts on your laptop

The app runs only on your laptop. During testing it ran with `APP_ENV=dev` and `OUTBOUND_MODE=test`; since going live (2026-12-20, §6) it runs with `APP_ENV=prod` and `OUTBOUND_MODE=live` on the same database. Three app accounts, each with one job:

| App account | Role | Job | Gmail connected? |
|---|---|---|---|
| `bavlywilliamwork@gmail.com` | owner (System Owner) | Approves every message, manages users and settings, holds the stop switch. Sends no outreach. In test mode every Gmail draft is addressed here. | No (not needed) |
| `m.desouki150@gmail.com` | sales_agent | "Testing account", used while testing. Owns no language since 2026-12-20, so no outreach goes out from it. Cannot approve. | Yes |
| `amira.ayman@oceanairtravels.com` | sales_manager | Amira Elqadey, Operations Director. Owns every language, so every email goes out from her Ocean Air mailbox (Drafts, or sent by the app with live sending on). May also approve first-contact emails without prices in her languages, and discounts up to 15 %. | Yes |

**No VP account (decided 2026-12-07).** The team's task is finding leads. The VP (Hamada) follows only closed deals and near-closed opportunities. Anything above Amira's authority, such as a discount over 15 %, she takes to him outside the app, and the app keeps it blocked.

If you work in Amira's account yourself, her approval rights are yours in practice. To send every Spanish email to the admin for approval as well, give her account the `sales_agent` role (*Users and access → Edit a user*).

## 1. Settings file (once)

Open a terminal **in the project folder** (the one that contains `app` and `ui`):

```powershell
cd "E:\My Files\Importnat files and shit\AI projects Portofolio\Ocean Air project\Docuemnts\Ocean-air-b2b"
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt        # adds dnspython (email-domain check)
python -m app.cli new-secret           # prints a random value
```

Open `.env` in VS Code and fill in three lines, then save:

```
TOKEN_PEPPER=<the value new-secret printed>
GEMINI_API_KEY=<your key from Google AI Studio>
TEST_EMAIL_ADDRESS=bavlywilliamwork@gmail.com
```

`TOKEN_PEPPER` is the app's own secret key. The database stores login sessions only as fingerprints made with this key, so someone holding a copy of the database, but not your `.env`, can't use them. Make it once and keep it. Changing it logs everyone out; passwords keep working.

Check, then start (stop a running Streamlit with Ctrl+C first: settings are read at start):

```powershell
python -m pytest                       # 322 passed
streamlit run ui/streamlit_app.py
```

Log in as `bavlywilliamwork@gmail.com` with your usual password (forgotten: `python -m app.cli reset-owner-password`).

## 2. Accounts (once, in the app as the owner)

Everyone logs in with an email address and a password; you set the passwords (no invitation codes since 2026-12-08). During testing you use all three accounts yourself.

1. *Users and access → Edit a user* → `m.desouki150@gmail.com`: it is still called "Amira Marmora" from testing. Enter the name and job title Italian prospects should see in the signature, role **sales_agent**, Save. Its password is the one set on 29 November; if unknown, *Set a new password*.
2. *Add a user* → email `amira.ayman@oceanairtravels.com`, full name "Amira Elqadey" (as she signs), job title (as in her signature), role **sales_manager**, a password of your choice → *Create user*. If the table already lists her with login status *no password yet* (made with a code that was never used), use *Set a new password* instead.
3. *Settings → Language owners*, with the "also move…" box ticked: **Italian** → the Italian account, Save; **Spanish** → Amira Elqadey, Save. On today's data that moves 21 Italian companies with 12 drafts and 18 Spanish companies with 8 drafts. Not-fit companies stay where they are. Draft #5 (Bravo Bike) stays too: it's Spanish, but the company is marked English. Cancel it.

## 3. Gmail (once, then every 7 days)

Follow docs/SETUP-GOOGLE.md §3 (OAuth client, *External*, *Testing*, both seller addresses as test users, the JSON in `data\secrets\gmail_client_secret.json`). Then, once per seller:

```powershell
python -m app.cli gmail-connect        # log in as that seller's app account, then pick the SAME Google account
```

The app refuses a different Google account. Google ends these connections after 7 days while the app is in *Testing*; the app then says so, and you run `gmail-connect` again for that seller. Ocean Air's mail is on Google Workspace, so Amira's address works with Gmail; if Google says the app is blocked, the Workspace admin has to allow it. Amira should do her own sign-in, or at least know it's done: the app reads replies in her inbox and puts drafts there under her name.

## 4. Before the first real drafts

All 106 catalogue items are still drafts, so the AI can't mention any tour. In *Catalogue*, approve the items you want prospects to hear about, then make the drafts again (cancel the old ones, *Draft outreach*), so the emails name real products.

## 5. Every day

Open two browser tabs at http://localhost:8501: one logged in as the admin, one as the seller you're working as (each tab keeps its own login; refreshing a tab logs it out). Start on **Today** in both.

One test run end to end, Italian:
1. Seller tab: open a qualified company → *Draft outreach* → *Outreach → My drafts* → **Submit**.
2. Admin tab: *Today* shows it → *Outreach → Approval centre* → **Approve**.
3. Seller tab: *Outbox* → **Create Gmail draft** → open it in the m.desouki150 Gmail: it is addressed to bavlywilliamwork (test mode), with the real recipient in the subject → **Send**.
4. Seller tab: **Check Gmail**. The company becomes *contacted* and its follow-up is planned (*Outreach → Follow-ups and inbox*). In test mode it goes to you too.

To stop everything at once: *Settings → Stop all outreach* (only the admin can resume).

## 6. Going live (2026-12-20)

Real addresses, the same database, and the owner's live-sending switch. In this order:

1. Stop Streamlit (Ctrl+C). Back up the database **before** changing `.env`:
   ```powershell
   python -m app.cli backup
   ```
2. In `.env`, set these lines (change them if they are there, add them if not), and delete any `COMPANY_WEBSITE` line (no website under the signature):
   ```
   APP_ENV=prod
   OUTBOUND_MODE=live
   DATABASE_PATH=data/oceanair_dev.sqlite3
   DAILY_EMAIL_LIMIT=100
   ```
   `prod` would otherwise open a new, empty database; `DATABASE_PATH` keeps the current one (users, leads, drafts, Gmail connections). Check:
   ```powershell
   python -m app.cli init-db     # must say: Database ready: ...\data\oceanair_dev.sqlite3 (environment: prod)
   python -m pytest              # 322 passed (the tests never read .env)
   streamlit run ui/streamlit_app.py
   ```
   If `init-db` says `oceanair_prod`, the `DATABASE_PATH` line is wrong: fix it before going on.
3. *Users and access → Edit a user* → Amira: full name `Amira Elqadey`, Save. Her signature changes on every email from now on; her Gmail connection stays (it belongs to her account, not her name).
4. *Settings → Sending* → **Run the go-live clean-up**. It unlinks the [TEST] Gmail drafts from their approved emails, adds the banner to every unsent first contact that has none, and takes Qatar out of the destination lists of unsent drafts (Qatar is a desert-safari option only); approved ones that change go back to the Approval centre. It lists which [TEST] drafts to delete.
5. In Gmail, **delete** every draft whose subject starts with `[TEST →` (in m.desouki150's mailbox and in Amira's). Do not send them: they are addressed to you.
6. First email, with no risk: *Outreach → Approval centre* → **Approve** one email. Open Amira's Gmail Drafts: it must be addressed to the real partner, no [TEST] in the subject, the banner on top, signed Amira Elqadey, no website line. That is exactly what the app sends.
7. From then on, in *Outreach → Approval centre*, each email has two buttons: **Approve → Gmail Drafts** (Amira sends it from Gmail) and **Approve and send** (tick the confirm box that names the recipient and Amira's mailbox; it goes out at once). With two or more waiting, the top of the page offers **Approve all → Gmail Drafts** and **Approve all and send** (tick its confirm box first; at most `DAILY_EMAIL_LIMIT` a day, `SEND_GAP_SECONDS` apart, 5 by default). Sent emails appear in *Outreach → Sent*, the company becomes *contacted*, and its one follow-up is planned for 3 business days later. The app sends it by itself while it is open; approving the email approved it too.

To stop everything: *Settings → Stop all outreach*. Back to test mode: `APP_ENV=dev`, `OUTBOUND_MODE=test`, and remove the `DATABASE_PATH` line. Google ends Amira's Gmail connection every 7 days while the Google app is in *Testing*: when a send says her Gmail is not ready, run `python -m app.cli gmail-connect` as Amira.
