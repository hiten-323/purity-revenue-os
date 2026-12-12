"""TA-13 PAUSE,FIX,RESUME (Hiten 23 Nov 2026 8:39 PM IST).
(a) phantom attempts: a call that was only QUEUED (sidecar pacing / overnight
    hold) is not an attempt; a call that rang counts on the day it rang.
(b) the worker queues no new AI call after AI_CALL_QUEUE_CUTOFF_IST (18:30).
(c) HoReCa needs_enrichment leads are written to a report file (phones masked).
Offline: in-memory DB, never dials."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import cold_retry_policy as P
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm) - IST


MON, TUE, WED = (2026, 11, 23), (2026, 11, 24), (2026, 11, 25)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("AI_CALL_COLD_RETRY_POLICY", "AI_CALL_DAY_GATE_FIRST_DIALS", "CALLBACK_OVERRIDES_CATEGORY_DAY",
              "AI_CALL_QUEUE_CUTOFF", "AI_CALL_QUEUE_CUTOFF_IST", "AI_CALL_QUEUE_CUTOFF_CALLBACKS_EXEMPT",
              "COLD_RETRY_ENRICHMENT_REPORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    from app.services.call_intelligence.models import ensure_for_session
    ensure_for_session(s)
    P.ensure_tables(s)
    s.commit()
    yield s
    s.close()
    eng.dispose()


def _mk(db, company, cat, phone="+919876500015", **kw):
    kw.setdefault("outreach_stage", "AI_NO_ANSWER")
    kw.setdefault("call_outcome_last", "NO_ANSWER")
    kw.setdefault("ai_call_count", 3)
    kw.setdefault("last_call_date", datetime(2026, 10, 23, 7, 52))
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat, **kw)
    db.add(l)
    db.commit()
    return l


def _row(db, lead, started, status="FINAL", outcome=None, answered=None, ended=None, term=None):
    from app.services.call_intelligence.models import CallResult
    db.add(CallResult(call_id="t-%s-%s-%s" % (lead.id, started.isoformat(), status), lead_id=lead.id, provider="test",
                      status=status, started_at=started, answered_at=answered, ended_at=ended,
                      outcome=outcome, termination_reason=term))
    db.commit()


# ── (a) phantom attempts ─────────────────────────────────────────────────────

def test_queued_only_call_is_not_an_attempt(db):
    """Lead 2266 shape: queued Mon 18:48 IST, held to Tue 09:30, never rang."""
    l = _mk(db, "Singla Agencies test", "distributor", outreach_stage="AI_CALL_ATTEMPTED",
            call_status="CALLING", last_call_date=utc(*MON, 18, 48), ai_call_count=4)
    _row(db, l, utc(*MON, 18, 48), status="OPEN")
    assert P.attempt_times(l, db) == []                       # neither the OPEN row nor last_call_date
    l.outreach_stage, l.call_status = "AI_NO_ANSWER", "NO_ANSWER"
    db.commit()
    assert P.no_answer_days(l, db, now=utc(*MON, 23)) == []   # Monday is not a no-answer category day


def test_cancelled_queue_row_never_counts(db):
    l = _mk(db, "Modern agency test", "distributor", last_call_date=datetime(2026, 10, 23, 8, 40))
    _row(db, l, utc(*MON, 18, 59), status="CANCELLED")
    assert [t for t, _ in P.attempt_times(l, db) if t >= utc(*MON, 0)] == []
    assert P.no_answer_days(l, db, now=utc(*MON, 23)) == []
    assert P.refusal(l, db, now=utc(2026, 11, 30, 10)) is None   # next Monday: dialled again


def test_rung_call_counts_on_the_day_it_rang_not_the_day_queued(db):
    """Queued Mon 18:59 IST, rang (no answer) Tue 09:31 -> a Tuesday attempt."""
    l = _mk(db, "Reliance test", "supermarket", last_call_date=utc(*TUE, 9, 31))
    _row(db, l, utc(*MON, 18, 59), outcome="NO_ANSWER", ended=utc(*TUE, 9, 31))
    times = P.attempt_times(l, db)
    assert len(times) == 1 and P.to_ist(times[0][0]).date() == datetime(*TUE).date()
    assert P.no_answer_days(l, db, now=utc(*TUE, 19, 30)) == [datetime(*TUE).date()]
    # Tuesday morning slot used -> afternoon still allowed, morning refused
    assert "morning" in P.refusal(l, db, now=utc(*TUE, 11))
    assert P.refusal(l, db, now=utc(*TUE, 13)) is None


def test_slot_follows_ring_time_not_queue_time(db):
    """Queued 12:20 (morning), rang 12:45 (afternoon) -> the afternoon slot is used."""
    l = _mk(db, "Hotel test", "hotel", last_call_date=utc(*WED, 12, 45))
    _row(db, l, utc(*WED, 12, 20), outcome="NO_ANSWER", ended=utc(*WED, 12, 45))
    assert P.refusal(l, db, now=utc(*WED, 12, 25)) is None        # morning slot still free
    assert "afternoon" in P.refusal(l, db, now=utc(*WED, 14))


def test_answered_time_wins(db):
    l = _mk(db, "Hotel test", "hotel", last_call_date=utc(*WED, 16, 2))
    _row(db, l, utc(*WED, 15, 10), outcome="CALLEE_HUNGUP", answered=utc(*WED, 16, 0), ended=utc(*WED, 16, 1))
    assert P.attempt_times(l, db)[0][0] == utc(*WED, 16, 0)


def test_never_rang_still_excluded_and_its_last_call_date_not_readded(db):
    l = _mk(db, "Dist test", "distributor", last_call_date=utc(*MON, 12, 40))
    _row(db, l, utc(*MON, 12, 10), outcome="DISPATCH_FAILED", ended=utc(*MON, 12, 40), term="PRE_RING_FAILURE")
    assert [t for t, _ in P.attempt_times(l, db) if t >= utc(*MON, 0)] == []


def test_legacy_dial_without_ledger_row_still_counts(db):
    l = _mk(db, "Legacy test", "hotel", last_call_date=utc(*WED, 10))
    assert P.attempt_times(l, db) == [(utc(*WED, 10), "NO_ANSWER")]


def test_inprogress_call_not_counted_until_outcome(db):
    l = _mk(db, "Hotel test", "hotel", outreach_stage="AI_CALL_ATTEMPTED", call_status="CALLING",
            last_call_date=utc(*WED, 10))
    _row(db, l, utc(*WED, 10), status="OPEN")
    assert P.attempt_times(l, db) == []
    from app.services.call_intelligence.models import CallResult
    r = db.query(CallResult).filter_by(lead_id=l.id).one()
    r.status, r.outcome, r.ended_at = "FINAL", "NO_ANSWER", utc(*WED, 10, 1)
    l.call_status, l.outreach_stage = "NO_ANSWER", "AI_NO_ANSWER"
    db.commit()
    assert [t for t, _ in P.attempt_times(l, db)] == [utc(*WED, 10, 1)]


# ── (b) 18:30 IST queue cutoff ───────────────────────────────────────────────

def test_cutoff_default_1830_and_kill_switch(monkeypatch):
    from app.services import ai_call_cycle as acc
    assert acc.queue_cutoff_ist() == (18, 30)
    assert not acc.past_queue_cutoff(utc(*MON, 18, 29))
    assert acc.past_queue_cutoff(utc(*MON, 18, 30))
    assert acc.past_queue_cutoff(utc(*MON, 18, 59))
    monkeypatch.setenv("AI_CALL_QUEUE_CUTOFF_IST", "18:00")
    assert acc.past_queue_cutoff(utc(*MON, 18, 10))
    monkeypatch.setenv("AI_CALL_QUEUE_CUTOFF_IST", "garbage")
    assert acc.queue_cutoff_ist() == (18, 30)               # bad value -> safe default, not "off"
    monkeypatch.setenv("AI_CALL_QUEUE_CUTOFF", "0")
    assert acc.queue_cutoff_ist() is None and not acc.past_queue_cutoff(utc(*MON, 18, 59))


def _cycle(monkeypatch, db, now, leads):
    from app.services import ai_call_cycle as acc
    from app.services.calling_agent import CallingAgentService
    import app.services.call_intelligence.volume as vol
    import app.services.outbound_cohort as oc
    monkeypatch.setattr(acc, "armed", lambda: True)
    monkeypatch.setattr(vol, "dial_budget", lambda db, limit=None: 3)
    monkeypatch.setattr(oc, "call_refusal", lambda *a, **k: None)
    monkeypatch.setattr(acc, "select_call_candidates", lambda db, limit=None, rotation_now=None: list(leads))
    real = acc.datetime

    class _D(real):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(acc, "datetime", _D)
    placed = []
    monkeypatch.setattr(CallingAgentService, "trigger_vapi_call",
                        staticmethod(lambda db, lead, dry_run=False: (placed.append(lead.id) or True, "")))
    res = acc.run_cycle(db, dry_run=True)
    monkeypatch.setattr(acc, "datetime", real)
    return res, placed


def test_cycle_queues_nothing_after_cutoff_but_callbacks(db, monkeypatch):
    cold = _mk(db, "Cold Dist", "distributor", phone="+919876500201")
    cb = _mk(db, "Callback Dist", "distributor", phone="+919876500202", outreach_stage="AI_CALLBACK_REQUESTED",
             call_outcome_last="CALLBACK_REQUESTED", founder_callback_window="2026-11-23 18:45")
    res, placed = _cycle(monkeypatch, db, utc(*MON, 18, 40), [cold, cb])
    assert cold.id not in placed and cb.id in placed           # the requested callback still goes
    assert any("queue_cutoff" in r["reason"] for r in res["refused"] if r["lead_id"] == cold.id)
    monkeypatch.setenv("AI_CALL_QUEUE_CUTOFF_CALLBACKS_EXEMPT", "0")
    res, placed = _cycle(monkeypatch, db, utc(*MON, 18, 40), [cold, cb])
    assert placed == [] and res.get("queue_cutoff") is True


def test_cycle_before_cutoff_unchanged(db, monkeypatch):
    cold = _mk(db, "Cold Dist", "distributor", phone="+919876500203")
    res, placed = _cycle(monkeypatch, db, utc(*MON, 18, 20), [cold])
    assert placed == [cold.id] and not res.get("queue_cutoff")
    monkeypatch.setenv("AI_CALL_QUEUE_CUTOFF", "0")
    res, placed = _cycle(monkeypatch, db, utc(*MON, 18, 50), [cold])
    assert placed == [cold.id]


# ── (c) HoReCa enrichment report ─────────────────────────────────────────────

def _flag(db, lead, group):
    from sqlalchemy import text
    db.execute(text("insert into lead_retry_state (lead_id, needs_enrichment, needs_enrichment_at, reason, category_group) "
                    "values (:l, 1, :n, 'every number unreachable', :g)"), {"l": lead.id, "n": utc(*WED, 19, 5), "g": group})
    P.add_number(db, lead.id, lead.phone, position=0, label="record", status="UNREACHABLE")
    db.commit()


def test_horeca_report_written_masked(db, tmp_path, monkeypatch):
    monkeypatch.setenv("COLD_RETRY_ENRICHMENT_REPORT_DIR", str(tmp_path))
    h = _mk(db, "Motel Report", "hotel", phone="+919876501234", city="Ludhiana")
    d = _mk(db, "Dist Report", "distributor", phone="+919876505678")
    _flag(db, h, "horeca")
    _flag(db, d, "distributor")
    out = P.write_enrichment_reports(db, now=utc(*WED, 19, 10))
    path, n = out["horeca"]
    assert n == 1 and path == str(tmp_path / "horeca.csv")
    j = json.loads((tmp_path / "horeca.json").read_text())
    assert [x["lead_id"] for x in j["leads"]] == [h.id] and j["leads"][0]["company"] == "Motel Report"
    blob = (tmp_path / "horeca.json").read_text() + (tmp_path / "horeca.csv").read_text()
    assert "9876501234" not in blob and "xxxxxx1234" in blob          # masked
    assert "Dist Report" not in blob


def test_report_switch_off(db, tmp_path, monkeypatch):
    monkeypatch.setenv("COLD_RETRY_ENRICHMENT_REPORT_DIR", str(tmp_path))
    monkeypatch.setenv("COLD_RETRY_ENRICHMENT_REPORT", "0")
    assert P.write_enrichment_reports(db) == {} and not list(tmp_path.iterdir())


def test_cycle_writes_report_when_a_lead_is_newly_flagged(db, tmp_path, monkeypatch):
    monkeypatch.setenv("COLD_RETRY_ENRICHMENT_REPORT_DIR", str(tmp_path))
    from app.services import ai_call_cycle as acc
    calls = []
    monkeypatch.setattr(P, "maintain", lambda db, apply=True, **k: {"switched": [], "needs_enrichment": [{"lead_id": 1}], "checked": 1})
    monkeypatch.setattr(P, "write_enrichment_reports", lambda db, **k: calls.append(1) or {})
    import app.services.call_intelligence.volume as vol
    monkeypatch.setattr(acc, "armed", lambda: True)
    monkeypatch.setattr(vol, "dial_budget", lambda db, limit=None: 1)
    monkeypatch.setattr(acc, "select_call_candidates", lambda db, limit=None, rotation_now=None: [])
    acc.run_cycle(db, dry_run=False)
    assert calls == [1]
    calls.clear()
    acc.run_cycle(db, dry_run=True)                       # dry runs write nothing
    assert calls == []
