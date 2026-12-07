"""Setup for three mailboxes, the stop switch, the Today page, extra message checks,
email-domain checks and the lead export. No network: DNS is faked too."""
import pytest

from app import auth, drafting, leads, messages, outreach_control, today
from app.leads import lookup_mx as real_lookup_mx
from app.mail import FakeMailProvider, mailbox_mismatch
from app.rbac import PermissionDenied
from tests.test_platform import company, s, spanish_draft, team  # noqa: F401 (fixtures)

AGENT_PW = "ItalianSell3r!"


@pytest.fixture
def italian(conn, s, team):
    """The Italian seller account (a sales agent), owner of Italian leads."""
    owner, _ = team
    uid, tok = auth.create_user(conn, s, owner, email="seller.it@example.com", full_name="Italian Seller",
                                role_code="sales_agent")
    sid = auth.redeem_token(conn, s, email="seller.it@example.com", code=tok.plaintext, new_password=AGENT_PW)
    leads.set_language_owner(conn, s, owner, "it", uid)
    return auth.current_user(conn, s, sid)


def italian_company(conn, s, actor, name="Viaggi Roma", site="https://viaggiroma.it"):
    return company(conn, s, actor, name, site, "IT", "it", email=f"info@{site.split('//')[1]}")


def checks(conn, cid, contact, body, *, ai=False, subject="Hola"):
    return {c["code"]: c["severity"] for c in messages.check_message(
        conn, company_id=cid, contact_id=contact, channel="email", kind="first_contact", language="es",
        subject=subject, body=body, ai_generated=ai)}


# ----------------------------------------------------------------- message checks

def test_template_leftovers_block_the_message(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    for body in ("Hola [NOMBRE], somos Ocean Air.", "Hola {{first_name}}, somos Ocean Air.",
                 "Hola, somos Ocean Air. TODO: añadir circuito.", "Estimado <CONTACT NAME>, gracias."):
        assert checks(conn, cid, contact, body)["placeholder"] == "error", body
    assert "placeholder" not in checks(conn, cid, contact, "Hola, somos Ocean Air desde Dubái.")


def test_links_to_other_websites(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)   # viajessol.es
    ok = "Más información en https://www.oceanairtravels.com/tours y https://alkhayma.com/menu."
    assert "outside_link" not in checks(conn, cid, contact, ok, ai=True)
    assert "outside_link" not in checks(conn, cid, contact, "Vimos https://viajessol.es/egipto.", ai=True)
    other = "Mira www.otra-agencia.com/oferta."
    assert checks(conn, cid, contact, other, ai=True)["outside_link"] == "error"
    assert checks(conn, cid, contact, other, ai=False)["outside_link"] == "warning"


def test_email_domain_that_accepts_no_mail_blocks(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    body = "Hola, somos Ocean Air desde Dubái."
    for status, expected in (("no_mail", "error"), ("no_domain", "error"), ("unknown", None), ("ok", None)):
        conn.execute("UPDATE contacts SET mx_status=? WHERE id=?", (status, contact))
        assert checks(conn, cid, contact, body).get("email_domain") == expected, status


def test_email_domain_check_one_lookup_per_domain(conn, s, team):
    owner, _ = team
    cid, c1 = company(conn, s, owner)
    c2 = leads.add_contact(conn, s, owner, cid, leads.ContactIn(email="ventas@viajessol.es"))
    _, c3 = company(conn, s, owner, "Gone SL", "https://gone.es", email="info@gone.es")
    asked = []

    def fake(domain):
        asked.append(domain)
        return {"viajessol.es": "ok", "gone.es": "no_domain"}[domain]
    assert leads.check_email_domains(conn, lookup=fake) == {"ok": 2, "no_mail": 0, "no_domain": 1, "unknown": 0}
    assert sorted(asked) == ["gone.es", "viajessol.es"]
    st = lambda c: conn.execute("SELECT mx_status FROM contacts WHERE id=?", (c,)).fetchone()[0]
    assert (st(c1), st(c2), st(c3)) == ("ok", "ok", "no_domain")
    asked.clear()
    leads.check_email_domains(conn, lookup=fake)          # checked recently: not again
    assert asked == []
    leads.check_email_domains(conn, lookup=fake, force=True)
    assert sorted(asked) == ["gone.es", "viajessol.es"]


def test_lookup_mx_reads_dns_answers(monkeypatch):
    import dns.resolver

    class MX:
        def __init__(self, host):
            self.exchange = host
    answers = {}

    def resolve(self, domain, rtype):
        a = answers[(domain, rtype)]
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(dns.resolver.Resolver, "resolve", resolve)
    answers[("good.es", "MX")] = [MX("aspmx.l.google.com.")]
    answers[("null.es", "MX")] = [MX(".")]                       # RFC 7505: accepts no email
    answers[("gone.es", "MX")] = dns.resolver.NXDOMAIN()
    answers[("bare.es", "MX")] = dns.resolver.NoAnswer()          # no MX: the address record receives mail
    answers[("bare.es", "A")] = ["1.2.3.4"]
    answers[("slow.es", "MX")] = dns.exception.Timeout()
    assert [real_lookup_mx(d) for d in ("good.es", "null.es", "gone.es", "bare.es", "slow.es")] == \
        ["ok", "no_mail", "no_domain", "ok", "unknown"]


# ----------------------------------------------------------------- stop all outreach

def test_stop_switch_blocks_sending_but_not_drafting(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    with pytest.raises(ValueError):
        outreach_control.stop(conn, s, amira, "  ")             # a reason is required
    outreach_control.stop(conn, s, amira, "Wrong price list attached")
    assert outreach_control.status(conn)["by"] == "Amira"
    messages.approve(conn, s, amira, mid)                      # approving still works
    with pytest.raises(outreach_control.OutreachPaused, match="Wrong price list"):
        messages.create_gmail_draft(conn, s, amira, mid, FakeMailProvider("amira@example.com"))
    spanish_draft(conn, s, amira, cid, contact)                # drafting still works
    with pytest.raises(PermissionDenied):
        outreach_control.resume(conn, s, amira)                 # only the owner resumes
    outreach_control.resume(conn, s, owner)
    assert outreach_control.status(conn) is None
    messages.create_gmail_draft(conn, s, amira, mid, FakeMailProvider("amira@example.com"))
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'outreach.%'")]
    assert actions == ["outreach.stopped", "outreach.resumed"]


# ----------------------------------------------------------------- three mailboxes

def test_each_language_goes_out_from_its_sellers_mailbox(conn, s, team, italian):
    owner, amira = team
    es_cid, es_contact = company(conn, s, owner)
    it_cid, it_contact = italian_company(conn, s, owner)
    assert conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (it_cid,)).fetchone()[0] == italian.id
    es = spanish_draft(conn, s, amira, es_cid, es_contact)
    it = drafting.draft_outreach(conn, s, italian, None, company_id=it_cid, contact_id=it_contact)
    for mid, author in ((es, amira), (it, italian)):
        messages.submit(conn, s, author, mid)
        messages.approve(conn, s, owner, mid)
    with pytest.raises(PermissionDenied):
        messages.approve(conn, s, italian, it)                  # an agent never approves
    with pytest.raises(messages.MessageError, match="assigned to Amira"):
        messages.create_gmail_draft(conn, s, owner, es, FakeMailProvider("owner@example.com"))
    with pytest.raises(messages.MessageError, match="assigned to Italian Seller"):
        messages.create_gmail_draft(conn, s, amira, it, FakeMailProvider("amira@example.com"))
    it_box = FakeMailProvider("seller.it@example.com")
    messages.create_gmail_draft(conn, s, italian, it, it_box)   # the agent places its own approved email
    messages.create_gmail_draft(conn, s, amira, es, FakeMailProvider("amira@example.com"))
    assert it_box.drafts["d1"].from_name == "Italian Seller · OceanAir Travels"


def test_moving_a_language_moves_only_untouched_work(conn, s, team, italian):
    owner, amira = team
    fresh, fresh_contact = company(conn, s, owner)
    done, done_contact = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    unsent = spanish_draft(conn, s, amira, fresh, fresh_contact)
    submitted = spanish_draft(conn, s, amira, done, done_contact)
    messages.submit(conn, s, amira, submitted)
    conn.execute("UPDATE companies SET status='contacted' WHERE id=?", (done,))
    with pytest.raises(PermissionDenied):
        leads.set_language_owner(conn, s, amira, "es", italian.id, move_open_work=True)
    moved = leads.set_language_owner(conn, s, owner, "es", italian.id, move_open_work=True)
    assert moved == {"companies": 1, "drafts": 1}
    owner_of = lambda c: conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (c,)).fetchone()[0]
    author = lambda m: conn.execute("SELECT created_by FROM messages WHERE id=?", (m,)).fetchone()[0]
    assert owner_of(fresh) == italian.id and owner_of(done) == amira.id   # contacted stays (its thread)
    assert author(unsent) == italian.id and author(submitted) == amira.id


def test_owner_edits_signature_name_and_role(conn, s, team):
    owner, amira = team
    with pytest.raises(PermissionDenied):
        auth.update_profile(conn, s, amira, amira.id, full_name="Amira A.", job_title="Boss")
    with pytest.raises(ValueError):
        auth.update_profile(conn, s, owner, amira.id, full_name=" ", job_title="x")
    auth.update_profile(conn, s, owner, amira.id, full_name="Amira Ayman", job_title="Operations Manager")
    assert messages._signature(conn, amira)[:2] == ["Amira Ayman", "Operations Manager · OceanAir Travels"]


def test_gmail_connect_refuses_another_mailbox():
    assert mailbox_mismatch("amira.ayman@oceanairtravels.com", "Amira.Ayman@oceanairtravels.com") is None
    problem = mailbox_mismatch("seller.it@example.com", "owner@example.com")
    assert "owner@example.com" in problem and "seller.it@example.com" in problem
    assert mailbox_mismatch(None, "anyone@example.com") is None


def test_reply_check_reads_only_its_own_mailbox(conn, s, team, italian):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    amira_box = FakeMailProvider("amira@example.com")
    messages.execute_email(conn, s, amira, mid, amira_box)
    from app import inbox
    assert inbox.sync_replies(conn, s, FakeMailProvider("seller.it@example.com"))["threads"] == 0
    assert inbox.sync_replies(conn, s, amira_box)["threads"] == 1


# ----------------------------------------------------------------- today and export

def test_today_shows_each_person_their_next_step(conn, s, team, italian):
    owner, amira = team
    it_cid, it_contact = italian_company(conn, s, owner)
    conn.execute("UPDATE companies SET status='qualified', score=80 WHERE id=?", (it_cid,))
    assert [r["company"] for r in today.build(conn, italian)["qualified"]] == ["Viaggi Roma"]
    mid = drafting.draft_outreach(conn, s, italian, None, company_id=it_cid, contact_id=it_contact)
    assert [r["id"] for r in today.build(conn, italian)["unfinished"]] == [mid]
    messages.submit(conn, s, italian, mid)
    assert [r["id"] for r in today.build(conn, owner)["approve"]] == [mid]
    assert today.build(conn, italian)["approve"] == []
    messages.approve(conn, s, owner, mid)
    assert [r["id"] for r in today.build(conn, italian)["to_gmail"]] == [mid]
    assert today.build(conn, owner)["to_gmail"] == []           # not the owner's mailbox
    assert today.build(conn, amira)["to_gmail"] == []
    messages.create_gmail_draft(conn, s, italian, mid, FakeMailProvider("seller.it@example.com"))
    now = today.build(conn, italian)
    assert [r["id"] for r in now["in_gmail"]] == [mid] and now["to_gmail"] == []
    outreach_control.stop(conn, s, owner, "Checking prices")
    assert today.build(conn, italian)["paused"]["reason"] == "Checking prices"


def test_export_explains_why_each_company_fits(conn, s, team, italian):
    owner, amira = team
    es_cid, _ = company(conn, s, owner)
    italian_company(conn, s, owner)
    conn.execute("UPDATE companies SET score=84, score_json=? WHERE id=?", (
        '{"score": 84, "threshold": 55, "breakdown": {"region_overlap": 30, "company_type": 20, "phone": 0},'
        ' "gates": {"has_website": true, "contactable": true}}', es_cid))
    rows = {r["company"]: r for r in leads.export_rows(conn, owner)}
    assert rows["Viajes Sol"]["why_it_fits"] == "Score 84/100 (qualifies at 55): region overlap +30, company type +20"
    assert rows["Viaggi Roma"]["why_it_fits"] == "Not scored yet (run research)."
    assert rows["Viajes Sol"]["assigned_to"] == "Amira"
    assert [r["company"] for r in leads.export_rows(conn, italian)] == ["Viaggi Roma"]   # agents: their own
    csv_text = leads.export_csv(leads.export_rows(conn, owner))
    assert csv_text.splitlines()[0].startswith("id,company,website,country")
