"""Command-line administration and automation.

Usage (from the project folder, with the virtual environment active):
  Access
    python -m app.cli new-secret                      random value for TOKEN_PEPPER
    python -m app.cli init-db                         create or upgrade the database
    python -m app.cli create-owner                    you, once
    python -m app.cli create-user                     new user: email, name, role, password
    python -m app.cli set-password --email X          new password for a user (forgotten, or first one)
    python -m app.cli deactivate --email X
    python -m app.cli reset-owner-password            if you forget your own password
    python -m app.cli set-language-owner --language es --email amira@... [--move-existing]
    python -m app.cli update-user --email X --name "Full Name" --title "Job title" [--role sales_agent]
    python -m app.cli audit
  Catalogue and assets
    python -m app.cli import-file catalogue_data/morocco_collection_2026_27.json
    python -m app.cli import-website [--limit 5] [--refresh]   new pages only, unless --refresh
    python -m app.cli import-restaurant --url URL --menu-url URL --destination dubai
        (both read every page with Gemini: off unless CATALOGUE_AI_IMPORT=true; use import-file)
    python -m app.cli register-assets                 the 10 email banners (as drafts)
  Leads
    python -m app.cli discover --source overture --type travel_agency --location Madrid --country ES --language es   (free)
    python -m app.cli discover --type tour_operator --location Madrid --country ES --language es   (OpenStreetMap, free)
    python -m app.cli discover --source gemini --type tour_operator --location Madrid --language es
    python -m app.cli discover --source places --type travel_agency --location Milano --language it --region IT
    python -m app.cli import-leads exhibitors.csv --label "FITUR 2027"
    python -m app.cli discovery-status [--clear gemini_search]   what each source needs, costs, has used
    python -m app.cli research --pending 10           research, score and match new leads
    python -m app.cli check-email-domains [--force]   do contacts' email domains accept mail? (DNS only)
    python -m app.cli export-leads leads.csv          every visible company with the reason it fits
  Outreach (email goes to Gmail Drafts; with live sending on, the owner can also "Approve and send")
    python -m app.cli draft --company ID [--contact ID] [--channel email] [--no-ai]
    python -m app.cli gmail-connect                   connect YOUR Gmail (browser consent)
    python -m app.cli gmail-draft --message ID        create a Gmail draft from an approved email
    python -m app.cli check-gmail                     which Gmail drafts were sent or deleted by hand
    python -m app.cli sync-inbox                      record replies, opt-outs, bounces
    python -m app.cli followups                       send the follow-ups that are due (no login: each was
                                                      approved with its first email). For a scheduled task
  Safety
    python -m app.cli stop-outreach --reason "..."     nothing reaches a prospect until resumed
    python -m app.cli resume-outreach                 System Owner only
  Going live (once, System Owner; also in the app: Settings → Live sending)
    python -m app.cli reset-test-drafts               unlink [TEST] Gmail drafts from approved emails
    python -m app.cli add-default-banners             banner on unsent first contacts that have none
    python -m app.cli fix-qatar-drafts                Qatar out of unsent drafts' destination lists (safaris only)
    python -m app.cli replace-gmail-drafts            approved emails in Gmail Drafts: new drafts, today's banners
  Operations
    python -m app.cli report [--by market|language|country|assigned_user|lead_source]
    python -m app.cli backup
    python -m app.cli purge-places                    clear Places data older than 30 days
Commands that act ask for your email and password. Passwords are hidden while
you type: nothing appears on screen. Type, then Enter.
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import audit, auth, security
from .config import ConfigError, get_settings
from .db import connect, migrate
from .discovery import DiscoveryError
from .llm import LLMError
from .mail import MailError
from .web import FetchError


def _conn():
    s = get_settings()
    c = connect(s.database_path)
    migrate(c)
    return s, c


def _owner(s, c):
    email = input("Owner email: ")
    pw = getpass.getpass("Owner password (hidden while typing): ")
    return auth.verify_owner_password(c, s, email, pw)


def _user(s, c):
    """Any user: email + password, as in the app."""
    email = input("Your email: ")
    sid = auth.login(c, s, email=email, password=getpass.getpass("Password (hidden while typing): "))
    return auth.current_user(c, s, sid)


def _model(s, required: bool = True, tier: str = "main"):
    from . import llm
    if not s.gemini_api_key:
        if required:
            raise LLMError("GEMINI_API_KEY is not set in .env")
        return None
    return llm.gemini_transport(s, tier=tier)


def _new_password() -> str:
    print(f"Choose a password: at least {security.MIN_PASSWORD_LENGTH} characters with upper case,"
          " lower case and a digit.\nNothing appears on screen while you type. Press Enter when done.")
    while True:
        pw = getpass.getpass("New password: ")
        if pw != getpass.getpass("Repeat password: "):
            print("Passwords do not match. Try again.")
            continue
        try:
            security.check_password_strength(pw)
            return pw
        except ValueError as e:
            print(e)


def _user_id(c, email: str) -> int:
    row = c.execute("SELECT id FROM users WHERE email=?", (email.strip(),)).fetchone()
    if not row:
        raise ValueError("No user with that email.")
    return row["id"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("new-secret", "init-db", "create-owner", "create-user",
                 "reset-owner-password", "register-assets", "gmail-connect", "check-gmail", "sync-inbox", "followups",
                 "backup", "purge-places", "reset-test-drafts", "add-default-banners", "fix-qatar-drafts",
                 "replace-gmail-drafts"):
        sub.add_parser(name)
    sub.add_parser("set-password").add_argument("--email", required=True)
    sub.add_parser("deactivate").add_argument("--email", required=True)
    au = sub.add_parser("audit")
    au.add_argument("--limit", type=int, default=50)
    slo = sub.add_parser("set-language-owner")
    slo.add_argument("--language", required=True)
    slo.add_argument("--email", default=None, help="omit for the shared pool")
    slo.add_argument("--move-existing", action="store_true",
                     help="also move this language's not-yet-contacted companies and unsubmitted drafts")
    uu = sub.add_parser("update-user", help="name and job title (email signature), and role")
    uu.add_argument("--email", required=True)
    uu.add_argument("--name", required=True)
    uu.add_argument("--title", required=True)
    uu.add_argument("--role", default=None, choices=["sales_manager", "vp", "sales_agent", "viewer"])
    sub.add_parser("stop-outreach").add_argument("--reason", required=True)
    sub.add_parser("resume-outreach")
    ced = sub.add_parser("check-email-domains")
    ced.add_argument("--force", action="store_true", help="check every contact again")
    sub.add_parser("export-leads").add_argument("path")
    sub.add_parser("import-file").add_argument("path")
    imw = sub.add_parser("import-website")
    imw.add_argument("--limit", type=int, default=None)
    imw.add_argument("--refresh", action="store_true",
                     help="re-read pages already imported too (uses more AI quota)")
    imr = sub.add_parser("import-restaurant")
    imr.add_argument("--url", required=True)
    imr.add_argument("--menu-url", default=None)
    imr.add_argument("--destination", default="dubai")
    d = sub.add_parser("discover")
    d.add_argument("--source", choices=["overture", "osm", "gemini", "places"], default="osm",
                   help="overture = Overture Maps (free, needs --country); osm = OpenStreetMap (free); gemini and places are billed and must be enabled in .env")
    d.add_argument("--country", default=None, help="ISO country code to avoid same-named cities, e.g. ES")
    d.add_argument("--type", required=True, help="tour_operator, travel_agency, dmc, ...")
    d.add_argument("--location", required=True)
    d.add_argument("--language", required=True, choices=["es", "it", "en", "ar", "pt"])
    d.add_argument("--region", default=None, help="ISO country code for Places, e.g. ES, IT, AE")
    d.add_argument("--market", default=None, choices=["ES_LATAM", "IT", "UAE", "BR"])
    d.add_argument("--limit", type=int, default=None, help="results at most (capped by DISCOVERY_MAX_RESULTS)")
    d.add_argument("--force", action="store_true",
                   help="run a billed search again even if the same search ran in the last DISCOVERY_REPEAT_DAYS")
    ds = sub.add_parser("discovery-status")
    ds.add_argument("--clear", default=None, choices=["overture", "openstreetmap", "gemini_search", "google_places"],
                    help="owner: clear a source's pause (e.g. after enabling billing)")
    il = sub.add_parser("import-leads")
    il.add_argument("path")
    il.add_argument("--label", default="csv")
    r = sub.add_parser("research")
    r.add_argument("--company", type=int, default=None)
    r.add_argument("--pending", type=int, default=None, help="research the N newest unresearched leads")
    dr = sub.add_parser("draft")
    dr.add_argument("--company", type=int, required=True)
    dr.add_argument("--contact", type=int, default=None)
    dr.add_argument("--channel", default="email", choices=["email", "whatsapp", "linkedin"])
    dr.add_argument("--no-ai", action="store_true")
    gd = sub.add_parser("gmail-draft", help="place an approved email in Gmail Drafts for manual review")
    gd.add_argument("--message", type=int, required=True)
    rp = sub.add_parser("report")
    rp.add_argument("--by", default="market")
    a = p.parse_args(argv)

    if a.cmd == "new-secret":
        print(security.new_secret())
        return 0
    try:
        s, c = _conn()
    except ConfigError as e:
        print(f"Configuration problem: {e}", file=sys.stderr)
        return 2

    try:
        return _run(a, s, c)
    except (auth.AuthError, PermissionError, ValueError, LLMError, FetchError, MailError,
            DiscoveryError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _run(a, s, c) -> int:  # noqa: C901 - one branch per command, on purpose
    if a.cmd == "init-db":
        print(f"Database ready: {s.database_path} (environment: {s.app_env})")
    elif a.cmd == "create-owner":
        u = auth.create_owner(c, s, email=input("Your email: "), full_name=input("Your full name: "),
                              password=_new_password())
        print(f"Owner created: {u.email}. Log in to the app with this email and password.")
    elif a.cmd == "create-user":
        owner = _owner(s, c)
        roles = [r["code"] for r in c.execute("SELECT code FROM roles WHERE code!='owner'")]
        email = input("New user's email (their username): ")
        name = input("Full name (as in the email signature): ")
        title = input("Job title (as in the email signature): ")
        role = input(f"Role {roles}: ").strip()
        print("Their password:")
        auth.create_user(c, s, owner, email=email, full_name=name, role_code=role, password=_new_password(),
                         job_title=title)
        print(f"User created: {email}. They log in with this email and the password you just set.")
    elif a.cmd == "set-password":
        owner = _owner(s, c)
        uid = _user_id(c, a.email)
        print(f"New password for {a.email}:")
        auth.set_password(c, s, owner, uid, _new_password())
        print(f"Password set. {a.email} is logged out everywhere and logs in with the new password.")
    elif a.cmd == "deactivate":
        owner = _owner(s, c)
        auth.set_active(c, s, owner, _user_id(c, a.email), False)
        print(f"{a.email} deactivated. Their sessions have ended.")
    elif a.cmd == "reset-owner-password":
        auth.owner_reset_password(c, s, email=input("Owner email: "), new_password=_new_password())
        print("Owner password changed.")
    elif a.cmd == "audit":
        _owner(s, c)
        for r in audit.recent(c, a.limit):
            print(f"{r['occurred_at']}  {r['actor_email'] or '-':<30} {r['action']:<26}"
                  f" {r['entity_type'] or ''}:{r['entity_id'] or ''}  {r['details_json']}")
    elif a.cmd == "set-language-owner":
        from . import leads
        owner = _owner(s, c)
        moved = leads.set_language_owner(c, s, owner, a.language, _user_id(c, a.email) if a.email else None,
                                         move_open_work=a.move_existing)
        print(f"{a.language} leads now go to {a.email or 'the shared pool'} by default."
              + (f" Moved {moved['companies']} companies and {moved['drafts']} drafts." if a.move_existing else ""))
    elif a.cmd == "update-user":
        owner = _owner(s, c)
        uid = _user_id(c, a.email)
        auth.update_profile(c, s, owner, uid, full_name=a.name, job_title=a.title)
        if a.role:
            auth.change_role(c, s, owner, uid, a.role)
        print(f"{a.email}: {a.name}, {a.title}" + (f", role {a.role}" if a.role else "") + ".")
    elif a.cmd == "stop-outreach":
        from . import outreach_control
        outreach_control.stop(c, s, _user(s, c), a.reason)
        print("All outreach is stopped. Emails already in Gmail Drafts are not removed: do not send them.")
    elif a.cmd == "resume-outreach":
        from . import outreach_control
        outreach_control.resume(c, s, _owner(s, c))
        print("Outreach resumed.")
    elif a.cmd == "reset-test-drafts":
        from . import live_prep
        done = live_prep.reset_test_drafts(c, s, _owner(s, c))
        for r in done:
            print(f"  #{r['id']} {r['company']}: delete its [TEST] draft in {r['mailbox']}")
        print(f"{len(done)} [TEST] Gmail drafts unlinked. Delete them in Gmail; do not send them.")
    elif a.cmd == "add-default-banners":
        from . import live_prep
        r = live_prep.add_default_banners(c, s, _owner(s, c))
        for x in r["added"]:
            print(f"  #{x['id']} {x['company']}: {x['banner']}"
                  + (" (back in the Approval centre)" if x["back_to_approval"] else ""))
        for x in r["skipped"]:
            print(f"  #{x['id']} {x['company']}: not changed, {x['reason']}")
        print(f"Banner added to {len(r['added'])} emails.")
    elif a.cmd == "fix-qatar-drafts":
        from . import live_prep
        r = live_prep.fix_qatar_mentions(c, s, _owner(s, c))
        for x in r["fixed"]:
            print(f"  #{x['id']} {x['company']}: Qatar taken out of the destination list")
        for x in r["check"]:
            print(f"  #{x['id']} {x['company']}: {x['reason']}")
        print(f"{len(r['fixed'])} drafts fixed, {len(r['check'])} to check by hand.")
    elif a.cmd == "replace-gmail-drafts":
        from . import live_prep
        from .mail import GmailProvider
        r = live_prep.replace_gmail_drafts(c, s, _owner(s, c), lambda uid: GmailProvider(s, uid))
        for x in r["replaced"]:
            print(f"  #{x['id']} {x['company']}: new draft in {x['mailbox']}")
        for x in r["skipped"]:
            print(f"  #{x['id']} {x['company']}: {x['reason']}")
        print(f"{len(r['replaced'])} Gmail drafts replaced, {len(r['skipped'])} left as they were.")
    elif a.cmd == "check-email-domains":
        from . import leads
        _user(s, c)
        print(leads.check_email_domains(c, force=a.force))
    elif a.cmd == "export-leads":
        from pathlib import Path

        from . import leads
        rows = leads.export_rows(c, _user(s, c))
        Path(a.path).write_text(leads.export_csv(rows), encoding="utf-8-sig")
        print(f"{len(rows)} companies written to {a.path} (internal use only; do not publish).")
    elif a.cmd == "import-file":
        from .importers.catalogue_file import import_file
        print("Imported as drafts:", import_file(c, s, _owner(s, c), a.path),
              "\nReview them on the Catalogue page.")
    elif a.cmd in ("import-website", "import-restaurant") and not s.catalogue_ai_import:
        sys.exit(f"{a.cmd} reads every page with Gemini and is switched off (CATALOGUE_AI_IMPORT is not true), "
                 "so it cannot use up the AI quota. Import a reviewed catalogue file instead: "
                 "python -m app.cli import-file catalogue_data/<file>.json")
    elif a.cmd == "import-website":
        from . import llm
        from .importers.website import import_site
        from .web import PoliteFetcher
        report = import_site(c, s, _owner(s, c), PoliteFetcher(), llm.gemini_transport(s, tier="light"),
                             limit=a.limit, skip_existing=not a.refresh)
        print("\nDone:", report, "\nReview the drafts on the Catalogue page.")
    elif a.cmd == "import-restaurant":
        from . import llm
        from .importers.restaurant import import_restaurant
        from .web import PoliteFetcher
        rid = import_restaurant(c, s, _owner(s, c), PoliteFetcher(), llm.gemini_transport(s, tier="light"), url=a.url,
                                menu_url=a.menu_url, destination_slug=a.destination)
        print(f"Restaurant imported as a draft (id {rid}). Review it on the Catalogue page.")
    elif a.cmd == "register-assets":
        from . import assets
        print("Creative assets:", assets.register_from_manifest(c, s, _owner(s, c)),
              "\nApprove them on the Creative assets page before they can be used.")
    elif a.cmd == "discover":
        from . import discovery
        user = _user(s, c)
        if a.source == "overture":
            from . import overture
            run = discovery.run_overture_search(c, s, user, overture.overture_client(), company_type=a.type,
                                                location=a.location, country_iso2=a.country or a.region or "",
                                                language=a.language, market_code=a.market, limit=a.limit)
        elif a.source == "osm":
            run = discovery.run_osm_search(c, s, user, discovery.overpass_client(), company_type=a.type,
                                           location=a.location, language=a.language,
                                           country_iso2=a.country or a.region, market_code=a.market,
                                           limit=a.limit)
        elif a.source == "gemini":
            run = discovery.run_gemini_search(c, s, user, discovery.gemini_search_chain(s),
                                              company_type=a.type, location=a.location, language=a.language,
                                              market_code=a.market, limit=a.limit, force=a.force)
        else:
            run = discovery.run_places_search(c, s, user, discovery.places_client(s), company_type=a.type,
                                              location=a.location, language=a.language, region_code=a.region,
                                              market_code=a.market, limit=a.limit, force=a.force)
        r = c.execute("SELECT * FROM discovery_runs WHERE id=?", (run,)).fetchone()
        print(f"Search {r['id']}: {r['query']}{' (from cache)' if r['from_cache'] else ''}\nfound {r['found']},"
              f" new {r['created']}, already known {r['duplicates']}, skipped {r['skipped']},"
              f" billed units {r['units']}.")
        for cand in discovery.run_candidates(c, user, run):
            print(f"  [{cand['new']}] {cand['company']} {cand['website']}\n      why: {cand['why it may fit'][:120]}"
                  f"\n      found on: {cand['found on'][:160]}")
        print(f"Next: python -m app.cli research --pending {r['created'] or 10}")
    elif a.cmd == "discovery-status":
        from . import discovery_guard as guard
        if a.clear:
            guard.clear_pause(c, s, _owner(s, c), a.clear)
            print(f"Pause cleared for {a.clear}.")
        for row in guard.source_status(c, s):
            print(f"{row['source']}\n  needs: {row['needs']} | key: {row['key']} | billing: {row['billing']}"
                  f"\n  cost: {row['cost']}\n  today: {row.get('today', '-')} | this month: {row.get('this_month', '-')}"
                  f"\n  status: {row['status']}\n")
    elif a.cmd == "import-leads":
        from . import discovery
        r = discovery.import_csv(c, s, _user(s, c), a.path, source_label=a.label)
        print(f"new {r['created']}, already known {r['duplicates']}, skipped {r['skipped']}")
        for e in r["errors"]:
            print("  -", e)
    elif a.cmd == "research":
        from . import matching, research, scoring
        from .web import PoliteFetcher
        user, model, fetch = _user(s, c), _model(s, required=False, tier="light"), PoliteFetcher()
        if a.company:
            ids = [a.company]
        else:
            ids = [r[0] for r in c.execute("SELECT id FROM companies WHERE research_status IN ('pending',"
                                           "'failed') AND status NOT IN ('do_not_contact') AND domain IS NOT"
                                           " NULL ORDER BY id DESC LIMIT ?", (a.pending or 10,))]
        for cid in ids:
            name = c.execute("SELECT name FROM companies WHERE id=?", (cid,)).fetchone()[0]
            try:
                rep = research.research_company(c, s, user, fetch, model, cid)
                sc = scoring.score_company(c, s, user, cid)
                matches = matching.match_company(c, cid)
                print(f"[{cid}] {name}: {rep['pages']} pages, {rep['emails']} emails, language "
                      f"{rep['language']}, score {sc['score']} ({'qualified' if sc['qualified'] else 'not fit'}),"
                      f" {len(matches)} product matches")
            except (FetchError, ValueError, LLMError) as e:
                print(f"[{cid}] {name}: {e}")
    elif a.cmd == "draft":
        from . import drafting
        user = _user(s, c)
        mid = drafting.draft_outreach(c, s, user, None if a.no_ai else _model(s), company_id=a.company,
                                      contact_id=a.contact, channel=a.channel)
        print(f"Draft {mid} created. Review, edit and submit it in the app (Outreach).")
    elif a.cmd == "gmail-connect":
        from .mail import gmail_connect
        user = _user(s, c)
        print(f"Connected {gmail_connect(s, user.id, user.email)} for {user.email}. Mode: {s.outbound_mode}"
              + (f" (all emails go to {s.test_email_address})" if s.outbound_mode == "test" else ""))
    elif a.cmd == "gmail-draft":
        from . import messages
        from .mail import GmailProvider
        user = _user(s, c)
        draft_id = messages.create_gmail_draft(c, s, user, a.message, GmailProvider(s, user.id))
        print(f"Gmail draft {draft_id} created. Review and send it from Gmail.")
    elif a.cmd == "sync-inbox":
        from . import inbox
        from .mail import GmailProvider
        user = _user(s, c)
        r = inbox.sync_all_replies(c, s, user, lambda uid: GmailProvider(s, uid),
                                   _model(s, required=False, tier="light"))
        problems = r.pop("problems")
        print(r)
        for p in problems:
            print("  " + p)
    elif a.cmd == "check-gmail":
        from . import messages
        from .mail import GmailProvider
        r = messages.sync_gmail_drafts(c, s, _user(s, c), lambda uid: GmailProvider(s, uid))
        for key, title in (("sent", "sent, now recorded"), ("deleted", "deleted in Gmail, cancelled here"),
                           ("waiting", "not sent yet"), ("skipped", "not checked")):
            print(f"{len(r[key])} {title}")
            for x in r[key]:
                print(f"  #{x['id']} {x['company']}" + (f": {x['note']}" if x["note"] else ""))
    elif a.cmd == "followups":
        from . import followups
        from .mail import GmailProvider
        r = followups.check(c, s, lambda uid: GmailProvider(s, uid), _model(s, required=False, tier="light"))
        for key, title in (("sent", "follow-ups sent"), ("cancelled", "not needed any more"), ("waiting", "waiting")):
            print(f"{len(r[key])} {title}")
            for x in r[key]:
                print(f"  {x['company']}" + (f": {x['note']}" if x["note"] else ""))
        for p in r["problems"]:
            print("Problem: " + p)
    elif a.cmd == "report":
        from . import reports
        user = _user(s, c)
        for r in reports.funnel(c, user, a.by):
            print(f"{r['grp']:<22} leads {r['leads']:>4} | contacted {r['contacted'] or 0:>3} | replies "
                  f"{r['reply_rate']:<12} | qualified {r['qualified_rate']:<12} | conversion {r['conversion_rate']}")
    # Server jobs: whoever can run them already has the database file, so like
    # init-db they need no login (and can be scheduled). Both are audited.
    elif a.cmd == "backup":
        from .backup import backup
        path = backup(s, c)
        audit.log(c, "system.backup", actor_user_id=None, environment=s.app_env, details={"file": path.name})
        print(f"Backup written: {path}")
    elif a.cmd == "purge-places":
        from .discovery import purge_expired_places_data
        n = purge_expired_places_data(c)
        audit.log(c, "system.purge_places", actor_user_id=None, environment=s.app_env, details={"rows": n})
        print(f"Cleared {n} expired Places records.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
