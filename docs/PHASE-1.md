# Phase 1: Foundations

## Objective

Give the platform a safe base before any business feature: configuration per environment, a database schema that already models markets, languages, companies and contacts, users with roles, owner-controlled access, login, and an audit trail of every action.

## How access works

Everyone logs in with their **email address (the username) and a password**. Invitation codes were removed on 2026-12-08 (owner decision): during testing the System Owner uses every account himself.

1. **You (System Owner)** create your account once with `python -m app.cli create-owner` and log in with email and password.
2. **Adding a user (e.g. Amira):** in the app, *Users and access → Add a user*: email, name, job title, role and a password. Give the password to the person privately. (Or `python -m app.cli create-user`.)
3. **Forgotten password:** *Users and access → Set a new password* (or `python -m app.cli set-password --email X`). It logs them out everywhere and clears a lock-out.
4. **Removing access:** *Activate or deactivate a user → Deactivate*. Their open sessions end immediately.
5. **If you forget your own password:** `python -m app.cli reset-owner-password` on the computer that runs the app.

Why it is safe enough for now: passwords are stored only as scrypt hashes, must be at least 12 characters with upper case, lower case and a digit, and 5 wrong attempts lock the account for 15 minutes. Only the owner creates users and sets passwords. Every login, failed attempt and change is in the audit log (never the password).

## Files

| File | Purpose |
|---|---|
| `app/config.py` | Settings from `.env`; refuses a missing or weak `TOKEN_PEPPER` |
| `app/db.py` | SQLite connection (foreign keys on, WAL), transactions, migration runner |
| `app/migrations/001_foundations.sql` | Schema and seed data |
| `app/migrations/002_invitation_login.sql` | Email + password login (its one-time codes are unused since 2026-12-08) |
| `app/security.py` | Password hashing, session ids and their hashing |
| `app/rbac.py` | Permissions and what each role can do |
| `app/auth.py` | Users, passwords, login, sessions |
| `app/audit.py` | Append-only audit log |
| `app/cli.py` | Owner administration from the terminal |
| `ui/streamlit_app.py` | Login, dashboard, users and access, audit log |
| `tests/` | Automated tests |

## Tables

`roles`, `languages`, `markets`, `countries`, `company_types` (reference data, seeded) · `users`, `access_tokens` (one-time codes, unused since 2026-12-08), `sessions` · `audit_log` · `companies`, `contacts`, `suppression` (used from Phase 3) · `schema_migrations`.

## Settings in `.env`

| Setting | Meaning |
|---|---|
| `APP_ENV` | `dev` on your PC, `prod` on the company server. Each has its own database file |
| `TOKEN_PEPPER` | Secret used to scramble login sessions before saving. Generate with `python -m app.cli new-secret` |
| `GEMINI_API_KEY` | Used from Phase 3 |
| `TEST_EMAIL_ADDRESS` | The only address emails may go to while testing |
| `SESSION_TTL_MINUTES` | How long you stay logged in (default 480 = 8 hours) |

## Run and verify (Windows PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.cli init-db          # applies any new migration
python -m pytest                   # all tests pass
streamlit run ui/streamlit_app.py
```

Then:
* Log in with email and password only.
* *Users and access → Add a user* with role `sales_manager`, a made-up email and a password.
* In a private browser window, log in with that email and password. You land on *Today* with role `sales_manager` and no *Users and access* page.
* Back as owner: *Set a new password* for the test user. Their window is logged out at the next click; the old password no longer works.
* Back as owner: deactivate the test user and refresh their window: they are logged out.
* *Audit log* shows all of it.

## Not in this phase

Gemini, Gmail, research, drafting and approvals.
