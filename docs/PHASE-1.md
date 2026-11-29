# Phase 1: Foundations

## Objective

Give the platform a safe base before any business feature: configuration per environment, a database schema that already models markets, languages, companies and contacts, users with roles, owner-controlled access, login, and an audit trail of every action.

## How access works

1. **You (System Owner)** create your account once with `python -m app.cli create-owner` and log in with email and password. No code needed.
2. **Adding a user (e.g. Amira):** in the app, *Users and access → Add a user*. The system creates the account with no password and shows a one-time code such as `OA-7KQ2-M9XD-4RTW-PZ3H-8NCV`. Send it to her privately.
3. **Her first visit:** she opens the app, picks *First time or reset password*, enters her email, the code and a password of her own. The code is now used up. From then on she logs in with email and password only.
4. **Forgotten password:** *Users and access → New code*. It works the same way and logs her out everywhere.
5. **Removing access:** *Activate or deactivate a user → Deactivate*. Her open sessions end immediately.
6. **If you forget your own password:** `python -m app.cli reset-owner-password` on the computer that runs the app.

Why it is safe: the code is only a one-time key to set a password; it expires (default 7 days), works once, can be cancelled, and is stored only as a hash. You never know anyone's password. Every login, failed attempt, code and change is in the audit log.

## Files

| File | Purpose |
|---|---|
| `app/config.py` | Settings from `.env`; refuses a missing or weak `TOKEN_PEPPER` |
| `app/db.py` | SQLite connection (foreign keys on, WAL), transactions, migration runner |
| `app/migrations/001_foundations.sql` | Schema and seed data |
| `app/migrations/002_invitation_login.sql` | Switch to one-time codes and email + password login |
| `app/security.py` | Password hashing, code generation and hashing |
| `app/rbac.py` | Permissions and what each role can do |
| `app/auth.py` | Users, codes, login, sessions |
| `app/audit.py` | Append-only audit log |
| `app/cli.py` | Owner administration from the terminal |
| `ui/streamlit_app.py` | Login, dashboard, users and access, audit log |
| `tests/` | Automated tests |

## Tables

`roles`, `languages`, `markets`, `countries`, `company_types` (reference data, seeded) · `users`, `access_tokens` (one-time codes), `sessions` · `audit_log` · `companies`, `contacts`, `suppression` (used from Phase 3) · `schema_migrations`.

## Settings in `.env`

| Setting | Meaning |
|---|---|
| `APP_ENV` | `dev` on your PC, `prod` on the company server. Each has its own database file |
| `TOKEN_PEPPER` | Secret used to scramble codes and sessions before saving. Generate with `python -m app.cli new-secret` |
| `GEMINI_API_KEY` | Used from Phase 3 |
| `TEST_EMAIL_ADDRESS` | The only address emails may go to while testing |
| `SESSION_TTL_MINUTES` | How long you stay logged in (default 480 = 8 hours) |
| `TOKEN_DEFAULT_TTL_DAYS` | How long a one-time code stays valid, 1 to 30 days (default 7) |

## Run and verify (Windows PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.cli init-db          # applies any new migration
python -m pytest                   # all tests pass
streamlit run ui/streamlit_app.py
```

Then:
* Log in with email and password only.
* *Users and access → Add a user* with role `sales_manager` and a made-up email. Copy the code.
* In a private browser window: *First time or reset password*, enter that email, the code, and a password. You land on the dashboard with role `sales_manager` and no *Users and access* page.
* Try the same code again: it is refused.
* Back as owner: deactivate the test user and refresh their window: they are logged out.
* *Audit log* shows all of it.

## Not in this phase

Gemini, Gmail, research, drafting and approvals.
