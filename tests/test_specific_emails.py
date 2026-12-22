"""Round 11 (2026-12-22): first emails written for one company, and Amira on every lead.
- The AI gets what the company says on its own website, and every statement about it must quote that website.
- The seller's introduction is the owner's fixed text, put in by code; it is the only wording about price allowed.
- A text that repeats another company's email, names a tour in English or makes a claim is written again once.
- One seller owns every language: every new lead is theirs, whatever its language."""
import json

import pytest

from app import auth, drafting, language as lang, leads, messages
from app.leads import CompanyIn
from tests.test_platform import FakeJSON, approved_product, company, s, team  # noqa: F401 (fixtures)

PAGE = ("Viajes Sol es una agencia de Madrid especializada en viajes de novios desde 1998. " + "Lunas de miel a medida. " * 40)
BODY = ("Estimado equipo de Viajes Sol:\n\nOrganizan viajes de novios desde 1998, casi siempre a medida.\n\n[[INTRODUCTION]]\n\n"
        "Para esas parejas pienso en tres días en el desierto de Siwa, con noche en campamento y baño en los lagos "
        "salados. Lo adaptamos a su programa.\n\n¿Le envío el programa día a día?")
FOLLOW = "Estimado equipo de Viajes Sol:\n\nLe escribo de nuevo por las parejas que viajan en otoño. ¿Le envío el programa?"
ABOUT = [{"statement": "Viajes de novios desde 1998", "quote": "especializada en viajes de novios desde 1998"}]


def answer(**changes):
    return {"subject": "Tres días en Siwa para sus parejas", "body": BODY, "follow_up_body": FOLLOW, "about_them": ABOUT, **changes}


@pytest.fixture
def sol(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    conn.execute("INSERT INTO research_pages (company_id, url, fetched_at, text_hash, text) VALUES (?,?,?,?,?)",
                 (cid, "https://viajessol.es/quienes-somos", "2026-12-22T00:00:00Z", "x", PAGE))
    auth.update_profile(conn, s, owner, amira.id, full_name="Amira", job_title="Operations Director")
    return lambda model: messages.get(conn, drafting.draft_outreach(conn, s, amira, model, company_id=cid, contact_id=contact))


def checks(m):
    return {c["code"]: c["severity"] for c in json.loads(m["checks_json"])}


# ----------------------------------------------------------------- the introduction

@pytest.mark.parametrize("code", ["es", "it", "en", "ar", "pt"])
def test_the_approved_introduction_is_the_only_wording_about_price_allowed(code):
    hello = lang.introduction(code, "Amira", "Operations Director")
    assert "Amira" in hello and hello != lang.introduction(code, "Amira", "B2B Partnerships")
    assert lang.COMMERCIAL_RE.search(hello) and not lang.is_commercial(f"Hola.\n\n{hello}\n\nAdiós.")
    assert not lang.HYPE_RE.search(lang.without_approved_wording(hello))


def test_any_other_wording_about_price_is_still_stopped():
    assert lang.is_commercial("I can help you get the best service at a lower price.")
    assert lang.is_commercial(lang.introduction("en", "Amira") + " Our prices start at 40 euros.")


def test_code_puts_the_introduction_in_the_email(sol):
    m = sol(FakeJSON(answer()))
    hello = "Soy Amira y dirijo las operaciones de OceanAir Travels en Dubái. Puedo ayudarles a conseguir el mejor servicio a un precio razonable."
    assert m["body"].split("\n\n")[2] == hello and "[[" not in m["body"]
    assert not {k for k, v in checks(m).items() if v == "error"} and "hype" not in checks(m)
    assert m["has_commercial_terms"] == 0                                       # Amira may approve it herself


def test_a_forgotten_mark_greeting_or_an_added_signature_are_put_right(sol):
    body = BODY.replace("[[INTRODUCTION]]\n\n", "").split("\n\n", 1)[1] + "\n\nUn saludo,\nAmira"
    paragraphs = sol(FakeJSON(answer(body=body)))["body"].split("\n\n")
    assert paragraphs[0] == "Estimado equipo de Viajes Sol:" and paragraphs[2].startswith("Soy Amira y dirijo")
    assert paragraphs[-1].startswith("¿Le envío")


def test_the_template_introduces_the_seller_the_same_way(sol):
    assert "Soy Amira y dirijo las operaciones de OceanAir Travels" in sol(None)["body"]


# ----------------------------------------------------------------- about this company

def test_the_ai_gets_their_own_words_and_real_tour_details(conn, s, team, sol):
    owner, _ = team
    pid = approved_product(conn, s, owner, "Siwa Oasis Camp", "cairo", "desert")
    conn.execute("UPDATE products SET duration_days=3, highlights_json='[\"Salt lakes\"]' WHERE id=?", (pid,))
    model = FakeJSON(answer())
    sol(model)
    prompt = model.prompts[0][1]
    assert "especializada en viajes de novios desde 1998" in prompt and len(model.prompts) == 1
    assert f"{pid} | Siwa Oasis Camp | Cairo | 3 days | Dunes and dinner. | Highlights: Salt lakes" in prompt


def test_a_statement_that_is_not_on_their_website_is_written_again_or_refused(conn, sol):
    invented = answer(about_them=[{"statement": "Ganaron un concurso", "quote": "agencia del año 2020"}])
    model = FakeJSON(invented, answer())
    assert "Siwa" in sol(model)["body"]
    assert "not on their website" in model.prompts[1][1] and "Ganaron un concurso" in model.prompts[1][1]


def test_a_statement_invented_twice_gives_no_draft(conn, sol):
    invented = answer(about_them=[{"statement": "Ganaron un concurso", "quote": "agencia del año 2020"}])
    with pytest.raises(Exception, match="not on their website"):
        sol(FakeJSON(invented))
    assert not conn.execute("SELECT 1 FROM messages").fetchone()


def test_claims_and_english_tour_names_are_written_again(conn, s, team, sol):
    owner, _ = team
    approved_product(conn, s, owner, "Three Day Siwa Oasis Camp Tour", "cairo", "desert")
    first = answer(body=BODY.replace("tres días en el desierto", "el Three Day Siwa Oasis Camp Tour en el desierto"),
                   follow_up_body=FOLLOW + " Es un servicio exclusivo.")
    model = FakeJSON(first, answer())
    m = sol(model)
    assert "Three Day" not in m["body"] and "exclusivo" not in m["follow_up_body"]
    assert "Three Day Siwa Oasis Camp Tour" in model.prompts[1][1] and '"exclusivo"' in model.prompts[1][1]


def test_an_email_that_repeats_another_companys_is_written_again_and_flagged(conn, s, team, sol):
    owner, amira = team
    other, contact = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    same = BODY.replace("Viajes Sol", "Viajes Luna")
    drafting.draft_outreach(conn, s, amira, FakeJSON({"subject": "Siwa", "body": same}), company_id=other, contact_id=contact)
    model = FakeJSON(answer())
    m = sol(model)
    assert len(model.prompts) == 2 and "repeats an earlier email" in model.prompts[1][1]
    assert checks(m)["repetitive"] == "warning"
    shown = model.prompts[0][1].split("EMAILS ALREADY WRITTEN")[1]
    assert "(company)" in shown and "Viajes Luna" not in shown          # another partner's name is never passed on


def test_two_companies_in_a_row_get_different_shapes():
    assert len({drafting.SHAPES[i % len(drafting.SHAPES)] for i in range(4)}) == 4


def test_shared_wording():
    assert lang.shared_wording("uno dos tres cuatro cinco seis", "cero uno dos tres cuatro cinco") == 0.5
    assert lang.shared_wording("corto", "corto") == 0.0


# ----------------------------------------------------------------- every lead is Amira's

def test_one_seller_for_every_language_gets_every_new_lead(conn, s, owner, amira):
    auth.create_user(conn, s, owner, email="tester.agent@example.com", full_name="Testing account",
                     role_code="sales_agent", password="TestingAcc0unt!")
    for code in ("es", "it", "en", "ar"):
        leads.set_language_owner(conn, s, owner, code, amira.id)
    # Portuguese has no owner here: it used to go to whoever had the fewest leads.
    cid, _ = leads.create_company(conn, s, owner, CompanyIn(name="Viagens Mar", website="https://viagensmar.com.br",
                                                            preferred_language="pt"))
    assert conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (cid,)).fetchone()[0] == amira.id
