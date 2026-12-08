# Your setup: three accounts on your laptop

The app runs only on your laptop for now (`APP_ENV=dev`, `OUTBOUND_MODE=test`). Three app accounts, each with one job:

| App account | Role | Job | Gmail connected? |
|---|---|---|---|
| `bavlywilliamwork@gmail.com` | owner (System Owner) | Approves every message, manages users and settings, holds the stop switch. Sends no outreach. In test mode every Gmail draft is addressed here. | No (not needed) |
| `m.desouki150@gmail.com` | sales_agent | Italian leads: drafts, submits, places its approved emails in its own Gmail and sends them from there. Cannot approve. | Yes |
| `amira.ayman@oceanairtravels.com` | sales_manager | Amira, Operations Director. Spanish leads, the same way, from her company mailbox. May also approve Spanish first-contact emails without prices, and discounts up to 15 %. | Yes |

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
python -m pytest                       # 153 passed
streamlit run ui/streamlit_app.py
```

Log in as `bavlywilliamwork@gmail.com` with your usual password (forgotten: `python -m app.cli reset-owner-password`).

## 2. Accounts (once, in the app as the owner)

Everyone logs in with an email address and a password; you set the passwords (no invitation codes since 2026-12-08). During testing you use all three accounts yourself.

1. *Users and access → Edit a user* → `m.desouki150@gmail.com`: it is still called "Amira Marmora" from testing. Enter the name and job title Italian prospects should see in the signature, role **sales_agent**, Save. Its password is the one set on 29 November; if unknown, *Set a new password*.
2. *Add a user* → email `amira.ayman@oceanairtravels.com`, full name "Amira Ayman", job title (as in her signature), role **sales_manager**, a password of your choice → *Create user*. If the table already lists her with login status *no password yet* (made with a code that was never used), use *Set a new password* instead.
3. *Settings → Language owners*, with the "also move…" box ticked: **Italian** → the Italian account, Save; **Spanish** → Amira Ayman, Save. On today's data that moves 21 Italian companies with 12 drafts and 18 Spanish companies with 8 drafts. Not-fit companies stay where they are. Draft #5 (Bravo Bike) stays too: it's Spanish, but the company is marked English. Cancel it.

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
4. Seller tab: **Check whether it was sent**. The company becomes *contacted* and follow-ups are scheduled.

To stop everything at once: *Settings → Stop all outreach* (only the admin can resume).

## Later: going live

When the tests look right, the switch is `APP_ENV=prod` and `OUTBOUND_MODE=live` (docs/SETUP-GOOGLE.md). `prod` uses its own empty database, so accounts, catalogue and leads are set up there again.
