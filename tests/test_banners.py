"""Banners (2026-12-20): the partner's name on every banner as the email is built (since
2026-12-22 beside the logo, in the headline typeface, instead of a pill in the corner), a
banner that fits the partner after the master header, and the new set (Portuguese,
English, Doha out of the headers and the grid)."""
import json

import pytest
from PIL import Image, ImageChops

from app import assets as assets_mod, banners, drafting, messages
from app.config import PROJECT_ROOT
from tests.test_auto_gmail_draft import Boxes
from tests.test_platform import company, s, team  # noqa: F401 (fixtures)

HEADER = PROJECT_ROOT / "assets" / "email" / "01_es_header_agencias.jpg"
MANIFEST = json.loads((PROJECT_ROOT / "assets" / "email" / "manifest.json").read_text(encoding="utf-8"))


def differs_only_beside_the_logo(a, b):
    """Real changes (not JPEG noise) are all in the space the manifest keeps for the name."""
    diff = ImageChops.difference(Image.open(a).convert("L"), Image.open(b).convert("L"))
    box = diff.point(lambda v: 255 if v > 48 else 0).getbbox()
    left, top, right, bottom = banners.partner_area(a)
    return box is not None and box[0] > left and box[2] <= right + 2 and box[1] >= top - 12 and box[3] <= bottom + 12


# ----------------------------------------------------------------- the name on the banner

def test_the_name_is_drawn_on_a_copy_beside_the_logo(tmp_path):
    before = HEADER.read_bytes()
    out = banners.labelled(HEADER, "Viajes Sol", "es")
    assert out != HEADER and out.parent == tmp_path / "banners" and HEADER.read_bytes() == before
    assert Image.open(out).size == Image.open(HEADER).size
    assert differs_only_beside_the_logo(HEADER, out)
    assert banners.labelled(HEADER, "Viajes Sol", "es") == out                       # made once, reused
    assert banners.labelled(HEADER, "Viajes Luna", "es") != out                      # one copy per name
    assert banners.labelled(HEADER, "Viajes Sol", "it") != out                       # "Per", not "Para"


def test_the_word_follows_the_language():
    assert [banners.WORD[x] for x in ("es", "pt", "it", "en", "ar")] == ["Para", "Para", "Per", "For", "For"]


def test_names_the_font_cannot_write_get_the_plain_banner():
    assert banners.labelled(HEADER, "شركة السفر", "ar") == HEADER
    assert banners.labelled(HEADER, "Путешествия", "en") == HEADER
    assert banners.labelled(HEADER, "   ", "es") == HEADER
    assert banners.font_covers("Agência São João · Viagens") is True


def test_long_names_are_shortened():
    long = "Jumeirah Beach Hotel Concierge Services and Events Limited"
    assert banners.label_text(long).endswith("…") and len(banners.label_text(long)) == banners.MAX_NAME
    assert banners.label_text("  Viajes   Sol ") == "Viajes Sol"


@pytest.mark.parametrize("name", ["Sol", "Viajes Sol", "Agenzia Viaggi Meridiana di Collina Alta",
                                  "Unnomelunghissimosenzaspazidiagenzia.it"])
def test_the_name_stays_in_its_place_on_every_banner(name):
    """Short, long and unbreakable names: never over the logo, the photo's captions or the banner's own title."""
    for a in MANIFEST["assets"]:
        f = PROJECT_ROOT / a["file"]
        out = banners.labelled(f, name, a["language"])
        assert out != f and differs_only_beside_the_logo(f, out), a["slug"]


def test_a_banner_without_a_place_for_the_name_goes_out_plain(tmp_path):
    new = tmp_path / "99_new_banner.jpg"
    new.write_bytes(HEADER.read_bytes())
    assert banners.partner_area(new) is None and banners.labelled(new, "Viajes Sol", "es") == new


def test_a_drawing_failure_falls_back_to_the_plain_banner(monkeypatch):
    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(banners, "_draw", broken)
    assert banners.labelled(HEADER, "Viajes Sol", "es") == HEADER


def _approved_email(conn, s, owner, amira, cid, contact):
    assets_mod.register_from_manifest(conn, s, owner)
    aid = conn.execute("SELECT id FROM creative_assets WHERE slug='01-es-header-agencias'").fetchone()[0]
    assets_mod.set_status(conn, s, owner, aid, "approved")
    mid = drafting.draft_outreach(conn, s, amira, None, company_id=cid, contact_id=contact)
    messages.submit(conn, s, amira, mid)
    return mid


def test_the_sent_email_carries_the_labelled_banner(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = _approved_email(conn, s, owner, amira, cid, contact)
    boxes = Boxes(conn)
    assert messages.approve_and_send(conn, s, owner, mid, provider_for=boxes)["status"] == "sent"
    [email] = boxes.boxes[amira.id].sent
    [(cid_, path)] = email.inline_images
    assert path != HEADER and differs_only_beside_the_logo(HEADER, path)


def test_label_can_be_switched_off(conn, s, team):
    owner, amira = team
    off = s.model_copy(update={"banner_company_name": False})
    cid, contact = company(conn, off, owner)
    mid = _approved_email(conn, off, owner, amira, cid, contact)
    boxes = Boxes(conn)
    messages.approve_and_send(conn, off, owner, mid, provider_for=boxes)
    [email] = boxes.boxes[amira.id].sent
    assert email.inline_images[0][1] == HEADER


# ----------------------------------------------------------------- which banners an email gets

def test_a_dubai_hotel_gets_the_english_header_and_a_dubai_banner(conn, s, team):
    owner, _ = team
    assets_mod.register_from_manifest(conn, s, owner)
    ids = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM creative_assets")}
    for slug in ("18-en-header-partners", "19-en-dubai-desert", "20-en-egypt", "09-all-destinations"):
        assets_mod.set_status(conn, s, owner, ids[slug], "approved")
    cid, _ = company(conn, s, owner, "Desert Palm Hotel", "https://desertpalm.ae", "AE", "en",
                     ctype="hotel_resort", email="sales@desertpalm.ae")
    comp = dict(conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone())
    comp["destinations_of_interest"] = []
    assert drafting.suggest_assets(conn, comp, "en") == [ids["18-en-header-partners"], ids["19-en-dubai-desert"]]
    comp.update(company_type_code="travel_agency", market_code="IT", destinations_of_interest=["egypt"])
    assert drafting.suggest_assets(conn, comp, "en") == [ids["18-en-header-partners"], ids["20-en-egypt"]]


def test_brazil_gets_the_portuguese_banners(conn, s, team):
    owner, _ = team
    assets_mod.register_from_manifest(conn, s, owner)
    ids = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM creative_assets")}
    for slug in ("11-pt-header-agencias", "14-pt-marrocos", "05-es-marruecos"):
        assets_mod.set_status(conn, s, owner, ids[slug], "approved")
    comp = {"destinations_of_interest": ["morocco"], "company_type_code": "travel_agency", "market_code": "BR"}
    assert drafting.suggest_assets(conn, comp, "pt") == [ids["11-pt-header-agencias"], ids["14-pt-marrocos"]]


# ----------------------------------------------------------------- the set itself

def test_the_banner_set():
    assets = {a["slug"]: a for a in MANIFEST["assets"]}
    assert len(assets) == 22
    for a in assets.values():
        f = PROJECT_ROOT / a["file"]
        assert f.exists() and Image.open(f).size == (a["width"], a["height"]), a["slug"]
    by_lang = {}
    for a in assets.values():
        by_lang.setdefault(a["language"], set()).add(a["slug"].split("-", 1)[1].split("-")[0])
    # Every outreach language has a master header.
    assert all(any(drafting.is_master_header({"slug": s_}) for s_ in assets if assets[s_]["language"] == lang)
               for lang in ("es", "it", "en", "pt"))
    assert {a["market"] for a in assets.values() if a["language"] == "pt"} == {"BR"}
    # Qatar is a desert safari only: no Doha in the headers or the grid any more.
    for slug in ("01-es-header-agencias", "02-it-header-agenzie", "09-all-destinations", "11-pt-header-agencias",
                 "18-en-header-partners"):
        assert "Doha" not in assets[slug]["alt"] and "qatar" not in assets[slug]["regions"] or slug == "09-all-destinations"
    assert "desert safari in Qatar" in assets["09-all-destinations"]["alt"]
    assert banners.FONT.exists() and all(len(a["partner_area"]) == 4 for a in assets.values())
    assert (PROJECT_ROOT / "assets" / "fonts" / "OFL.txt").exists()


# ----------------------------------------------------------------- emails already in Gmail Drafts

from app import live_prep  # noqa: E402
from tests.test_auto_gmail_draft import approve_es_header, submitted  # noqa: E402


@pytest.fixture
def live(s):
    return s.model_copy(update={"outbound_mode": "live"})


def _in_gmail(conn, live, owner, amira, boxes, n=1):
    approve_es_header(conn, live, owner)
    mids = []
    for i in range(n):
        cid, contact = company(conn, live, owner, f"Viajes Sol {i}", f"https://viajessol{i}.es",
                               email=f"info@viajessol{i}.es")
        mid = submitted(conn, live, amira, cid, contact)
        messages.approve_and_place_draft(conn, live, owner, mid, provider_for=boxes)
        mids.append(mid)
    return mids


def test_replace_swaps_each_draft_for_one_with_todays_banner(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    [mid] = _in_gmail(conn, live, owner, amira, boxes)
    old = messages.get(conn, mid)
    box = boxes.boxes[amira.id]
    old_draft = box.drafts[old["gmail_draft_id"]]
    r = live_prep.replace_gmail_drafts(conn, live, owner, boxes)
    assert [x["id"] for x in r["replaced"]] == [mid] and not r["skipped"]
    new = messages.get(conn, mid)
    assert old["gmail_draft_id"] not in box.drafts and list(box.drafts) == [new["gmail_draft_id"]]
    assert new["gmail_draft_id"] != old["gmail_draft_id"] and new["gmail_owner_user_id"] == amira.id
    assert (new["status"], new["approved_by"], new["body"], new["subject"]) == \
        ("approved", old["approved_by"], old["body"], old["subject"])          # text and approval unchanged
    draft = box.drafts[new["gmail_draft_id"]]
    assert draft.to == old_draft.to == "info@viajessol0.es"
    assert differs_only_beside_the_logo(HEADER, draft.inline_images[0][1])            # the partner's name is on it
    assert not box.sent                                                         # nothing was sent


def test_a_draft_already_sent_from_gmail_is_left_alone(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    [mid] = _in_gmail(conn, live, owner, amira, boxes)
    box = boxes.boxes[amira.id]
    box.send_draft(messages.get(conn, mid)["gmail_draft_id"])                   # Amira sent it in Gmail
    r = live_prep.replace_gmail_drafts(conn, live, owner, boxes)
    assert not r["replaced"] and "already sent from Gmail" in r["skipped"][0]["reason"]
    assert len(box.sent) == 1 and not box.drafts                                # no second copy


def test_nothing_is_touched_while_a_banner_waits_for_approval(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    [mid] = _in_gmail(conn, live, owner, amira, boxes)
    draft_id = messages.get(conn, mid)["gmail_draft_id"]
    aid = conn.execute("SELECT id FROM creative_assets WHERE slug='01-es-header-agencias'").fetchone()[0]
    assets_mod.set_status(conn, live, owner, aid, "draft")                       # e.g. the new header, unapproved
    r = live_prep.replace_gmail_drafts(conn, live, owner, boxes)
    assert not r["replaced"] and "waiting for approval" in r["skipped"][0]["reason"]
    assert draft_id in boxes.boxes[amira.id].drafts and messages.get(conn, mid)["gmail_draft_id"] == draft_id


def test_an_unreachable_gmail_leaves_the_old_draft(conn, live, team):
    owner, amira = team
    boxes = Boxes(conn)
    [mid] = _in_gmail(conn, live, owner, amira, boxes)
    draft_id = messages.get(conn, mid)["gmail_draft_id"]
    boxes.broken.add(amira.id)
    r = live_prep.replace_gmail_drafts(conn, live, owner, boxes)
    assert "the old draft is untouched" in r["skipped"][0]["reason"]
    assert messages.get(conn, mid)["gmail_draft_id"] == draft_id


def test_replace_needs_live_mode_and_the_owner(conn, s, live, team):
    owner, amira = team
    with pytest.raises(ValueError, match="Test mode"):
        live_prep.replace_gmail_drafts(conn, s, owner, Boxes(conn))
    from app.rbac import PermissionDenied
    with pytest.raises(PermissionDenied):
        live_prep.replace_gmail_drafts(conn, live, amira, Boxes(conn))
