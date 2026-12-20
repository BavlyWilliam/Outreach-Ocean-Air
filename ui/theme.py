"""Ocean Air look and feel for the Streamlit app.

Colours, fonts and corner radii are set in .streamlit/config.toml. This module
adds what the theme file cannot express:

  * the side menu: logo, page groups, icons, the highlighted current page,
    a count on Today, the signed-in user card;
  * one page header for every page (group, title, one-line description, status chips);
  * button roles: primary (filled blue, the main action), secondary (outlined)
    and danger (red text, for reject / cancel / deactivate / stop);
  * cards for metrics, forms, expanders and Today's sections.

Presentation only: nothing here changes what a page does or who may do it.
The menu is still the single sidebar radio (key "nav") whose options are the
page labels in ui/streamlit_app.PAGES, so routes and tests are unchanged.
"""
from __future__ import annotations

import base64
import html
from functools import lru_cache
from pathlib import Path

import streamlit as st

BRAND = "#0097CA"
NAVY = "#0B2540"
NAV_KEY = "nav"
DANGER = "danger_"   # key prefix: st.button(..., key=DANGER + "reject1") is styled as a destructive action

_BRAND_DIR = Path(__file__).resolve().parent.parent / "assets" / "brand"
LOGO = _BRAND_DIR / "oceanair-logo.png"
LOGO_WHITE = _BRAND_DIR / "oceanair-logo-white.png"
MARK = _BRAND_DIR / "oceanair-mark.png"
MARK_WHITE = _BRAND_DIR / "oceanair-mark-white.png"

ROLE_NAMES = {"owner": "System Owner", "sales_manager": "Sales manager", "sales_agent": "Sales agent",
              "vp": "VP", "viewer": "Viewer"}

# Menu: the group shown above a page and the page's icon (Material Symbols names).
NAV = {
    "Today": ("Workspace", "today"),
    "Dashboard": ("Workspace", "space_dashboard"),
    "Lead discovery": ("Sales", "travel_explore"),
    "Companies": ("Sales", "domain"),
    "Outreach": ("Sales", "forward_to_inbox"),
    "Deals and quotations": ("Sales", "handshake"),
    "Catalogue": ("Products", "map"),
    "Creative assets": ("Products", "photo_library"),
    "Sales analytics": ("Insights", "monitoring"),
    "Settings": ("Admin", "settings"),
    "Users and access": ("Admin", "manage_accounts"),
    "Audit log": ("Admin", "history"),
}


def page_icon():
    """Browser-tab icon: the Ocean Air mark (falls back to the old globe if the file is missing)."""
    return str(MARK) if MARK.exists() else "🌍"


@lru_cache(maxsize=8)
def _data_uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _css(text: str) -> None:
    st.html(f"<style>{text}</style>")


# ---------------------------------------------------------------------------
# Global styles
# ---------------------------------------------------------------------------
_BASE_CSS = """
/* ---------- canvas ---------- */
[data-testid="stHeader"] { background: transparent; }
[data-testid="stMainBlockContainer"] { padding-top: 2.4rem; padding-bottom: 4rem; max-width: 1320px; }
[data-testid="stMain"] h2, [data-testid="stMain"] h3, [data-testid="stMain"] h4 { color: #0B2540; letter-spacing: -0.005em; }
[data-testid="stMain"] h3 { margin-top: .6rem; }
[data-testid="stMain"] [data-testid="stCaptionContainer"] { color: #5B6F82; }
[data-testid="stMain"] [data-testid="stWidgetLabel"] p { font-weight: 600; font-size: .9rem; color: #34495E; }
[data-testid="stMain"] hr { margin: 1.4rem 0; border-color: #E6ECF1; }

/* ---------- page header ---------- */
.oa-header { margin: 0 0 1.4rem; padding-bottom: 1.1rem; border-bottom: 1px solid #E6ECF1; }
.oa-eyebrow { display: flex; align-items: center; gap: .35rem; font-size: .74rem; font-weight: 700;
  letter-spacing: .09em; text-transform: uppercase; color: #0097CA; }
.oa-eyebrow .oa-ico { font-size: 1rem; }
.oa-title { margin: .2rem 0 .25rem; font-size: 2rem; line-height: 1.2; font-weight: 700; color: #0B2540;
  letter-spacing: -0.015em; }
.oa-sub { margin: 0; color: #5B6F82; font-size: 1rem; line-height: 1.5; max-width: 78ch; }
.oa-chips { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .75rem; }
.oa-chip { display: inline-flex; align-items: center; gap: .3rem; font-size: .78rem; font-weight: 600;
  line-height: 1; padding: .32rem .65rem; border-radius: 999px; background: #EEF4F8; color: #3E5468;
  border: 1px solid #DCE6EE; white-space: nowrap; }
.oa-chip .oa-ico { font-size: .95rem; }
.oa-chip.ok { background: #E8F6EF; color: #1E7A55; border-color: #CBEBDB; }
.oa-chip.warn { background: #FFF4E2; color: #8F5500; border-color: #F5DDB0; }
.oa-chip.bad { background: #FDECEA; color: #B3261E; border-color: #F6CFCB; }
.oa-chip.brand { background: #E5F5FB; color: #006C93; border-color: #BFE6F4; }
.oa-ico { font-family: "Material Symbols Rounded"; font-weight: normal; font-style: normal; line-height: 1;
  letter-spacing: normal; text-transform: none; white-space: nowrap; direction: ltr;
  -webkit-font-feature-settings: "liga"; font-feature-settings: "liga"; -webkit-font-smoothing: antialiased; }

/* ---------- section heading inside a page ---------- */
.oa-section { display: flex; align-items: baseline; gap: .6rem; margin: 1.1rem 0 .35rem; }
.oa-section-title { font-size: 1.12rem; font-weight: 650; color: #0B2540; }
.oa-section-note { font-size: .85rem; color: #6B7F92; }

/* ---------- cards ---------- */
[data-testid="stMetric"] { background: #FFFFFF; border: 1px solid #E3E9EF; border-radius: 12px;
  padding: .95rem 1.1rem; box-shadow: 0 1px 2px rgba(16,42,67,.04), 0 3px 10px rgba(16,42,67,.04); }
[data-testid="stMetricLabel"] p { font-size: .88rem; font-weight: 600; color: #5B6F82; }
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] div, [data-testid="stMetricLabel"] p {
  white-space: normal; overflow: visible; text-overflow: clip; }
[data-testid="stMetricValue"] { color: #0B2540; }
[data-testid="stForm"] { background: #FAFCFD; border: 1px solid #E3E9EF; border-radius: 12px;
  padding: 1.25rem 1.35rem 1.1rem; }
[data-testid="stExpander"] details { background: #FFFFFF; border: 1px solid #E3E9EF; border-radius: 12px; }
[data-testid="stExpander"] summary { padding-top: .8rem; padding-bottom: .8rem; }
[data-testid="stExpander"] summary p { font-weight: 600; font-size: .97rem; color: #1B2B3A; }
[data-testid="stExpander"] summary:hover p { color: #0097CA; }
.oa-card-head { display: flex; flex-direction: column; gap: .25rem; }
.oa-card-title { display: flex; align-items: center; gap: .55rem; font-size: 1.08rem; font-weight: 650;
  color: #0B2540; }
.oa-count { display: inline-flex; align-items: center; justify-content: center; min-width: 1.6rem;
  height: 1.45rem; padding: 0 .45rem; border-radius: 999px; background: #0097CA; color: #FFFFFF;
  font-size: .8rem; font-weight: 700; }
.oa-where { display: flex; align-items: center; gap: .3rem; font-size: .84rem; color: #6B7F92; }
.oa-where b { color: #3E5468; font-weight: 600; }
.oa-where .oa-ico { font-size: 1rem; color: #0097CA; }

/* ---------- tabs ---------- */
[data-testid="stTabs"] [role="tablist"] { gap: .2rem; }
[data-testid="stTabs"] [role="tab"] { padding: .5rem .85rem; border-radius: 8px 8px 0 0; }
[data-testid="stTabs"] [role="tab"] p { font-size: .95rem; font-weight: 600; color: #5B6F82; }
[data-testid="stTabs"] [role="tab"]:hover p { color: #0B2540; }
[data-testid="stTabs"] [role="tab"][aria-selected="true"] { background: #F0F8FC; }
[data-testid="stTabs"] [role="tab"][aria-selected="true"] p { color: #007AA5; }

/* ---------- buttons ---------- */
[data-testid="stMain"] button[kind], [data-testid="stMain"] a[kind] { font-weight: 600; min-height: 2.5rem;
  padding-left: 1rem; padding-right: 1rem; transition: background .15s, border-color .15s, box-shadow .15s,
  transform .15s, color .15s; }
[data-testid="stMain"] button[kind] p, [data-testid="stMain"] a[kind] p { font-weight: 600; }
button[kind="primary"], button[kind="primaryFormSubmit"], a[kind="primary"] {
  box-shadow: 0 1px 2px rgba(0,110,150,.25), 0 4px 12px rgba(0,151,202,.22); }
button[kind="primary"]:hover, button[kind="primaryFormSubmit"]:hover, a[kind="primary"]:hover {
  transform: translateY(-1px); box-shadow: 0 2px 4px rgba(0,110,150,.25), 0 8px 18px rgba(0,151,202,.28); }
[data-testid="stMain"] button[kind="secondary"], [data-testid="stMain"] button[kind="secondaryFormSubmit"],
[data-testid="stMain"] a[kind="secondary"] { background: #FFFFFF; border-color: #C9D5E0; color: #1B2B3A; }
[data-testid="stMain"] button[kind="secondary"]:hover, [data-testid="stMain"] button[kind="secondaryFormSubmit"]:hover,
[data-testid="stMain"] a[kind="secondary"]:hover { border-color: #0097CA; color: #007AA5; background: #F3FAFD; }
[data-testid="stMain"] [class*="st-key-danger_"] button { background: #FFFFFF; border-color: #F0C8C4;
  color: #B3261E; box-shadow: none; }
[data-testid="stMain"] [class*="st-key-danger_"] button p { color: #B3261E; }
[data-testid="stMain"] [class*="st-key-danger_"] button:hover { background: #FDECEA; border-color: #B3261E;
  color: #B3261E; transform: none; }
button[kind]:focus-visible, a[kind]:focus-visible { outline: 2px solid #0097CA; outline-offset: 2px; }
button[kind]:disabled { box-shadow: none; transform: none; }

/* ---------- side menu ---------- */
[data-testid="stSidebar"] { box-shadow: 2px 0 16px rgba(11,37,64,.18); }
[data-testid="stSidebarHeader"] { padding-top: 1.25rem; padding-bottom: .2rem; }
[data-testid="stSidebarLogo"] { height: 2.1rem; max-width: 12rem; }
[data-testid="stSidebarUserContent"] { padding-top: .2rem; }
.st-key-nav, .st-key-nav [data-testid="stRadio"], .st-key-nav [role="radiogroup"] { width: 100% !important; }
.st-key-nav [role="radiogroup"] { gap: 1px; }
.st-key-nav [role="radiogroup"] > div { width: 100%; }
.st-key-nav [data-testid="stRadioOption"] { width: 100%; margin: 0; padding: .42rem .75rem; border-radius: 8px;
  cursor: pointer; transition: background .15s; }
.st-key-nav [data-testid="stRadioOption"] > div { width: 100%; }
.st-key-nav [data-testid="stRadioOption"] > div > div:first-child { display: none; }   /* the radio dot */
.st-key-nav [data-testid="stRadioOption"] [data-testid="stMarkdownContainer"] { flex: 1; }
.st-key-nav [data-testid="stRadioOption"] p { display: flex; align-items: center; gap: .75rem; width: 100%;
  font-size: .95rem; font-weight: 500; color: #C3D2E0; }
.st-key-nav [data-testid="stRadioOption"] p::before { font-family: "Material Symbols Rounded"; font-size: 1.25rem;
  font-weight: normal; line-height: 1; color: #7E9DBA; -webkit-font-feature-settings: "liga";
  font-feature-settings: "liga"; }
.st-key-nav [data-testid="stRadioOption"]:hover { background: rgba(255,255,255,.07); }
.st-key-nav [data-testid="stRadioOption"]:hover p { color: #FFFFFF; }
.st-key-nav [data-testid="stRadioOption"][data-selected="true"] { background: rgba(59,184,230,.17);
  box-shadow: inset 3px 0 0 #3BB8E6; }
.st-key-nav [data-testid="stRadioOption"][data-selected="true"] p { color: #FFFFFF; font-weight: 650; }
.st-key-nav [data-testid="stRadioOption"][data-selected="true"] p::before { color: #3BB8E6; }
.st-key-nav [data-testid="stRadioOption"][data-focus-visible="true"] { outline: 2px solid #3BB8E6; outline-offset: -2px; }
.oa-user { display: flex; align-items: center; gap: .7rem; padding: .8rem .85rem; margin-top: .4rem;
  border-radius: 12px; background: rgba(255,255,255,.05); border: 1px solid rgba(255,255,255,.08); }
.oa-avatar { flex: none; width: 2.3rem; height: 2.3rem; border-radius: 50%; display: flex; align-items: center;
  justify-content: center; background: #0097CA; color: #FFFFFF; font-weight: 700; font-size: .9rem; }
.oa-user-name { color: #FFFFFF; font-weight: 650; font-size: .95rem; line-height: 1.25; }
.oa-user-role { color: #3BB8E6; font-size: .78rem; font-weight: 600; }
.oa-user-email { color: #8FA8C0; font-size: .78rem; word-break: break-all; }
[data-testid="stSidebar"] .oa-chips { margin: .6rem 0 .2rem; }
[data-testid="stSidebar"] .oa-chip { background: rgba(255,255,255,.06); color: #C3D2E0; border-color: rgba(255,255,255,.12); }
[data-testid="stSidebar"] .oa-chip.warn { background: rgba(242,165,65,.14); color: #F6C27A; border-color: rgba(242,165,65,.35); }
[data-testid="stSidebar"] .oa-chip.bad { background: rgba(224,88,78,.16); color: #F59A92; border-color: rgba(224,88,78,.4); }
[data-testid="stSidebar"] .oa-chip.ok { background: rgba(47,163,123,.16); color: #7ED6B3; border-color: rgba(47,163,123,.4); }
[data-testid="stSidebar"] [data-testid="stAlert"] p { color: #FFD9D5; }
[data-testid="stSidebar"] button[kind="secondary"] { background: transparent; border-color: #2C5274; color: #E7EEF5; }
[data-testid="stSidebar"] button[kind="secondary"]:hover { background: rgba(255,255,255,.07); border-color: #3BB8E6;
  color: #FFFFFF; }

/* ---------- login ---------- */
.stApp:has(.oa-login-brand) { background: linear-gradient(180deg, #E8F5FB 0%, #FFFFFF 46%); }
.oa-login-brand { text-align: center; margin: 3.2rem 0 1.4rem; }
.oa-login-brand img { width: 230px; max-width: 70%; }
.oa-login-title { margin-top: 1rem; font-size: 1.35rem; font-weight: 700; color: #0B2540; }
.oa-login-sub { margin-top: .2rem; color: #5B6F82; font-size: .95rem; }
.oa-login-brand .oa-chips { justify-content: center; }
.oa-login-foot { text-align: center; margin-top: 1.2rem; color: #7A8C9D; font-size: .8rem; }
"""


def apply() -> None:
    """Inject the global styles. Call once per run, right after st.set_page_config."""
    _css(_BASE_CSS)


# ---------------------------------------------------------------------------
# Page header, sections, chips
# ---------------------------------------------------------------------------
def chip(text: str, tone: str = "", icon: str = "") -> str:
    """HTML for a small status pill. tone: "", "ok", "warn", "bad" or "brand"."""
    ico = f'<span class="oa-ico">{html.escape(icon)}</span>' if icon else ""
    return f'<span class="oa-chip {tone}">{ico}{html.escape(text)}</span>'


def page_header(title: str, subtitle: str = "", chips: list[str] | tuple[str, ...] = (), *,
                page: str | None = None) -> None:
    """The same header on every page: menu group, title, one line on what the page is for, status chips.
    `page` is the menu label when it differs from the title."""
    group, icon = NAV.get(page or title, ("", ""))
    eyebrow = (f'<div class="oa-eyebrow"><span class="oa-ico">{icon}</span>{html.escape(group)}</div>'
               if group else "")
    sub = f'<p class="oa-sub">{html.escape(subtitle)}</p>' if subtitle else ""
    row = f'<div class="oa-chips">{"".join(chips)}</div>' if chips else ""
    st.html(f'<div class="oa-header">{eyebrow}<div class="oa-title" role="heading" aria-level="1">'
            f'{html.escape(title)}</div>{sub}{row}</div>')


def section(title: str, note: str = "") -> None:
    """A heading for a block inside a page (smaller than the page title, bigger than a caption)."""
    n = f'<span class="oa-section-note">{html.escape(note)}</span>' if note else ""
    st.html(f'<div class="oa-section"><span class="oa-section-title" role="heading" aria-level="2">'
            f'{html.escape(title)}</span>{n}</div>')


def sending_chips(settings, gmail_connected: bool | None = None, live_sending: bool | None = None) -> list[str]:
    """Chips for the sending mode, the owner's live-sending switch (when known) and,
    when known, the user's Gmail connection."""
    out = []
    if settings.outbound_mode == "test":
        to = settings.test_email_address or "TEST_EMAIL_ADDRESS not set"
        out.append(chip(f"Test mode · emails go to {to}", "warn", "science"))
    else:
        out.append(chip("Live mode · emails go to real partners", "bad", "public"))
    if live_sending is not None:
        out.append(chip("Live sending ON · “Approve and send” sends at once", "bad", "send") if live_sending
                   else chip("Live sending off · approved emails go to Gmail Drafts", "", "drafts"))
    if gmail_connected is not None:
        out.append(chip("Gmail connected", "ok", "check_circle") if gmail_connected
                   else chip("Gmail not connected", "bad", "link_off"))
    return out


# ---------------------------------------------------------------------------
# Side menu
# ---------------------------------------------------------------------------
def sidebar_brand() -> None:
    if LOGO_WHITE.exists():
        st.logo(str(LOGO_WHITE), size="large", icon_image=str(MARK_WHITE) if MARK_WHITE.exists() else None)


def nav_css(labels: list[str], counts: dict[str, int] | None = None) -> None:
    """Icons, group labels and counts for the menu items, by position (the menu depends on the role)."""
    _css(nav_rules(labels, counts))


def nav_rules(labels: list[str], counts: dict[str, int] | None = None) -> str:
    """The CSS for nav_css: an icon per item, a group label above the first item of each group, a count."""
    counts = counts or {}
    rules, previous = [], None
    for i, label in enumerate(labels, start=1):
        group, icon = NAV.get(label, ("", "chevron_right"))
        item = f'.st-key-nav [role="radiogroup"] > div:nth-child({i})'
        rules.append(f'{item} [data-testid="stRadioOption"] p::before {{ content: "{icon}"; }}')
        if group and group != previous:
            top = "1.35rem" if i > 1 else "1.1rem"
            rules.append(f'{item} {{ position: relative; margin-top: {top}; }}')
            rules.append(f'{item}::before {{ content: "{group.upper()}"; position: absolute; top: -1.15rem; '
                         'left: .75rem; font-size: .68rem; font-weight: 700; letter-spacing: .11em; '
                         'color: #6F8EAB; }')
        previous = group or previous
        n = counts.get(label) or 0
        if n:
            rules.append(f'{item} [data-testid="stRadioOption"] p::after {{ content: "{min(n, 99)}"; '
                         'margin-left: auto; min-width: 1.35rem; height: 1.3rem; padding: 0 .4rem; '
                         'border-radius: 999px; background: #0097CA; color: #FFFFFF; font-size: .74rem; '
                         'font-weight: 700; display: inline-flex; align-items: center; justify-content: center; }')
    return "\n".join(rules)


def user_card(user, settings) -> None:
    initials = "".join(w[0] for w in (user.full_name or user.email).split()[:2]).upper() or "?"
    role = ROLE_NAMES.get(user.role_code, user.role_code)
    env_tone = {"prod": "ok", "test": "", "dev": ""}.get(settings.app_env, "")
    send = (chip("Test mode", "warn", "science") if settings.outbound_mode == "test"
            else chip("Live mode", "bad", "public"))
    st.html(f'<div class="oa-user"><div class="oa-avatar">{html.escape(initials)}</div><div>'
            f'<div class="oa-user-name">{html.escape(user.full_name or "")}</div>'
            f'<div class="oa-user-role">{html.escape(role)}</div>'
            f'<div class="oa-user-email">{html.escape(user.email)}</div></div></div>'
            f'<div class="oa-chips">{chip(settings.app_env.upper(), env_tone, "dns")}{send}</div>')


def go_to(label: str) -> None:
    """Button callback: open another page of the menu."""
    st.session_state[NAV_KEY] = label


def open_page_button(label: str, key: str) -> None:
    """A small "Open <page>" button, shown only if the user's menu has that page."""
    if label in st.session_state.get("_oa_pages", ()):
        st.button(f"Open {label}", key=key, on_click=go_to, args=(label,), icon=":material/arrow_forward:",
                  icon_position="right")


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------
def login_brand(settings) -> None:
    img = f'<img src="{_data_uri(LOGO)}" alt="Ocean Air">' if LOGO.exists() else ""
    st.html(f'<div class="oa-login-brand">{img}<div class="oa-login-title">B2B Sales Platform</div>'
            f'<div class="oa-login-sub">Partner prospecting, outreach and quotations</div>'
            f'<div class="oa-chips">{chip("Environment: " + settings.app_env, "", "dns")}</div></div>')
