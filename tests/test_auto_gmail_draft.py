"""Approve once, and the email lands in the assigned seller's Gmail Drafts.

The System Owner approves; the draft is created in the mailbox of the seller the
company is assigned to (the language owner), with their name, signature and the
approved banners. If that cannot happen, the approval still stands. No network:
every mailbox here is a FakeMailProvider."""
import pytest

from app import assets as assets_mod, auth, drafting, leads, messages, outreach_control
from app.mail import FakeMailProvider, MailError
from tests.test_platform import company, s, spanish_draft, team, vp  # noqa: F401 (fixtures)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)

AGENT_PW = "TestingAcc0unt!"


class Boxes:
    """provider_for(user_id): one fake mailbox per seller, recording who was asked."""

    def __init__(self, conn, broken: set[int] | None = None, failing: set[int] | None = None):
        self.conn, self.broken, self.failing = conn, broken or set(), failing or set()
        self.boxes: dict[int, FakeMailProvider] = {}
        self.asked: list[int] = []

    def __call__(self, user_id: int):
        self.asked.append(user_id)
        if user_id in self.broken:
            raise MailError("This user has not connected Gmail yet: python -m app.cli gmail-connect")
        email = self.conn.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()[0]
        box = self.boxes.setdefault(user_id, FakeMailProvider(email))
        if user_id in self.failing:
            def boom(_email):
                raise MailError("Gmail said no")
            box.create_draft = boom
        return box


@pytest.fixture
def testing_account(conn, s, team):
    """The "Testing account": a sales agent who owns Spanish and Italian."""
    owner, _ = team
    uid = auth.create_user(conn, s, owner, email="tester.agent@example.com", full_name="Testing account",
                           role_code="sales_agent", password=AGENT_PW)
    leads.set_language_owner(conn, s, owner, "es", uid)
    leads.set_language_owner(conn, s, owner, "it", uid)
    sid = auth.login(conn, s, email="tester.agent@example.com", password=AGENT_PW)
    return auth.current_user(conn, s, sid)


def submitted(conn, s, author, cid, contact):
    mid = spanish_draft(conn, s, author, cid, contact)
    messages.submit(conn, s, author, mid)
    return mid


def approve_es_header(conn, s, owner):
    assets_mod.register_from_manifest(conn, s, owner)
    aid = conn.execute("SELECT id FROM creative_assets WHERE slug='01-es-header-agencias'").fetchone()[0]
    assets_mod.set_status(conn, s, owner, aid, "approved")
    return aid


def actions(conn, mid):
    return [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE entity_type='message' AND entity_id=?"
                                       " ORDER BY id", (mid,))]


# ----------------------------------------------------------------- the happy path

def test_owner_approval_puts_the_email_in_the_sellers_gmail_drafts(conn, s, team):
    owner, amira = team                                   # Spanish belongs to Amira (sales manager)
    header = approve_es_header(conn, s, owner)
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    boxes = Boxes(conn)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)
    assert r["status"] == "created" and "Amira's Gmail Drafts" in r["message"]
    assert boxes.asked == [amira.id]                      # her mailbox, not the owner's
    draft = boxes.boxes[amira.id].drafts[r["draft_id"]]
    assert draft.from_name == "Amira · OceanAir Travels"
    assert draft.to == "tester@example.com"               # test mode
    assert draft.subject.startswith("[TEST → info@viajessol.es]")
    assert draft.inline_images and draft.inline_images[0][0] == f"asset{header}@oceanair"
    assert "cid:asset" in draft.html
    m = messages.get(conn, mid)
    assert (m["status"], m["approved_by"], m["gmail_owner_user_id"]) == ("approved", owner.id, amira.id)
    assert m["send_error"] is None
    assert actions(conn, mid)[-3:] == ["message.approved", "message.gmail_draft_created",
                                       "message.gmail_draft_auto"]
    assert box_sent_nothing(boxes)


def box_sent_nothing(boxes: Boxes) -> bool:
    return all(not b.sent for b in boxes.boxes.values())   # the app never sends


def test_a_sales_agent_language_owner_works_too(conn, s, team, testing_account):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    assert conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (cid,)).fetchone()[0] \
        == testing_account.id
    mid = submitted(conn, s, testing_account, cid, contact)
    boxes = Boxes(conn)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)
    assert r["status"] == "created"
    assert boxes.boxes[testing_account.id].drafts[r["draft_id"]].from_name \
        == "Testing account · OceanAir Travels"
    # The seller sees the draft as theirs and can reconcile it after sending from Gmail.
    assert messages.get(conn, mid)["gmail_owner_user_id"] == testing_account.id


def test_owner_written_draft_speaks_in_the_sellers_name(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, owner, cid, contact)     # the owner writes it, Amira's mailbox sends it
    assert "Soy Amira, de OceanAir" in messages.get(conn, mid)["body"]
    own_cid, own_contact = company(conn, s, owner, "Viaggi Roma", "https://viaggiroma.it", "IT", "it",
                                   email="info@viaggiroma.it")     # Italian belongs to Giulia here
    it = drafting.draft_outreach(conn, s, owner, None, company_id=own_cid, contact_id=own_contact)
    assert "sono Giulia di OceanAir" in messages.get(conn, it)["body"]


# ----------------------------------------------------------------- the approval always stands

def test_no_gmail_connected_keeps_the_approval_and_the_button_retries(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=Boxes(conn, broken={amira.id}))
    assert r["status"] == "skipped" and "Amira's Gmail is not ready" in r["message"]
    m = messages.get(conn, mid)
    assert m["status"] == "approved" and m["gmail_draft_id"] is None
    assert m["send_error"].startswith("Gmail draft not created")
    assert "message.gmail_draft_auto_skipped" in actions(conn, mid)
    # Retry from the Outbox once Gmail is connected (the owner's button) ...
    boxes = Boxes(conn)
    r = messages.auto_gmail_draft(conn, s, owner, mid, boxes)
    assert r["status"] == "created" and messages.get(conn, mid)["send_error"] is None
    # ... and never a second draft for the same message.
    again = messages.auto_gmail_draft(conn, s, owner, mid, boxes)
    assert again["status"] == "not_needed" and len(boxes.boxes[amira.id].drafts) == 1
    with pytest.raises(messages.MessageError, match="already linked"):
        messages.create_gmail_draft(conn, s, amira, mid, boxes(amira.id))


def test_the_sellers_own_button_still_works_after_a_skip(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    messages.approve_and_place_draft(conn, s, owner, mid, provider_for=Boxes(conn, broken={amira.id}))
    messages.create_gmail_draft(conn, s, amira, mid, FakeMailProvider("amira@example.com"))
    assert messages.get(conn, mid)["gmail_draft_id"] == "d1"


def test_gmail_failure_keeps_the_approval(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=Boxes(conn, failing={amira.id}))
    assert r["status"] == "failed" and "Gmail said no" in r["message"]
    m = messages.get(conn, mid)
    assert m["status"] == "approved" and m["gmail_draft_id"] is None
    assert {"message.gmail_draft_failed", "message.gmail_draft_auto_skipped"} <= set(actions(conn, mid))


def test_a_vp_language_owner_gets_a_clear_reason_not_a_silent_failure(conn, s, team, vp):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)         # written while Amira had Spanish
    leads.set_language_owner(conn, s, owner, "es", vp.id, move_open_work=True)
    conn.execute("UPDATE companies SET assigned_user_id=? WHERE id=?", (vp.id, cid))
    boxes = Boxes(conn)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)
    assert r["status"] == "skipped" and "cannot hold Gmail drafts" in r["message"]
    assert boxes.asked == []                              # nobody's mailbox was touched
    assert messages.get(conn, mid)["status"] == "approved"
    assert "cannot hold Gmail drafts" in messages.mailbox_problem(conn, vp.id, check_token=False)


def test_stop_switch_blocks_the_automatic_draft_but_not_the_approval(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    outreach_control.stop(conn, s, owner, "Checking the price list")
    boxes = Boxes(conn)
    r = messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)
    assert r["status"] == "failed" and "stopped" in r["message"]
    assert messages.get(conn, mid)["status"] == "approved"
    assert not any(b.drafts for b in boxes.boxes.values())


def test_switched_off_means_the_seller_creates_the_draft(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    boxes = Boxes(conn)
    off = s.model_copy(update={"auto_gmail_draft_on_approve": False})
    r = messages.approve_and_place_draft(conn, off, owner, mid, provider_for=boxes)
    assert r["status"] == "not_needed" and boxes.asked == []
    assert messages.get(conn, mid)["gmail_draft_id"] is None


def test_setting_reads_from_env(monkeypatch, tmp_path):
    from app.config import load_settings
    base = dict(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="y" * 48)
    monkeypatch.delenv("AUTO_GMAIL_DRAFT_ON_APPROVE", raising=False)
    assert load_settings(**base).auto_gmail_draft_on_approve is True
    monkeypatch.setenv("AUTO_GMAIL_DRAFT_ON_APPROVE", "false")
    assert load_settings(**base).auto_gmail_draft_on_approve is False


def test_whatsapp_approval_needs_no_gmail_draft(conn, s, team):
    owner, amira = team
    cid, _ = company(conn, s, owner, email=None)
    contact = leads.add_contact(conn, s, owner, cid, leads.ContactIn(phone_e164="+34600111222",
                                                                     whatsapp_opt_in=True))
    mid = messages.create(conn, s, amira, company_id=cid, contact_id=contact, channel="whatsapp",
                          kind="first_contact", language="es", subject=None,
                          body="Hola, somos OceanAir Travels desde Dubái. ¿Le envío nuestro catálogo?")
    messages.submit(conn, s, amira, mid)
    boxes = Boxes(conn)
    assert messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)["status"] == "not_needed"
    assert boxes.asked == []


def test_mailbox_problem_checks_the_token_file(conn, s, team, monkeypatch, tmp_path):
    owner, amira = team
    monkeypatch.setattr("app.mail.gmail_token_path", lambda uid: tmp_path / f"tok{uid}.json")
    assert "has not connected Gmail" in messages.mailbox_problem(conn, amira.id)
    (tmp_path / f"tok{amira.id}.json").write_text("{}")
    assert messages.mailbox_problem(conn, amira.id) is None
    assert "Nobody is assigned" in messages.mailbox_problem(conn, None)


# ----------------------------------------------------------------- default banner

def test_master_header_is_the_default_banner(conn, s, team):
    owner, amira = team
    assets_mod.register_from_manifest(conn, s, owner)
    ids = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM creative_assets")}
    for slug in ("01-es-header-agencias", "03-es-dubai-desierto", "09-all-destinations", "02-it-header-agenzie"):
        assets_mod.set_status(conn, s, owner, ids[slug], "approved")
    cid, contact = company(conn, s, owner)
    conn.execute("UPDATE companies SET destinations_of_interest='[\"uae\"]' WHERE id=?", (cid,))
    mid = spanish_draft(conn, s, amira, cid, contact)
    # Header first, then the banner that fits this partner (it sells the UAE): the desert one,
    # not the language-neutral grid (owner request 2026-12-20: "adjusted to the company").
    assert [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=? ORDER BY asset_id",
                                       (mid,))] == [ids["01-es-header-agencias"], ids["03-es-dubai-desierto"]]
    # A partner whose regions are unknown gets the header alone.
    cid3, contact3 = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    mid3 = spanish_draft(conn, s, amira, cid3, contact3)
    assert [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?", (mid3,))] \
        == [ids["01-es-header-agencias"]]
    # Without an approved header, the best-fitting banner in the language is used.
    assets_mod.set_status(conn, s, owner, ids["01-es-header-agencias"], "draft")
    mid2 = spanish_draft(conn, s, amira, cid, contact)
    assert [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?", (mid2,))] \
        == [ids["03-es-dubai-desierto"]]
    # It stays editable before approval: the seller may drop it.
    messages.edit(conn, s, amira, mid, subject=messages.get(conn, mid)["subject"],
                  body=messages.get(conn, mid)["body"], asset_ids=[])
    assert not conn.execute("SELECT 1 FROM message_assets WHERE message_id=?", (mid,)).fetchone()


# ----------------------------------------------------------------- in the app (Streamlit AppTest)

def test_ui_approve_shows_why_no_draft_and_settings_warns(app_env, monkeypatch, tmp_path, request):
    """Approving in the app works without Gmail connected and says why no draft was made;
    Settings → Language owners warns about an owner whose role cannot hold drafts."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_resource.clear()            # the app caches its database setup across runs in one process
    request.addfinalizer(st.cache_resource.clear)   # leave no cached database for the next AppTest
    # Never read the real data/secrets tokens on this computer: no user has Gmail here.
    monkeypatch.setattr("app.mail.gmail_token_path", lambda uid: tmp_path / f"no_token_{uid}.json")

    from tests.test_ui_smoke import APP
    s, c = app_env
    owner = auth.current_user(c, s, auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!"))
    amira = auth.current_user(c, s, auth.login(c, s, email="amira@example.com", password="AmiraPassw0rd!"))
    leads.set_language_owner(c, s, owner, "es", amira.id, move_open_work=True)
    cid = c.execute("SELECT id FROM companies WHERE name='Viajes Sol'").fetchone()[0]
    contact = c.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = submitted(c, s, amira, cid, contact)
    vp_id = auth.create_user(c, s, owner, email="vp@example.com", full_name="Vice President", role_code="vp",
                             password="VicePresid3nt!")
    leads.set_language_owner(c, s, owner, "it", vp_id)

    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
    at.run()
    at.sidebar.radio[0].set_value("Outreach").run()
    at.button(key=f"ap{mid}").click().run()
    assert not at.exception, at.exception
    assert messages.get(c, mid)["status"] == "approved"           # the approval stands
    assert any("Gmail draft not created" in w.value for w in at.warning)
    labels = at.sidebar.radio[0].options
    at.sidebar.radio[0].set_value(next(lbl for lbl in labels if lbl.startswith("Settings"))).run()
    assert not at.exception, at.exception
    assert any("cannot hold Gmail drafts" in w.value for w in at.warning)
