"""The companies list: a table with a filter in every column header and one box that ticks all rows shown.

Streamlit's own table can sort from the header but not filter, so this is a small table of our own (HTML and
JavaScript in this file, nothing downloaded). The browser filters and sorts; Python gets back only company ids:
the ones ticked and, while a filter is on, the ones shown. Ids, not row numbers: a tick can never move to another
company when the list changes. A filter that hides a ticked company unticks it, so nothing is written to a company
the person cannot see.

Names, cities and domains come from other people's websites: the script puts them in as text, never as HTML.
"""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from app.leads import city_name
from ui.common import LANG_NAMES, MARKETS, pretty_df

# column -> how its header filters: "pick" (a list to tick), "text" (contains) or "min" (at least)
FILTERS = {"name": "text", "domain": "text", "type": "pick", "country": "pick", "city": "pick", "market": "pick",
           "language": "pick", "status": "pick", "score": "min", "first_contact": "pick", "assigned_to": "pick",
           "lead_source": "pick"}

CSS = """
:host, .oa-t { font-family: var(--st-font, 'Source Sans', sans-serif); color: #1B2B3A; }
.oa-t { position: relative; background: #fff; font-size: 13.5px; }
.oa-t * { box-sizing: border-box; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-height: 34px; margin-bottom: 8px; color: #5B6F82; }
.bar b { color: #0B2540; }
.bar .grow { flex: 1; }
button { font: inherit; cursor: pointer; }
.btn, .chip { border: 1px solid #DCE6EE; background: #fff; color: #0B2540; border-radius: 8px; padding: 5px 11px; }
.btn:hover { border-color: #0097CA; color: #006C93; }
.btn.go { background: #0097CA; border-color: #0097CA; color: #fff; font-weight: 600; }
.btn.go:hover { background: #007FAB; color: #fff; }
.chip { border-radius: 999px; background: #E5F5FB; border-color: #BFE6F4; color: #006C93; padding: 3px 10px; }
.wrap { overflow: auto; max-height: 440px; border: 1px solid #E3E9EF; border-radius: 10px; }
table { border-collapse: separate; border-spacing: 0; width: 100%; }
th, td { padding: 6px 10px; border-bottom: 1px solid #EDF1F5; border-right: 1px solid #EDF1F5; text-align: left; white-space: nowrap; }
th { position: sticky; top: 0; z-index: 2; background: #EEF4F8; padding: 4px 4px 4px 10px; font-weight: 600; color: #3E5468; }
th .in { display: flex; align-items: center; justify-content: space-between; gap: 4px; }
th button { border: 0; background: none; color: inherit; padding: 4px 2px; border-radius: 6px; font-weight: 600; }
th button.f { width: 26px; height: 26px; padding: 0; display: grid; place-items: center; color: #6B7F92; }
th button.f:hover { background: #D8E6EF; color: #006C93; }
th button.f.on { background: #0097CA; color: #fff; }
th.tick, td.tick { position: sticky; left: 0; width: 40px; min-width: 40px; text-align: center; padding: 4px; background: #F4F8FB; z-index: 1; }
th.tick { z-index: 3; background: #EEF4F8; }
td.num, th.num .in { text-align: right; font-variant-numeric: tabular-nums; }
tbody tr { cursor: pointer; }
tbody tr:hover td { background: #F7FBFD; }
tbody tr.on td { background: #E5F5FB; }
input[type=checkbox] { width: 16px; height: 16px; accent-color: #0097CA; cursor: pointer; vertical-align: middle; margin: 0; }
button:focus-visible, input:focus-visible { outline: 2px solid #0097CA; outline-offset: 1px; }
.none { padding: 26px; text-align: center; color: #5B6F82; }
.pop { position: absolute; z-index: 9; width: 250px; background: #fff; border: 1px solid #CBD8E2; border-radius: 10px;
  box-shadow: 0 10px 30px rgba(11,37,64,.18); padding: 10px; }
.pop .t { font-weight: 600; color: #0B2540; margin-bottom: 6px; }
.pop input[type=text], .pop input[type=number] { width: 100%; font: inherit; padding: 6px 9px; border: 1px solid #CBD8E2; border-radius: 7px; }
.pop .list { max-height: 210px; overflow: auto; margin: 8px 0; }
.pop label { display: flex; align-items: center; gap: 8px; padding: 4px 3px; border-radius: 6px; cursor: pointer; }
.pop label:hover { background: #F1F7FA; }
.pop label span { flex: 1; overflow: hidden; text-overflow: ellipsis; }
.pop label i { font-style: normal; color: #6B7F92; }
.pop .end { display: flex; justify-content: space-between; gap: 8px; margin-top: 8px; }
.oa-t.big { position: fixed; inset: 0; z-index: 1000000; padding: 14px 16px; display: flex; flex-direction: column; }
.oa-t.big .wrap { max-height: none; flex: 1; }
"""

HTML = '<div class="oa-t"><div class="bar"></div><div class="wrap"><table><thead></thead><tbody></tbody></table></div></div>'

JS = r"""
const make = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in e ? (e[k] = v) : e.setAttribute(k, v);
  e.append(...kids);
  return e;
};
const FUNNEL = '<svg width="13" height="13" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M1.5 2h13L9.6 8.2v5.3l-3.2-1.7V8.2z"/></svg>';

export default function (component) {
  const { data, parentElement, setStateValue } = component;
  const root = parentElement.querySelector('.oa-t');
  const T = root._oa || (root._oa = start(root, data.view));
  T.send = (view) => setStateValue('view', view);
  T.update(data);
}

function start(root, view) {
  const [bar, head, body, wrap] = ['.bar', 'thead', 'tbody', '.wrap'].map((s) => root.querySelector(s));
  const S = { filters: (view && view.filters) || {}, sort: (view && view.sort) || null,
              picked: new Set((view && view.picked) || []), rows: [], columns: [], can: true, pop: null };
  const T = { send: null };
  const label = (c, v) => (c.labels && c.labels[v]) || v;
  const keep = (row, c) => {
    const f = S.filters[c.key], v = row[c.key];
    if (f === undefined) return true;
    if (c.filter === 'pick') return f.includes(String(v));
    if (c.filter === 'min') return v !== null && Number(v) >= Number(f);
    return String(v).toLowerCase().includes(String(f).toLowerCase());
  };
  const passes = (row, except) => S.columns.every((c) => c.key === except || !c.filter || keep(row, c));
  const shown = () => {
    const rows = S.rows.filter((r) => passes(r));
    if (!S.sort) return rows;
    const { key, down } = S.sort;
    const empty = (v) => v === null || v === '—';
    return rows.sort((a, b) => {
      const x = a[key], y = b[key];
      if (empty(x) || empty(y)) return empty(x) - empty(y);      // blanks last, whichever way it is sorted
      const d = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y));
      return down ? -d : d;
    });
  };
  const filtering = () => Object.keys(S.filters).length > 0;

  function changed() {       // after a click: untick what is hidden, draw, tell Python
    const rows = shown(), ids = new Set(rows.map((r) => r.id));
    S.picked = new Set([...S.picked].filter((id) => ids.has(id)));
    draw(rows);
    T.send(viewOf(rows));
  }
  const viewOf = (rows) => ({ picked: [...S.picked], shown: filtering() ? rows.map((r) => r.id) : null, filters: S.filters, sort: S.sort });
  function setFilter(key, value) {
    if (value === undefined) delete S.filters[key]; else S.filters[key] = value;
    changed();
  }

  function draw(rows) {
    // the line above the table
    const chips = S.columns.filter((c) => S.filters[c.key] !== undefined).map((c) => {
      const f = S.filters[c.key];
      const what = c.filter === 'pick' ? (f.length > 2 ? f.length + ' chosen' : f.map((v) => label(c, v)).join(', ') || 'none')
        : c.filter === 'min' ? 'at least ' + f : '“' + f + '”';
      return make('button', { className: 'chip', title: 'Remove this filter', onclick: () => setFilter(c.key) }, `${c.label}: ${what}  ✕`);
    });
    const count = make('span', {}, make('b', {}, String(rows.length)), filtering() ? ` of ${S.rows.length} companies` : ' companies');
    if (S.can && S.picked.size) count.append(' · ', make('b', {}, `${S.picked.size} ticked`));
    const full = root.classList.contains('big');
    bar.replaceChildren(count, ...chips, make('span', { className: 'grow' }));
    if (full && S.picked.size) bar.append(make('button', { className: 'btn go', onclick: () => fill(false) },
      S.picked.size > 1 ? `Continue with ${S.picked.size} companies` : 'Open this company'));
    bar.append(make('button', { className: 'btn', onclick: () => fill(!full) },
      full ? 'Close full screen' : 'Full screen'));

    // the header: tick all, then a sort button and a filter button per column
    const cells = [];
    if (S.can) {
      const on = rows.filter((r) => S.picked.has(r.id)).length;
      const all = make('input', { type: 'checkbox', checked: rows.length > 0 && on === rows.length,
        title: 'Select all companies shown', onchange: () => {
          S.picked = new Set(on === rows.length ? [] : rows.map((r) => r.id)); changed(); } });
      all.setAttribute('aria-label', 'Select all companies shown');
      all.indeterminate = on > 0 && on < rows.length;
      cells.push(make('th', { className: 'tick' }, all));
    }
    for (const c of S.columns) {
      const arrow = S.sort && S.sort.key === c.key ? (S.sort.down ? ' ↓' : ' ↑') : '';
      const inner = make('div', { className: 'in' }, make('button', { title: 'Sort', onclick: () => {
        const s = S.sort && S.sort.key === c.key ? S.sort : null;
        S.sort = !s ? { key: c.key, down: c.number } : s.down === !!c.number ? { key: c.key, down: !s.down } : null;
        changed(); } }, c.label + arrow));
      if (c.filter) {
        const b = make('button', { className: 'f' + (S.filters[c.key] !== undefined ? ' on' : ''), title: `Filter by ${c.label.toLowerCase()}`,
          onclick: () => (S.pop && S.pop.key === c.key ? close() : open(c)) });
        b.setAttribute('aria-label', `Filter by ${c.label.toLowerCase()}`);
        b.dataset.key = c.key;
        b.innerHTML = FUNNEL;
        inner.append(b);
      }
      cells.push(make('th', { className: c.number ? 'num' : '' }, inner));
    }
    head.replaceChildren(make('tr', {}, ...cells));

    // the companies
    body.replaceChildren(...rows.map((r) => {
      const on = S.picked.has(r.id);
      const tr = make('tr', { className: on ? 'on' : '' });
      if (S.can) {
        const box = make('input', { type: 'checkbox', checked: on, tabIndex: 0 });
        box.setAttribute('aria-label', `Select ${r.name}`);
        tr.append(make('td', { className: 'tick' }, box));
        tr.onclick = () => { S.picked.has(r.id) ? S.picked.delete(r.id) : S.picked.add(r.id); changed(); };
      }
      for (const c of S.columns) tr.append(make('td', { className: c.number ? 'num' : '', dir: 'auto' }, r[c.key] === null ? '—' : String(r[c.key])));
      return tr;
    }));
    if (!rows.length) body.replaceChildren(make('tr', {}, make('td', { className: 'none', colSpan: S.columns.length + 1 }, 'No company matches these filters.')));
  }

  function fill(on) { close(); root.classList.toggle('big', on); draw(shown()); }      // the whole window, and back
  function close() { if (S.pop) { S.pop.el.remove(); S.pop = null; root.style.minHeight = ''; } }
  function open(c) {
    close();
    const el = make('div', { className: 'pop' }, make('div', { className: 't' }, c.label));
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', `Filter by ${c.label.toLowerCase()}`);
    S.pop = { key: c.key, el };
    const end = make('div', { className: 'end' }, make('button', { className: 'btn', onclick: () => { close(); setFilter(c.key); } }, 'Clear'),
      make('button', { className: 'btn go', onclick: close }, 'Done'));
    let first;
    if (c.filter === 'pick') {
      const counts = new Map();
      for (const r of S.rows) if (passes(r, c.key)) counts.set(String(r[c.key]), (counts.get(String(r[c.key])) || 0) + 1);
      for (const v of S.filters[c.key] || []) if (!counts.has(v)) counts.set(v, 0);
      const values = [...counts.keys()].sort((a, b) => (a === '—') - (b === '—') || label(c, a).localeCompare(label(c, b)));
      const list = make('div', { className: 'list' });
      const refill = () => list.replaceChildren(...values.filter((v) => label(c, v).toLowerCase().includes(first.value.toLowerCase())).map((v) => {
        const f = S.filters[c.key];
        const box = make('input', { type: 'checkbox', checked: !!f && f.includes(v), onchange: () => {
          const now = new Set(S.filters[c.key] || []);
          box.checked ? now.add(v) : now.delete(v);
          setFilter(c.key, now.size ? [...now] : undefined); } });
        return make('label', {}, box, make('span', {}, label(c, v) === '—' ? 'Not known' : label(c, v)), make('i', {}, String(counts.get(v))));
      }));
      first = make('input', { type: 'text', placeholder: 'Search', oninput: refill });
      refill();
      el.append(first, list, end);
    } else {
      let wait;
      first = make('input', { type: c.filter === 'min' ? 'number' : 'text', value: S.filters[c.key] ?? '',
        placeholder: c.filter === 'min' ? 'At least…' : 'Contains…', oninput: () => { clearTimeout(wait); wait = setTimeout(() =>
          setFilter(c.key, first.value.trim() === '' ? undefined : first.value.trim()), 350); } });
      el.append(first, end);
    }
    first.setAttribute('aria-label', `Filter by ${c.label.toLowerCase()}`);
    el.addEventListener('keydown', (e) => { if (e.key === 'Escape' || (e.key === 'Enter' && c.filter !== 'pick')) { e.stopPropagation(); close(); } });
    root.append(el);
    const at = head.querySelector(`button.f[data-key="${c.key}"]`).getBoundingClientRect(), box = root.getBoundingClientRect();
    el.style.top = `${at.bottom - box.top + 6}px`;
    el.style.left = `${Math.max(4, Math.min(at.right - box.left - 250, box.width - 254))}px`;
    if (!root.classList.contains('big')) root.style.minHeight = `${at.bottom - box.top + el.offsetHeight + 16}px`;
    first.focus();
  }

  root.getRootNode().addEventListener('pointerdown', (e) => {
    if (S.pop && !S.pop.el.contains(e.target) && !e.target.closest('button.f')) close();
  });
  wrap.addEventListener('scroll', () => close());
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape' && root.classList.contains('big')) fill(false); });

  T.update = (data) => {
    S.rows = data.rows; S.columns = data.columns; S.can = data.selectable;
    const known = new Set(S.rows.map((r) => r.id));
    S.picked = new Set([...S.picked].filter((id) => known.has(id)));
    const rows = shown(), view = viewOf(rows);
    draw(rows);
    // Companies came or went while a filter is on: Python's list of those shown is out of date.
    if (view.shown && JSON.stringify(view.shown) !== JSON.stringify((data.view || {}).shown)) T.send(view);
  };
  return T;
}
"""

_table = st.components.v2.component("ocean_air_company_table", html=HTML, css=CSS, js=JS)


def table_data(rows: list[dict], countries: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """(columns, rows) for the browser: the same readable values as every other table, one name per city."""
    if not rows:
        return [], []
    df = pd.DataFrame([{**r, "city": city_name(r["city"]), "first_contact": r["first_contact"] or "none yet"} for r in rows])
    shown = pretty_df(df)
    labels = dict(zip(df.columns, shown.columns))
    names = {"country": countries, "market": MARKETS, "language": LANG_NAMES}
    columns = [{"key": k, "label": labels[k], "filter": FILTERS.get(k), "number": k in ("id", "score"),
                "labels": names.get(k, {})} for k in df.columns]
    shown.columns = list(df.columns)
    clean = lambda v: None if v is None or v != v else (v.item() if hasattr(v, "item") else v)
    return columns, [{k: clean(v) for k, v in r.items()} for r in shown.to_dict("records")]


def company_table(rows: list[dict], *, countries: dict[str, str], selectable: bool, key: str) -> tuple:
    """Draw the list. Returns (ids ticked, ids shown, the filters as text); the ids are always among `rows`."""
    columns, data = table_data(rows, countries)
    before = st.session_state.get(key)
    result = _table(key=key, data={"columns": columns, "rows": data, "selectable": selectable,
                                   "view": before.get("view") if before else None},
                    default={"view": None}, on_view_change=lambda: None)
    return *chosen([r["id"] for r in rows], result.view, selectable), json.dumps((result.view or {}).get("filters") or {})


def chosen(ids: list[int], view: dict | None, selectable: bool = True) -> tuple[list[int], list[int]]:
    """What the browser says is ticked and shown, checked against the companies this person may see."""
    view = view or {}
    listed = view.get("shown")
    shown = ids if listed is None else [i for i in ids if i in set(listed)]
    picked = set(view.get("picked") or []) if selectable else set()
    return [i for i in shown if i in picked], shown
