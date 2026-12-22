# Deployment for company use (you and Amira)

SQLite is one file on one machine, so the app runs once on a server and both of you use it in the browser. Each person logs in with their own account; everything lands in one database.

## Recommended shape

* A small Linux VM (1–2 vCPU, 2 GB RAM) in a region near Dubai, e.g. a cloud provider's Middle East or Europe region.
* Python 3.12+, this repository, a `.env` with `APP_ENV=prod` and a **new** `TOKEN_PEPPER`.
* Streamlit bound to localhost; **Caddy** in front for HTTPS with an automatic certificate:

```
b2b.oceanairtravels.com {
    reverse_proxy 127.0.0.1:8501
}
```

* Run Streamlit as a service (systemd) with `streamlit run ui/streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true`.
* Firewall: only 22 (SSH, key-only) and 443 open.

## Steps

1. Push the repository to a **private** GitHub repo (`.env`, `data/`, `backups/`, `assets/source/`, `assets/design/` are ignored).
2. On the server: clone, `python -m venv .venv`, `pip install -r requirements.txt`, copy your `.env` to the server over SSH (never through GitHub: it is ignored there), then set `APP_ENV=prod` and replace `TOKEN_PEPPER` with a new one from `python -m app.cli new-secret`.
3. `python -m app.cli init-db`, `python -m app.cli create-owner`, `python -m app.cli register-assets`.
4. Copy the catalogue data in: `python -m app.cli import-file catalogue_data/morocco_collection_2026_27.json`, `... al_khayma_heritage_dubai.json`, `python -m app.cli import-website`.
5. Add Amira: *Users and access → Add a user* (role sales_manager) with a password → give it to her privately. If she forgets it: *Set a new password*.
6. `python -m app.cli set-language-owner --language es --email <amira's address>`
7. Gmail: Workspace OAuth client (*Internal*), then each of you runs `gmail-connect` once (see SETUP-GOOGLE.md).
8. Only when you decide to go live: `OUTBOUND_MODE=live` in the production `.env`.

## Scheduled jobs (cron, as the app user)

```
0 2 * * *   cd /srv/oceanair && .venv/bin/python -m app.cli backup
0 3 * * 0   cd /srv/oceanair && .venv/bin/python -m app.cli purge-places
```

`backup` and `purge-places` are server jobs (whoever can run them already holds the database file), so they need no login and are recorded in the audit log as `system`. So does `followups`: it only sends follow-ups a person already approved. The app does the same by itself every 30 minutes from the first time someone opens it after a start; schedule the command (for example hourly) if the app is not always open. Inbox sync acts on someone's mailbox, so it runs from the app's **Outreach → Follow-ups and inbox** button (or the CLI with a login). Copy backups off the server (e.g. a company storage bucket) daily.

## Later: PostgreSQL

When more people use it or you want managed backups, move to PostgreSQL (see ARCHITECTURE.md).
