"""Catalogue page: review imported drafts, edit, approve, manage prices."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from app import catalogue
from app.rbac import Perm
from ui import theme
from ui.common import pretty_df

STATUS_BADGE = {"draft": "🟡 draft", "approved": "🟢 approved", "archived": "⚪ archived"}


def _lines(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if l.strip()]


def render(conn, settings, user) -> None:
    theme.page_header("Catalogue", "Imported items start as drafts. Only approved items can be used in outreach. "
                      "Editing an approved item sends it back to draft.")
    tab_products, tab_restaurants, tab_destinations = st.tabs(
        ["Tours and experiences", "Restaurants and menus", "Destinations"])
    with tab_products:
        _products(conn, settings, user)
    with tab_restaurants:
        _restaurants(conn, settings, user)
    with tab_destinations:
        _destinations(conn, settings, user)


def _products(conn, settings, user) -> None:
    dests = [r["slug"] for r in conn.execute("SELECT slug FROM destinations ORDER BY name")]
    c1, c2 = st.columns(2)
    status = c1.selectbox("Status", ["all", "draft", "approved", "archived"])
    dest = c2.selectbox("Destination", ["all"] + dests)
    rows = catalogue.list_products(conn, user, status=None if status == "all" else status,
                                   destination_slug=None if dest == "all" else dest)
    if not rows:
        st.info("No products yet. Import some with the commands in docs/PHASE-2.md.")
        return
    df = pd.DataFrame([dict(r) for r in rows])
    df["status"] = df["status"].map(STATUS_BADGE)
    st.dataframe(pretty_df(df), hide_index=True, width="stretch")

    labels = {f"{r['id']} · {r['title']} ({r['destination']})": r["id"] for r in rows}
    st.divider()
    pid = labels[st.selectbox("Open a product", list(labels))]
    p = catalogue.get_product(conn, pid)

    with st.container(border=True, key=f"product_panel_{pid}"):
        st.subheader(p["title"], anchor=False)
        st.write(f"**{STATUS_BADGE[p['status']]}** · {p['destination_name']} · {p['kind']} · "
                 f"{p['duration_text'] or ''} · source: {p['source_ref']}")
        for n in p["notes"]:
            (st.warning if n.startswith("REVIEW") else st.caption)(n)

        row = st.container(horizontal=True)
        if p["status"] != "approved" and user.can(Perm.CATALOGUE_APPROVE):
            if row.button("Approve for outreach", key=f"ap{pid}", type="primary", icon=":material/check:"):
                catalogue.set_product_status(conn, settings, user, pid, "approved")
                st.rerun()
        if p["status"] != "draft" and user.can(Perm.CATALOGUE_EDIT):
            if row.button("Back to draft", key=f"dr{pid}", icon=":material/undo:"):
                catalogue.set_product_status(conn, settings, user, pid, "draft")
                st.rerun()
        if p["status"] != "archived" and user.can(Perm.CATALOGUE_EDIT):
            if row.button("Archive (not sold any more)", key=f"{theme.DANGER}ar{pid}", icon=":material/archive:"):
                catalogue.set_product_status(conn, settings, user, pid, "archived")
                st.rerun()

        if user.can(Perm.CATALOGUE_EDIT):
            _edit_form(conn, settings, user, pid, p, dests)
        else:
            st.json({k: p[k] for k in ("summary", "highlights", "itinerary", "included", "excluded")})
        _prices(conn, settings, user, pid)


def _edit_form(conn, settings, user, pid, p, dests) -> None:
    cats = [r["code"] for r in conn.execute("SELECT code FROM product_categories")]
    with st.form(f"edit{pid}"):
        title = st.text_input("Title", p["title"])
        c1, c2, c3 = st.columns(3)
        dest = c1.selectbox("Destination", dests, index=dests.index(p["destination_slug"]))
        cat = c2.selectbox("Category", cats, index=cats.index(p["category_code"])
                           if p["category_code"] in cats else len(cats) - 1)
        duration = c3.text_input("Duration", p["duration_text"] or "")
        summary = st.text_area("Summary", p["summary"])
        best_for = st.text_input("Best for", p["best_for"])
        c1, c2 = st.columns(2)
        highlights = c1.text_area("Highlights (one per line)", "\n".join(p["highlights"]))
        included = c2.text_area("Included (one per line)", "\n".join(p["included"]))
        excluded = c1.text_area("Not included (one per line)", "\n".join(p["excluded"]))
        notes = c2.text_area("Notes and caveats (one per line)", "\n".join(p["notes"]))
        st.markdown("**Itinerary**")
        itinerary = st.data_editor(pd.DataFrame(p["itinerary"] or [
            {"day_or_time": "", "title": "", "details": ""}]), num_rows="dynamic",
            width="stretch", key=f"it{pid}")
        warn = " (this sends it back to draft)" if p["status"] == "approved" else ""
        if st.form_submit_button(f"Save changes{warn}", type="primary", icon=":material/save:"):
            steps = [s for s in itinerary.fillna("").to_dict("records")
                     if any(str(v).strip() for v in s.values())]
            try:
                data = catalogue.product_to_input(conn, pid).model_copy(update={
                    "title": title, "destination_slug": dest, "category_code": cat,
                    "duration_text": duration or None, "summary": summary, "best_for": best_for,
                    "highlights": _lines(highlights), "included": _lines(included),
                    "excluded": _lines(excluded), "notes": _lines(notes),
                    "itinerary": [catalogue.ItineraryStep(**s) for s in steps]})
                outcome = catalogue.update_product(conn, settings, user, pid,
                                                   catalogue.ProductIn(**data.model_dump()))
                st.session_state["flash"] = {"unchanged": "Nothing changed.",
                                             "updated": "Saved.",
                                             "reopened": "Saved. It is a draft again and "
                                                         "needs approval."}[outcome]
                st.rerun()
            except ValueError as e:
                st.error(str(e))
    if msg := st.session_state.pop("flash", None):
        st.success(msg, icon=":material/check_circle:")


def _prices(conn, settings, user, pid) -> None:
    theme.section("Prices")
    st.caption("Public = shown to anyone. Reference = internal base for B2B negotiation. "
               "Partner = agreed with one partner only.")
    prices = catalogue.list_prices(conn, user, pid)
    if prices:
        st.dataframe(pretty_df(pd.DataFrame(prices)[["price_type", "amount", "currency", "unit", "partner",
                                                     "valid_from", "valid_to", "source_ref", "created_at"]]),
                     hide_index=True, width="stretch")
    else:
        st.caption("No prices recorded.")
    if not user.can(Perm.CATALOGUE_EDIT):
        return
    with st.expander("Add a price"):
        types = ["public", "reference"] + (["partner"] if user.can(Perm.PARTNER_PRICES_EDIT) else [])
        companies = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM companies")}
        with st.form(f"price{pid}", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            ptype = c1.selectbox("Type", types)
            amount = c2.text_input("Amount", placeholder="393.00")
            currency = c3.text_input("Currency", "AED", max_chars=3)
            unit = c4.selectbox("Unit", ["per_person", "per_adult", "per_child", "per_group",
                                         "per_vehicle", "per_item"])
            partner = st.selectbox("Partner (partner prices only)", ["-"] + list(companies))
            c1, c2 = st.columns(2)
            vf = c1.text_input("Valid from (YYYY-MM-DD, optional)")
            vt = c2.text_input("Valid to (YYYY-MM-DD, optional)")
            src = st.text_input("Source", placeholder="e.g. 2026 rate sheet, email from ops")
            if st.form_submit_button("Add price", type="primary", icon=":material/add:"):
                try:
                    catalogue.add_price(conn, settings, user, pid, catalogue.PriceIn(
                        price_type=ptype, amount=amount, currency=currency.upper(), unit=unit,
                        partner_company_id=companies.get(partner), valid_from=vf or None,
                        valid_to=vt or None, source_ref=src))
                    st.rerun()
                except ValueError as e:
                    st.error(str(e))


def _restaurants(conn, settings, user) -> None:
    rows = conn.execute("SELECT r.id, r.name, d.name AS destination, r.status, r.website_url,"
                        " (SELECT COUNT(*) FROM menu_items i JOIN menu_categories c"
                        "  ON c.id = i.category_id WHERE c.restaurant_id = r.id) AS dishes"
                        " FROM restaurants r JOIN destinations d ON d.id = r.destination_id"
                        " ORDER BY r.name").fetchall()
    if not rows:
        st.info("No restaurants yet. Import Al Khayma with the command in docs/PHASE-2.md.")
        return
    st.dataframe(pretty_df(pd.DataFrame([dict(r) for r in rows])), hide_index=True, width="stretch")
    st.divider()
    names = {r["name"]: r for r in rows}
    r = names[st.selectbox("Open a restaurant", list(names))]
    full = conn.execute("SELECT * FROM restaurants WHERE id=?", (r["id"],)).fetchone()
    with st.container(border=True, key=f"restaurant_panel_{r['id']}"):
        st.subheader(full["name"], anchor=False)
        st.write(f"**{STATUS_BADGE[full['status']]}** · {full['address'] or ''}")
        st.write(full["description"])
        if full["experience"]:
            st.write(f"*Experience:* {full['experience']}")
        st.caption("Menu prices are public prices. Dietary labels marked (unverified) must be "
                   "confirmed with the restaurant before being promised to a partner.")
        st.dataframe(pretty_df(pd.DataFrame(catalogue.menu(conn, r["id"]))), hide_index=True, width="stretch")
        if full["status"] != "approved" and user.can(Perm.CATALOGUE_APPROVE):
            if st.button("Approve restaurant for outreach", type="primary", icon=":material/check:"):
                catalogue.set_restaurant_status(conn, settings, user, r["id"], "approved")
                st.rerun()


def _destinations(conn, settings, user) -> None:
    rows = conn.execute("SELECT d.name, d.slug, c.name AS country,"
                        " (SELECT COUNT(*) FROM products p WHERE p.destination_id = d.id) AS products"
                        " FROM destinations d JOIN countries c ON c.iso2 = d.country_iso2"
                        " ORDER BY c.name, d.name").fetchall()
    st.dataframe(pretty_df(pd.DataFrame([dict(r) for r in rows])), hide_index=True, width="stretch")
    if user.can(Perm.CATALOGUE_EDIT):
        countries = {r["name"]: r["iso2"] for r in conn.execute(
            "SELECT iso2, name FROM countries ORDER BY name")}
        with st.form("dest", clear_on_submit=True):
            c1, c2 = st.columns(2)
            name = c1.text_input("New destination (city or area)")
            country = c2.selectbox("Country", list(countries))
            if st.form_submit_button("Add destination", type="primary", icon=":material/add_location_alt:"):
                try:
                    catalogue.add_destination(conn, settings, user, name=name,
                                              country_iso2=countries[country])
                    st.rerun()
                except Exception as e:  # duplicate name etc.
                    st.error(str(e))
