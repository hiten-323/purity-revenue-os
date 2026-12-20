"""7 Dec 2026 (Hiten t875u): a recorded WhatsApp consent sends the Klaviyo event NOW,
not on the next cron tick; every safety gate stays. No network, no live DB."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.services import auto_send, klaviyo_sync as ks, whatsapp_drafts as wd, whatsapp_instant as wi
from app.services import whatsapp_pacer as pacer

LEAD_ID = 9301
REAL_EVALUATE = auto_send.evaluate_whatsapp      # captured before any fixture patches it


class FakeDB:
    def __init__(self):
        self.lead = SimpleNamespace(id=LEAD_ID, consent_phone="+919876543210")
    def expire_all(self): pass
    def close(self): pass
    def query(self, *a):
        outer = self
        class Q:
            def filter(self, *x): return self
            def first(self): return outer.lead
        return Q()


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WA_INSTANT_TEST", "1")           # enabled() is off under pytest otherwise
    monkeypatch.delenv("WA_INSTANT_SEND", raising=False)
    monkeypatch.setattr(wd, "STORE", tmp_path / "drafts.json")
    monkeypatch.setattr(pacer, "LOCK", str(tmp_path / "wa.lock"))
    import app.database.database as dbm
    monkeypatch.setattr(dbm, "SessionLocal", lambda: FakeDB())
    monkeypatch.setattr(pacer, "in_hours", lambda now=None: True)
    monkeypatch.setattr(pacer, "eligible", lambda db, lead: (True, "eligible"))
    monkeypatch.setattr(pacer, "slot_free", lambda db, now=None: (True, "slot free"))
    sent = []

    def fake_eval(db, dry_run=True, only_source=None, only_ids=None):
        rep = {"approved": [], "would_approve": [], "blocked": []}
        for did, v in wd.all_drafts().items():
            if v["status"] != "PENDING" or (only_ids is not None and did not in only_ids):
                continue
            wd.approve(did, "test")
            rep["approved"].append(did)
        return rep

    def fake_send(db, did, draft, lead):
        sent.append(did)
        wd.mark_sent(str(did), "pb-wa-%s-%s" % (lead.id, did))
        return SimpleNamespace(status="queued_to_klaviyo", reason="ok", message_id="pb-wa-%s-%s" % (lead.id, did))

    monkeypatch.setattr(auto_send, "evaluate_whatsapp", fake_eval)
    monkeypatch.setattr(wi, "send_approved_draft", fake_send)
    return sent


def _draft():
    return wd.create(LEAD_ID, "pb_b2b_fullrange_hinglish", {"followup_type": "first", "source": wi.OPTIN_SOURCE})


def test_consent_draft_is_sent_immediately_once(env):
    did = _draft()
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert out["sent"] and env == [did]
    assert wd.all_drafts()[did]["status"] == "SENT"
    # a second trigger (duplicate consent callback, tick, retry) never sends the intro twice
    again = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert not again["sent"] and env == [did]


def test_outside_window_waits_for_the_tick(env, monkeypatch):
    did = _draft()
    monkeypatch.setattr(pacer, "in_hours", lambda now=None: False)
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert not out["sent"] and "outside" in out["reason"] and env == []
    assert wd.all_drafts()[did]["status"] == "PENDING"      # the tick sends it at 09:30 next working day


def test_gates_still_block(env, monkeypatch):
    _draft()
    def blocked(db, dry_run=True, only_source=None, only_ids=None):
        return {"approved": [], "would_approve": [], "blocked": [(d, "opted out / suppressed") for d in wd.all_drafts()]}
    monkeypatch.setattr(auto_send, "evaluate_whatsapp", blocked)
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert not out["sent"] and "opted out" in out["reason"] and env == []


def test_eligibility_rechecked_under_the_lock(env, monkeypatch):
    _draft()
    monkeypatch.setattr(pacer, "eligible", lambda db, lead: (False, "messaged in the last 2.8 days"))
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert not out["sent"] and env == [] and "messaged" in out["reason"]


def test_short_gap_is_waited_out_not_deferred(env, monkeypatch):
    _draft()
    answers = [(False, "waiting random gap (0 min)"), (False, "waiting random gap (0 min)"), (True, "slot free")]
    monkeypatch.setattr(pacer, "slot_free", lambda db, now=None: answers.pop(0))
    slept = []
    out = wi.dispatch_for_lead(LEAD_ID, sleep=slept.append)
    assert out["sent"] and len(slept) == 2


def test_hourly_cap_is_not_bypassed(env, monkeypatch):
    _draft()
    monkeypatch.setattr(pacer, "slot_free", lambda db, now=None: (False, "hourly cap 6 reached"))
    slept = []
    out = wi.dispatch_for_lead(LEAD_ID, sleep=slept.append)
    assert not out["sent"] and "hourly cap" in out["reason"] and slept == [] and env == []


def test_busy_lock_waits_then_gives_up(env):
    did = _draft()
    with pacer.OneAtATime():
        out = wi.dispatch_for_lead(LEAD_ID, max_wait=0, sleep=lambda s: None)
    assert not out["sent"] and "in progress" in out["reason"] and env == []
    assert wd.all_drafts()[did]["status"] == "APPROVED"      # left for the safety-net tick


def test_uncommitted_consent_is_retried_then_sent(env, monkeypatch):
    did = _draft()
    calls = {"n": 0}
    def flaky(db, dry_run=True, only_source=None, only_ids=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"approved": [], "would_approve": [], "blocked": [(did, "no opt-in on record (consent_status=UNKNOWN)")]}
        wd.approve(did, "test")
        return {"approved": [did], "would_approve": [], "blocked": []}
    monkeypatch.setattr(auto_send, "evaluate_whatsapp", flaky)
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert out["sent"] and calls["n"] == 2


def test_kill_switch(env, monkeypatch):
    _draft()
    monkeypatch.setenv("WA_INSTANT_SEND", "0")
    out = wi.dispatch_for_lead(LEAD_ID, sleep=lambda s: None)
    assert not out["sent"] and "off" in out["reason"] and env == []
    assert pacer._gap_for(datetime(2026, 12, 7, 15, 0)) >= 300      # old random 5-15 min gap is back


def test_gap_is_short_and_fixed_when_instant(env):
    assert pacer._gap_for(datetime(2026, 12, 7, 15, 0)) == 45
    assert pacer._gap_for(datetime(2026, 12, 7, 15, 7)) == 45


def test_evaluate_whatsapp_only_ids_leaves_other_drafts(monkeypatch):
    a = wd.create(1, "pb_b2b_fullrange_hinglish", {"followup_type": "first", "source": wi.OPTIN_SOURCE})
    b = wd.create(2, "pb_b2b_fullrange_hinglish", {"followup_type": "first", "source": wi.OPTIN_SOURCE})
    monkeypatch.setattr(auto_send, "in_window", lambda now=None: False)

    class DB:
        def query(s, *x): raise AssertionError("outside the window: no lookup")
    rep = REAL_EVALUATE(DB(), dry_run=False, only_source=wi.OPTIN_SOURCE, only_ids={a})
    assert [d for d, _ in rep["blocked"]] == [a]                    # b never looked at


def test_sync_and_follow_dispatches_after_the_draft(monkeypatch):
    calls = []
    monkeypatch.setattr(ks, "sync_lead", lambda lead, **kw: {"ok": True, "profile_id": "P1"})
    monkeypatch.setattr(ks, "ensure_consent_applied", lambda *a, **kw: {"verified": True})
    monkeypatch.setattr(ks, "queue_first_whatsapp", lambda lead: {"lead_id": "9301", "draft_id": "abc"})
    monkeypatch.setattr(wi, "dispatch_for_lead", lambda lid, **kw: calls.append(lid) or {"sent": True})
    res = ks.sync_and_follow({"id": 9301, "consent_source": "AI_CALL_WHATSAPP_REQUEST"}, sleep=lambda s: None)
    assert calls == [9301] and res["instant"]["sent"]


def test_sync_and_follow_does_not_dispatch_unverified_consent(monkeypatch):
    calls = []
    monkeypatch.setattr(ks, "sync_lead", lambda lead, **kw: {"ok": True, "profile_id": "P1"})
    monkeypatch.setattr(ks, "ensure_consent_applied", lambda *a, **kw: {"verified": False})
    monkeypatch.setattr(wi, "dispatch_for_lead", lambda lid, **kw: calls.append(lid))
    ks.sync_and_follow({"id": 9301}, sleep=lambda s: None)
    assert calls == []
