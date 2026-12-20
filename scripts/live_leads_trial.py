"""Trial run: how would the Gemini Live models land leads? TEST ONLY (2026-12-20).

Run it from the project folder, with the venv active (pip install google-genai first):

    python scripts/live_leads_trial.py --location "Ciudad de México" --language es
    python scripts/live_leads_trial.py --location Dubai --language en --type hotel_resort
    python scripts/live_leads_trial.py --location "Ciudad de México" --language es --engine standard

--engine live (default) uses a Gemini Live model for both steps; --engine standard uses
the app's normal models (GEMINI_SEARCH_MODELS, GEMINI_LIGHT_MODEL) for the same search,
so the two can be compared. --model picks a Live model; without it the newest-looking
one on your key is used.

Everything happens in a throwaway database, data/live_trial.sqlite3, rebuilt on every run.
Your real leads, drafts and Gmail are never touched and nothing is sent. The steps are
the app's own code:
  1. search Google through Gemini        (app.discovery.run_gemini_search)
  2. read each company's website         (app.research.research_company)
  3. score it                            (app.scoring.score_company)
It prints a table and saves data/live_leads_trial_<engine>.json: paste that back to Claude.
Each run uses 1 search plus 1 research request per company found (up to --limit).
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app import auth, discovery, research, scoring  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.db import connect, migrate  # noqa: E402

MARKET_OF = {"es": "ES_LATAM", "it": "IT", "en": "UAE", "ar": "UAE", "pt": "BR"}


def trial_settings(db_path: Path):
    """The user's .env (keys, models), but test mode, a throwaway database and search on."""
    s = load_settings(app_env="test", database_path=db_path, outbound_mode="test",
                      test_email_address="trial@example.invalid")
    return s.model_copy(update={"discovery": s.discovery.model_copy(update={
        "gemini_search_enabled": True, "min_interval_seconds": 2, "gemini_daily_limit": 50})})


def fresh_db(path: Path):
    for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        p.unlink(missing_ok=True)
    conn = connect(path)
    migrate(conn)
    return conn


def run_trial(settings, conn, *, search_model, research_model, fetch, company_type: str, location: str,
              language: str, limit: int, research_too: bool = True, progress=print) -> dict:
    """Search, research and score in the trial database. Returns the report."""
    owner = auth.create_owner(conn, settings, email="trial-owner@example.invalid", full_name="Trial",
                              password="Tr1al-" + secrets.token_urlsafe(16))
    started = time.monotonic()
    report: dict = {"search": {"type": company_type, "location": location, "language": language,
                               "limit": limit}, "companies": []}
    try:
        run_id = discovery.run_gemini_search(conn, settings, owner, search_model, company_type=company_type,
                                             location=location, language=language,
                                             market_code=MARKET_OF.get(language), limit=limit, force=True)
    except Exception as e:  # noqa: BLE001 - the report says why the search failed
        report["search"]["error"] = f"{type(e).__name__}: {e}"[:500]
        return report
    run = dict(conn.execute("SELECT found, created, skipped, duplicates, units FROM discovery_runs WHERE id=?",
                            (run_id,)).fetchone())
    report["search"].update(seconds=round(time.monotonic() - started, 1), **run,
                            google_searches=json.loads(conn.execute(
                                "SELECT details_json FROM audit_log WHERE action='discovery.run'"
                                " ORDER BY id DESC").fetchone()[0] or "{}").get("searches"))
    progress(f"Search: {run['found']} found, {run['created']} new leads, {run['skipped']} skipped "
             f"({report['search']['seconds']} s)")
    for c in conn.execute("SELECT id, name, website, city, country_iso2, company_type_code FROM companies"
                          " ORDER BY id").fetchall():
        row = {"name": c["name"], "website": c["website"], "city": c["city"], "country": c["country_iso2"],
               "type_from_search": c["company_type_code"]}
        if research_too:
            t0 = time.monotonic()
            try:
                rep = research.research_company(conn, settings, owner, fetch, research_model, c["id"])
                sc = scoring.score_company(conn, settings, owner, c["id"])
                prof = research.latest_research(conn, c["id"]) or {}
                co = conn.execute("SELECT * FROM companies WHERE id=?", (c["id"],)).fetchone()
                row.update(seconds=round(time.monotonic() - t0, 1), pages_read=rep.get("pages"),
                           emails_found=rep.get("emails"), ai_error=rep.get("ai_error"),
                           language=co["preferred_language"], type_after_research=co["company_type_code"],
                           sells=prof.get("destinations_sold"), summary=(prof.get("summary") or "")[:300],
                           score=sc["score"], qualified=sc["qualified"], status=co["status"])
            except Exception as e:  # noqa: BLE001 - one bad website does not stop the trial
                row["research_error"] = f"{type(e).__name__}: {e}"[:300]
        report["companies"].append(row)
        progress(f"  {row['name'][:38]:38} score {row.get('score', '-')!s:>4} "
                 f"{'qualified' if row.get('qualified') else row.get('research_error') or row.get('ai_error') or 'not fit'}")
    report["seconds_total"] = round(time.monotonic() - started, 1)
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--location", required=True, help='e.g. "Ciudad de México", Bogotá, "Buenos Aires", Dubai')
    ap.add_argument("--language", required=True, choices=["es", "it", "en", "ar", "pt"])
    ap.add_argument("--type", default="tour_operator", choices=discovery.COMPANY_TYPES)
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--engine", choices=["live", "standard"], default="live")
    ap.add_argument("--model", help="a Live model name (live engine only)")
    ap.add_argument("--no-research", action="store_true", help="search only")
    a = ap.parse_args()

    db = ROOT / "data" / "live_trial.sqlite3"
    settings = trial_settings(db)
    conn = fresh_db(db)
    if a.engine == "live":
        import live_gemini
        tried: dict = {}
        try:
            name = live_gemini.pick_live_model(a.model, tried)
        except RuntimeError as e:
            out = ROOT / "data" / "live_leads_trial_live.json"
            out.write_text(json.dumps({"engine": "live", "error": str(e), "live_models_tried": tried,
                                       "models_the_key_lists": live_gemini.listed_models()},
                                      ensure_ascii=False, indent=2), encoding="utf-8")
            sys.exit(f"{e}\n\nSaved: {out}  (paste its contents back to Claude)")
        search_model, research_model = live_gemini.LiveGrounded(name), live_gemini.LiveJSON(name)
        print(f"Engine: Gemini Live, model {name}")
    else:
        from app import llm
        search_model = discovery.gemini_search_chain(settings)
        research_model = llm.gemini_transport(settings, tier="light")
        name = " → ".join(settings.gemini_search_models)
        print(f"Engine: standard, search {name}, research {settings.gemini_light_model}")
    from app.web import PoliteFetcher
    report = run_trial(settings, conn, search_model=search_model, research_model=research_model,
                       fetch=PoliteFetcher(), company_type=a.type, location=a.location, language=a.language,
                       limit=a.limit, research_too=not a.no_research)
    report["engine"], report["model"] = a.engine, name
    if a.engine == "live" and tried:
        report["live_models_that_did_not_answer"] = tried
    out = ROOT / "data" / f"live_leads_trial_{a.engine}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if report["search"].get("error"):
        print(f"Search failed: {report['search']['error']}")
    print(f"\nSaved: {out}  (paste its contents back to Claude)")


if __name__ == "__main__":
    main()
