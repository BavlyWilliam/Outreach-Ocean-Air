"""Round 11 (2026-12-22): the companies list with a filter in every column header.
The browser filters, sorts and ticks; Python gets company ids and checks them against the companies listed."""
import json
import re

from app import leads
from tests.test_amira_sends_everything import app  # noqa: F401 (fixture)
from tests.test_live_sending import second_company
from tests.test_platform import company, s, team  # noqa: F401 (fixtures)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)
from ui import company_table as table


def rows(conn, owner):
    return [dict(r) for r in leads.list_companies(conn, owner)]


def test_every_column_a_person_chooses_by_has_a_filter(conn, s, team):
    owner, _ = team
    company(conn, s, owner)
    columns, data = table.table_data(rows(conn, owner), leads.company_countries(conn, owner))
    kinds = {c["key"]: c["filter"] for c in columns}
    assert {kinds[k] for k in ("country", "city", "type", "status", "language", "assigned_to", "first_contact")} == {"pick"}
    assert (kinds["name"], kinds["score"], kinds["id"], kinds["updated_at"]) == ("text", "min", None, None)
    assert next(c for c in columns if c["key"] == "country")["labels"] == {"ES": "Spain"}
    assert data[0]["name"] == "Viajes Sol" and data[0]["first_contact"] == "none yet"
    json.dumps([columns, data], allow_nan=False)          # what the browser gets: no NaN, no numpy numbers


def test_a_city_written_in_arabic_is_the_same_city_in_the_filter(conn, s, team):
    owner, _ = team
    for name, city in (("Duna Tours", "Dubai"), ("Oasis Tours", "دبي")):
        cid, _ = company(conn, s, owner, name, f"https://{name.split()[0].lower()}.ae", "AE", "en", email=None)
        conn.execute("UPDATE companies SET city=? WHERE id=?", (city, cid))
    _, data = table.table_data(rows(conn, owner), {})
    assert [r["city"] for r in data] == ["Dubai", "Dubai"]
    assert leads.city_name("Madrid") == "Madrid" and leads.city_name(None) is None


def test_only_companies_listed_and_shown_count_as_ticked():
    ids = [5, 3, 9]
    assert table.chosen(ids, None) == ([], ids)
    assert table.chosen(ids, {"picked": [9, 5], "shown": None}) == ([5, 9], ids)
    assert table.chosen(ids, {"picked": [9, 5], "shown": [9, 3]}) == ([9], [3, 9])        # 5 is hidden: not written to
    assert table.chosen(ids, {"picked": [9, 77], "shown": [9, 77]}) == ([9], [9])         # 77 is not theirs to see
    assert table.chosen(ids, {"picked": ids, "shown": None}, selectable=False) == ([], ids)
    assert table.chosen(ids, {"picked": ids, "shown": []}) == ([], [])                    # a filter nothing passes


def test_text_from_other_websites_is_never_put_in_as_html():
    assert re.findall(r"\.(?:innerHTML|outerHTML)\s*=\s*(.+?);", table.JS) == ["FUNNEL"]
    assert "insertAdjacentHTML" not in table.JS and "document.write" not in table.JS


def pick(monkeypatch, view):
    """The page as if the browser had sent this view."""
    import ui.leads_page as page
    monkeypatch.setattr(page, "company_table", lambda data, **_: (
        *table.chosen([r["id"] for r in data], view), json.dumps(view.get("filters") or {})))


def test_ui_the_real_table_renders(app):
    *_, open_page = app
    at = open_page("Companies")
    assert not at.exception and not at.error
    assert not [b for b in at.selectbox if b.label in ("Country", "Market", "Status", "Assigned to")]     # in the headers now


def test_ui_all_ticked_but_not_fit_ones_wait_for_a_choice(app, monkeypatch):
    s, c, owner, _, _, open_page = app
    ids = [second_company(c, s, owner, n)[0] for n in (1, 2)]
    c.execute("UPDATE companies SET status='not_fit' WHERE id=?", (ids[0],))
    everyone = [r[0] for r in c.execute("SELECT id FROM companies")]
    pick(monkeypatch, {"picked": everyone})
    at = open_page("Companies")
    assert at.button(key="bulk_draft").label == "Research and draft 2 companies"      # three ticked, one not fit
    at.checkbox(key="bulk_not_fit").check().run()
    assert not at.exception and at.button(key="bulk_draft").label == "Research and draft 3 companies"


def test_ui_the_page_works_on_the_companies_the_filter_shows(app, monkeypatch):
    s, c, owner, _, _, open_page = app
    dubai = [company(c, s, owner, f"{n} Tours", f"https://{n.lower()}tours.ae", "AE", "en",
                     email=f"info@{n.lower()}tours.ae")[0] for n in ("Duna", "Oasis")]
    everyone = [r[0] for r in c.execute("SELECT id FROM companies")]
    pick(monkeypatch, {"picked": everyone, "shown": dubai, "filters": {"city": ["Dubai"]}})
    at = open_page("Companies")
    assert not at.exception, at.exception
    assert at.button(key="bulk_draft").label == "Research and draft 2 companies"
    assert len(next(b for b in at.selectbox if b.label == "Open a company").options) == 2
