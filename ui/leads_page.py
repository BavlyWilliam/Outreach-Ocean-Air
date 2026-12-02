"""Lead discovery and companies."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import streamlit as st

from app import discovery, drafting, leads, matching, research, scoring
from app.leads import CompanyIn, ContactIn
from app.rbac import Perm
from app.research import latest_research
from app.web import PoliteFetcher
from ui.common import LANG_NAMES, MARKETS, flash, model, run_action, table, users

TYPES = discovery.COMPANY_TYPES


def discovery_page(conn, settings, user) -> None:
    st.header("Lead discovery")
    flash()
    st.caption("Finds companies through OpenStreetMap (free), Google Search via Gemini and Google Places "
               "(both need billing on the Google project). LinkedIn, Instagram and Facebook are never "
               "scraped: public profile links are recorded when they appear in results or on the company's "
               "own website. Every result is a candidate until research verifies it on its own website.")
    if not user.can(Perm.DISCOVERY_RUN):
        st.warning("You cannot run searches.")
        return
    tab_o, tab_g, tab_p, tab_csv, tab_manual = st.tabs(["OpenStreetMap (free)", "Google Search (Gemini)",
                                                        "Google Places", "Import CSV", "Add manually"])
    with tab_o, st.form("osm"):
        st.caption(f"Travel agencies, tour operators and 4-5 star hotels that OpenStreetMap lists with a "
                   f"website. Data {discovery.OSM_ATTRIBUTION}: internal use only.")
        c1, c2, c3, c4 = st.columns(4)
        ctype = c1.selectbox("Company type", list(discovery.OSM_FILTERS), key="o_type")
        location = c2.text_input("City (local name: Milano, Ciudad de México)", "Madrid", key="o_loc")
        country = c3.text_input("Country code", "ES", max_chars=2, key="o_cc")
        language = c4.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="o_lang")
        limit = st.slider("How many new companies at most", 5, 60, 25, key="o_lim")
        if st.form_submit_button("Search OpenStreetMap"):
            with st.spinner("Asking OpenStreetMap…"):
                run_action(lambda: discovery.run_osm_search(
                    conn, settings, user, discovery.overpass_client(), company_type=ctype, location=location,
                    language=language, country_iso2=country or None, limit=limit),
                    "Search finished. Research the new companies next (Companies page).")
    with tab_g, st.form("gsearch"):
        c1, c2, c3 = st.columns(3)
        ctype = c1.selectbox("Company type", TYPES, key="g_type")
        location = c2.text_input("City or country", "Madrid", key="g_loc")
        language = c3.selectbox("Search language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="g_lang")
        market = st.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "auto"))
        limit = st.slider("How many companies", 3, 20, 10)
        if st.form_submit_button("Search"):
            with st.spinner("Searching Google…"):
                run_action(lambda: discovery.run_gemini_search(
                    conn, settings, user, discovery.gemini_grounded_transport(settings), company_type=ctype,
                    location=location, language=language, market_code=market, limit=limit),
                    "Search finished. New companies are listed below; research them next.")
    with tab_p, st.form("places"):
        c1, c2, c3, c4 = st.columns(4)
        ctype = c1.selectbox("Company type", TYPES, key="p_type")
        location = c2.text_input("City", "Milano", key="p_loc")
        language = c3.selectbox("Language", list(LANG_NAMES), format_func=LANG_NAMES.get, key="p_lang")
        region = c4.text_input("Country code", "IT", max_chars=2)
        if st.form_submit_button("Search Places"):
            run_action(lambda: discovery.run_places_search(
                conn, settings, user, discovery.places_client(settings), company_type=ctype, location=location,
                language=language, region_code=region.upper() or None), "Places search finished.")
    with tab_csv:
        st.write("Columns: " + ", ".join(discovery.CSV_COLUMNS) + " (only `name` is required).")
        label = st.text_input("Where is this list from?", "FITUR 2027 exhibitors")
        up = st.file_uploader("CSV file", type=["csv"])
        if up and st.button("Import"):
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
        c1, c2, c3 = st.columns(3)
        country = c1.text_input("Country code (ES, MX, IT, AE…)", max_chars=2)
        ctype = c2.selectbox("Type", TYPES, key="m_type")
        language = c3.selectbox("Preferred language", [None, *LANG_NAMES], format_func=lambda l: LANG_NAMES.get(l, "unknown"))
        if st.form_submit_button("Add company"):
            run_action(lambda: leads.create_company(conn, settings, user, CompanyIn(
                name=name, website=site or None, country_iso2=country.upper() or None, company_type_code=ctype,
                preferred_language=language)), "Company added.")

    st.subheader("Recent searches")
    runs = conn.execute("SELECT id, source, query, status, found, created, duplicates, skipped, started_at,"
                        " error, search_entry_point FROM discovery_runs ORDER BY id DESC LIMIT 20").fetchall()
    table([{k: r[k] for k in r.keys() if k != "search_entry_point"} for r in runs])
    latest = next((r for r in runs if r["search_entry_point"]), None)
    if latest:
        st.caption("Google Search suggestions for the latest grounded search (shown as Google requires):")
        st.html(latest["search_entry_point"])


def companies_page(conn, settings, user) -> None:
    st.header("Companies")
    flash()
    c1, c2, c3, c4 = st.columns(4)
    market = c1.selectbox("Market", [None, *MARKETS], format_func=lambda m: MARKETS.get(m, "All"))
    status = c2.selectbox("Status", [None, "new", "researching", "qualified", "contacted", "replied",
                                     "negotiating", "partner", "not_fit", "do_not_contact"],
                          format_func=lambda s: s or "All")
    people = users(conn)
    assigned = c3.selectbox("Assigned to", [None, *people], format_func=lambda u: people.get(u, "Anyone"))
    search = c4.text_input("Search")
    rows = leads.list_companies(conn, user, market=market, status=status, assigned=assigned, search=search)
    table(rows, "No companies yet. Use Lead discovery.")
    pending = [r["id"] for r in rows if r["status"] in ("new",)]
    if pending and user.can(Perm.LEADS_EDIT) and st.button(f"Research the {min(len(pending), 5)} newest new leads"):
        _research(conn, settings, user, pending[:5])
    if not rows:
        return
    labels = {f"{r['id']} · {r['name']} ({r['status']})": r["id"] for r in rows}
    cid = labels[st.selectbox("Open a company", list(labels))]
    company_detail(conn, settings, user, cid)


def _research(conn, settings, user, ids: list[int]) -> None:
    fetch, m = PoliteFetcher(), model(settings, "light")
    with st.spinner("Reading their websites…"):
        for cid in ids:
            try:
                research.research_company(conn, settings, user, fetch, m, cid)
                scoring.score_company(conn, settings, user, cid)
                matching.match_company(conn, cid)
            except Exception as e:
                st.warning(f"Company {cid}: {e}")
    st.session_state["flash"] = "Research done."
    st.rerun()


def company_detail(conn, settings, user, cid: int) -> None:
    c = leads.get_company(conn, user, cid)
    st.subheader(c["name"])
    st.write(f"**{c['status']}** · {c['company_type_code'] or '?'} · {c['country_iso2'] or '?'} {c['city'] or ''}"
             f" · market {c['market_code'] or '?'} · language **{LANG_NAMES.get(c['preferred_language'], '?')}**"
             f" ({c['language_source']}) · score {c['score'] if c['score'] is not None else '–'}")
    if c["website"]:
        st.write(c["website"])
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
        st.write("**Matched approved products**")
        table(matching.stored_matches(conn, cid), "No approved products match yet (approve catalogue items first).")
        b1, b2, b3 = st.columns(3)
        if user.can(Perm.LEADS_EDIT) and b1.button("Research / refresh"):
            _research(conn, settings, user, [cid])
        lang = b2.selectbox("Set language", list(LANG_NAMES), format_func=LANG_NAMES.get,
                            index=list(LANG_NAMES).index(c["preferred_language"]) if c["preferred_language"] in LANG_NAMES else 0)
        if b2.button("Save language"):
            run_action(lambda: leads.set_language(conn, settings, user, cid, lang, source="manual"), "Language saved.")
        if user.can(Perm.LEADS_REASSIGN):
            people = users(conn)
            to = b3.selectbox("Assign to", list(people), format_func=people.get)
            if b3.button("Reassign"):
                run_action(lambda: leads.reassign(conn, settings, user, cid, to), "Reassigned.")
        if user.can(Perm.SUPPRESSION_MANAGE) and c["domain"] and st.button("Do not contact this company (suppress domain)"):
            run_action(lambda: leads.suppress(conn, settings, user, kind="domain", value=c["domain"], reason="manual"),
                       "Suppressed.")
    with t_contacts:
        table(conn.execute("SELECT id, full_name, job_title, email, phone_e164, is_generic_address AS generic,"
                           " whatsapp_opt_in, source_url FROM contacts WHERE company_id=?", (cid,)).fetchall(),
              "No contacts yet.")
        with st.form(f"contact{cid}"):
            c1, c2 = st.columns(2)
            name, title = c1.text_input("Name"), c2.text_input("Job title")
            email, phone = c1.text_input("Email"), c2.text_input("WhatsApp/phone (+country code)")
            src = st.text_input("Where was this published? (URL or 'business card at FITUR')")
            opt = st.checkbox("This person agreed to be contacted on WhatsApp")
            if st.form_submit_button("Add contact"):
                run_action(lambda: leads.add_contact(conn, settings, user, cid, ContactIn(
                    full_name=name or None, job_title=title or None, email=email or None,
                    phone_e164=phone.replace(" ", "") or None, source_url=src or None, whatsapp_opt_in=opt)),
                    "Contact added.")
        st.write("**Social profiles** (links only; open them yourself to check)")
        socials = conn.execute("SELECT id, platform, url, found_via, verified FROM social_profiles WHERE company_id=?",
                               (cid,)).fetchall()
        table(socials, "None found.")
        new = st.text_input("Add a LinkedIn / Instagram / Facebook link")
        if new and st.button("Add link"):
            run_action(lambda: leads.add_social(conn, cid, new, "manual"), "Link added.")
        for sp in socials:
            if not sp["verified"] and st.button(f"I checked {sp['platform']}: it is theirs", key=f"v{sp['id']}"):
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
                if st.form_submit_button("Create draft"):
                    run_action(lambda: drafting.draft_outreach(
                        conn, settings, user, model(settings) if use_ai else None, company_id=cid,
                        contact_id=contact, channel=channel, language=language, extra_instructions=extra),
                        "Draft created. Review it under Outreach → My drafts.")
            from app.messages import list_messages
            table(list_messages(conn, user, company_id=cid), "No messages yet.")
    with t_time:
        if user.can(Perm.INTERACTIONS_LOG):
            with st.form(f"log{cid}"):
                c1, c2 = st.columns(2)
                ch = c1.selectbox("What happened", ["phone", "meeting", "note", "whatsapp", "linkedin", "email"])
                direction = c2.selectbox("Direction", ["internal", "inbound", "outbound"])
                body = st.text_area("Summary")
                if st.form_submit_button("Record"):
                    run_action(lambda: leads.log_interaction(conn, settings, user, company_id=cid, channel=ch,
                                                             direction=direction, body=body), "Recorded.")
        table(leads.timeline(conn, user, cid), "No interactions recorded yet.")
