"""Round 9 (2026-12-22), owner's rules:
- Every email is written, signed and sent as the seller (Amira, all languages), never as the System Owner.
- A company is never written to twice: other records of it, emails sent by hand, old copies in Gmail.
- Emails already in Gmail Drafts are reconciled with what a person did there (Check Gmail, Take it back).
- Drafts are approved to Gmail Drafts, or sent, one or all at once; also from the company's own page.
No network: every mailbox here is a FakeMailProvider."""
import pytest

from app import auth, drafting, inbox, leads, live_prep, messages
from app.leads import CompanyIn, ContactIn
from app.mail import FakeMailProvider, MailError
from app.rbac import PermissionDenied
from tests.test_auto_gmail_draft import Boxes
from tests.test_live_sending import live, second_company  # noqa: F401 (fixture)
from tests.test_platform import company, s, spanish_draft  # noqa: F401 (fixture)
from tests.test_ui_smoke import APP, app_env  # noqa: F401 (fixture)

LANGS = ("es", "it", "en", "ar", "pt")


@pytest.fixture
def team(conn, s, owner, amira):
    """As in the real database: Amira handles every language."""
    for code in LANGS:
        leads.set_language_owner(conn, s, owner, code, amira.id)
    return owner, amira


def status(conn, mid):
    return messages.get(conn, mid)["status"]


def in_gmail(conn, s, owner, boxes, n=1):
    """One approved first email in Amira's Gmail Drafts, as the System Owner makes it."""
    cid, contact = second_company(conn, s, owner, n)
    mid = spanish_draft(conn, s, owner, cid, contact)
    r = messages.approve_drafts(conn, s, owner, [mid], send=False, provider_for=boxes)
    assert r["drafted"] == [mid], r
    return cid, mid


# ----------------------------------------------------------------- always Amira, never the owner

def test_a_company_assigned_to_the_owner_is_still_written_and_sent_as_amira(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    conn.execute("UPDATE companies SET assigned_user_id=? WHERE id=?", (owner.id, cid))
    mid = spanish_draft(conn, s, owner, cid, contact)
    body = messages.get(conn, mid)["body"]
    assert "Amira" in body and "Owner" not in body
    boxes = Boxes(conn)
    messages.approve_drafts(conn, s, owner, [mid], send=False, provider_for=boxes)
    assert boxes.asked == [amira.id]
    [draft] = boxes.boxes[amira.id].drafts.values()
    assert draft.from_name.startswith("Amira ·") and "Owner" not in draft.text
    # Nor can the owner place it in his own mailbox.
    messages.take_back(conn, s, owner, mid, boxes)
    messages.submit(conn, s, owner, mid)
    messages.approve(conn, s, owner, mid)
    with pytest.raises(messages.MessageError, match="Amira"):
        messages.create_gmail_draft(conn, s, owner, mid, FakeMailProvider("owner@example.com"))


@pytest.mark.parametrize("lang", LANGS)
def test_the_first_email_introduces_amira_in_every_language(conn, s, team, lang):
    owner, amira = team
    cid, contact = company(conn, s, owner, lang=lang)
    mid = drafting.draft_outreach(conn, s, owner, None, company_id=cid, contact_id=contact)
    body = messages.get(conn, mid)["body"]
    assert "Owner" not in body
    assert messages.seller_of(conn, messages.get(conn, mid))["id"] == amira.id


def test_a_lead_with_no_language_yet_is_amiras_and_stays_hers(conn, s, team):
    owner, amira = team
    cid, _ = leads.create_company(conn, s, owner, CompanyIn(name="Sin Idioma", website="https://sinidioma.com",
                                                            preferred_language=None))
    who = lambda: conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (cid,)).fetchone()[0]
    assert who() == amira.id
    leads.set_language(conn, s, owner, cid, "it", source="manual")
    assert who() == amira.id


def test_a_deactivated_sellers_companies_go_out_as_the_language_owner(conn, s, team):
    owner, amira = team
    agent = auth.create_user(conn, s, owner, email="tester.agent@example.com", full_name="Testing account",
                             role_code="sales_agent", password="TestingAcc0unt!")
    cid, contact = company(conn, s, owner)
    conn.execute("UPDATE companies SET assigned_user_id=? WHERE id=?", (agent, cid))
    conn.execute("UPDATE users SET is_active=0 WHERE id=?", (agent,))
    m = messages.get(conn, spanish_draft(conn, s, owner, cid, contact))
    assert "Amira" in m["body"] and "Testing account" not in m["body"]
    assert messages.seller_of(conn, m)["id"] == amira.id


def test_with_no_seller_nothing_is_written_in_the_owners_name(conn, s, owner):
    cid, contact = company(conn, s, owner)            # nobody handles Spanish, no sales user exists
    with pytest.raises(ValueError, match="nothing goes out from the System Owner's mailbox"):
        spanish_draft(conn, s, owner, cid, contact)
    assert leads.seller_for(conn, cid) is None


def test_a_text_that_names_the_owner_is_blocked_even_when_already_approved(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    m = messages.get(conn, mid)
    messages.edit(conn, s, amira, mid, subject=m["subject"], body=m["body"].replace("Amira", "Owner"))
    r = messages.approve_drafts(conn, s, owner, [mid], send=False, provider_for=Boxes(conn))
    assert not r["approved"] and "names Owner" in r["skipped"][0]["reason"]
    assert status(conn, mid) == "draft"
    # One approved before this rule existed is stopped at the last step.
    from app.approvals import message_hash
    conn.execute("UPDATE messages SET status='approved', approved_hash=?, approved_version=version, approved_by=?,"
                 " approved_at=updated_at WHERE id=?", (message_hash(conn, messages.get(conn, mid)), owner.id, mid))
    boxes = Boxes(conn)
    r = messages.auto_gmail_draft(conn, s, owner, mid, boxes)
    assert r["status"] == "failed" and "names Owner" in r["message"] and not boxes.boxes[amira.id].drafts


# ----------------------------------------------------------------- never the same company twice

def test_two_records_of_one_company_get_one_email(conn, s, team):
    owner, amira = team
    a, ca = company(conn, s, owner, "Viajes Prisma Madrid", "https://madrid.viajesprisma.es", email="m@viajesprisma.es")
    b, _ = company(conn, s, owner, "Viajes Prisma Sevilla", "https://sevilla.viajesprisma.es", email="s@viajesprisma.es")
    assert set(leads.same_company_ids(conn, a)) == {a, b}
    spanish_draft(conn, s, amira, a, ca)
    r = drafting.draft_many(conn, s, owner, None, [b])
    assert not r["created"] and "other record" in r["skipped"][0]["reason"]


def test_different_companies_on_a_shared_host_are_not_one_company(conn, s, team):
    owner, _ = team
    a, _ = company(conn, s, owner, "Uno Viajes", "https://uno.blogspot.com", email="uno@gmail.com")
    b, _ = company(conn, s, owner, "Dos Viajes", "https://dos.blogspot.com", email="dos@gmail.com")
    assert list(leads.same_company_ids(conn, a)) == [a] and list(leads.same_company_ids(conn, b)) == [b]


def test_an_email_recorded_by_hand_counts_as_the_first_email(conn, s, team):
    owner, amira = team
    cid, _ = company(conn, s, owner)
    leads.log_interaction(conn, s, amira, company_id=cid, channel="email", direction="outbound", body="Sent by me.")
    r = drafting.draft_many(conn, s, owner, None, [cid])
    assert not r["created"] and "already emailed" in r["skipped"][0]["reason"]


def test_live_mode_looks_in_gmail_sent_before_placing_or_sending(conn, live, team):
    from app.mail import OutgoingEmail
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    boxes(amira.id).send(OutgoingEmail(to="ventas@viajessol.es", subject="Hola", text="x", html="x", from_name="Amira"))
    # That one was written by hand, to another address of the same company.
    r = messages.approve_drafts(conn, live, owner, [mid], send=False, provider_for=boxes)
    assert "already wrote to this company" in r["skipped"][0]["reason"]
    with pytest.raises(messages.MessageError, match="already wrote to this company"):
        messages.send_from_app(conn, live, owner, mid, boxes)
    assert not boxes.boxes[amira.id].drafts and len(boxes.boxes[amira.id].sent) == 1


def test_when_gmail_cannot_be_searched_nothing_goes_out(conn, live, team, monkeypatch):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, amira, cid, contact)
    boxes = Boxes(conn)

    def down(_recipient):
        raise MailError("Gmail is down")
    boxes(amira.id).find_sent_to = down
    r = messages.approve_drafts(conn, live, owner, [mid], send=True, provider_for=boxes)
    assert "could not be checked" in r["skipped"][0]["reason"] and not boxes.boxes[amira.id].sent


def test_a_send_that_timed_out_but_worked_is_never_sent_again(conn, live, team):
    owner, amira = team
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, amira, cid, contact)
    boxes = Boxes(conn)
    box = boxes(amira.id)
    really_send = box.send

    def timeout(email):
        really_send(email)
        raise OSError("timed out")
    box.send = timeout
    messages.approve_drafts(conn, live, owner, [mid], send=True, provider_for=boxes)
    assert status(conn, mid) == "failed" and len(box.sent) == 1
    box.send = really_send
    with pytest.raises(messages.MessageError, match="Gmail shows this email went out"):
        messages.send_from_app(conn, live, owner, mid, boxes)
    # Changing the text and approving again does not get around it.
    m = messages.get(conn, mid)
    messages.edit(conn, live, owner, mid, subject=m["subject"], body=m["body"] + " Gracias.")
    messages.approve_drafts(conn, live, owner, [mid], send=True, provider_for=boxes)
    assert len(box.sent) == 1
    r = messages.sync_gmail_drafts(conn, live, owner, boxes)
    assert [x["id"] for x in r["sent"]] == [mid] and status(conn, mid) == "sent"


# ----------------------------------------------------------------- the right person at the company

@pytest.mark.parametrize("emails, best", [
    (["accounts@dunatours.ae", "flights@dunatours.ae", "info@dunatours.ae"], "info@dunatours.ae"),
    (["0112@dunatours.ae", "amministrazione@dunatours.ae", "holidays@dunatours.ae"], "holidays@dunatours.ae"),
    (["paymentsupport@dunatours.ae", "filiale.milano@dunatours.ae"], "filiale.milano@dunatours.ae"),
    (["%20hello@dunatours.ae", "accounts@dunatours.ae"], "accounts@dunatours.ae"),
])
def test_the_first_email_goes_to_the_general_address_not_to_accounts(conn, s, team, emails, best):
    owner, _ = team
    cid, _ = company(conn, s, owner, "Duna Tours", "https://dunatours.ae", "AE", "en", email=None)
    for e in emails:
        leads.add_contact(conn, s, owner, cid, ContactIn(email=e))
    assert leads.best_email(conn, cid)["email"] == best
    leads.add_contact(conn, s, owner, cid, ContactIn(email="sara@dunatours.ae", full_name="Sara Aziz"))
    assert leads.best_email(conn, cid)["email"] == "sara@dunatours.ae"             # a named person comes first


def test_an_address_after_an_encoded_space_is_read_correctly():
    from app.research import extract_emails
    assert extract_emails('<a href="mailto:%20hello@dunatours.ae">Write</a>', "dunatours.ae") == ["hello@dunatours.ae"]


# ----------------------------------------------------------------- an old copy never stays in Gmail

def test_an_email_in_gmail_is_taken_back_before_it_is_changed_or_cancelled(conn, s, team):
    owner, amira = team
    boxes = Boxes(conn)
    _, mid = in_gmail(conn, s, owner, boxes)
    m = messages.get(conn, mid)
    with pytest.raises(messages.MessageError, match="Take it back"):
        messages.edit(conn, s, owner, mid, subject=m["subject"], body=m["body"] + " Más.")
    with pytest.raises(messages.MessageError, match="Take it back"):
        messages.cancel(conn, s, owner, mid)
    assert messages.take_back(conn, s, owner, mid, boxes) == "taken_back"
    assert status(conn, mid) == "draft" and not boxes.boxes[amira.id].drafts
    messages.edit(conn, s, owner, mid, subject=m["subject"], body=m["body"] + " Más.")
    messages.approve_drafts(conn, s, owner, [mid], send=False, provider_for=boxes)
    [only] = boxes.boxes[amira.id].drafts.values()
    assert "Más." in only.text


def test_take_back_after_it_was_sent_records_the_send(conn, s, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = in_gmail(conn, s, owner, boxes)
    boxes.boxes[amira.id].send_draft(messages.get(conn, mid)["gmail_draft_id"])
    assert messages.take_back(conn, s, owner, mid, boxes) == "sent"
    assert status(conn, mid) == "sent" and leads.get_company(conn, owner, cid)["status"] == "contacted"


def test_take_back_changes_nothing_when_gmail_is_unreachable(conn, s, team):
    owner, amira = team
    boxes = Boxes(conn)
    _, mid = in_gmail(conn, s, owner, boxes)
    boxes.broken.add(amira.id)
    with pytest.raises(messages.MessageError, match="nothing was changed"):
        messages.take_back(conn, s, owner, mid, boxes)
    assert status(conn, mid) == "approved" and messages.get(conn, mid)["gmail_draft_id"]


# ----------------------------------------------------------------- Check Gmail

def test_check_gmail_records_sent_frees_deleted_and_leaves_waiting(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    made = [in_gmail(conn, live, owner, boxes, n) for n in (1, 2, 3, 4)]
    box = boxes.boxes[amira.id]
    draft = lambda i: messages.get(conn, made[i][1])["gmail_draft_id"]
    box.send_draft(draft(0))                                       # sent as it was
    edited = box.drafts.pop(draft(1))                              # rewritten in Gmail: another Message-ID
    box.send(edited.__class__(**{**edited.__dict__, "rfc822_message_id": "<new@mail.gmail.com>"}))
    box.threads = {k: [i.__class__(**{**i.__dict__, "sent_at": "2099-01-01T10:00:00Z"}) for i in v]
                   for k, v in box.threads.items()}
    box.delete_draft(draft(2))                                     # deleted
    boxes.asked.clear()
    r = messages.sync_gmail_drafts(conn, live, owner, boxes)
    ids = lambda key: [x["id"] for x in r[key]]
    assert ids("sent") == [made[0][1], made[1][1]] and ids("deleted") == [made[2][1]]
    assert ids("waiting") == [made[3][1]] and not r["skipped"]
    assert set(boxes.asked) == {amira.id}                          # never the owner's mailbox
    assert [status(conn, mid) for _, mid in made] == ["sent", "sent", "cancelled", "approved"]
    # Sent: never again. Deleted: the company can get a new first email, but only from a person's click.
    r = drafting.draft_many(conn, live, owner, None, [made[0][0], made[2][0]])
    assert [x["company_id"] for x in r["created"]] == [made[2][0]]
    # The banner tool never puts a deleted draft back.
    before = set(box.drafts)
    live_prep.replace_gmail_drafts(conn, live, owner, boxes)
    assert len(box.drafts) == len(before) == 1


def test_check_gmail_changes_nothing_when_gmail_cannot_be_read(conn, s, team):
    owner, amira = team
    boxes = Boxes(conn)
    _, mid = in_gmail(conn, s, owner, boxes)
    boxes.broken.add(amira.id)
    r = messages.sync_gmail_drafts(conn, s, owner, boxes)
    assert [x["id"] for x in r["skipped"]] == [mid] and not r["deleted"]
    assert status(conn, mid) == "approved"


def test_the_owner_checks_replies_in_amiras_mailbox(conn, s, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, owner, cid, contact)
    messages.approve_drafts(conn, s, owner, [mid], send=True, provider_for=boxes)
    boxes.boxes[amira.id].add_reply(messages.get(conn, mid)["thread_id"], from_address="info@viajessol.es",
                                    body="Nos interesa, ¿podemos hablar?")
    boxes.asked.clear()
    r = inbox.sync_all_replies(conn, s, owner, boxes)
    assert r["new"] == 1 and not r["problems"] and boxes.asked == [amira.id]
    boxes.broken.add(amira.id)
    assert "Amira's Gmail could not be read" in inbox.sync_all_replies(conn, s, owner, boxes)["problems"][0]


# ----------------------------------------------------------------- approve all drafts

def drafts_for(conn, s, owner, count):
    out = []
    for n in range(1, count + 1):
        cid, contact = second_company(conn, s, owner, n)
        out.append(spanish_draft(conn, s, owner, cid, contact))
    return out


def test_approve_all_drafts_to_gmail_leaves_the_bad_one_a_draft(conn, s, team):
    owner, amira = team
    mids = drafts_for(conn, s, owner, 3)
    messages.edit(conn, s, owner, mids[1], subject="Hola", body="Estimado [NAME]: escríbame.")
    boxes = Boxes(conn)
    r = messages.approve_drafts(conn, s, owner, mids, send=False, provider_for=boxes)
    assert r["drafted"] == [mids[0], mids[2]] and [x["id"] for x in r["skipped"]] == [mids[1]]
    assert [status(conn, m) for m in mids] == ["approved", "draft", "approved"]
    assert len(boxes.boxes[amira.id].drafts) == 2 and not boxes.boxes[amira.id].sent
    acts = [x[0] for x in conn.execute("SELECT action FROM approval_events WHERE entity_id=? ORDER BY id", (mids[0],))]
    assert acts == ["submitted", "approved"]                       # the approval record is complete


def test_approve_all_and_send_goes_from_amiras_mailbox_with_a_pause(conn, s, team):
    owner, amira = team
    mids = drafts_for(conn, s, owner, 3)
    boxes, waits = Boxes(conn), []
    r = messages.approve_drafts(conn, s, owner, mids, send=True, provider_for=boxes, sleep=waits.append)
    assert r["sent"] == mids and len(waits) == 2 and set(boxes.asked) == {amira.id}
    assert {messages.get(conn, m)["sent_from"] for m in mids} == {"amira@example.com"}
    # A second click sends nothing.
    r = messages.approve_drafts(conn, s, owner, mids, send=True, provider_for=boxes, sleep=waits.append)
    assert not r["sent"] and len(boxes.boxes[amira.id].sent) == 3


def test_amira_approves_her_first_emails_but_never_sends_from_the_app_or_approves_prices(conn, s, team):
    owner, amira = team
    mids = drafts_for(conn, s, owner, 2)
    m = messages.get(conn, mids[1])
    messages.edit(conn, s, amira, mids[1], subject=m["subject"], body=m["body"] + "\n\nDesde EUR 90 por persona.")
    boxes = Boxes(conn)
    r = messages.approve_drafts(conn, s, amira, mids, send=False, provider_for=boxes)
    assert r["drafted"] == [mids[0]] and "System Owner must approve" in r["skipped"][0]["reason"]
    assert status(conn, mids[1]) == "draft"
    with pytest.raises(PermissionDenied):
        messages.approve_drafts(conn, s, amira, [mids[1]], send=True, provider_for=boxes)
    assert messages.submit_many(conn, s, amira, [mids[1]])["submitted"] == [mids[1]]


def test_a_sales_agent_cannot_approve_drafts(conn, s, team):
    owner, amira = team
    auth.create_user(conn, s, owner, email="agent@example.com", full_name="Agent", role_code="sales_agent",
                     password="AgentPassw0rd!")
    agent = auth.current_user(conn, s, auth.login(conn, s, email="agent@example.com", password="AgentPassw0rd!"))
    [mid] = drafts_for(conn, s, owner, 1)
    boxes = Boxes(conn)
    r = messages.approve_drafts(conn, s, agent, [mid], send=False, provider_for=boxes)
    assert not r["approved"] and "not allowed" in r["skipped"][0]["reason"] and not boxes.asked
    assert status(conn, mid) == "draft"


# ----------------------------------------------------------------- the screens (Streamlit AppTest)

@pytest.fixture
def app(app_env, monkeypatch):
    """The app as the System Owner sees it, with Amira on every language and fake mailboxes."""
    from streamlit.testing.v1 import AppTest
    from app.config import get_settings
    monkeypatch.setenv("TEST_EMAIL_ADDRESS", "tester@example.com")
    get_settings.cache_clear()
    s, c = app_env
    owner = auth.current_user(c, s, auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!"))
    amira_id = c.execute("SELECT id FROM users WHERE full_name='Amira'").fetchone()[0]
    for code in LANGS:
        leads.set_language_owner(c, s, owner, code, amira_id, move_open_work=True)
    boxes = Boxes(c)
    for module in ("ui.draft_panel", "ui.outreach_page"):
        # A plain lookup: the page runs in another thread than this test's database connection.
        monkeypatch.setattr(f"{module}.mail_provider", lambda _settings, uid: boxes.boxes[uid])
    for uid, address in ((amira_id, "amira@example.com"), (owner.id, "owner@example.com")):
        boxes.boxes[uid] = FakeMailProvider(address)

    def open_page(page):
        at = AppTest.from_file(APP, default_timeout=60)
        at.session_state["sid"] = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
        at.run()
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, at.exception
        return at
    return s, c, owner, boxes.boxes[amira_id], boxes.boxes[owner.id], open_page


def test_ui_a_companys_first_email_from_draft_to_amiras_gmail_on_its_own_page(app):
    _, c, _, amira_box, owner_box, open_page = app
    cid = c.execute("SELECT id FROM companies WHERE name='Viajes Sol'").fetchone()[0]
    at = open_page("Companies")
    next(x for x in at.selectbox if x.key == f"first_lang_{cid}").set_value("en")
    at.button(key=f"draft_first_{cid}").click().run()
    assert not at.exception, at.exception
    m = c.execute("SELECT * FROM messages WHERE company_id=?", (cid,)).fetchone()
    assert m["status"] == "draft" and m["language_code"] == "en"
    # The list above hides companies that have a draft, but this one stays open with its draft in it.
    [body] = [x for x in at.text_area if x.label == "Message"]
    assert body.value == m["body"]
    assert any("From: Amira" in x.value for x in at.caption)
    body.set_value(m["body"] + "\n\nWarm regards.")                 # changed, not saved, then approved
    at.button(key=f"da{m['id']}").click().run()
    assert not at.exception, at.exception
    assert any("Gmail Drafts" in x.value for x in at.success), [x.value for x in at.warning]
    [draft] = amira_box.drafts.values()
    assert "Warm regards." in draft.text and draft.from_name.startswith("Amira")
    assert not amira_box.sent and not owner_box.drafts and not owner_box.sent
    assert any("in Amira's Gmail Drafts" in x.value for x in at.info)


def test_ui_approve_and_send_from_a_draft_needs_the_tick(app):
    s, c, owner, amira_box, _, open_page = app
    cid = c.execute("SELECT id FROM companies WHERE name='Viajes Sol'").fetchone()[0]
    contact = c.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = spanish_draft(c, s, owner, cid, contact)
    at = open_page("Outreach")
    at.button(key=f"danger_dn{mid}").click().run()
    assert any("Tick the" in x.value for x in at.warning) and not amira_box.sent
    assert status(c, mid) == "draft"
    # Another recipient than the one the box names: saved, and asked again.
    other = leads.add_contact(c, s, owner, cid, ContactIn(email="ventas@viajessol.es"))
    at.run()
    next(x for x in at.checkbox if x.key == f"ds{mid}v1").check()
    next(x for x in at.selectbox if x.key == f"dto{mid}").set_value(other)
    at.button(key=f"danger_dn{mid}").click().run()
    assert messages.get(c, mid)["contact_id"] == other and status(c, mid) == "draft" and not amira_box.sent
    box = next(x for x in at.checkbox if x.key == f"ds{mid}v2")
    assert not box.value
    box.check()
    at.button(key=f"danger_dn{mid}").click().run()
    assert not at.exception, at.exception
    assert status(c, mid) == "sent" and amira_box.sent[0].to == "tester@example.com"
    assert "ventas@viajessol.es" in amira_box.sent[0].subject       # test mode names the real recipient


def test_ui_approve_all_drafts_then_check_gmail_and_take_back(app):
    s, c, owner, amira_box, _, open_page = app
    mids = drafts_for(c, s, owner, 3)
    at = open_page("Outreach")
    assert at.button(key="my_drafts_drafts").label == "Approve all 3 → Gmail Drafts"
    assert at.button(key="danger_my_drafts_send").disabled          # sending all needs its own tick
    at.button(key="my_drafts_drafts").click().run()
    assert not at.exception, at.exception
    assert [status(c, m) for m in mids] == ["approved"] * 3 and len(amira_box.drafts) == 3
    gmail = lambda m: messages.get(c, m)["gmail_draft_id"]
    amira_box.send_draft(gmail(mids[0]))
    amira_box.delete_draft(gmail(mids[1]))
    at.button(key="check_gmail").click().run()
    assert not at.exception, at.exception
    assert [status(c, m) for m in mids] == ["sent", "cancelled", "approved"]
    at.button(key=f"tb{mids[2]}").click().run()
    assert not at.exception, at.exception
    assert status(c, mids[2]) == "draft" and not amira_box.drafts


def test_ui_ticks_do_not_move_to_other_companies_when_the_list_changes(app, monkeypatch):
    s, c, owner, _, _, open_page = app
    import ui.leads_page as page
    keys, real = [], page._company_table
    monkeypatch.setattr(page, "_company_table", lambda rows, selectable, key: keys.append(key) or real(rows, selectable, key))
    for n in (1, 2):
        second_company(c, s, owner, n)
    at = open_page("Companies")
    first = keys[-1]
    at.run()
    assert keys[-1] == first                                       # same list: ticks stay
    cid = at.selectbox[[x.label for x in at.selectbox].index("Open a company")].value
    at.button(key=f"draft_first_{cid}").click().run()
    assert keys[-1] != first                                       # a company left the list: ticks are cleared


def test_ui_ticking_several_drafts_all_and_approves_all_in_place(app, monkeypatch):
    s, c, owner, amira_box, _, open_page = app
    import ui.leads_page as page
    for n in (1, 2):
        second_company(c, s, owner, n)
    ticked = {"on": True}
    monkeypatch.setattr(page, "_company_table",
                        lambda rows, selectable, key: [{**dict(r), "first_contact": r["first_contact"] or "none yet"}
                                                       for r in rows] if ticked["on"] else [])
    at = open_page("Companies")
    at.button(key="bulk_draft").click().run()
    ticked["on"] = False                                           # the new list starts with nothing ticked
    at.run()
    assert not at.exception, at.exception
    assert at.button(key="just_drafted_drafts").label == "Approve all 3 → Gmail Drafts"
    at.button(key="just_drafted_drafts").click().run()
    assert not at.exception, at.exception
    assert len(amira_box.drafts) == 3


def test_ui_the_header_shows_amiras_gmail_to_the_owner(app, monkeypatch, tmp_path):
    _, _, _, _, _, open_page = app
    monkeypatch.setattr("app.mail.gmail_token_path", lambda uid: tmp_path / f"no_token_{uid}.json")
    at = open_page("Outreach")
    assert any("Amira has not connected Gmail" in x.value for x in at.caption)
