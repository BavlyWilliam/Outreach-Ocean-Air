"""A company gets one first contact, even when two drafts for it are written at the same time.

Before this rule only a *sent* first contact blocked another, so two drafts for one
company could both be submitted, approved and placed in the seller's Gmail Drafts."""
import pytest

from app import messages
from tests.test_auto_gmail_draft import Boxes
from tests.test_platform import company, s, spanish_draft, team  # noqa: F401 (fixtures)


def codes(conn, mid):
    return {c["code"] for c in messages.refresh_checks(conn, mid) if c["severity"] == "error"}


def test_second_draft_cannot_be_submitted_while_the_first_is_under_way(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    first = spanish_draft(conn, s, amira, cid, contact)
    second = spanish_draft(conn, s, amira, cid, contact)       # two drafts may exist side by side
    assert "first_contact_under_way" not in codes(conn, second)
    messages.submit(conn, s, amira, first)
    with pytest.raises(messages.MessageError, match="Fix the failing checks"):
        messages.submit(conn, s, amira, second)
    assert "first_contact_under_way" in codes(conn, second)
    msg = next(c["message"] for c in messages.refresh_checks(conn, second) if c["code"] == "first_contact_under_way")
    assert f"#{first}" in msg and "waiting for approval" in msg
    # Still blocked once the first is approved ...
    messages.approve(conn, s, owner, first)
    assert "first_contact_under_way" in codes(conn, second)
    # ... and free again once the first is cancelled.
    messages.cancel(conn, s, owner, first)
    messages.submit(conn, s, amira, second)
    assert messages.get(conn, second)["status"] == "submitted"


def test_a_sent_back_or_rejected_first_does_not_block(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    first = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, first)
    messages.request_changes(conn, s, owner, first, "Shorter, please")
    second = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, second)
    with pytest.raises(messages.MessageError, match="Fix the failing checks"):
        messages.submit(conn, s, amira, first)                 # now the first one waits
    messages.reject(conn, s, owner, second, "Wrong tone")
    messages.submit(conn, s, amira, first)


def test_other_companies_are_not_affected(conn, s, team):
    owner, amira = team
    a, ca = company(conn, s, owner)
    b, cb = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    ma, mb = spanish_draft(conn, s, amira, a, ca), spanish_draft(conn, s, amira, b, cb)
    messages.submit(conn, s, amira, ma)
    messages.submit(conn, s, amira, mb)
    assert messages.get(conn, mb)["status"] == "submitted"


def test_two_submitted_before_the_rule_the_first_approval_wins(conn, s, team, monkeypatch):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    first, second = spanish_draft(conn, s, amira, cid, contact), spanish_draft(conn, s, amira, cid, contact)
    with monkeypatch.context() as mp:                          # how the data looked before this rule
        mp.setattr(messages, "first_contact_clash", lambda *a, **k: None)
        messages.submit(conn, s, amira, first)
        messages.submit(conn, s, amira, second)
    boxes = Boxes(conn)
    assert messages.approve_and_place_draft(conn, s, owner, first, provider_for=boxes)["status"] == "created"
    with pytest.raises(messages.MessageError, match="is approved"):
        messages.approve_and_place_draft(conn, s, owner, second, provider_for=boxes)
    assert messages.get(conn, second)["status"] == "submitted"
    assert len(boxes.boxes[amira.id].drafts) == 1


def test_two_approved_before_the_rule_only_one_reaches_gmail(conn, s, team, monkeypatch):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    first, second = spanish_draft(conn, s, amira, cid, contact), spanish_draft(conn, s, amira, cid, contact)
    off = s.model_copy(update={"auto_gmail_draft_on_approve": False})
    with monkeypatch.context() as mp:
        mp.setattr(messages, "first_contact_clash", lambda *a, **k: None)
        for mid in (first, second):
            messages.submit(conn, s, amira, mid)
            messages.approve_and_place_draft(conn, off, owner, mid, provider_for=Boxes(conn))
    boxes = Boxes(conn)
    assert messages.auto_gmail_draft(conn, s, owner, first, boxes)["status"] == "created"
    r = messages.auto_gmail_draft(conn, s, owner, second, boxes)
    assert r["status"] == "failed" and "already in Gmail Drafts" in r["message"]
    with pytest.raises(messages.MessageError, match="already in Gmail Drafts"):
        messages.create_gmail_draft(conn, s, amira, second, boxes(amira.id))
    assert len(boxes.boxes[amira.id].drafts) == 1
