"""17 Dec 2026 (Hiten 2:09 PM IST, pt447u): first-touch PB intro emails skip the founder
approve-first step; follow-ups and anything not provably first-touch keep it."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, EmailDraft, WorkflowEvent
from app.services import auto_send as a
from app.services import first_touch_intro as fti
from conftest import memory_engine

GOOD_BODY = ("Hi,\n\nPurica, Purista and Bold are pure coffee with no chicory. "
             "Ultra Blend is our coffee-chicory blend.\n\nWould a short call help?")


@pytest.fixture
def db(tmp_path, monkeypatch):
    from app.services import whatsapp_drafts
    monkeypatch.setattr(whatsapp_drafts, "STORE", tmp_path / "wa.json")
    monkeypatch.setenv("EMAIL_DAILY_STATE_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setenv("EMAIL_DAILY_CAP", "15")
    data = tmp_path / "data"
    data.mkdir()
    (data / "box_email_sends.jsonl").write_text("")
    (data / "server_email_sends.jsonl").write_text("")
    monkeypatch.setenv("SERVER_BACKEND_ROOT", str(tmp_path))
    monkeypatch.delenv("FIRST_TOUCH_INTRO_NO_APPROVAL", raising=False)
    monkeypatch.delenv("FIRST_TOUCH_BOX_LEDGER", raising=False)
    monkeypatch.delenv("FIRST_TOUCH_SERVER_LEDGER", raising=False)
    q = tmp_path / "approve_queue.jsonl"
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_PATH", str(q))
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    s._tmp = tmp_path  # for tests
    yield s
    s.close()
    eng.dispose()


def _lead_draft(db, email="owner@sharma.example", fut="intro", status="DRAFT", body=GOOD_BODY, **kw):
    kw.setdefault("email_trust", "TRUSTED")
    kw.setdefault("email_confidence", 80)
    l = B2BLead(company="Store " + email, email=email, phone="9855593323", **kw)
    db.add(l); db.commit()
    d = EmailDraft(lead_id=l.id, subject="Direct factory pricing: Purity Beans instant coffee",
                   body=body, status=status, recipient=l.email, follow_up_type=fut)
    db.add(d); db.commit()
    return l, d


def _pass(monkeypatch):
    monkeypatch.setattr(a, "lead_check", lambda db, lead, recipient="", decision=True: (True, "ok"))
    monkeypatch.setattr(a, "in_window", lambda now=None: True)
    monkeypatch.setattr(a, "room", lambda db: 10)
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")


def _queue_ids(db):
    q = db._tmp / "approve_queue.jsonl"
    if not q.exists():
        return []
    return [json.loads(x).get("draft_id") for x in q.read_text().splitlines() if x.strip()]


def test_flag_default_off(db, monkeypatch):
    assert fti.enabled() is False
    ff = db._tmp / "flags.env"
    ff.write_text("SERVER_APPROVE_QUEUE=1\nFIRST_TOUCH_INTRO_NO_APPROVAL=1\n")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_FLAGS", str(ff))
    assert fti.enabled() is True
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "0")
    assert fti.enabled() is False


def test_flag_off_intro_still_queued(db, monkeypatch):
    _pass(monkeypatch)
    l, d = _lead_draft(db)
    rep = a.evaluate_email(db, dry_run=False)
    db.refresh(d)
    assert d.status == "DRAFT" and rep["approved"] == []
    assert d.id in _queue_ids(db)


def test_flag_on_first_touch_intro_auto_approved(db, monkeypatch):
    _pass(monkeypatch)
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db, fut="introduction")
    rep = a.evaluate_email(db, dry_run=False)
    db.refresh(d)
    assert d.status == "AUTO_APPROVED" and d.status != "FOUNDER_APPROVED"
    assert rep["approved"] == [d.id] and rep.get("first_touch_intro_auto") == [d.id]
    assert d.id not in _queue_ids(db)
    ev = db.query(WorkflowEvent).filter(WorkflowEvent.event_type == "OUTREACH_APPROVED").one()
    assert ev.actor == "AUTO_SEND"





def test_flag_on_followups_still_queued(db, monkeypatch):
    _pass(monkeypatch)
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    ids = []
    for i, fut in enumerate(("nudge", "proof", "ask", "breakup", "warm_followup")):
        l, d = _lead_draft(db, email=f"f{i}@shop{i}.example", fut=fut)
        ids.append(d.id)
    a.evaluate_email(db, dry_run=False)
    for did in ids:
        assert db.get(EmailDraft, did).status == "DRAFT"
        assert did in _queue_ids(db)


def test_flag_on_intro_after_prior_send_still_queued(db, monkeypatch):
    _pass(monkeypatch)
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db)
    db.add(WorkflowEvent(lead_id=l.id, event_type="EMAIL_SENT", actor="QUEUE_DRAIN", channel="email",
                         payload={"to": l.email, "message_id": "<m1@test>"}, occurred_at=datetime(2026, 10, 5)))
    db.commit()
    a.evaluate_email(db, dry_run=False)
    db.refresh(d)
    assert d.status == "DRAFT" and d.id in _queue_ids(db)
    assert fti.first_touch_intro(db, l, d)[0] is False


def test_flag_on_intro_address_emailed_by_box_still_queued(db, monkeypatch):
    _pass(monkeypatch)
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db, email="support@gifttology.example")
    h = hashlib.sha1(l.email.encode()).hexdigest()
    (db._tmp / "data" / "box_email_sends.jsonl").write_text(json.dumps({"bot": "B-B OUTREACH", "rcpt_sha1": h}) + "\n")
    a.evaluate_email(db, dry_run=False)
    db.refresh(d)
    assert d.status == "DRAFT" and d.id in _queue_ids(db)


def test_unproven_prior_send_still_counts_as_contacted(db, monkeypatch):
    l, d = _lead_draft(db)
    db.add(WorkflowEvent(lead_id=l.id, event_type="EMAIL_SENT", actor="X", channel="email",
                         payload={"to": l.email}, occurred_at=datetime(2026, 10, 5)))
    db.commit()
    assert fti.first_touch_intro(db, l, d)[0] is False


def test_prior_sent_draft_counts(db, monkeypatch):
    l, d = _lead_draft(db)
    db.add(EmailDraft(lead_id=l.id, subject="s", body="b", status="SENT", follow_up_type="intro"))
    db.commit()
    assert fti.first_touch_intro(db, l, d)[0] is False


def test_missing_box_ledger_fails_closed(db, monkeypatch):
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db)
    (db._tmp / "data" / "box_email_sends.jsonl").unlink()
    ok, why = fti.first_touch_intro(db, l, d)
    assert ok is False and "unavailable" in why


def test_warm_lead_not_first_touch(db, monkeypatch):
    l, d = _lead_draft(db)
    l.status = "REPLIED"; db.commit()
    assert fti.first_touch_intro(db, l, d)[0] is False


def test_send_time_first_touch_intro_skips_queue_but_keeps_lead_gates(db, monkeypatch):
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db)
    d.status = "AUTO_APPROVED"; db.commit()
    monkeypatch.setattr(a, "content_check", lambda s, b: ("OK", ""))
    monkeypatch.setattr(a, "lead_check", lambda db, lead, recipient="", decision=True: (True, "ok"))
    ok, why = a.send_time_check(db, l, d)
    assert ok is True, why
    # a lead gate failure still blocks
    monkeypatch.setattr(a, "lead_check", lambda db, lead, recipient="", decision=True: (False, "bounce/suppression: x"))
    ok, why = a.send_time_check(db, l, d)
    assert ok is False and "suppression" in why
    # bad copy still blocks
    monkeypatch.setattr(a, "content_check", lambda s, b: ("BLOCK", "samples"))
    ok, why = a.send_time_check(db, l, d)
    assert ok is False and "content" in why


def test_send_time_followup_still_needs_approval(db, monkeypatch):
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db, fut="nudge")
    monkeypatch.setattr(a, "content_check", lambda s, b: ("OK", ""))
    monkeypatch.setattr(a, "lead_check", lambda db, lead, recipient="", decision=True: (True, "ok"))
    ok, why = a.send_time_check(db, l, d)
    assert ok is False and "approval" in why


def test_bad_copy_intro_never_auto_approved(db, monkeypatch):
    _pass(monkeypatch)
    monkeypatch.setenv("FIRST_TOUCH_INTRO_NO_APPROVAL", "1")
    l, d = _lead_draft(db, body="Hi, shall we send a sample?")
    rep = a.evaluate_email(db, dry_run=False)
    db.refresh(d)
    assert d.status == "DRAFT" and rep["approved"] == []
