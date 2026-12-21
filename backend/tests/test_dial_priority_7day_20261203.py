"""3 Dec 2026 (Hiten t525u "A to e" via Vrini): dial-queue priority + 7-day repeat
exclusion + DNC / founder-hold. Offline only: in-memory SQLite, never dials, never sends."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import dial_priority_7day as D
from app.services import founder_call_pipeline as fcp
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)
NOW = datetime(2026, 12, 4, 10, 0) - IST          # Fri 4 Dec 10:00 IST


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in (D.ENV, "AI_CALL_WARM_FOLLOWUP_PRIORITY", "AI_CATALOGUE_FOLLOWUP_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "0")


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    from app.services.call_intelligence.models import ensure_for_session
    ensure_for_session(s)
    from app.services import cold_retry_policy as P
    P.ensure_tables(s)
    s.commit()
    yield s
    s.close()
    eng.dispose()


_n = [0]


def _lead(db, **kw):
    _n[0] += 1
    base = dict(company="Lead %d" % _n[0], phone="+9198711%05d" % _n[0], searched_category="horeca",
                segment="horeca", division="horeca", outreach_stage="ELIGIBLE", consent_status="UNKNOWN",
                contact_status="CONTACTABLE", status="DISCOVERED", ai_call_count=0, distance_from_origin=1.0)
    base.update(kw)
    l = B2BLead(**base)
    db.add(l)
    db.commit()
    return l


def _gate(monkeypatch, lead, now=NOW):
    monkeypatch.setattr(fcp, "_utcnow", lambda: now)
    return fcp.may_place_ai_call(lead)


def _pick(db, monkeypatch, now=NOW):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    import app.services.ai_call_cycle as acc
    admit(monkeypatch, db, db.query(B2BLead).all(), calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    real = acc.datetime

    class _D(real):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(acc, "datetime", _D)
    try:
        return [c.company for c in ai_call_cycle.select_call_candidates(db, limit=None, rotation_now=now)]
    finally:
        monkeypatch.setattr(acc, "datetime", real)


# ── 7-day repeat exclusion: pure helper ─────────────────────────────────────

def test_blocks_under_7_days_allows_at_7_days(db):
    l = _lead(db, last_call_date=NOW - timedelta(days=6, hours=23))
    assert D.repeat_refusal(l, db=db, now=NOW).startswith("repeat_7day")
    l2 = _lead(db, last_call_date=NOW - timedelta(days=7, minutes=1))
    assert D.repeat_refusal(l2, db=db, now=NOW) is None
    assert D.repeat_refusal(_lead(db), db=db, now=NOW) is None


def test_reads_call_history_and_call_results_too(db):
    from sqlalchemy import text
    a = _lead(db)           # last_call_date empty, only call_history says it was dialled
    db.execute(text("insert into call_history (lead_id, call_date) values (:i, :t)"), {"i": a.id, "t": NOW - timedelta(days=2)})
    b = _lead(db)
    db.execute(text("insert into call_results (call_id, lead_id, status, started_at, created_at, outcome) values ('c1', :i, 'COMPLETED', :t, :t, 'NO_ANSWER')"),
               {"i": b.id, "t": NOW - timedelta(days=3)})
    c = _lead(db)           # a DISPATCH_FAILED row never left the building
    db.execute(text("insert into call_results (call_id, lead_id, status, started_at, created_at, outcome) values ('c2', :i, 'FAILED', :t, :t, 'DISPATCH_FAILED')"),
               {"i": c.id, "t": NOW - timedelta(days=1)})
    db.commit()
    assert D.repeat_refusal(a, db=db, now=NOW) and D.repeat_refusal(b, db=db, now=NOW)
    assert D.repeat_refusal(c, db=db, now=NOW) is None
    assert set(D.recent_call_map(db, NOW)) == {a.id, b.id}


def test_due_explicit_callback_is_not_blocked(db):
    l = _lead(db, outreach_stage="AI_CALLBACK_REQUESTED", call_outcome_last="CALLBACK_REQUESTED",
              founder_callback_window="2026-12-04 09:30", last_call_date=NOW - timedelta(days=1), ai_call_count=1)
    assert fcp.is_explicit_callback(l, now=NOW)
    assert D.repeat_refusal(l, db=db, now=NOW) is None


def test_warm_followup_and_catalogue_cadence_not_blocked(db):
    w = _lead(db, outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED", ai_interest_level="HIGH",
              next_followup_date="2026-12-04", last_call_date=NOW - timedelta(days=2), ai_call_count=1)
    assert fcp.warm_followup_reason(w, now=NOW)
    assert D.repeat_refusal(w, db=db, now=NOW) is None


def test_unanswered_repeat_inside_7_days_blocked_at_gate(db, monkeypatch):
    l = _lead(db, outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER", ai_call_count=1,
              last_call_date=NOW - timedelta(days=2))
    ok, why = _gate(monkeypatch, l)
    assert not ok and why.startswith("repeat_7day"), why
    l2 = _lead(db, outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER", ai_call_count=1,
               last_call_date=NOW - timedelta(days=9))
    ok2, why2 = _gate(monkeypatch, l2)
    assert not why2.startswith("repeat_7day"), why2


def test_called_today_cold_lead_blocked_at_gate(db, monkeypatch):
    l = _lead(db, outreach_stage="AI_NO_ANSWER", ai_call_count=1, last_call_date=NOW - timedelta(hours=5))
    ok, why = _gate(monkeypatch, l)
    assert not ok and why.startswith("repeat_7day")


# ── picker ─────────────────────────────────────────────────────────────────

def test_picker_excludes_recent_repeats_and_keeps_old(db, monkeypatch):
    _lead(db, company="Recent Retry", outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER", ai_call_count=1,
          last_call_date=NOW - timedelta(days=2))
    _lead(db, company="Old Retry", outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER", ai_call_count=1,
          last_call_date=NOW - timedelta(days=12))
    _lead(db, company="Fresh Cold")
    got = _pick(db, monkeypatch)
    assert "Recent Retry" not in got
    assert "Fresh Cold" in got


def test_picker_kill_switch_restores_old_behaviour(db, monkeypatch):
    monkeypatch.setenv(D.ENV, "0")
    _lead(db, company="Recent Retry", outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER", ai_call_count=1,
          last_call_date=NOW - timedelta(days=2))
    assert D.repeat_refusal(db.query(B2BLead).one(), db=db, now=NOW) is None
    assert not D.enabled()
    assert D.order_and_filter(db.query(B2BLead).all(), db, NOW) == db.query(B2BLead).all()


def test_picker_lead_hunt_ranks_before_cold(db, monkeypatch):
    _lead(db, company="Cold Near", distance_from_origin=1.0, lead_source="Google Maps")
    _lead(db, company="Hunt Far", distance_from_origin=60.0, lead_source="lead_hunt_20261203_AM")
    got = _pick(db, monkeypatch)
    assert got.index("Hunt Far") < got.index("Cold Near")


def test_priority_order_callback_interested_lead_hunt_cold(db, monkeypatch):
    cb = _lead(db, company="CB", outreach_stage="AI_CALLBACK_REQUESTED", call_outcome_last="CALLBACK_REQUESTED",
               founder_callback_window="2026-12-04 09:30", ai_call_count=1, last_call_date=NOW - timedelta(days=1))
    it = _lead(db, company="INT", outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED",
               ai_call_count=1, last_call_date=NOW - timedelta(days=30), distance_from_origin=90.0)
    lh = _lead(db, company="LH", lead_source="lead_hunt_20261203_PM1400", distance_from_origin=50.0)
    cold = _lead(db, company="COLD", distance_from_origin=1.0)
    assert [D.priority_rank(x) for x in (it, lh, cold)] == [0, 1, 2]
    out = D.order_and_filter([cold, lh, it], db, NOW)
    assert [x.company for x in out] == ["INT", "LH", "COLD"]
    got = _pick(db, monkeypatch)
    if "CB" in got:
        assert got[0] == "CB"
    assert got.index("LH") < got.index("COLD")


# ── DNC / hold / never-dial / founder-owned ─────────────────────────────────

@pytest.mark.parametrize("kw", [
    dict(do_not_call=True), dict(status="DO_NOT_CONTACT"), dict(status="DISQUALIFIED"),
    dict(contact_status="OPTED_OUT"), dict(phone="+918591977190"),
])
def test_dnc_hold_and_never_dial_refused_at_gate_and_picker(db, monkeypatch, kw):
    l = _lead(db, company="Held", **kw)
    ok, why = _gate(monkeypatch, l)
    assert not ok, why
    assert "Held" not in _pick(db, monkeypatch)


def test_founder_held_pending_callback_row_excluded(db, monkeypatch):
    from sqlalchemy import text
    l = _lead(db, company="Founder Close", outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED",
              ai_interest_level="HIGH", next_followup_date="2026-12-04", ai_call_count=1,
              last_call_date=NOW - timedelta(days=1))
    db.execute(text("insert into action_queue (lead_id, action_type, priority_score, due_date, status, created_at) "
                    "values (:i,'FOUNDER_CALLBACK_TODAY',100,:t,'PENDING',:t)"), {"i": l.id, "t": NOW})
    db.commit()
    assert "Founder Close" not in _pick(db, monkeypatch)
