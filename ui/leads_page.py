"""Lead discovery and companies."""
from __future__ import annotations

import hashlib
import html
import json
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from app import (discovery, discovery_guard as guard, drafting, leads, matching, messages, overture, research,
                 scoring)
from app.leads import CompanyIn, ContactIn
from app.rbac import Perm
from app.research import latest_research
from app.web import PoliteFetcher
from ui import theme
from ui.common import LANG_NAMES, MARKETS, flash, model, pretty_df, run_action, table, users
from ui.draft_panel import approval_card, draft_editor, drafts_bar, preview

TYPES = discovery.COMPANY_TYPES


def _source_banner(conn, settings, code: str) -> str | None:
    """Show which source this tab uses, what it needs and costs. Returns why it cannot run, or None."""
    info = guard.SOURCES[code]
    reason = guard.readiness(conn, settings, code)
    key_state = "not needed" if not info.billed else ("set" if guard.has_key(settings, code) else "missing")
    st.html(f'<div class="oa-chips" style="margin:.2rem 0 .1rem">'
            f'{theme.chip("Source: " + info.label, "brand", "database")}'
            f'{theme.chip("Needs: " + info.needs, "", "checklist")}'
            f'{theme.chip("Key: " + key_state, "bad" if key_state == "missing" else "", "key")}'
            f'{theme.chip("Billing: " + ("required" if info.billed else "not needed"), "warn" if info.billed else "ok", "payments")}'
            f'</div>')
    st.caption(info.cost)
    if reason:
        st.warning(reason)
    return reason


def discovery_page(conn, settings, user) -> None:
    theme.page_header("Lead discovery", "Discovery finds CANDIDATES: a company, its own website, where it was found "
                      "and why it may fit. It never sends anything. Research (Companies page) then verifies each "
                      "candidate on its own website before any outreach. LinkedIn, Instagram, Facebook and Google "
                      "Maps pages are never scraped: Google data comes only from the official APIs.")
    flash()
    if not user.can(Perm.DISCOVERY_RUN):
        st.warning("You cannot run searches.")
        return
    d = settings.discovery
    with st.expander("Search sources: what each needs, costs and has used", expanded=False):
        table(guard.source_status(conn, settings))
        st.caption(f"Each search returns at most {d.max_results} companies. Pause between two requests to the "
                   f"same source: {d.min_interval_seconds} s. One search per source at a time. A source that "
                   "answers 'quota used up' or 'billing needed' is paused until the quota resets, never retried. "
                   f"Identical billed searches are refused for {d.repeat_days} days (their results are saved); "
                   f"OpenStreetMap answers are reused for {d.osm_cache_days} days, Overture Maps answers for "
                   f"{d.overture_cache_days}. Limits are set in .env.")
        if user.can(Perm.SETTINGS_MANAGE):
            for code in ("overture", "openstreetmap", "gemini_search", "google_places"):
                if guard.pause_of(conn, code) and st.button(f"Clear the pause on {guard.SOURCES[code].label}",
                                                            key=f"unpause_{code}", icon=":material/play_arrow:"):
                    run_action(lambda: guard.clear_pause(conn, settings, user, code), "Pause cleared.")
    tab_v, tab_o, tab_csv, tab_manual, tab_g, tab_p = st.tabs([
        "Overture Maps (free)", "OpenStreetMap (free)", "Import CSV (free)", "Add manually",
        "Google Search via Gemini (billed)", "Google Places (billed)"])
    hi = d.max_results
    with tab_v:
        blocked = _source_banner(conn, settings, "overture")
        with st.form("overture"):
            st.caption("Open business data with the most travel companies per city. Those whose name suggests trips to "
                       "our destinations come first. Search the same city again to get the next ones. "
                       f"Data: {overture.ATTRIBUTION}.")
            c1, c2, c3, c4 = st.columns(4, vertical_alignment="bottom")
            ctype = c1.selectbox("Company type", list(overture.CATEGORIES), key="v_type",
                                 format_func=lambda t: t.replace("_", " ").capitalize())
            location = c2.text_input("City", "Madrid", key="v_loc")
            names = dict(conn.execute("SELECT iso2, name FROM countries").fetchall())
            codes = sorted(overture.countries(), key=lambda code: names.get(code, code))
            country = c3.selectbox("Country", codes, index=codes.index("ES"), key="v_cc",
                                   format_func=lambda code: names.get(code, code))
            language = c4.selectbox("Language", [None, *LANG_NAMES], key="v_lang",
                                    format_func=lambda code: LANG_NAMES.get(code, "Automatic"),
                                    help="Automatic: the country's language. Research corrects it from their website.")
            limit = st.slider("How many new companies at most", 1, hi, min(10, hi), key="v_lim")
            if st.form_submit_button("Search Overture Maps", type="primary", icon=":material/search:"):
                with st.spinner("Reading Overture Maps… the first search of a city can take a minute."):
                    run_action(lambda: discovery.run_overture_search(
                        conn, settings, user, overture.overture_client(), company_type=ctype, location=location,
                        country_iso2=country, language=language, limit=limit),
                        "Search finished. Open the run below to see the candidates; research them next.")
        if blocked:
            st.caption("Only cities searched before can be searched while this source is unavailable.")
    with tab_o:
        blocked = _source_banner(conn, settings, "openstreetmap")
        with st.form("osm"):
            st.caption("Travel agencies, tour operators and 4-5 star hotels that OpenStreetMap lists with a "
                       f"website. Data {discovery.OSM_ATTRIBUTION}: internal use only. A repeated search is "
                       "answered from the cache and works even when the source is paused or at its limit.")
            c1, c2, c3, c4 = st.columns(4, vertical_alignment="bottom")
            ctype = c1.selectbox("Company type", list(discovery.OSM_FILTERS), key="o_type")
            location = c2.text_input("City (local name: Milano, Ciudad de México)", "Madrid", key="o_loc")
            country = c3.text_input("Country code", "ES", max_chars=2, key="o_cc")
            language = c4.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="o_lang")
            limit = st.slider("How many new companies at most", 1, hi, min(10, hi), key="o_lim")
            if st.form_submit_button("Search OpenStreetMap", type="primary", icon=":material/search:"):
                with st.spinner("Asking OpenStreetMap…"):
                    run_action(lambda: discovery.run_osm_search(
                        conn, settings, user, discovery.overpass_client(), company_type=ctype, location=location,
                        language=language, country_iso2=country or None, limit=limit),
                        "Search finished. Open the run below to see the candidates; research them next.")
        if blocked:
            st.caption("Only cached searches can run while this source is unavailable.")
    with tab_g:
        blocked = _source_banner(conn, settings, "gemini_search")
        with st.form("gsearch"):
            c1, c2, c3 = st.columns(3)
            ctype = c1.selectbox("Company type", TYPES, key="g_type")
            location = c2.text_input("City or country", "Madrid", key="g_loc")
            language = c3.selectbox("Search language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="g_lang")
            market = st.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "auto"))
            limit = st.slider("How many companies", 1, min(hi, 20), min(5, hi), key="g_lim")
            force = st.checkbox("Run again anyway if this exact search ran recently (spends another search)",
                                key="g_force")
            if st.form_submit_button("Search Google via Gemini", disabled=bool(blocked), type="primary",
                                     icon=":material/search:"):
                with st.spinner("Searching Google…"):
                    run_action(lambda: discovery.run_gemini_search(
                        conn, settings, user, discovery.gemini_search_chain(settings), company_type=ctype,
                        location=location, language=language, market_code=market, limit=limit, force=force),
                        "Search finished. Open the run below to see the candidates; research them next.")
    with tab_p:
        blocked = _source_banner(conn, settings, "google_places")
        with st.form("places"):
            c1, c2, c3, c4 = st.columns(4, vertical_alignment="bottom")
            ctype = c1.selectbox("Company type", TYPES, key="p_type")
            location = c2.text_input("City", "Milano", key="p_loc")
            language = c3.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="p_lang")
            region = c4.text_input("Country code", "IT", max_chars=2)
            limit = st.slider("How many companies", 1, min(hi, 20), min(10, hi), key="p_lim")
            force = st.checkbox("Run again anyway if this exact search ran recently (spends another request)",
                                key="p_force")
            if st.form_submit_button("Search Google Places", disabled=bool(blocked), type="primary",
                                     icon=":material/search:"):
                with st.spinner("Asking Google Places…"):
                    run_action(lambda: discovery.run_places_search(
                        conn, settings, user, discovery.places_client(settings), company_type=ctype,
                        location=location, language=language, region_code=region.upper() or None, limit=limit,
                        force=force), "Places search finished. Open the run below to see the candidates.")
    with tab_csv:
        st.html(f'<div class="oa-chips" style="margin:.2rem 0 .6rem">{theme.chip("Source: CSV import", "brand", "database")}'
                f'{theme.chip("Needs: nothing", "", "checklist")}{theme.chip("Key: not needed", "", "key")}'
                f'{theme.chip("Billing: not needed", "ok", "payments")}</div>')
        st.write("Columns: " + ", ".join(discovery.CSV_COLUMNS) + " (only `name` is required).")
        label = st.text_input("Where is this list from?", "FITUR 2027 exhibitors")
        up = st.file_uploader("CSV file", type=["csv"])
        if up and st.button("Import", type="primary", icon=":material/upload_file:"):
            tmp = Path(tempfile.mkdtemp()) / "leads.csv"
            tmp.write_bytes(up.getvalue())
            r = run_action(lambda: discovery.import_csv(conn, settings, user, tmp, source_label=label), rerun=False)
            if r:
                st.success(f"New {r['created']}, already known {r['duplicates']}, skipped {r['skipped']}")
                for e in r["errors"]:
                    st.caption(e)
    with tab_manual, st.form("manual"):
        name = st.text_input("Company name")
        site = st.text_input("Website")
        c1, c2, c3 = st.columns(3, vertical_alignment="bottom")
        country = c1.text_input("Country code (ES, MX, IT, AE…)", max_chars=2)
        ctype = c2.selectbox("Type", TYPES, key="m_type")
        language = c3.selectbox("Preferred language", [None, *LANG_NAMES], format_func=lambda l: LANG_NAMES.get(l, "unknown"))
        if st.form_submit_button("Add company", type="primary", icon=":material/add_business:"):
            run_action(lambda: leads.create_company(conn, settings, user, CompanyIn(
                name=name, website=site or None, country_iso2=country.upper() or None, company_type_code=ctype,
                preferred_language=language)), "Company added.")

    theme.section("Recent searches", "the last 20, newest first")
    runs = conn.execute("SELECT id, source, query, status, found, created, duplicates, skipped, units,"
                        " from_cache, started_at, error, search_entry_point FROM discovery_runs"
                        " ORDER BY id DESC LIMIT 20").fetchall()
    labels = {c: i.label for c, i in guard.SOURCES.items()}
    table([{"id": r["id"], "source": labels.get(r["source"], r["source"]), "query": r["query"],
            "status": r["status"], "found": r["found"], "new": r["created"], "already known": r["duplicates"],
            "skipped": r["skipped"], "billed units": r["units"], "from cache": "yes" if r["from_cache"] else "",
            "started (UTC)": r["started_at"], "error": r["error"]} for r in runs], "No searches yet.")
    latest = next((r for r in runs if r["search_entry_point"]), None)
    if latest:
        st.caption("Google Search suggestions for the latest grounded search (shown as Google requires):")
        st.html(latest["search_entry_point"])
    if runs:
        pick = {f"{r['id']} · {labels.get(r['source'], r['source'])} · {r['query'][:60]}": r["id"] for r in runs}
        run_id = pick[st.selectbox("Candidates found by a search", list(pick))]
        table(discovery.run_candidates(conn, user, run_id),
              "No candidates kept (all skipped: no own website, a directory or OTA, or on the do-not-contact list).")
        st.caption("Candidates are not verified yet. Research them on the Companies page: research reads "
                   "their own website, and outreach to a discovered company is blocked until it has.")


def companies_page(conn, settings, user) -> None:
    theme.page_header("Companies", "Every prospect and partner. Tick a company to open it, write its first email and "
                      "approve it right here. Tick several to draft to all of them.")
    flash()
    c1, c7, c2, c3 = st.columns(4)
    c6, c4, c5 = st.columns([1, 1, 2])
    market = c1.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "All"))
    countries = leads.company_countries(conn, user, market)
    country = c7.selectbox("Country", [None, *countries], format_func=lambda c: countries.get(c, "All"),
                           key=f"companies_country_{market}")
    status = c2.selectbox("Status", [None, "new", "researching", "qualified", "contacted", "replied",
                                     "negotiating", "partner", "not_fit", "do_not_contact"],
                          format_func=lambda s: s or "All")
    people = users(conn)
    assigned = c3.selectbox("Assigned to", [None, *people], format_func=lambda u: people.get(u, "Anyone"))
    sorts = {"score": "Compatibility score (best first)", "newest": "Newest first", "name": "Name (A to Z)"}
    sort = c4.selectbox("Sort by", list(sorts), format_func=sorts.get)
    search = c5.text_input("Search", placeholder="Name or website")
    first_emails = {"none": "Not drafted yet", "started": "Drafted, approved or sent", None: "Any"}
    first_email = c6.selectbox("First email", list(first_emails), format_func=first_emails.get,
                               help="Companies whose first email is already drafted, waiting in Gmail Drafts "
                                    "or sent are hidden by default.")
    rows = leads.list_companies(conn, user, market=market, country=country, status=status, assigned=assigned,
                                search=search, sort=sort, first_email=first_email)
    # The table key changes with the filters and with the companies listed: ticks are row numbers, so in a
    # table that kept its key they would move to other companies when a drafted one leaves the list.
    filters = f"{market}_{country}_{status}_{assigned}_{sort}_{search}_{first_email}"
    listed = hashlib.sha1(",".join(str(r["id"]) for r in rows).encode()).hexdigest()[:12]
    table_key = f"companies_{filters}_{listed}"
    can_tick = user.can(Perm.DRAFTS_CREATE)
    actions = st.container(horizontal=True)
    if can_tick and rows:
        _select_all_button(actions, table_key, len(rows))
    pending = [r["id"] for r in rows if r["status"] in ("new",)]
    if pending and user.can(Perm.LEADS_EDIT) and actions.button(
            f"Research the {min(len(pending), 5)} newest new leads", icon=":material/manage_search:"):
        _research(conn, settings, user, pending[:5])
    no_email = drafting.without_email(conn, [r["id"] for r in rows]) if user.can(Perm.LEADS_EDIT) else []
    if no_email and actions.button(f"Find missing emails ({len(no_email)})", icon=":material/alternate_email:",
                                   key="find_emails", help="For the companies listed here that have no email address: "
                                   "reads the contact, legal and about pages of their own website. No AI is used."):
        _find_missing_emails(conn, settings, user, no_email)
    actions.download_button("Download all companies with the reason each one fits (CSV)",
                       leads.export_csv(leads.export_rows(conn, user)).encode("utf-8-sig"),
                       file_name="ocean_air_companies.csv", mime="text/csv",
                       help="Internal use only. Lists built from OpenStreetMap must not be published.",
                       icon=":material/download:")
    if user.can(Perm.LEADS_EDIT) and actions.button("Check contacts' email domains (DNS only, nothing is sent)",
                                                    icon=":material/dns:"):
        r = run_action(lambda: leads.check_email_domains(conn), rerun=False)
        if r is not None:
            st.success(f"Checked: {r['ok']} accept email, {r['no_mail'] + r['no_domain']} do not, "
                       f"{r['unknown']} could not be checked.")
    picked = _company_table(rows, selectable=can_tick, key=table_key)
    if len(picked) > 1:
        _draft_selected(conn, settings, user, picked)
    _just_drafted(conn, settings, user)

    # One company stays open while you work on it, also when its new draft takes it off the list above.
    if len(picked) == 1 and picked[0]["id"] != st.session_state.get("company_tick"):
        st.session_state["company_open"] = (filters, picked[0]["id"])
    st.session_state["company_tick"] = picked[0]["id"] if len(picked) == 1 else None
    names = {r["id"]: f"{r['id']} · {r['name']} ({r['status']})" for r in rows}
    kept_for, open_id = st.session_state.get("company_open") or (None, None)
    if kept_for != filters:
        open_id = None
    elif open_id not in names:
        try:
            c = leads.get_company(conn, user, open_id)
            names = {open_id: f"{open_id} · {c['name']} ({c['status']})", **names}
        except (ValueError, PermissionError):     # no longer theirs to see
            open_id = None
    if not names:
        return
    st.divider()
    ids = list(names)
    cid = st.selectbox("Open a company", ids, index=ids.index(open_id) if open_id in ids else 0,
                       format_func=names.get)
    st.session_state["company_open"] = (filters, cid)
    with st.container(border=True, key=f"company_panel_{cid}"):
        company_detail(conn, settings, user, cid)


def _just_drafted(conn, settings, user) -> None:
    """The drafts made a moment ago for several ticked companies: read them and approve them here."""
    ids = st.session_state.get("just_drafted") or []
    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        f" WHERE m.id IN ({','.join('?' * len(ids))}) AND m.status IN ('draft','changes_requested')"
                        " ORDER BY m.id", ids).fetchall() if ids else []
    if not rows:
        st.session_state.pop("just_drafted", None)
        return
    theme.section(f"Just drafted ({len(rows)})", "read them, then approve them all here, or change one in Outreach → My drafts")
    drafts_bar(conn, settings, user, rows, key="just_drafted")
    for m in rows:
        with st.expander(f"#{m['id']} · {m['company']} · {LANG_NAMES.get(m['language_code'], m['language_code'])}"
                         f" · {m['subject'] or ''}"):
            preview(conn, m, settings)


def _select_all_button(place, table_key: str, count: int) -> None:
    """Tick every company listed (all the filters let through), or clear the ticks when all are ticked."""
    ticked = len(((st.session_state.get(table_key) or {}).get("selection") or {}).get("rows") or [])

    def tick(rows: list[int]) -> None:      # a callback: it runs before the table is drawn again
        st.session_state[table_key] = {"selection": {"rows": rows, "columns": [], "cells": []}}

    if ticked < count:
        place.button(f"Select all {count}", icon=":material/select_all:", key="select_all",
                     on_click=tick, args=(list(range(count)),),
                     help="Ticks every company the filters above let through.")
    if ticked:
        place.button("Clear selection", icon=":material/deselect:", key="select_none", on_click=tick, args=([],))


def _find_missing_emails(conn, settings, user, ids: list[int]) -> None:
    bar = st.progress(0.0, text="Starting…")
    r = run_action(lambda: drafting.find_missing_emails(
        conn, settings, user, PoliteFetcher(timeout=15), ids,
        progress=lambda done, total, name: bar.progress(done / max(total, 1), text=f"Reading the website: {name}")),
        rerun=False)
    if r is None:
        return
    st.session_state["flash"] = f"Email address found for {len(r['found'])} of {len(ids)} companies." + "".join(
        f"\n- {x['company']}: {', '.join(x['emails'])}" for x in r["found"])
    if r["missing"]:
        st.session_state["flash_warning"] = "Still without one:\n\n" + "\n".join(
            f"- {x['company']}: {x['reason']}" for x in r["missing"])
    st.rerun()


def _company_table(rows, selectable: bool, key: str) -> list[dict]:
    """The companies list. With drafting rights, rows can be ticked (left edge); returns the ticked rows."""
    if not rows:
        st.info("No companies here. Change the filters above, or find new ones in Lead discovery.",
                icon=":material/inbox:")
        return []
    data = [dict(r) for r in rows]
    for d in data:
        d["first_contact"] = d["first_contact"] or "none yet"
    df = pretty_df(pd.DataFrame(data))
    if not selectable:
        st.dataframe(df, hide_index=True)
        return []
    event = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="multi-row", key=key)
    st.caption("Tick one company on the left edge to open it below and write to it. Tick several to draft a first "
               "email to each of them.")
    return [data[i] for i in event.selection.rows if 0 <= i < len(data)]


def _draft_selected(conn, settings, user, picked: list[dict]) -> None:
    ready = [p for p in picked if p["first_contact"] == "none yet" and p["status"] != "do_not_contact"]
    not_fit = [p for p in ready if p["status"] == "not_fit"]
    with st.container(border=True):
        st.markdown(f"**{len(picked)} ticked** · {len(ready)} without a first email yet"
                    + (" · the others are skipped" if len(ready) < len(picked) else ""))
        # "Select all" ticks these too, so writing to them is a choice, not the default.
        if not_fit and not st.checkbox(f"Also write to the {len(not_fit)} marked not fit", key="bulk_not_fit",
                                       help="Their score is too low, or they are not a travel business or cannot be "
                                            "reached. Open one to see why."):
            ready = [p for p in ready if p["status"] != "not_fit"]
        unresearched = [p for p in ready if drafting.needs_research(conn, p["id"])]
        st.caption(", ".join(p["name"] for p in ready[:30]) + (" …" if len(ready) > 30 else ""))
        c1, c2 = st.columns(2)
        use_ai = c1.checkbox("Write with AI (uses Gemini)", value=bool(settings.gemini_api_key), key="bulk_ai")
        do_research = bool(unresearched) and user.can(Perm.LEADS_EDIT) and c1.checkbox(
            f"Research the {len(unresearched)} not researched yet first (reads their website)", value=True,
            key="bulk_research", help="Found by automatic search, so their website is read first: this checks "
                                      "they are a real travel business and usually finds their email address "
                                      "and language. Without it their drafts cannot be submitted.")
        langs = {None: "Each company's own language", **LANG_NAMES}
        language = c2.selectbox("Email language", list(langs), format_func=langs.get, key="bulk_lang",
                                help="Dubai and other UAE companies usually work in English.")
        label = (f"Research and draft {len(ready)} companies" if do_research else
                 f"Create drafts for {len(ready)} companies")
        if not st.button(label, type="primary", icon=":material/edit_note:", disabled=not ready, key="bulk_draft"):
            return
    bar = st.progress(0.0, text="Starting…")
    fetch, light = PoliteFetcher(), model(settings, "light")
    result = run_action(lambda: drafting.draft_many(
        conn, settings, user, model(settings) if use_ai else None, [p["id"] for p in ready], language=language,
        research=(lambda cid: drafting.research_and_score(conn, settings, user, fetch, light, cid))
        if do_research else None,
        progress=lambda done, total, text: bar.progress(done / max(total, 1), text=f"Drafting: {text}")),
        rerun=False)
    if result is None:
        return
    st.session_state["just_drafted"] = [x["message_id"] for x in result["created"]]
    st.session_state["flash"] = (
        (f"{len(result['researched'])} researched, " if result["researched"] else "")
        + f"{len(result['created'])} drafts created."
        + (" Read them below, then approve them. They are also in Outreach → My drafts." if result["created"] else ""))
    if result["skipped"]:
        st.session_state["flash_warning"] = "Not drafted:\n\n" + "\n".join(
            f"- {s['company']}: {s['reason']}" for s in result["skipped"])
    st.rerun()


def _research(conn, settings, user, ids: list[int]) -> None:
    fetch, m = PoliteFetcher(), model(settings, "light")
    with st.spinner("Reading their websites…"):
        for cid in ids:
            try:
                drafting.research_and_score(conn, settings, user, fetch, m, cid)
            except Exception as e:
                st.warning(f"Company {cid}: {e}")
    st.session_state["flash"] = "Research done."
    st.rerun()


def _first_email_action(conn, settings, user, c: dict) -> None:
    """The company's first email, start to finish on its own page: write it, change it, approve it.
    A company found by automatic search is researched first (its website is read), in the same click."""
    first = conn.execute(
        "SELECT m.*, u.full_name AS mailbox FROM messages m LEFT JOIN users u ON u.id = m.gmail_owner_user_id"
        " WHERE m.company_id=? AND m.kind='first_contact' AND m.status NOT IN ('cancelled','rejected')"
        " ORDER BY m.id DESC LIMIT 1", (c["id"],)).fetchone()
    if first:
        _first_email_status(conn, settings, user, first)
        return
    if not user.can(Perm.DRAFTS_CREATE) or c["status"] == "do_not_contact":
        return
    clash = messages.first_contact_clash(conn, c["id"], under_way=("draft", "changes_requested", "submitted",
                                                                   "approved", "failed"))
    if clash:       # another record of this company, or an email recorded by hand
        st.info(clash[2], icon=":material/mark_email_read:")
        return
    research_first = drafting.needs_research(conn, c["id"]) and user.can(Perm.LEADS_EDIT)
    has_email = drafting.best_email_contact(conn, c["id"]) is not None
    own = LANG_NAMES.get(c["preferred_language"])
    langs = {None: f"The company's own: {own}" if own else "The company's own", **LANG_NAMES}
    c1, c2, c3 = st.columns([1, 1.4, 1], vertical_alignment="bottom")
    language = c1.selectbox("Email language", list(langs), format_func=langs.get, key=f"first_lang_{c['id']}",
                            help="Dubai and other UAE companies usually work in English.")
    extra = c2.text_input("What should the email focus on? (optional)", key=f"first_focus_{c['id']}",
                          disabled=not settings.gemini_api_key)
    use_ai = c3.checkbox("Write with AI (uses Gemini)", value=bool(settings.gemini_api_key),
                         key=f"first_ai_{c['id']}", disabled=not settings.gemini_api_key)
    label = "Research and draft the first email" if research_first else "Draft the first email"
    if st.button(label, type="primary", icon=":material/edit_note:", key=f"draft_first_{c['id']}",
                 disabled=not (has_email or research_first)):
        fetch, light = PoliteFetcher(), model(settings, "light")
        with st.spinner("Reading their website and writing the email…" if research_first else "Writing the email…"):
            result = run_action(lambda: drafting.draft_many(
                conn, settings, user, model(settings) if use_ai else None, [c["id"]], language=language,
                extra_instructions=extra if use_ai else "",
                research=(lambda cid: drafting.research_and_score(conn, settings, user, fetch, light, cid))
                if research_first else None), rerun=False)
        if result is not None:
            if result["created"]:
                st.session_state["flash"] = ("Draft created in " + LANG_NAMES.get(
                    messages.get(conn, result["created"][0]["message_id"])["language_code"], "?")
                    + ". Read it below, change it if needed, then approve it.")
            else:
                st.session_state["flash_warning"] = "Not drafted: " + result["skipped"][0]["reason"]
            st.rerun()
    if not (has_email or research_first):
        st.caption("Add a contact with an email address first (Contacts and social).")


def _first_email_status(conn, settings, user, m) -> None:
    """Where the first email stands, with what this user can do about it."""
    if m["status"] in ("draft", "changes_requested") and user.can(Perm.DRAFTS_CREATE):
        theme.section("First email", "a draft: change it here, then approve it")
        draft_editor(conn, settings, user, m)
        return
    if m["status"] == "submitted":
        q = next((q for q in messages.approval_queue(conn, user) if q["id"] == m["id"]), None)
        if q:
            theme.section("First email", "waiting for approval")
            approval_card(conn, settings, user, q)
            return
    where = {"sent": f"sent on {(m['sent_at'] or '')[:10]} to {m['sent_to'] or '?'}",
             "approved": (f"approved, in {m['mailbox'] or 'the seller'}'s Gmail Drafts. Send it from Gmail"
                          if m["gmail_draft_id"] else "approved, not in Gmail Drafts yet. See Outreach → Outbox"),
             "failed": "approved, but sending failed. See Outreach → Outbox"}.get(m["status"], m["status"])
    f = conn.execute("SELECT f.status, f.due_at, f.cancel_reason, s.sent_at FROM follow_ups f LEFT JOIN messages s"
                     " ON s.id=f.draft_message_id WHERE f.message_id=?", (m["id"],)).fetchone()
    follow = "" if not f else {
        "scheduled": f" Follow-up planned for {f['due_at'][:10]}, unless they reply.",
        "cancelled": f" No follow-up: {f['cancel_reason']}.",
        "done": f" Follow-up sent on {(f['sent_at'] or '')[:10]}."}.get(f["status"], " Follow-up: see Outreach → Outbox.")
    st.info(f"First email #{m['id']}: {where}.{follow}", icon=":material/mark_email_read:")
    with st.expander("Read it", icon=":material/visibility:"):
        preview(conn, m, settings)


def company_detail(conn, settings, user, cid: int) -> None:
    c = leads.get_company(conn, user, cid)
    tone = {"qualified": "brand", "contacted": "brand", "replied": "ok", "negotiating": "ok", "partner": "ok",
            "not_fit": "bad", "do_not_contact": "bad"}.get(c["status"], "")
    site = (f'<a href="{html.escape(c["website"])}" target="_blank" rel="noopener">{html.escape(c["website"])}</a>'
            if c["website"] else "")
    st.html(f'<div class="oa-card-title" style="font-size:1.45rem">{html.escape(c["name"])}</div>'
            f'<div class="oa-chips" style="margin:.5rem 0 .2rem">'
            f'{theme.chip(c["status"].replace("_", " "), tone, "flag")}'
            f'{theme.chip((c["company_type_code"] or "?").replace("_", " "), "", "storefront")}'
            f'{theme.chip(((c["country_iso2"] or "?") + " " + (c["city"] or "")).strip(), "", "location_on")}'
            f'{theme.chip("market " + (c["market_code"] or "?"), "", "public")}'
            f'{theme.chip(LANG_NAMES.get(c["preferred_language"], "?") + " (" + str(c["language_source"]) + ")", "brand", "translate")}'
            f'{theme.chip("score " + (str(c["score"]) if c["score"] is not None else "–"), "", "star")}'
            f'</div><div class="oa-where" style="margin-top:.35rem">{site}</div>')
    _first_email_action(conn, settings, user, c)
    t_over, t_contacts, t_out, t_time = st.tabs(["Overview", "Contacts and social", "Draft outreach", "Timeline"])
    with t_over:
        if c["description"]:
            st.write(c["description"])
        r = latest_research(conn, cid)
        if r:
            st.caption(f"Research {r['created_at']}: sells {', '.join(r['destinations_sold']) or '?'}; "
                       f"Ocean Air regions {', '.join(r['regions']) or 'none'}; target customers: "
                       f"{r['target_customers'] or '?'}")
            for ev in r["evidence"]:
                st.caption(f"✓ {ev['claim']}: “{ev['quote']}” ({ev['url']})")
            if r["dropped_evidence"]:
                st.caption(f"{r['dropped_evidence']} AI quote(s) were not found on the pages and were dropped.")
        if c["score_json"]:
            with st.expander("Score breakdown"):
                st.json(c["score_json"])
        theme.section("Matched approved products")
        table(matching.stored_matches(conn, cid), "No approved products match yet (approve catalogue items first).")
        b1, b2, b3 = st.columns(3, vertical_alignment="bottom")
        if user.can(Perm.LEADS_EDIT) and b1.button("Research / refresh", icon=":material/refresh:"):
            _research(conn, settings, user, [cid])
        lang = b2.selectbox("Set language", list(LANG_NAMES), format_func=LANG_NAMES.get,
                            index=list(LANG_NAMES).index(c["preferred_language"]) if c["preferred_language"] in LANG_NAMES else 0)
        if b2.button("Save language", icon=":material/translate:"):
            run_action(lambda: leads.set_language(conn, settings, user, cid, lang, source="manual"), "Language saved.")
        if user.can(Perm.LEADS_REASSIGN):
            people = {uid: name for uid, name in users(conn).items() if leads.can_send_outreach(conn, uid)}
            to = b3.selectbox("Assign to", list(people), format_func=people.get, help="Emails go out from this person.",
                              index=list(people).index(c["assigned_user_id"]) if c["assigned_user_id"] in people else 0)
            if b3.button("Reassign", icon=":material/swap_horiz:", disabled=to is None):
                run_action(lambda: leads.reassign(conn, settings, user, cid, to), "Reassigned.")
        if user.can(Perm.SUPPRESSION_MANAGE) and c["domain"] and st.button(
                "Do not contact this company (suppress domain)", key=f"{theme.DANGER}suppress{cid}",
                icon=":material/block:"):
            run_action(lambda: leads.suppress(conn, settings, user, kind="domain", value=c["domain"], reason="manual"),
                       "Suppressed.")
    with t_contacts:
        table(conn.execute("SELECT id, full_name, job_title, email, phone_e164, is_generic_address AS generic,"
                           " whatsapp_opt_in, source_url FROM contacts WHERE company_id=?", (cid,)).fetchall(),
              "No contacts yet.")
        hidden = None if drafting.best_email_contact(conn, cid) else research.hidden_email_page(conn, cid)
        if hidden:
            st.info(f"Their website shows an email address to people but hides it from programs. Open {hidden} in "
                    "your browser, then add the address here.", icon=":material/alternate_email:")
        with st.form(f"contact{cid}"):
            c1, c2 = st.columns(2)
            name, title = c1.text_input("Name"), c2.text_input("Job title")
            email, phone = c1.text_input("Email"), c2.text_input("WhatsApp/phone (+country code)")
            src = st.text_input("Where was this published? (URL or 'business card at FITUR')")
            opt = st.checkbox("This person agreed to be contacted on WhatsApp")
            if st.form_submit_button("Add contact", type="primary", icon=":material/person_add:"):
                run_action(lambda: leads.add_contact(conn, settings, user, cid, ContactIn(
                    full_name=name or None, job_title=title or None, email=email or None,
                    phone_e164=phone.replace(" ", "") or None, source_url=src or None, whatsapp_opt_in=opt)),
                    "Contact added.")
        theme.section("Social profiles", "links only; open them yourself to check")
        socials = conn.execute("SELECT id, platform, url, found_via, verified FROM social_profiles WHERE company_id=?",
                               (cid,)).fetchall()
        table(socials, "None found.")
        new = st.text_input("Add a LinkedIn / Instagram / Facebook link")
        if new and st.button("Add link", icon=":material/add_link:"):
            run_action(lambda: leads.add_social(conn, cid, new, "manual"), "Link added.")
        for sp in socials:
            if not sp["verified"] and st.button(f"I checked {sp['platform']}: it is theirs", key=f"v{sp['id']}",
                                                icon=":material/verified:"):
                run_action(lambda: leads.verify_social(conn, settings, user, sp["id"]), "Marked as verified.")
    with t_out:
        if not user.can(Perm.DRAFTS_CREATE):
            st.info("You cannot create drafts.")
        else:
            contacts = {r["id"]: f"{r['full_name'] or ''} {r['email'] or r['phone_e164'] or ''}".strip()
                        for r in conn.execute("SELECT * FROM contacts WHERE company_id=?", (cid,))}
            with st.form(f"draft{cid}"):
                c1, c2, c3 = st.columns(3)
                contact = c1.selectbox("Contact", [None, *contacts], format_func=lambda x: contacts.get(x, "—"))
                channel = c2.selectbox("Channel", ["email", "whatsapp", "linkedin"])
                language = c3.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get,
                                        index=list(LANG_NAMES).index(c["preferred_language"])
                                        if c["preferred_language"] in LANG_NAMES else 0)
                use_ai = st.checkbox("Write with AI (uses Gemini)", value=bool(settings.gemini_api_key))
                extra = st.text_input("Anything the AI should focus on (optional)")
                if st.form_submit_button("Create draft", type="primary", icon=":material/edit_note:"):
                    run_action(lambda: drafting.draft_outreach(
                        conn, settings, user, model(settings) if use_ai else None, company_id=cid,
                        contact_id=contact, channel=channel, language=language, extra_instructions=extra),
                        "Draft created. Review it under Outreach → My drafts.")
            from app.messages import list_messages
            theme.section("Messages for this company")
            table(list_messages(conn, user, company_id=cid), "No messages yet.")
    with t_time:
        if user.can(Perm.INTERACTIONS_LOG):
            with st.form(f"log{cid}"):
                c1, c2 = st.columns(2)
                ch = c1.selectbox("What happened", ["phone", "meeting", "note", "whatsapp", "linkedin", "email"])
                direction = c2.selectbox("Direction", ["internal", "inbound", "outbound"])
                body = st.text_area("Summary")
                if st.form_submit_button("Record", type="primary", icon=":material/add_comment:"):
                    run_action(lambda: leads.log_interaction(conn, settings, user, company_id=cid, channel=ch,
                                                             direction=direction, body=body), "Recorded.")
        table(leads.timeline(conn, user, cid), "No interactions recorded yet.")
