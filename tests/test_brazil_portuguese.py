"""Brazil (owner decision 2026-12-20): Portuguese emails carry a full English translation
under the Portuguese text, after the line "— English version —". Brazil is a market of its
own; Portuguese gets the Spanish seller as its default owner (Amira on the live database)."""
import json
from datetime import date, timedelta

import pytest

from app import drafting, language as lang, leads, messages, pricing
from app.leads import CompanyIn, ContactIn
from app.mail import render_email
from tests.test_auto_gmail_draft import Boxes
from tests.test_platform import FakeJSON, company, priced_product, s, team  # noqa: F401 (fixtures)

PT_BODY = ("Prezada equipe da Viagens Sol,\n\nsou a Amira, da OceanAir Travels, operadora com sede em Dubai desde "
           "2010. Criamos nossas próprias experiências nos Emirados, no Egito e no Marrocos.\n\nVocê gostaria de "
           "receber nosso catálogo para agências?")
EN_BODY = ("Dear Viagens Sol team,\n\nI am Amira from OceanAir Travels, a Dubai-based operator since 2010. We "
           "design our own experiences in the UAE, Egypt and Morocco.\n\nWould you like to receive our "
           "partner catalogue?")


def brazilian(conn, s, actor, name="Viagens Sol", site="https://viagenssol.com.br", email="contato@viagenssol.com.br"):
    return company(conn, s, actor, name, site, "BR", "pt", email=email)


def codes(conn, mid):
    return {c["code"]: c["severity"] for c in json.loads(messages.get(conn, mid)["checks_json"])}


# ----------------------------------------------------------------- language rules

def test_portuguese_is_told_apart_from_spanish_and_italian():
    assert lang.detect(PT_BODY)[0] == "pt"
    assert lang.detect("Estimado equipo: somos un operador con base en Dubái. ¿Le envío el catálogo para "
                       "agencias de viajes?")[0] == "es"
    assert lang.detect("Gentile team, siamo un operatore con sede a Dubai. Le farebbe piacere ricevere il "
                       "nostro catalogo per agenzie?")[0] == "it"


def test_translation_is_joined_and_split_on_the_heading_line():
    body = lang.with_translation(PT_BODY, EN_BODY, "pt")
    assert "\n\n— English version —\n\n" in body
    assert lang.split_translation(body) == (PT_BODY, EN_BODY)
    assert lang.with_translation(PT_BODY, EN_BODY, "es") == PT_BODY        # only pt carries one
    assert lang.split_translation("Sin traducción") == ("Sin traducción", None)


def test_opt_out_comes_in_both_languages_on_two_lines():
    line = lang.opt_out_line("pt")
    assert line.splitlines() == [lang.OPT_OUT["pt"], lang.OPT_OUT["en"]]
    text, html_doc = render_email(body="Olá", signature_lines=["Amira"], opt_out=line, asset_cids=[])
    assert lang.OPT_OUT["pt"] in text and lang.OPT_OUT["en"] in text
    assert "«sair»" in html_doc and "<br>If you would rather" in html_doc


def test_portuguese_replies_are_classified_by_rules():
    assert lang.classify_reply_by_rules("Re: OceanAir", "Por favor, quero me descadastrar.", "a@b.com.br") == "unsubscribe"
    assert lang.classify_reply_by_rules("Re: OceanAir", "sair", "a@b.com.br") == "unsubscribe"
    assert lang.classify_reply_by_rules("Resposta automática", "Estou fora do escritório até segunda.",
                                        "a@b.com.br") == "out_of_office"
    assert lang.classify_reply_by_rules("Re: OceanAir", "Obrigado, mas não temos interesse no momento.",
                                        "a@b.com.br") == "not_interested"
    assert lang.is_commercial("Podemos oferecer um desconto nas tarifas líquidas") is True
    assert lang.FORBIDDEN_CLAIMS_RE.search("trabalhamos em parceria com a TAP") is not None


# ----------------------------------------------------------------- market and approvals

def test_portuguese_gets_the_spanish_sellers_ownership_on_migration(conn, s, team):
    """Migration 012 copies the Spanish owner (Amira) to Portuguese; on a fresh database
    there is no Spanish owner yet when it runs, so Portuguese starts without one."""
    from app.config import PROJECT_ROOT
    owner, amira = team                                    # team: Spanish -> Amira
    sql = (PROJECT_ROOT / "app" / "migrations" / "012_brazil_portuguese.sql").read_text(encoding="utf-8")
    statement = sql[sql.index("INSERT OR IGNORE INTO language_owners"):].split(";")[0]
    conn.execute("DELETE FROM language_owners WHERE language_code='pt'")
    conn.execute(statement)
    assert conn.execute("SELECT user_id FROM language_owners WHERE language_code='pt'").fetchone()[0] == amira.id


def test_a_brazilian_lead_goes_to_the_portuguese_owner_who_may_then_approve_it(conn, s, team):
    owner, amira = team
    leads.set_language_owner(conn, s, owner, "pt", amira.id)       # as on the live database
    cid, contact = brazilian(conn, s, owner)
    c = conn.execute("SELECT market_code, preferred_language, assigned_user_id FROM companies WHERE id=?",
                     (cid,)).fetchone()
    assert tuple(c) == ("BR", "pt", amira.id)
    mid = drafting.draft_outreach(conn, s, amira, None, company_id=cid, contact_id=contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    assert messages.get(conn, mid)["status"] == "approved"


def test_without_a_portuguese_owner_only_the_system_owner_approves(conn, s, team):
    owner, amira = team
    cid, contact = brazilian(conn, s, owner)
    assert conn.execute("SELECT market_code FROM companies WHERE id=?", (cid,)).fetchone()[0] == "BR"
    mid = drafting.draft_outreach(conn, s, amira, None, company_id=cid, contact_id=contact)
    messages.submit(conn, s, amira, mid)
    with pytest.raises(Exception, match="own languages"):
        messages.approve(conn, s, amira, mid)
    messages.approve(conn, s, owner, mid)
    assert messages.get(conn, mid)["status"] == "approved"


# ----------------------------------------------------------------- drafting

def test_template_draft_is_portuguese_then_english(conn, s, team):
    owner, amira = team
    cid, contact = brazilian(conn, s, owner)
    mid = drafting.draft_outreach(conn, s, owner, None, company_id=cid, contact_id=contact)
    m = messages.get(conn, mid)
    original, translation = lang.split_translation(m["body"])
    assert m["language_code"] == "pt" and lang.detect(original)[0] == "pt"
    assert translation.startswith("Dear Viagens Sol team") and lang.detect(translation)[0] == "en"
    assert m["subject"].startswith("Experiências sob medida nos Emirados")
    assert not {k for k, v in codes(conn, mid).items() if v == "error"}


def test_ai_draft_gets_its_translation_added_under_the_heading(conn, s, team):
    owner, _ = team
    cid, contact = brazilian(conn, s, owner)
    model = FakeJSON({"subject": "Egito e Marrocos para seus clientes", "body": PT_BODY, "body_en": EN_BODY})
    mid = drafting.draft_outreach(conn, s, owner, model, company_id=cid, contact_id=contact)
    m = messages.get(conn, mid)
    original, translation = lang.split_translation(m["body"])      # each with the seller's approved introduction
    for text, written, code in ((original, PT_BODY, "pt"), (translation, EN_BODY, "en")):
        hello = lang.introduction(code, "Amira")
        assert text.count(hello) == 1 and text.replace(f"{hello}\n\n", "") == written
    assert "TRANSLATION: also return body_en" in model.prompts[0][1]
    assert "português do Brasil" in model.prompts[0][1]
    assert "translation" not in codes(conn, mid)


def test_ai_draft_without_translation_is_blocked(conn, s, team):
    owner, _ = team
    cid, contact = brazilian(conn, s, owner)
    model = FakeJSON({"subject": "Egito e Marrocos para seus clientes", "body": PT_BODY})
    mid = drafting.draft_outreach(conn, s, owner, model, company_id=cid, contact_id=contact)
    assert codes(conn, mid).get("translation") == "error"
    with pytest.raises(messages.MessageError):
        messages.submit(conn, s, owner, mid)


def test_spanish_and_italian_prompts_ask_for_no_translation(conn, s, team):
    owner, _ = team
    cid, contact = company(conn, s, owner)
    model = FakeJSON({"subject": "Egipto para sus clientes", "body": "Estimado equipo: somos OceanAir Travels, "
                      "operador con base en Dubái. ¿Les envío nuestro catálogo para agencias?"})
    drafting.draft_outreach(conn, s, owner, model, company_id=cid, contact_id=contact)
    assert "TRANSLATION" not in model.prompts[0][1]


def test_word_limit_counts_the_portuguese_part_only(conn, s, team):
    owner, _ = team
    cid, contact = brazilian(conn, s, owner)
    long_pt = " ".join(["Prezada equipe, nossa agência em Dubai cria roteiros no Egito com você."] * 18)   # ~216 words
    long_en = " ".join(["Dear team, our agency in Dubai designs Egypt itineraries for you."] * 18)
    body = lang.with_translation(long_pt, long_en, "pt")
    assert len(body.split()) > messages.MAX_WORDS["email"]
    checks = messages.check_message(conn, company_id=cid, contact_id=contact, channel="email", kind="first_contact",
                                    language="pt", subject="Egito para seus clientes", body=body, ai_generated=False)
    assert "too_long" not in {c["code"] for c in checks}


def test_translation_in_the_wrong_language_is_flagged(conn, s, team):
    owner, _ = team
    cid, contact = brazilian(conn, s, owner)
    spanish = "Estimado equipo: somos un operador con base en Dubái. ¿Le envío el catálogo para agencias de viajes?"
    checks = messages.check_message(conn, company_id=cid, contact_id=contact, channel="email", kind="first_contact",
                                    language="pt", subject="Egito para seus clientes",
                                    body=lang.with_translation(PT_BODY, spanish, "pt"), ai_generated=False)
    assert {c["code"]: c["severity"] for c in checks}.get("translation") == "warning"


def test_the_email_as_sent_has_both_languages_and_both_opt_outs(conn, s, team):
    owner, amira = team
    cid, contact = brazilian(conn, s, owner)
    mid = drafting.draft_outreach(conn, s, owner, None, company_id=cid, contact_id=contact)
    messages.submit(conn, s, owner, mid)
    boxes = Boxes(conn)
    assert messages.approve_and_send(conn, s, owner, mid, provider_for=boxes)["status"] == "sent"
    [email] = [e for b in boxes.boxes.values() for e in b.sent]
    assert "— English version —" in email.text and "Dear Viagens Sol team" in email.text
    assert lang.OPT_OUT["pt"] in email.text and lang.OPT_OUT["en"] in email.text


# ----------------------------------------------------------------- quotations

def test_a_brazilian_quotation_comes_with_its_english_version(conn, s, team):
    owner, _ = team
    cid, contact = brazilian(conn, s, owner)
    pid = priced_product(conn, s, owner)
    qid = pricing.create_quote(conn, s, owner, pricing.QuoteIn(
        company_id=cid, contact_id=contact, language_code="pt", currency="AED",
        valid_until=date.today() + timedelta(days=30),
        lines=[pricing.QuoteLineIn(product_id=pid, description="Safari", quantity=20, unit_price="100")]))
    pricing.submit_quote(conn, s, owner, qid)
    pricing.approve_quote(conn, s, owner, qid)
    mid = pricing.create_quote_message(conn, s, owner, qid)
    m = messages.get(conn, mid)
    original, translation = lang.split_translation(m["body"])
    assert m["subject"].startswith("Cotação OA-Q") and "Válida até" in original and "Prezado parceiro" in original
    assert translation.startswith("Dear partner") and "Valid until" in translation
    assert "translation" not in codes(conn, mid)


def test_discovery_searches_brazil_in_portuguese():
    from app import discovery
    assert discovery.build_query("tour_operator", "São Paulo", "pt") == \
        "operadora de turismo São Paulo Dubai, Egito ou Marrocos"
    assert drafting.listed_regions(["Egito", "Marrocos", "Emirados Árabes"]) == ["uae", "egypt", "morocco"]


def test_manual_lead_in_brazil_can_be_added(conn, s, team):
    owner, _ = team
    cid, _ = leads.create_company(conn, s, owner, CompanyIn(name="Rio Turismo", website="https://rioturismo.com.br",
                                                             country_iso2="BR", preferred_language="pt",
                                                             company_type_code="travel_agency"))
    leads.add_contact(conn, s, owner, cid, ContactIn(email="vendas@rioturismo.com.br",
                                                     source_url="https://rioturismo.com.br"))
    assert conn.execute("SELECT market_code FROM companies WHERE id=?", (cid,)).fetchone()[0] == "BR"
