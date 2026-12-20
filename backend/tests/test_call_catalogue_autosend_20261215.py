"""15 Dec 2026 (Hiten pt441u): the catalogue goes on WhatsApp after EVERY AI call that asks
for it, one per (lead, call), every gate kept. No network, no live DB, no sends."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from app.services import auto_send, call_catalogue_autosend as cca, whatsapp_drafts as wd

LEAD_ID = 9415


class FakeDB:
    def __init__(self, lead, unbound=()):
        self.lead, self.unbound, self.added = lead, list(unbound), []
    def query(self, *cols):
        outer = self
        class Q:
            def filter(self, *x): return self
            def first(self): return outer.lead
            def all(self): return [(p,) for p in outer.unbound]
        return Q()
    def add(self, row): self.added.append(row)
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass
    def expire_all(self): pass


def _lead(**kw):
    base = dict(id=LEAD_ID, company="Test Kirana", contact_name="", city="X", segment="", division="",
                email="", phone="+919876500001", whatsapp_number="+919876500001",
                consent_phone="+919876500001", whatsapp_verified=True, do_not_call=False,
                consent_status="EXPLICIT", consent_source="AI_CALL_WHATSAPP_REQUEST", consent_timestamp=None)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("WA_CALL_CATALOGUE_TEST", "1")
    monkeypatch.delenv("WA_CALL_CATALOGUE_AUTOSEND", raising=False)
    monkeypatch.setattr(wd, "STORE", tmp_path / "drafts.json")
    calls = []
    def fake_dispatch(lead_id):
        calls.append(lead_id)
        return {"sent": True, "status": "queued_to_klaviyo", "reason": "ok", "unique_id": "u-%s" % lead_id}
    return SimpleNamespace(calls=calls, dispatch=fake_dispatch)


def _sent_first(call_ref="ppp-call-1"):
    did = wd.create(LEAD_ID, "pb_b2b_fullrange_hinglish",
                    {"followup_type": "first", "source": cca.OPTIN_SOURCE, "call_ref": call_ref})
    wd.mark_sent(did, "pb-wa-x")
    return did


def _run(env, db, call_ref):
    return cca.run(LEAD_ID, call_ref, settle=0, dispatch=env.dispatch, session_factory=lambda: db)


def _for_call(call_ref):
    return [k for k, v in wd.all_drafts().items() if (v.get("params") or {}).get("call_ref") == call_ref]


# ---- trigger conditions
def test_first_request_is_left_to_the_existing_klaviyo_path(env):
    out = _run(env, FakeDB(_lead()), "ppp-call-1")
    assert not out["queued"] and "klaviyo_sync" in out["reason"] and env.calls == []
    assert wd.all_drafts() == {}


def test_repeat_request_on_a_later_call_queues_and_sends_once(env):
    _sent_first("ppp-call-1")
    db = FakeDB(_lead())
    out = _run(env, db, "ppp-call-2")
    assert out["queued"] and out["sent"] and env.calls == [LEAD_ID]
    [did] = _for_call("ppp-call-2")
    d = wd.all_drafts()[did]
    assert d["params"]["followup_type"] == cca.FOLLOWUP_TYPE and d["params"]["source"] == cca.OPTIN_SOURCE
    assert d["template_key"] == "pb_b2b_fullrange_hinglish"          # existing approved template, no new copy
    assert [e.event_type for e in db.added] == [cca.EVENT]
    assert db.added[0].payload["result"] == "QUEUED_TO_KLAVIYO" and db.added[0].payload["call_ref"] == "ppp-call-2"


# ---- idempotency
def test_same_call_twice_never_makes_a_second_draft_or_send(env):
    _sent_first("ppp-call-1")
    _run(env, FakeDB(_lead()), "ppp-call-2")
    again = _run(env, FakeDB(_lead()), "ppp-call-2")
    assert not again["queued"] and "already exists for this call" in again["reason"]
    assert env.calls == [LEAD_ID] and len(_for_call("ppp-call-2")) == 1


def test_the_first_calls_own_draft_counts_for_that_call(env):
    _sent_first("ppp-call-1")
    out = _run(env, FakeDB(_lead()), "ppp-call-1")
    assert not out["queued"] and env.calls == []


def test_a_held_draft_is_not_duplicated_by_a_newer_call(env):
    _sent_first("ppp-call-1")
    env_dispatch_held = lambda lid: {"sent": False, "reason": "one marketing WhatsApp per 7 days"}
    db = FakeDB(_lead())
    out = cca.run(LEAD_ID, "ppp-call-2", settle=0, dispatch=env_dispatch_held, session_factory=lambda: db)
    assert out["queued"] and not out["sent"] and db.added[0].payload["result"] == "HELD"
    out3 = _run(env, FakeDB(_lead()), "ppp-call-3")
    assert not out3["queued"] and "already PENDING" in out3["reason"] and env.calls == []


def test_concurrent_retries_for_one_call_make_one_draft(env):
    _sent_first("ppp-call-1")
    res = []
    ts = [threading.Thread(target=lambda: res.append(_run(env, FakeDB(_lead()), "ppp-call-9"))) for _ in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(_for_call("ppp-call-9")) == 1 and sum(r["queued"] for r in res) == 1


def test_no_call_ref_means_no_send(env):
    _sent_first()
    out = _run(env, FakeDB(_lead()), "")
    assert not out["queued"] and "idempotency" in out["reason"]


# ---- suppression / consent
@pytest.mark.parametrize("kw,why", [
    ({"do_not_call": True}, "do_not_call"),
    ({"whatsapp_verified": False}, "not on WhatsApp"),
    ({"consent_status": "REVOKED"}, "EXPLICIT"),
    ({"consent_status": "NO_OBJECTION"}, "EXPLICIT"),
    ({"consent_phone": "+918591977190"}, "never-message"),
])
def test_suppressed_or_unconsented_leads_get_nothing(env, kw, why):
    _sent_first()
    db = FakeDB(_lead(**kw))
    out = _run(env, db, "ppp-call-2")
    assert not out["queued"] and why in out["reason"] and env.calls == []
    assert _for_call("ppp-call-2") == [] and db.added[0].payload["result"] == "NOT_QUEUED"


def test_unbound_ask_on_this_call_gets_nothing(env):
    _sent_first()
    db = FakeDB(_lead(), unbound=[{"call_ref": "ppp-call-2", "note": "landline"}])
    out = _run(env, db, "ppp-call-2")
    assert not out["queued"] and "UNBOUND" in out["reason"] and env.calls == []


def test_kill_switch(env, monkeypatch):
    _sent_first()
    monkeypatch.setenv("WA_CALL_CATALOGUE_AUTOSEND", "0")
    out = _run(env, FakeDB(_lead()), "ppp-call-2")
    assert not out["queued"] and env.calls == []


def test_off_under_pytest_without_the_test_flag(env, monkeypatch):
    monkeypatch.delenv("WA_CALL_CATALOGUE_TEST")
    assert not cca.enabled()
    started = []
    monkeypatch.setattr(cca.threading, "Thread", lambda *a, **k: started.append(1))
    cca.schedule(_lead(), call_ref="ppp-call-2")
    assert started == []


# ---- auto-approval gate: the new type is approvable, every other gate still applies
def _eval_env(monkeypatch, eligible=(True, "eligible")):
    monkeypatch.setattr(auto_send, "in_window", lambda *a, **k: True)
    monkeypatch.setattr(auto_send, "enabled", lambda: True)
    monkeypatch.setattr(auto_send, "hold_ids", lambda: set())
    monkeypatch.setattr(auto_send, "wa_templates", lambda: {"pb_b2b_fullrange_hinglish"})
    from app.services import whatsapp_pacer
    monkeypatch.setattr(whatsapp_pacer, "eligible", lambda db, lead: eligible)


def test_evaluate_approves_the_call_catalogue_type(env, monkeypatch):
    _eval_env(monkeypatch)
    did = wd.create(LEAD_ID, "pb_b2b_fullrange_hinglish",
                    {"followup_type": cca.FOLLOWUP_TYPE, "source": cca.OPTIN_SOURCE, "flags": [], "call_ref": "c2"})
    rep = auto_send.evaluate_whatsapp(FakeDB(_lead()), dry_run=False, only_source=cca.OPTIN_SOURCE, only_ids={did})
    assert rep["approved"] == [did]


def test_evaluate_still_blocks_on_eligibility_and_nudges(env, monkeypatch):
    _eval_env(monkeypatch, eligible=(False, "one marketing WhatsApp per 7 days"))
    did = wd.create(LEAD_ID, "pb_b2b_fullrange_hinglish",
                    {"followup_type": cca.FOLLOWUP_TYPE, "source": cca.OPTIN_SOURCE, "flags": [], "call_ref": "c2"})
    rep = auto_send.evaluate_whatsapp(FakeDB(_lead()), dry_run=False, only_source=cca.OPTIN_SOURCE, only_ids={did})
    assert rep["approved"] == [] and rep["blocked"] == [(did, "one marketing WhatsApp per 7 days")]
    wd.reject(did)
    _eval_env(monkeypatch)
    nud = wd.create(LEAD_ID, "pb_b2b_fullrange_hinglish",
                    {"followup_type": "nudge", "source": cca.OPTIN_SOURCE, "flags": []})
    rep = auto_send.evaluate_whatsapp(FakeDB(_lead()), dry_run=False, only_source=cca.OPTIN_SOURCE, only_ids={nud})
    assert rep["approved"] == [] and "nudges stay with Hiten" in rep["blocked"][0][1]


# ---- wiring: the hook sits in the bound-consent WHATSAPP_OPT_IN branch
def test_pipeline_schedules_after_bound_whatsapp_opt_in():
    import inspect
    from app.services import founder_call_pipeline as fcp
    src = inspect.getsource(fcp.record_ai_outcome)
    i_branch = src.index('elif key == "WHATSAPP_OPT_IN":')
    i_klav = src.index("klaviyo_sync.schedule(", i_branch)
    i_hook = src.index("call_catalogue_autosend.schedule(", i_branch)
    i_end = src.index("if target == AI_OPTED_OUT:", i_branch)
    assert i_branch < i_klav < i_hook < i_end
