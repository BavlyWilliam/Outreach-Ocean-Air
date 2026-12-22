"""The one follow-up (owner's rule, 2026-12-22): personalised, approved with the first email, sent by the app
from the seller's Gmail 3 business days later, and never a third email to a company that has not replied.
No network: every mailbox here is a FakeMailProvider."""
import json

import pytest

from app import auth, drafting, followups, inbox, messages, outreach_control
from app.business_days import add_business_days, is_business_day
from app.db import utcnow
from app.mail import MailError, MailItem
from app.rbac import PermissionDenied
from tests.test_amira_sends_everything import app, team  # noqa: F401 (fixtures)
from tests.test_auto_gmail_draft import Boxes
from tests.test_live_sending import live  # noqa: F401 (fixture)
from tests.test_platform import company, s, spanish_draft  # noqa: F401 (fixture)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)

LATER = "2099-01-07T10:00:00Z"          # a Wednesday, long after any follow-up is due
SATURDAY = "2099-01-10T10:00:00Z"


def no_sleep(_seconds):
    pass


def check(conn, s, boxes, now=LATER, model=None):
    return followups.check(conn, s, boxes, model, now=now, sleep=no_sleep)


def sent_first(conn, s, owner, boxes, name="Viajes Sol", site="https://viajessol.es", email="info@viajessol.es"):
    """A first email that went out from Amira's mailbox with one click."""
    cid, contact = company(conn, s, owner, name, site, email=email)
    mid = spanish_draft(conn, s, owner, cid, contact)
    r = messages.approve_drafts(conn, s, owner, [mid], send=True, provider_for=boxes, sleep=no_sleep)
    assert r["sent"] == [mid], r
    return cid, mid


def follow_up(conn, mid):
    return conn.execute("SELECT * FROM follow_ups WHERE message_id=?", (mid,)).fetchone()


def outbound(conn, cid):
    return conn.execute("SELECT COUNT(*) FROM interactions WHERE company_id=? AND channel='email'"
                        " AND direction='outbound'", (cid,)).fetchone()[0]


# ----------------------------------------------------------------- when

@pytest.mark.parametrize("sent, due", [
    ("2026-11-02T10:00:00Z", "2026-11-05T10:00:00Z"),      # Monday -> Thursday
    ("2026-11-05T10:00:00Z", "2026-11-10T10:00:00Z"),      # Thursday -> Tuesday, over the weekend
    ("2026-11-07T10:00:00Z", "2026-11-11T10:00:00Z"),      # sent on a Saturday -> Wednesday
    ("2026-12-22T10:00:00Z", "2026-12-28T10:00:00Z"),      # not on Christmas Day
])
def test_three_business_days(sent, due):
    assert add_business_days(sent, 3) == due


def test_weekends_and_public_holidays_are_not_business_days():
    from datetime import date
    assert not any(is_business_day(d) for d in (date(2026, 11, 7), date(2026, 11, 8), date(2026, 12, 25), date(2027, 1, 1)))
    assert is_business_day(date(2026, 12, 28))


# ----------------------------------------------------------------- written and approved with the first email

def ai(answer: dict):
    seen = []

    def call(system, prompt):
        seen.append(prompt)
        return json.dumps(answer), {}
    call.seen = seen
    return call


BODY = ("Estimado equipo de Viajes Sol:\n\nSoy Amira, de OceanAir Travels, operador con base en Dubái desde 2010. "
        "Adaptamos nuestros circuitos a sus programas y a sus clientes.\n\n¿Le parece bien que hablemos 15 minutos esta semana?")
REMINDER = ("Estimado equipo de Viajes Sol:\n\nLe escribí hace unos días sobre nuestros viajes a medida. Para sus grupos "
            "de empresa podemos preparar una cena en el desierto con guía en español.\n\n¿Le envío un ejemplo de programa?")


def test_the_ai_writes_the_follow_up_with_the_first_email_in_one_request(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    model = ai({"subject": "Viajes a medida en Emiratos", "body": BODY, "follow_up_body": REMINDER})
    mid = drafting.draft_outreach(conn, s, owner, model, company_id=cid, contact_id=contact)
    m = messages.get(conn, mid)
    assert m["follow_up_body"] == REMINDER and len(model.seen) == 1
    assert "3 business" in model.seen[0] and "this company alone" in model.seen[0]
    assert not messages.has_failing_checks(m)


@pytest.mark.parametrize("language", ["es", "it", "en", "ar", "pt"])
def test_without_ai_the_follow_up_is_a_template_in_the_same_language(conn, s, team, language):
    owner, _ = team
    cid, contact = company(conn, s, owner, lang=language)
    m = messages.get(conn, drafting.draft_outreach(conn, s, owner, None, company_id=cid, contact_id=contact))
    assert "Viajes Sol" in m["follow_up_body"] and "{" not in m["follow_up_body"]
    assert ("English version" in m["follow_up_body"]) == (language == "pt")
    assert not [c for c in json.loads(m["checks_json"]) if c["severity"] == "error"]


def test_no_follow_up_when_switched_off_or_not_an_email(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    off = s.model_copy(update={"followup_business_days": 0})
    m = messages.get(conn, drafting.draft_outreach(conn, off, owner, None, company_id=cid, contact_id=contact))
    assert m["follow_up_body"] is None
    m = messages.get(conn, drafting.draft_outreach(conn, s, owner, None, company_id=cid, contact_id=contact, channel="linkedin"))
    assert m["follow_up_body"] is None


def test_a_bad_follow_up_blocks_the_email_until_it_is_fixed(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, owner, cid, contact)
    m = messages.get(conn, mid)
    messages.edit(conn, s, owner, mid, subject=m["subject"], body=m["body"], follow_up_body="Hola [NOMBRE], ¿le interesa?")
    r = messages.approve_drafts(conn, s, owner, [mid], send=False, provider_for=Boxes(conn))
    assert not r["approved"] and "Follow-up: Template text" in r["skipped"][0]["reason"]
    # Prices in the follow-up count too: Amira cannot approve them.
    messages.edit(conn, s, owner, mid, subject=m["subject"], body=m["body"],
                  follow_up_body="Le escribo de nuevo: el circuito cuesta EUR 90 por persona. ¿Le interesa?")
    messages.submit(conn, s, owner, mid)
    with pytest.raises(PermissionDenied, match="prices"):
        messages.approve(conn, s, amira, mid)


def test_changing_only_the_follow_up_withdraws_the_approval(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, owner, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    m = messages.get(conn, mid)
    messages.edit(conn, s, amira, mid, subject=m["subject"], body=m["body"], follow_up_body=REMINDER)
    m = messages.get(conn, mid)
    assert (m["status"], m["version"], m["approved_hash"]) == ("draft", 2, None)
    messages.edit(conn, s, amira, mid, subject=m["subject"], body=m["body"] + " Gracias.")      # not named: kept
    assert messages.get(conn, mid)["follow_up_body"] == REMINDER


# ----------------------------------------------------------------- sent by itself

def test_it_goes_out_once_from_amiras_gmail_in_the_same_conversation(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    first, box = messages.get(conn, mid), boxes.boxes[amira.id]
    f = follow_up(conn, mid)
    assert f["status"] == "scheduled" and f["due_at"] == add_business_days(first["sent_at"], 3)
    assert not check(conn, live, boxes, now=first["sent_at"])["sent"] and len(box.sent) == 1        # not due yet
    r = check(conn, live, boxes)
    assert [x["company"] for x in r["sent"]] == ["Viajes Sol"] and not r["problems"]
    reminder = box.sent[1]
    assert reminder.to == "info@viajessol.es" and reminder.subject == f"Re: {first['subject']}"
    assert reminder.thread_id == first["thread_id"] and reminder.in_reply_to == first["rfc822_message_id"]
    assert reminder.from_name.startswith("Amira") and not reminder.inline_images and "baja" in reminder.text
    m = messages.get(conn, follow_up(conn, mid)["draft_message_id"])
    assert (m["kind"], m["status"], m["approved_by"], m["sent_by"]) == ("follow_up", "sent", owner.id, amira.id)
    assert m["body"] == first["follow_up_body"] and follow_up(conn, mid)["status"] == "done"
    for _ in range(3):
        assert not check(conn, live, boxes)["sent"]
    assert len(box.sent) == 2 and outbound(conn, cid) == 2


def test_the_days_count_from_when_amira_sends_the_gmail_draft(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, owner, cid, contact)
    messages.approve_drafts(conn, live, owner, [mid], send=False, provider_for=boxes)
    box = boxes.boxes[amira.id]
    assert not check(conn, live, boxes)["sent"] and follow_up(conn, mid) is None      # still a draft: nothing planned
    box.send_draft(messages.get(conn, mid)["gmail_draft_id"])                         # she presses Send in Gmail
    r = check(conn, live, boxes, now="2026-12-02T10:00:00Z")                          # nobody pressed Check Gmail
    assert messages.get(conn, mid)["status"] == "sent" and not r["sent"]
    assert follow_up(conn, mid)["due_at"] == "2026-12-04T10:00:00Z"                   # sent on Tuesday the 1st
    assert len(check(conn, live, boxes, now="2026-12-04T10:00:00Z")["sent"]) == 1 and len(box.sent) == 2


@pytest.mark.parametrize("body, reason", [
    ("Hola Amira, nos interesa. ¿Pueden enviarnos el catálogo?", "they replied"),
    ("Baja, gracias.", "do not contact"),
])
def test_an_answer_nobody_has_checked_yet_stops_it(conn, live, team, body, reason):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    box = boxes.boxes[amira.id]
    box.add_reply(messages.get(conn, mid)["thread_id"], from_address="info@viajessol.es", body=body)
    r = check(conn, live, boxes)
    assert not r["sent"] and reason in r["cancelled"][0]["note"] and len(box.sent) == 1
    assert follow_up(conn, mid)["status"] == "cancelled"


def test_an_answer_in_a_new_email_from_a_colleague_stops_it(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    boxes.boxes[amira.id].add_reply("another-conversation", from_address="marta@viajessol.es",
                                    body="Buenos días, le escribo por su propuesta. ¿Hablamos mañana?")
    r = check(conn, live, boxes)
    assert not r["sent"] and r["cancelled"][0]["note"] == "they replied"
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "replied"


def test_an_out_of_office_answer_does_not_stop_it(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    boxes.boxes[amira.id].add_reply(messages.get(conn, mid)["thread_id"], from_address="info@viajessol.es",
                                    subject="Respuesta automática: fuera de la oficina", body="Vuelvo el lunes.")
    assert len(check(conn, live, boxes)["sent"]) == 1


def test_if_amira_already_wrote_again_by_hand_it_is_not_sent(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    first, box = messages.get(conn, mid), boxes.boxes[amira.id]
    conversation = box.threads[first["thread_id"]]
    mine = dict(thread_id=first["thread_id"], from_address=box.address, to_address="info@viajessol.es",
                subject="Re:", body="Hola de nuevo", sent_at="2098-01-01T10:00:00Z")
    conversation.append(MailItem("byhand", is_draft=True, **mine))      # only typed so far: not an email yet
    assert followups._not_needed(conn, live, first, box, None) is None
    conversation[-1] = MailItem("byhand", **mine)
    r = check(conn, live, boxes)
    assert not r["sent"] and "already wrote to them again" in r["cancelled"][0]["note"]
    assert outbound(conn, cid) == 2                                      # it counts towards the two


def test_weekends_the_stop_switch_and_an_unreadable_gmail_only_delay_it(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    box = boxes.boxes[amira.id]
    assert "business day" in check(conn, live, boxes, now=SATURDAY)["waiting"][0]["note"]
    outreach_control.stop(conn, live, owner, "Checking prices")
    assert "stopped" in check(conn, live, boxes)["waiting"][0]["note"]
    outreach_control.resume(conn, live, owner)
    r = check(conn, live, Boxes(conn, broken={amira.id}))
    assert not r["sent"] and "not connected Gmail" in r["problems"][0]
    assert "not connected Gmail" in followups.last_check(conn)["problem"]
    read, box.thread_messages = box.thread_messages, lambda _t: (_ for _ in ()).throw(MailError("no answer from Google"))
    assert check(conn, live, boxes)["waiting"] and len(box.sent) == 1
    box.thread_messages = read
    assert len(check(conn, live, boxes)["sent"]) == 1 and followups.last_check(conn)["problem"] is None


def test_the_daily_limit_leaves_the_rest_for_tomorrow(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    sent_first(conn, live, owner, boxes)
    sent_first(conn, live, owner, boxes, "Viajes Luna", "https://viajesluna.es", "info@viajesluna.es")
    r = check(conn, live.model_copy(update={"daily_email_limit": 3}), boxes)      # two went out today already
    assert len(r["sent"]) == 1 and "today's limit" in r["waiting"][0]["note"]


def test_a_send_that_failed_is_left_to_a_person_and_never_repeated(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    box = boxes.boxes[amira.id]
    box.fail_next = True
    r = check(conn, live, boxes)
    assert not r["sent"] and "did not go out" in r["problems"][0]
    assert not check(conn, live, boxes)["sent"] and len(box.sent) == 1
    failed = follow_up(conn, mid)["draft_message_id"]
    assert messages.get(conn, failed)["status"] == "failed"
    messages.send_from_app(conn, live, owner, failed, boxes)                     # "Send now" in the Outbox
    assert len(box.sent) == 2 and follow_up(conn, mid)["status"] == "done"


def test_two_rounds_at_once_send_it_once(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    first, f = messages.get(conn, mid), follow_up(conn, mid)
    assert followups._claim(conn, live, f["id"], first) and followups._claim(conn, live, f["id"], first) is None
    assert not check(conn, live, boxes)["sent"]


def test_a_follow_up_that_is_not_the_approved_text_is_never_sent(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    conn.execute("UPDATE messages SET follow_up_body='Otro texto que nadie ha leído, ¿le interesa?' WHERE id=?", (mid,))
    sent_first(conn, live, owner, boxes, "Viajes Luna", "https://viajesluna.es", "info@viajesluna.es")
    r = check(conn, live, boxes)
    assert [x["company"] for x in r["sent"]] == ["Viajes Luna"]                  # one bad record stops nobody else
    assert "approved with the first email" in r["problems"][0] and follow_up(conn, mid)["status"] == "cancelled"
    assert [e.to for e in boxes.boxes[amira.id].sent] == ["info@viajessol.es", "info@viajesluna.es", "info@viajesluna.es"]


def test_a_person_can_stop_one(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    agent = auth.create_user(conn, live, owner, email="agent@example.com", full_name="Agent", role_code="sales_agent",
                             password="AgentPassw0rd!")
    [f] = followups.planned(conn, amira)
    with pytest.raises(PermissionDenied):
        followups.cancel(conn, live, auth._load_user(conn, agent), f["id"])
    followups.cancel(conn, live, amira, f["id"])
    assert not check(conn, live, boxes)["sent"] and not followups.planned(conn, owner)


def test_emails_from_before_this_feature_get_no_follow_up(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, contact = company(conn, live, owner)
    mid = spanish_draft(conn, live, owner, cid, contact)
    m = messages.get(conn, mid)
    messages.edit(conn, live, owner, mid, subject=m["subject"], body=m["body"], follow_up_body="")
    messages.approve_drafts(conn, live, owner, [mid], send=True, provider_for=boxes)
    assert messages.get(conn, mid)["status"] == "sent" and follow_up(conn, mid) is None
    assert not check(conn, live, boxes)["sent"]


# ----------------------------------------------------------------- never a third email without a reply

def extra_email(conn, s, owner, cid):
    contact = conn.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = messages.create(conn, s, owner, company_id=cid, contact_id=contact, channel="email", kind="other", language="es",
                          subject="Una idea más", body="Estimado equipo: le escribo con una idea para sus grupos. ¿Le interesa?")
    messages.submit(conn, s, owner, mid)
    messages.approve(conn, s, owner, mid)
    return mid


def test_no_third_email_of_any_kind_until_they_reply(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    check(conn, live, boxes)
    box = boxes.boxes[amira.id]
    third = extra_email(conn, live, owner, cid)
    with pytest.raises(messages.MessageError, match="already has 2 emails from us"):
        messages.send_from_app(conn, live, owner, third, boxes)
    assert "already has 2 emails" in messages.auto_gmail_draft(conn, live, owner, third, boxes)["message"]
    box.add_reply(messages.get(conn, mid)["thread_id"], from_address="info@viajessol.es", body="Sí, nos interesa mucho.")
    inbox.sync_replies(conn, live, box)
    messages.send_from_app(conn, live, owner, third, boxes)              # they answered: the conversation is open
    assert len(box.sent) == 3


def test_an_email_waiting_in_gmail_drafts_counts_towards_the_two(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    cid, mid = sent_first(conn, live, owner, boxes)
    assert messages.auto_gmail_draft(conn, live, owner, extra_email(conn, live, owner, cid), boxes)["status"] == "created"
    r = check(conn, live, boxes)
    assert not r["sent"] and "already has 2 emails" in r["cancelled"][0]["note"]


# ----------------------------------------------------------------- the screens and the background check

def test_ui_the_follow_up_is_shown_edited_and_approved_with_the_first_email(app):
    s, c, owner, amira_box, _, open_page = app
    cid = c.execute("SELECT id FROM companies WHERE name='Viajes Sol'").fetchone()[0]
    contact = c.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = spanish_draft(c, s, owner, cid, contact)
    at = open_page("Outreach")
    box = next(x for x in at.text_area if x.key == f"dfu{mid}v1")
    assert "3 business days" in box.label and box.value == messages.get(c, mid)["follow_up_body"]
    box.set_value(REMINDER)
    at.button(key=f"da{mid}").click().run()
    assert not at.exception, at.exception
    m = messages.get(c, mid)
    assert m["status"] == "approved" and m["follow_up_body"] == REMINDER
    amira_box.send_draft(m["gmail_draft_id"])
    for item in amira_box.threads[messages.get(c, mid)["thread_id"] or next(reversed(amira_box.threads))]:
        item.sent_at = utcnow()                                          # today, so the follow-up is not due yet
    at.button(key="followups_now").click().run()                         # records the sent email, plans the follow-up
    assert not at.exception, at.exception
    [f] = followups.planned(c, owner)
    at.button(key=f"danger_fu{f['id']}").click().run()
    assert not at.exception and not followups.planned(c, owner)


def test_the_background_check_starts_once_and_never_in_tests(s, monkeypatch):
    started = []

    class Thread:
        def __init__(self, *, name, **_):
            self.name = name

        def start(self):
            started.append(self)
    monkeypatch.setattr(followups.threading, "Thread", Thread)
    monkeypatch.setattr(followups.threading, "enumerate", lambda: list(started))
    assert not followups.start_background(s, None)
    real = s.model_copy(update={"app_env": "prod"})
    assert not followups.start_background(real.model_copy(update={"followup_business_days": 0}), None)
    assert followups.start_background(real, None) and not followups.start_background(real, None) and len(started) == 1
