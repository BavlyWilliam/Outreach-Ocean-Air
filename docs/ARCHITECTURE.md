# Architecture

## Shape

```
Streamlit UI  ─┐
               ├──>  app/ services (auth, leads, research, drafting, approvals...)  ──>  SQLite
CLI (owner) ───┘            │
                            ├──> Gemini API (research summaries, drafts; validated with Pydantic)
                            ├──> Company websites and search (read only, robots.txt respected)
                            └──> Gmail API (send only after approval; test address only while testing)
```

* **All rules live in Python services**, not in the UI and not in AI prompts. The UI and CLI only call services; every service checks permissions and writes the audit log. This is what makes "AI can draft but never approve" and "discounts above 15% need the VP" enforceable.
* **SQLite now, PostgreSQL later.** SQL is kept standard and all access goes through `app/db.py`, so moving to PostgreSQL when the app is deployed for several users is a contained change.
* **One database per environment** (`dev`, `test`, `prod`), chosen by `APP_ENV`.

## Shared use (you and Amira)

SQLite is a single file on one computer. If Amira ran her own copy, she would have her own separate database. For shared use the app is deployed once on a server (HTTPS) and both of you open it in a browser with your own login, so everything lands in one database. During testing it all runs on the owner's PC.

## Security model

| Concern | Approach |
|---|---|
| Login | Email + password. New users first redeem a one-time code issued by the owner to choose their own password |
| Passwords | scrypt with per-user salt |
| One-time codes | `OA-XXXX-XXXX-XXXX-XXXX-XXXX` (100 random bits), shown once, stored as HMAC-SHA256 with a server secret (`TOKEN_PEPPER`), single use, expire in 1-30 days (default 7), cancellable. Purposes: activation, password reset. The owner never sets or sees anyone's password |
| Sessions | Random id stored hashed, expire after `SESSION_TTL_MINUTES`, re-checked on every request |
| Removing access | Deactivate the user: open sessions end at once |
| Brute force | 5 failed logins or code attempts lock the account for 15 minutes |
| Who manages access | Only the `owner` role has `users.manage`; the owner role cannot be assigned; nobody can change their own role |
| Audit | Append-only `audit_log` (database triggers block UPDATE and DELETE); secrets are redacted |

## Roles

| Role | Who | Can |
|---|---|---|
| owner | System Owner | Everything, including users and tokens |
| sales_manager | Amira | Leads, drafts, approve messages, send, quotes, approve discounts up to 15% |
| vp | VP | Approve discounts above 15% and special arrangements |
| sales_agent | future staff | Leads, research, drafts, quotes; cannot approve |
| viewer | read-only | Dashboards |

Rule planned for Phase 4/5: nobody approves their own message or discount request.

## Markets and languages

Country (where a company is) and preferred language (how they want to be addressed) are separate fields. Markets (`ES_LATAM`, `IT`, `UAE`) group countries and carry a default owner. Adding a language or market is a row in a table, not a code change.
