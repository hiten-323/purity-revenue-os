"""Time-of-day retry rotation (Hiten t378u, 2 Dec 2026 12:43 PM IST: "they
should till we have a [definite] ans."). Strictly-unanswered cold leads are
retried in a DIFFERENT IST bucket each time (morning 09:30-12:30 / afternoon
12:30-16:00 / evening 16:00-19:00, least-tried bucket first) across Mon-Sat
calling days, max 2 per lead per IST day, >= 45 min apart (the 180-min cold gap
in founder_call_pipeline still applies), max 6 unanswered attempts per number;
definite answers are never retried; AI_CALL_TOD_RETRY_ROTATION=0 restores the
23 Nov category-day rules exactly. Offline: in-memory DB, never dials."""
from __future__ import annotations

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
    """IST wall clock -> naive UTC."""
    return datetime(y, m, d, hh, mm) - IST


WED = (2026, 12, 2)     # HoReCa category day
THU = (2026, 12, 3)
FRI = (2026, 12, 4)
SAT = (2026, 12, 5)
SUN = (2026, 12, 6)
MON = (2026, 12, 7)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("AI_CALL_COLD_RETRY_POLICY", "AI_CALL_DAY_GATE_FIRST_DIALS", "AI_CALL_CATEGORY_ROTATION",
              "CALLBACK_OVERRIDES_CATEGORY_DAY", "AI_CALL_TOD_RETRY_ROTATION"):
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


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from app.services import preference_registry as pref
    f = tmp_path / "dnd.txt"
    f.write_text("# empty\n", encoding="utf-8")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(f))
    pref._cache_key = None
    return f


def _mk(db, company="Motel Test", cat="hotel", phone="+919876500015", **kw):
    kw.setdefault("outreach_stage", "AI_NO_ANSWER")
    kw.setdefault("call_outcome_last", "NO_ANSWER")
    kw.setdefault("ai_call_count", 1)
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat, **kw)
    db.add(l)
    db.commit()
    return l


_n = [0]


def _attempt(db, lead, when_utc, outcome="NO_ANSWER", term=None):
    from app.services.call_intelligence.models import CallResult
    _n[0] += 1
    db.add(CallResult(call_id="tod-%s-%s" % (lead.id, _n[0]), lead_id=lead.id, provider="test",
                      status="FINAL", started_at=when_utc, ended_at=when_utc + timedelta(seconds=40),
                      outcome=outcome, termination_reason=term))
    lead.last_call_date = when_utc
    lead.call_outcome_last = outcome
    lead.ai_call_count = (lead.ai_call_count or 0) + 1
    db.commit()


# ── switches, buckets ────────────────────────────────────────────────────────

def test_default_on_and_buckets():
    assert P.tod_enabled() is True
    assert P.slots() == P.TOD_BUCKETS
    assert [(n, lo.strftime("%H:%M"), hi.strftime("%H:%M")) for n, lo, hi in P.TOD_BUCKETS] == [
        ("morning", "09:30", "12:30"), ("afternoon", "12:30", "16:00"), ("evening", "16:00", "19:00")]
    assert P.TOD_MAX_UNANSWERED_DEFAULT == 6 and P.tod_max_unanswered() == 6
    assert P.TOD_MAX_PER_DAY == 2 and P.TOD_MIN_GAP_MIN == 45
    assert P.slot_of(datetime(2026, 12, 2, 15, 45)) == 1      # afternoon now ends 16:00
    assert P.slot_of(datetime(2026, 12, 2, 19, 0)) is None


def test_config_can_lower_but_never_raise_cap(tmp_path, monkeypatch):
    import json
    f = tmp_path / "d.json"
    f.write_text(json.dumps({"tod_max_unanswered_attempts": 50}))
    monkeypatch.setattr(P, "CONFIG_FILE", str(f))
    assert P.tod_max_unanswered() == 6
    f.write_text(json.dumps({"tod_max_unanswered_attempts": 4}))
    assert P.tod_max_unanswered() == 4


# ── the rotation ─────────────────────────────────────────────────────────────

def test_morning_no_answer_rotates_to_afternoon_then_evening_or_next_day(db):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 10, 0))                       # morning, no answer
    assert P.tod_governs(l, db, utc(*WED, 11, 30))
    assert "different time of day" in P.refusal(l, db, now=utc(*WED, 11, 30))   # same morning bucket
    assert "different time of day" in P.refusal(l, db, now=utc(*WED, 12, 25))
    assert P.refusal(l, db, now=utc(*WED, 13, 30)) is None   # afternoon: allowed
    _attempt(db, l, utc(*WED, 13, 30))                       # afternoon, no answer
    assert "max 2 per lead per IST day" in P.refusal(l, db, now=utc(*WED, 17, 0))  # 2/day cap
    # next day: morning and afternoon tried once, evening untried -> evening only
    assert "less-tried bucket (evening)" in P.refusal(l, db, now=utc(*THU, 10, 0))
    assert P.refusal(l, db, now=utc(*THU, 14, 0)) is not None
    assert P.refusal(l, db, now=utc(*THU, 16, 30)) is None   # evening, off category day (calling_days)
    _attempt(db, l, utc(*THU, 16, 30))
    # all three tried once; last was evening -> next morning ok, evening no
    assert P.refusal(l, db, now=utc(*FRI, 10, 0)) is None
    assert "different time of day" in P.refusal(l, db, now=utc(*FRI, 16, 30))


def test_next_attempt_points_to_next_untried_bucket(db):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 10, 0))
    nxt, name = P.next_attempt(l, db, now=utc(*WED, 10, 1))
    assert name == "afternoon" and nxt == datetime(2026, 12, 2, 12, 30)


def test_no_sunday_and_category_day_mode(db, tmp_path, monkeypatch):
    l = _mk(db)
    _attempt(db, l, utc(*SAT, 10, 0))
    assert "Sunday" in P.refusal(l, db, now=utc(*SUN, 14, 0))
    assert P.refusal(l, db, now=utc(*MON, 14, 0)) is None
    import json
    f = tmp_path / "d.json"
    f.write_text(json.dumps({"tod_retry_days": "category_day"}))
    monkeypatch.setattr(P, "CONFIG_FILE", str(f))
    assert "category day" in P.refusal(l, db, now=utc(*MON, 14, 0))
    assert P.refusal(l, db, now=utc(2026, 12, 9, 14, 0)) is None        # next Wednesday


def test_45_min_floor_even_across_buckets(db):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 12, 20))                      # late morning
    assert "min 45 min" in P.refusal(l, db, now=utc(*WED, 12, 50))
    assert P.refusal(l, db, now=utc(*WED, 13, 10)) is None


def test_cap_of_six_then_unreachable_and_enrichment(db):
    l = _mk(db)
    slots = [utc(*WED, 10), utc(*WED, 14), utc(*THU, 17), utc(*FRI, 10), utc(*FRI, 14), utc(*SAT, 17)]
    for t in slots:
        assert P.refusal(l, db, now=t) is None, t
        _attempt(db, l, t)
    assert "6 unanswered attempts" in P.refusal(l, db, now=utc(*MON, 10))
    rep = P.maintain(db, now=utc(*MON, 9, 0), leads=[l]); db.commit()
    assert rep["needs_enrichment"] and P.needs_enrichment(l, db)
    assert "needs_enrichment" in P.refusal(l, db, now=utc(*MON, 10))


def test_cap_switches_to_stored_alternate_number_first(db, registry):
    l = _mk(db)
    P.add_number(db, l.id, "+919876500015", position=0, label="record", status="ACTIVE")
    P.add_number(db, l.id, "+919876500061", position=1, label="alt1")
    db.commit()
    for t in [utc(*WED, 10), utc(*WED, 14), utc(*THU, 17), utc(*FRI, 10), utc(*FRI, 14)]:
        _attempt(db, l, t)
    assert P.maintain(db, now=utc(*SAT, 9), leads=[l])["switched"] == []     # 5 < 6
    _attempt(db, l, utc(*SAT, 17))
    rep = P.maintain(db, now=utc(*MON, 9), leads=[l]); db.commit()
    assert rep["switched"] and l.phone == "+919876500061"


def test_two_per_day_cap_even_with_buckets_left(db):
    l = _mk(db)
    _attempt(db, l, utc(*THU, 9, 45))
    _attempt(db, l, utc(*THU, 13, 0))
    assert "max 2" in P.refusal(l, db, now=utc(*THU, 17, 30))


# ── definite answers never retried ───────────────────────────────────────────

@pytest.mark.parametrize("oc", ["NOT_INTERESTED", "DNC", "WRONG_NUMBER", "INTERESTED", "OPT_OUT",
                                "CONVERTED", "CLOSED", "INVALID_NUMBER", "WHATSAPP_OPT_IN"])
def test_definite_outcomes_never_retried(db, oc):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 10), outcome="NO_ANSWER")
    _attempt(db, l, utc(*WED, 14), outcome=oc)
    assert not P.tod_governs(l, db, utc(*THU, 17))
    for t in (utc(*THU, 10), utc(*THU, 17), utc(*FRI, 14), utc(2026, 12, 9, 10)):
        assert P.refusal(l, db, now=t) is not None


@pytest.mark.parametrize("oc", ["CALLEE_HUNGUP", "INCOMPLETE", "CALLBACK_REQUESTED", "CATALOGUE_REQUESTED"])
def test_answered_or_hungup_on_record_keeps_old_rules(db, oc):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 10), outcome=oc)
    l.call_outcome_last = "NO_ANSWER"; db.commit()
    _attempt(db, l, utc(*WED, 13), outcome="NO_ANSWER")
    assert not P.tod_governs(l, db, utc(*THU, 17))
    # old rule: off the category day -> refused
    assert P.refusal(l, db, now=utc(*THU, 17)) is not None


def test_dnc_and_founder_paths_untouched(db, monkeypatch):
    from app.services import founder_call_pipeline as fcp
    l = _mk(db, do_not_call=True)
    _attempt(db, l, utc(*WED, 10))
    assert not P.tod_governs(l, db, utc(*WED, 14))
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 14))
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "do_not_call" in why


def test_explicit_callback_not_governed(db):
    l = _mk(db, outreach_stage="AI_CALLBACK_REQUESTED", call_outcome_last="CALLBACK_REQUESTED",
            founder_callback_window="2026-12-03 11:00")
    assert not P.tod_governs(l, db, utc(*THU, 11, 5))


# ── 3-in-30 interaction in the dispatch gate ─────────────────────────────────

def _three_unanswered(db, l):
    for t in (utc(2026, 11, 25, 10), utc(2026, 11, 25, 14), utc(2026, 12, 2, 10)):
        _attempt(db, l, t)


def test_dispatch_gate_tod_replaces_3_in_30_for_unanswered(db, monkeypatch):
    from app.services import founder_call_pipeline as fcp
    l = _mk(db)
    _three_unanswered(db, l)                       # morning x2, afternoon x1 -> evening is next
    assert P.refusal(l, db, now=utc(*WED, 15, 0)) is not None
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 16, 30))
    ok, why = fcp.may_place_ai_call(l)
    assert "rolling retry cooling" not in why and "COLD_RETRY" not in why and "TOD_RETRY" not in why


def test_dispatch_gate_keeps_180_min_gap(db, monkeypatch):
    from app.services import founder_call_pipeline as fcp
    l = _mk(db)
    _attempt(db, l, utc(*WED, 11, 0))
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 13, 0))   # afternoon bucket, 120 min later
    assert P.refusal(l, db, now=utc(*WED, 13, 0)) is None
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "min_gap" in why and "180" in why


def test_kill_switch_restores_3_in_30_and_category_day(db, monkeypatch):
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setenv("AI_CALL_TOD_RETRY_ROTATION", "0")
    assert not P.tod_enabled() and P.slots() == P.SLOTS
    l = _mk(db)
    _three_unanswered(db, l)
    assert not P.tod_governs(l, db, utc(*WED, 15))
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 15, 0))
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "rolling retry cooling" in why


def test_kill_switch_exact_previous_refusals(db, monkeypatch):
    l = _mk(db)
    _attempt(db, l, utc(*WED, 10))
    times = [utc(*WED, 11), utc(*WED, 15, 45), utc(*THU, 17), utc(*FRI, 10), utc(2026, 12, 9, 10)]
    monkeypatch.setenv("AI_CALL_TOD_RETRY_ROTATION", "0")
    off = [P.refusal(l, db, now=t) for t in times]
    assert "already tried in the morning slot" in off[0]
    assert off[1] is None                                       # 15:45 = old evening slot
    assert "not this lead's category day" in off[2] and "not this lead's category day" in off[3]
    assert off[4] is None
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "0")
    assert P.refusal(l, db, now=utc(*THU, 17)) is None and not P.tod_governs(l, db, utc(*THU, 17))


def test_fresh_before_retry_inside_same_ring_and_category(db, monkeypatch):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    r = _mk(db, "Hotel Retry", "hotel", phone="+919876500101", distance_from_origin=2.0)
    _attempt(db, r, utc(*WED, 10))
    _mk(db, "Hotel Fresh", "hotel", phone="+919876500102", outreach_stage=None,
        call_outcome_last=None, ai_call_count=0, distance_from_origin=3.0)
    admit(monkeypatch, db, db.query(B2BLead).all(), calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    import app.services.ai_call_cycle as acc
    real = acc.datetime
    now = utc(*WED, 14, 0)

    class _D(real):
        @classmethod
        def utcnow(cls):
            return now
    monkeypatch.setattr(acc, "datetime", _D)
    got = [c.company for c in ai_call_cycle.select_call_candidates(db, limit=None, rotation_now=now)]
    monkeypatch.setattr(acc, "datetime", real)
    assert got == ["Hotel Fresh", "Hotel Retry"]
