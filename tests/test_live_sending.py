"""Sending from the app (2026-12-20). "Approve → Gmail Drafts" places the email in the
seller's Gmail Drafts, as before. "Approve and send" (owner only, no switch) sends it at
once from the mailbox of the seller the company is assigned to (Amira's Ocean Air Gmail),
built exactly like the Gmail draft. "Approve all" does either for the whole queue. Plus
the go-live clean-up ([TEST] drafts, missing banners, Qatar as a safari option only),
drafting from the Companies list, and no website line. No network: every mailbox here
is a FakeMailProvider."""
from pathlib import Path

import pytest

from app import auth, drafting, leads, live_prep, messages, outreach_control
from app.config import PROJECT_ROOT, load_settings
from app.mail import render_email
from app.outreach_control import OutreachPaused
from app.rbac import PermissionDenied
from tests.test_auto_gmail_draft import Boxes, actions, approve_es_header, submitted
from tests.test_platform import company, s, spanish_draft, team  # noqa: F401 (fixtures)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)


@pytest.fixture
def live(s):
    """Real addresses (OUTBOUND_MODE=live), as on the go-live day."""
    return s.model_copy(update={"outbound_mode": "live"})


def second_company(conn, s, owner, n=2):
    return company(conn, s, owner, f"Viajes Luna {n}", f"https://viajesluna{n}.es", email=f"info@viajesluna{n}.es")


# ----------------------------------------------------------------- two buttons, no switch

def test_approve_to_drafts_never_sends(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    r = messages.approve_and_place_draft(conn, live, owner, mid, provider_for=boxes)
    draft = boxes.boxes[amira.id].drafts[r["draft_id"]]
    assert draft.to == "info@viajessol.es" and not draft.subject.startswith("[TEST")
    assert not boxes.boxes[amira.id].sent


# ----------------------------------------------------------------- approve and send

def test_approve_and_send_sends_from_amiras_mailbox_to_the_real_partner(conn, live, team):
    owner, amira = team
    header = approve_es_header(conn, live, owner)
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    r = messages.approve_and_send(conn, live, owner, mid, provider_for=boxes)
    assert r["status"] == "sent" and r["message"] == "Sent to info@viajessol.es from amira@example.com."
    assert boxes.asked == [amira.id]                     # her mailbox, not the owner's
    [email] = boxes.boxes[amira.id].sent
    assert email.to == "info@viajessol.es" and not email.subject.startswith("[TEST")
    assert email.from_name == "Amira · OceanAir Travels"
    assert email.inline_images and email.inline_images[0][0] == f"asset{header}@oceanair"   # the banner
    assert "Amira<br>" in email.html and "oceanairtravels.com</a>" not in email.html          # no website line
    assert not boxes.boxes[amira.id].drafts              # nothing left in Drafts to send twice
    m = messages.get(conn, mid)
    assert (m["status"], m["approved_by"], m["sent_by"], m["sent_from"], m["sent_to"]) == \
        ("sent", owner.id, amira.id, "amira@example.com", "info@viajessol.es")
    assert m["external_id"] and m["rfc822_message_id"] == email.rfc822_message_id
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE message_id=?", (mid,)).fetchone()[0] == 1
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "contacted"
    assert conn.execute("SELECT COUNT(*) FROM interactions WHERE message_id=? AND direction='outbound'",
                        (mid,)).fetchone()[0] == 1
    assert actions(conn, mid)[-2:] == ["message.approved", "message.sent_from_app"]
    assert messages.sent_today(conn, amira.id) == 1


def test_only_the_owner_can_send_from_the_app(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)     # Amira may approve this one herself ...
    boxes = Boxes(conn)
    with pytest.raises(PermissionDenied):                # ... but not send it from the app
        messages.approve_and_send(conn, live, amira, mid, provider_for=boxes)
    assert messages.get(conn, mid)["status"] == "submitted" and boxes.asked == []


def test_test_mode_still_redirects_a_send_to_the_test_address(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    boxes = Boxes(conn)
    assert messages.approve_and_send(conn, s, owner, mid, provider_for=boxes)["status"] == "sent"
    [email] = boxes.boxes[amira.id].sent
    assert email.to == "tester@example.com" and email.subject.startswith("[TEST → info@viajessol.es]")


def test_daily_limit_per_mailbox_refuses_before_approving(conn, live, team):
    owner, amira = team
    one = live.model_copy(update={"daily_email_limit": 1})
    cid, contact = company(conn, one, owner)
    first = submitted(conn, one, amira, cid, contact)
    assert messages.approve_and_send(conn, one, owner, first, provider_for=Boxes(conn))["status"] == "sent"
    cid2, contact2 = company(conn, one, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    second = submitted(conn, one, amira, cid2, contact2)
    assert "limit of 1" in messages.delivery_preview(conn, one, second)["problem"]
    with pytest.raises(messages.MessageError, match="today's limit of 1"):
        messages.approve_and_send(conn, one, owner, second, provider_for=Boxes(conn))
    assert messages.get(conn, second)["status"] == "submitted"     # not approved either


def test_a_gmail_failure_keeps_the_approval_and_send_now_retries(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    boxes(amira.id).fail_next = True
    r = messages.approve_and_send(conn, live, owner, mid, provider_for=boxes)
    assert r["status"] == "failed" and "Approved, but not sent" in r["message"]
    m = messages.get(conn, mid)
    assert m["status"] == "failed" and m["approved_by"] == owner.id and "simulated failure" in m["send_error"]
    assert "message.send_failed" in actions(conn, mid)
    r = messages.send_from_app(conn, live, owner, mid, boxes)          # "Send now" in the Outbox
    assert r["status"] == "sent" and messages.get(conn, mid)["status"] == "sent"
    assert len(boxes.boxes[amira.id].sent) == 1


def test_wrong_gmail_connected_for_the_seller_sends_nothing(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    messages.approve(conn, live, owner, mid)
    boxes = Boxes(conn)
    boxes(amira.id).address = "someone.else@gmail.com"
    with pytest.raises(messages.MessageError, match="not amira@example.com"):
        messages.send_from_app(conn, live, owner, mid, boxes)
    assert not boxes.boxes[amira.id].sent and messages.get(conn, mid)["status"] == "approved"


def test_stop_switch_and_existing_gmail_draft_block_sending(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    outreach_control.stop(conn, live, owner, "checking something")
    with pytest.raises(OutreachPaused):
        messages.approve_and_send(conn, live, owner, mid, provider_for=Boxes(conn))
    outreach_control.resume(conn, live, owner)
    boxes = Boxes(conn)
    messages.approve_and_place_draft(conn, live, owner, mid, provider_for=boxes)   # now in Amira's Drafts
    with pytest.raises(messages.MessageError, match="already in Gmail Drafts"):
        messages.send_from_app(conn, live, owner, mid, boxes)
    assert not boxes.boxes[amira.id].sent


# ----------------------------------------------------------------- approve all

def test_approve_all_to_drafts_puts_every_email_in_amiras_drafts(conn, live, team):
    owner, amira = team
    ids = []
    for n in (1, 2, 3):
        cid, contact = second_company(conn, live, owner, n)
        ids.append(submitted(conn, live, amira, cid, contact))
    boxes = Boxes(conn)
    r = messages.approve_all(conn, live, owner, send=False, provider_for=boxes)
    assert r["approved"] == ids and r["drafted"] == ids and r["sent"] == [] and r["skipped"] == []
    assert len(boxes.boxes[amira.id].drafts) == 3 and not boxes.boxes[amira.id].sent
    assert {messages.get(conn, i)["status"] for i in ids} == {"approved"}


def test_approve_all_and_send_waits_between_emails_and_stops_at_the_daily_limit(conn, live, team):
    owner, amira = team
    two = live.model_copy(update={"daily_email_limit": 2, "send_gap_seconds": 7})
    ids = []
    for n in (1, 2, 3):
        cid, contact = second_company(conn, two, owner, n)
        ids.append(submitted(conn, two, amira, cid, contact))
    cid4, contact4 = second_company(conn, two, owner, 4)
    note = messages.create(conn, two, owner, company_id=cid4, contact_id=contact4, channel="linkedin",
                           kind="other", language="es", subject=None,
                           body="Hola, ¿podemos hablar sobre experiencias en Dubái para sus clientes?")
    messages.submit(conn, two, owner, note)
    waits, boxes = [], Boxes(conn)
    r = messages.approve_all(conn, two, owner, send=True, provider_for=boxes, sleep=waits.append)
    assert r["sent"] == ids[:2] and waits == [7]                 # one pause, between the two sends
    reasons = {s["id"]: s["reason"] for s in r["skipped"]}
    assert "today's limit of 2" in reasons[ids[2]] and "not an email" in reasons[note]
    assert messages.get(conn, ids[2])["status"] == "submitted"  # not approved: it waits for tomorrow
    assert messages.get(conn, note)["status"] == "submitted"
    assert len(boxes.boxes[amira.id].sent) == 2


def test_only_the_owner_can_approve_all_and_send(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    submitted(conn, live, amira, cid, contact)
    with pytest.raises(PermissionDenied):
        messages.approve_all(conn, live, amira, send=True, provider_for=Boxes(conn))
    # Amira may approve all she is allowed to approve (Spanish first contacts), into Drafts.
    r = messages.approve_all(conn, live, amira, send=False, provider_for=Boxes(conn))
    assert len(r["approved"]) == 1 and r["sent"] == []


# ----------------------------------------------------------------- Qatar: a desert-safari option only

def test_ai_facts_offer_qatar_only_as_a_desert_safari():
    facts = " ".join(drafting.OCEAN_AIR_FACTS)
    assert "Croatia (Dubrovnik) and Oman." in facts and "Qatar (Doha)" not in facts
    assert "Qatar: desert safaris near Doha only" in facts
    assert drafting.REGION_LABEL["qatar"] == "Qatar (desert safaris near Doha only)"


def test_an_email_mentioning_qatar_gets_a_warning_not_a_block(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, amira, cid, contact)
    m = messages.get(conn, mid)
    messages.edit(conn, live, amira, mid, subject=m["subject"],
                  body=m["body"] + "\n\nTambién ofrecemos un safari por el desierto en Catar, cerca de Doha.")
    checks = {c["code"]: c for c in __import__("json").loads(messages.get(conn, mid)["checks_json"])}
    assert checks["qatar"]["severity"] == "warning"
    messages.submit(conn, live, amira, mid)                       # a warning does not block


def test_fix_qatar_mentions_takes_qatar_out_of_destination_lists(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, amira, cid, contact)
    m = messages.get(conn, mid)
    body = "Operamos en los Emiratos Árabes Unidos, Egipto, Marruecos, Croacia, Catar y Omán.\n\n" + m["body"]
    messages.edit(conn, live, amira, mid, subject=m["subject"], body=body)
    messages.submit(conn, live, amira, mid)
    messages.approve(conn, live, owner, mid)
    cid2, contact2 = second_company(conn, live, owner)
    other = spanish_draft(conn, live, amira, cid2, contact2)
    o = messages.get(conn, other)
    messages.edit(conn, live, amira, other, subject=o["subject"], body=o["body"] + "\n\nVisite Doha con nosotros.")
    with pytest.raises(PermissionDenied):
        live_prep.fix_qatar_mentions(conn, live, amira)
    r = live_prep.fix_qatar_mentions(conn, live, owner)
    assert [f["id"] for f in r["fixed"]] == [mid]
    assert "Croacia y Omán." in messages.get(conn, mid)["body"]
    assert messages.get(conn, mid)["status"] == "submitted"     # changed after approval: approve again
    assert [(c["id"], c["reason"].split(":")[0]) for c in r["check"]] == [(other, "mentions Qatar")]
    assert live_prep.fix_qatar_mentions(conn, live, owner)["fixed"] == []


# ----------------------------------------------------------------- companies: sort and draft several

def test_companies_sort_by_score_and_show_their_first_contact(conn, live, team):
    owner, amira = team
    low, _ = second_company(conn, live, owner, 1)
    high, contact = second_company(conn, live, owner, 2)
    conn.execute("UPDATE companies SET score=CASE id WHEN ? THEN 20 ELSE 80 END WHERE id IN (?,?)", (low, low, high))
    spanish_draft(conn, live, amira, high, contact)
    rows = leads.list_companies(conn, owner, sort="score")
    assert [r["id"] for r in rows][:2] == [high, low]
    assert {r["id"]: r["first_contact"] for r in rows}[high] == "draft"
    assert [r["id"] for r in leads.list_companies(conn, owner, sort="newest")][:2] == [high, low]


def test_draft_several_companies_at_once_skips_the_ones_already_started(conn, live, team):
    owner, amira = team
    a, _ = second_company(conn, live, owner, 1)
    b, contact_b = second_company(conn, live, owner, 2)
    c, _ = company(conn, live, owner, "Viajes Sin Email", "https://viajessinemail.es", email=None)
    started = spanish_draft(conn, live, amira, b, contact_b)
    seen = []
    r = drafting.draft_many(conn, live, owner, None, [a, b, c], progress=lambda d, n, txt: seen.append((d, n)))
    assert [x["company_id"] for x in r["created"]] == [a]
    reasons = {x["company_id"]: x["reason"] for x in r["skipped"]}
    assert reasons[b] == f"already has a first contact (#{started}, draft)"
    assert reasons[c].startswith("no contact with an email address")
    m = messages.get(conn, r["created"][0]["message_id"])
    assert (m["kind"], m["channel"], m["language_code"], m["status"]) == ("first_contact", "email", "es", "draft")
    assert seen[0] == (0, 3) and seen[-1] == (3, 3)


# ----------------------------------------------------------------- go-live clean-up

def test_reset_test_drafts_unlinks_only_test_drafts_then_the_real_one_is_made(conn, s, live, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = submitted(conn, s, amira, cid, contact)
    boxes = Boxes(conn)
    messages.approve_and_place_draft(conn, s, owner, mid, provider_for=boxes)     # a [TEST] draft
    with pytest.raises(ValueError, match="Test mode is still on"):
        live_prep.reset_test_drafts(conn, s, owner)
    with pytest.raises(PermissionDenied):
        live_prep.reset_test_drafts(conn, live, amira)
    done = live_prep.reset_test_drafts(conn, live, owner)
    assert done == [{"id": mid, "company": "Viajes Sol", "mailbox": "amira@example.com"}]
    m = messages.get(conn, mid)
    assert (m["status"], m["gmail_draft_id"], m["thread_id"]) == ("approved", None, None)
    assert live_prep.reset_test_drafts(conn, live, owner) == []                  # safe to run twice
    r = messages.auto_gmail_draft(conn, live, owner, mid, boxes)                  # the real draft
    real = boxes.boxes[amira.id].drafts[r["draft_id"]]
    assert real.to == "info@viajessol.es" and not real.subject.startswith("[TEST")
    assert live_prep.reset_test_drafts(conn, live, owner) == []                  # a live draft stays linked


def test_add_default_banners_to_emails_written_before_the_banners_were_approved(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    approved_mid = submitted(conn, live, amira, cid, contact)    # written before any banner was approved
    messages.approve(conn, live, owner, approved_mid)
    cid2, contact2 = company(conn, live, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    draft_mid = spanish_draft(conn, live, amira, cid2, contact2)
    assert live_prep.add_default_banners(conn, live, owner)["skipped"] == [
        {"id": approved_mid, "company": "Viajes Sol", "reason": "no approved banner for language 'es'"},
        {"id": draft_mid, "company": "Viajes Luna", "reason": "no approved banner for language 'es'"}]
    header = approve_es_header(conn, live, owner)
    with pytest.raises(PermissionDenied):
        live_prep.add_default_banners(conn, live, amira)
    r = live_prep.add_default_banners(conn, live, owner)
    assert [(a["id"], a["banner"], a["back_to_approval"]) for a in r["added"]] == [
        (approved_mid, "ES · Master header for agencies", True),
        (draft_mid, "ES · Master header for agencies", False)]
    banner_of = lambda mid: [x[0] for x in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?",
                                                        (mid,))]
    assert banner_of(approved_mid) == [header] and banner_of(draft_mid) == [header]
    # The approved one changed, so its approval is withdrawn and it waits in the Approval centre again.
    assert messages.get(conn, approved_mid)["status"] == "submitted"
    assert messages.get(conn, approved_mid)["approved_by"] is None
    assert messages.get(conn, draft_mid)["status"] == "draft"
    assert live_prep.add_default_banners(conn, live, owner) == {"added": [], "skipped": []}


# ----------------------------------------------------------------- signature, website, database path

def test_no_website_line_unless_company_website_is_set(monkeypatch):
    monkeypatch.delenv("COMPANY_WEBSITE", raising=False)
    s = load_settings(app_env="test", database_path=Path("x.sqlite3"), token_pepper="x" * 48)
    assert s.company_website == ""
    text, doc = render_email(body="Hola.", signature_lines=["Amira Elqadey", "B2B Partnerships · OceanAir Travels",
                                                            "Dubai, UAE"], opt_out="Baja", asset_cids=[],
                             website=s.company_website)
    assert "<a href" not in doc and "oceanairtravels.com" not in text
    _, with_link = render_email(body="Hola.", signature_lines=["A"], opt_out="", asset_cids=[],
                                website="https://oceanairtravels.com")
    assert 'href="https://oceanairtravels.com"' in with_link


def test_renaming_amira_changes_the_signature_not_her_mailbox(conn, live, team):
    owner, amira = team
    auth.update_profile(conn, live, owner, amira.id, full_name="Amira Elqadey", job_title="B2B Partnerships")
    cid, contact = company(conn, live, owner)
    mid = submitted(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    messages.approve_and_send(conn, live, owner, mid, provider_for=boxes)
    [email] = boxes.boxes[amira.id].sent                 # same user id, same mailbox
    assert email.from_name == "Amira Elqadey · OceanAir Travels"
    assert email.text.count("Amira Elqadey\nB2B Partnerships · OceanAir Travels\nDubai, UAE") == 1


def test_prod_with_database_path_keeps_the_current_database(monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", "data/oceanair_dev.sqlite3")
    monkeypatch.setenv("OUTBOUND_MODE", "live")
    s = load_settings(app_env="prod", token_pepper="y" * 48)
    assert s.database_path == PROJECT_ROOT / "data" / "oceanair_dev.sqlite3"
    assert (s.app_env, s.outbound_mode, s.daily_email_limit) == ("prod", "live", 100)


# ----------------------------------------------------------------- the screens

def test_pages_render_and_send_needs_the_confirm_box(app_env, monkeypatch, request):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_resource.clear()            # the app caches its database setup across runs in one process
    request.addfinalizer(st.cache_resource.clear)

    from app.config import get_settings
    from tests.test_ui_smoke import APP, _pages_for
    s, c = app_env
    monkeypatch.setenv("TEST_EMAIL_ADDRESS", "tester@example.com")
    get_settings.cache_clear()
    owner = auth.current_user(c, s, auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!"))
    amira = auth.current_user(c, s, auth.login(c, s, email="amira@example.com", password="AmiraPassw0rd!"))
    cid = c.execute("SELECT id FROM companies WHERE name='Viajes Sol'").fetchone()[0]
    c.execute("UPDATE companies SET assigned_user_id=? WHERE id=?", (amira.id, cid))    # Amira's lead
    contact = c.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = spanish_draft(c, s, amira, cid, contact)
    messages.submit(c, s, amira, mid)
    _pages_for(s, c, "owner@example.com", "OwnerPassw0rd!")
    _pages_for(s, c, "amira@example.com", "AmiraPassw0rd!")

    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
    at.run()
    at.sidebar.radio[0].set_value("Outreach").run()
    assert not at.exception, at.exception
    send = at.button(key=f"danger_as{mid}")
    assert send.disabled                                   # locked until the confirm box is ticked
    assert at.button(key=f"ap{mid}").label == "Approve → Gmail Drafts"
    box = next(cb for cb in at.checkbox if cb.key == f"sc{mid}")
    assert box.label.startswith("Send it now to tester@example.com from Amira <amira@example.com>")
    box.check().run()
    assert not at.button(key=f"danger_as{mid}").disabled


def test_approve_all_bar_and_companies_selection_render(app_env, monkeypatch, request):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    from app.config import get_settings
    from tests.test_ui_smoke import APP
    st.cache_resource.clear()
    request.addfinalizer(st.cache_resource.clear)
    s, c = app_env
    monkeypatch.setenv("TEST_EMAIL_ADDRESS", "tester@example.com")
    get_settings.cache_clear()
    owner = auth.current_user(c, s, auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!"))
    amira = auth.current_user(c, s, auth.login(c, s, email="amira@example.com", password="AmiraPassw0rd!"))
    for n in (1, 2):
        cid, contact = second_company(c, s, owner, n)
        c.execute("UPDATE companies SET assigned_user_id=? WHERE id=?", (amira.id, cid))
        messages.submit(c, s, amira, spanish_draft(c, s, amira, cid, contact))
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
    at.run()
    at.sidebar.radio[0].set_value("Outreach").run()
    assert not at.exception, at.exception
    assert at.button(key="approve_all_drafts").label == "Approve all 2 → Gmail Drafts"
    assert at.button(key="danger_approve_all_send").disabled
    next(cb for cb in at.checkbox if cb.key == "approve_all_send_sure").check().run()
    assert not at.button(key="danger_approve_all_send").disabled
    at.sidebar.radio[0].set_value("Companies").run()
    assert not at.exception, at.exception
    assert any(sb.label == "Open a company" for sb in at.selectbox)


# ----------------------------------------------------------------- catalogue reading by AI is off

def test_catalogue_ai_import_is_off_unless_switched_on(monkeypatch, tmp_path):
    import subprocess
    import sys
    s = load_settings(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="x" * 48)
    assert s.catalogue_ai_import is False
    monkeypatch.setenv("CATALOGUE_AI_IMPORT", "true")
    assert load_settings(app_env="test", database_path=tmp_path / "x.sqlite3",
                         token_pepper="x" * 48).catalogue_ai_import is True
    import os
    # The CLI also reads the project's .env; everything that matters here is set explicitly.
    env = {**os.environ, "APP_ENV": "test", "OUTBOUND_MODE": "test", "CATALOGUE_AI_IMPORT": "false",
           "DATABASE_PATH": str(tmp_path / "cli.sqlite3"), "TOKEN_PEPPER": "x" * 48}
    for cmd in (["import-website"], ["import-restaurant", "--url", "https://x.example", "--menu-url",
                                     "https://x.example/menu", "--destination", "dubai"]):
        r = subprocess.run([sys.executable, "-m", "app.cli", *cmd], cwd=PROJECT_ROOT, env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode != 0 and "switched off" in r.stderr, (cmd, r.stdout, r.stderr)
