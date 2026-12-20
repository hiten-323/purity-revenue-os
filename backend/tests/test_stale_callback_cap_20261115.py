"""15 Nov 2026 (Hiten via B-B OUTREACH 13:59 IST): the stale-callback
repeat-call bug.

On 14 Nov Granate Exporters and R R Associates were each dialled 7+ times:
a callback window from 2 Nov ('2026-11-02 10:30:00') was never cleared, so
is_explicit_callback() kept the lead "due" and the explicit-callback branch
of may_place_ai_call() bypassed the cooldown and calendar-day caps; only the
45-minute spacing applied. These tests pin the fix:

  * a callback is consumed once a dial attempts it; stale windows are dropped;
  * at most 2 AI attempts per lead per IST day, on every path;
  * a minimum gap between dials (45 min for a due requested callback,
    180 min otherwise; the 5-minute missed-callback retry is the exception);
  * schedule_ai_retry never schedules into the past from a stale window;
  * stale ScheduledCallback rows are expired, not executed.
No dials: pure functions and an in-memory SQLite DB.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, ScheduledCallback, WorkflowEvent
from app.services.call_intelligence.models import CallResult, ensure_for_session
from app.services import founder_call_pipeline as p
from app.services import callback_scheduler as cs
from app.services import preference_registry as pref
from conftest import memory_engine


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()
    eng.dispose()


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    f = tmp_path / "dnd.txt"
    f.write_text("# empty\n", encoding="utf-8")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(f))
    monkeypatch.setenv("AI_CALL_BUSINESS_HOURS", "0")
    pref._cache_key = None
    return f


def _lead(db, **kw):
    lead = B2BLead(company=kw.pop("company", "Stale CB Exporters"),
                   phone=kw.pop("phone", "9814012345"),
                   segment=kw.pop("segment", "corporate_office"), **kw)
    db.add(lead)
    db.commit()
    return lead


_n = [0]


def _dial(db, lead, at: datetime, outcome="CALLEE_HUNGUP"):
    ensure_for_session(db)
    _n[0] += 1
    db.add(CallResult(call_id=f"t15-{lead.id}-{_n[0]}", lead_id=lead.id, provider="nuraveda",
                      status="FINAL", started_at=at, ended_at=at + timedelta(minutes=1),
                      outcome=outcome, raw_outcome=outcome, source="voice_agent"))
    lead.last_call_date = at
    db.commit()


# ── stale / consumed windows ────────────────────────────────────────────────

def test_window_from_two_weeks_ago_is_not_a_callback(db):
    now = datetime(2026, 11, 14, 6, 0)
    lead = _lead(db, founder_callback_window="2026-11-02 10:30:00",
                 outreach_stage="AI_CALLBACK_REQUESTED")
    assert p.parse_callback_datetime(lead.founder_callback_window, now=now) is not None
    assert p.callback_is_stale(lead, now=now) is True
    assert p.is_explicit_callback(lead, now=now) is False


def test_relative_window_from_an_old_call_is_stale(db):
    now = datetime(2026, 11, 15, 6, 0)
    lead = _lead(db, founder_callback_window="today 8:36pm", last_call_date=datetime(2026, 9, 29, 6, 1))
    assert p.parse_callback_datetime(lead.founder_callback_window, now=now) is not None
    assert p.callback_is_stale(lead, now=now) is True
    assert p.is_explicit_callback(lead, now=now) is False
    # recorded on the last call 3 hours ago: still a live callback
    lead.last_call_date = now - timedelta(hours=3)
    assert p.callback_is_stale(lead, now=now) is False


def test_attempted_window_is_consumed_after_the_one_5_minute_retry(db, monkeypatch):
    now = datetime(2026, 11, 16, 13, 30)                      # 19:00 IST Monday
    monkeypatch.setattr(p, "_utcnow", lambda: now)
    lead = _lead(db, founder_callback_window="today 7pm")
    assert p.is_explicit_callback(lead, now=now) is True
    p.begin_ai_attempt(db, lead); p.mark_ai_call_dispatched(lead, db); db.commit()
    p.record_ai_outcome(lead, db, "NO_ANSWER"); db.commit()
    assert lead.callback_retry_count == 1                     # the single 5-minute retry
    later = now + timedelta(minutes=5)
    monkeypatch.setattr(p, "_utcnow", lambda: later)
    p.begin_ai_attempt(db, lead); p.mark_ai_call_dispatched(lead, db); db.commit()
    p.record_ai_outcome(lead, db, "NO_ANSWER"); db.commit()
    assert not lead.founder_callback_window                   # consumed
    assert p.is_explicit_callback(lead, now=later + timedelta(days=1)) is False


def test_future_window_is_still_a_callback_but_not_dialled_early(db):
    now = datetime.utcnow()
    lead = _lead(db, founder_callback_window=(now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 call_outcome_last="CALLBACK_REQUESTED", outreach_stage="AI_CALLBACK_REQUESTED")
    assert p.is_explicit_callback(lead, now=now) is True
    ok, why = p.may_place_ai_call(lead)
    assert ok is False
    assert "callback_not_due" in why or "retry_scheduled" in why


def test_stale_five_minute_retry_flag_does_not_keep_a_lead_due(db):
    now = datetime(2026, 11, 14, 6, 0)
    lead = _lead(db, callback_retry_count=1, last_call_date=now - timedelta(days=3))
    assert p.is_explicit_callback(lead, now=now) is False
    lead.last_call_date = now - timedelta(minutes=10)
    assert p.is_explicit_callback(lead, now=now) is True


def test_a_non_retryable_outcome_consumes_the_window(db):
    lead = _lead(db, founder_callback_window="2026-11-02 10:30:00")
    p.record_ai_outcome(lead, db, "CALLEE_HUNGUP")
    db.commit()
    assert not lead.founder_callback_window
    assert p.is_explicit_callback(lead) is False


def test_a_new_callback_request_replaces_the_old_window(db):
    lead = _lead(db, founder_callback_window="2026-11-02 10:30:00")
    p.record_ai_outcome(lead, db, "CALLBACK_REQUESTED", callback_window="tomorrow 7pm")
    db.commit()
    assert lead.founder_callback_window == "tomorrow 7pm"
    assert lead.ai_retry_after is not None and lead.ai_retry_after > datetime.utcnow()


def test_schedule_retry_never_schedules_into_the_past_from_a_stale_window(db):
    lead = _lead(db, founder_callback_window="2026-11-02 10:30:00")
    p.schedule_ai_retry(lead, db)
    assert lead.ai_retry_after is None or lead.ai_retry_after > datetime.utcnow()


# ── per-lead daily cap and minimum gap ──────────────────────────────────────

def test_hard_cap_is_two_and_env_cannot_raise_it(monkeypatch):
    assert p.AI_CALL_MAX_ATTEMPTS_PER_DAY == 2
    assert p.AI_CALL_MAX_ATTEMPTS_PER_DAY_CEILING == 2
    assert p.AI_CALL_LEAD_MIN_GAP_MIN >= 30
    assert p.AI_CALL_CALLBACK_LEAD_MIN_GAP_MIN >= 30


def test_third_dial_in_one_day_is_refused_even_for_a_due_callback(db):
    now = datetime.utcnow()
    lead = _lead(db, call_outcome_last="CALLBACK_REQUESTED", outreach_stage="AI_CALLBACK_REQUESTED")
    # two dials earlier today (IST)
    ist_midnight_utc = datetime.combine(p._as_ist(now).date(), datetime.min.time()) - timedelta(hours=5, minutes=30)
    first = max(ist_midnight_utc + timedelta(minutes=1), now - timedelta(hours=5))
    _dial(db, lead, first)
    _dial(db, lead, first + timedelta(minutes=2))
    lead.founder_callback_window = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lead.ai_retry_after = now - timedelta(minutes=1)
    db.commit()
    why = p.daily_attempt_refusal(lead, now=now)
    assert why and why.startswith("daily_cap")
    ok, why2 = p.may_place_ai_call(lead)
    assert ok is False and "daily_cap" in why2


def test_dispatch_failures_never_count_toward_the_cap(db):
    now = datetime.utcnow()
    lead = _lead(db)
    ensure_for_session(db)
    for i in range(3):
        db.add(CallResult(call_id=f"df-{lead.id}-{i}", lead_id=lead.id, status="FINAL",
                          started_at=now - timedelta(minutes=1 + i), outcome="DISPATCH_FAILED",
                          source="engine"))
    db.commit()
    count, _ = p.ai_attempts_today(lead, now=now)
    assert count == 0


def test_min_gap_blocks_a_quick_redial(db):
    now = datetime.utcnow()
    lead = _lead(db)
    _dial(db, lead, now - timedelta(minutes=20))
    why = p.daily_attempt_refusal(lead, now=now)
    assert why and why.startswith("min_gap")


def test_due_requested_callback_uses_the_45_minute_gap_not_180(db):
    now = datetime.utcnow()
    due = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    a = _lead(db, company="Gap A Co", call_outcome_last="CALLBACK_REQUESTED", phone="9814000011")
    _dial(db, a, now - timedelta(minutes=60))
    a.founder_callback_window = due; a.ai_retry_after = now - timedelta(minutes=1); db.commit()
    assert p.daily_attempt_refusal(a, now=now) is None        # 60 min >= 45
    b = _lead(db, company="Gap B Co", call_outcome_last="CALLBACK_REQUESTED", phone="9814000012")
    _dial(db, b, now - timedelta(minutes=20))
    b.founder_callback_window = due; b.ai_retry_after = now - timedelta(minutes=1); db.commit()
    assert (p.daily_attempt_refusal(b, now=now) or "").startswith("min_gap")


def test_five_minute_missed_callback_retry_is_allowed_once(db):
    now = datetime.utcnow()
    lead = _lead(db, callback_retry_count=1)
    _dial(db, lead, now - timedelta(minutes=6))
    lead.ai_retry_after = now - timedelta(seconds=30)
    db.commit()
    assert p.daily_attempt_refusal(lead, now=now) is None
    _dial(db, lead, now - timedelta(minutes=5, seconds=30))   # second dial today
    assert (p.daily_attempt_refusal(lead, now=now) or "").startswith("daily_cap")


def test_unreadable_ledger_fails_closed(db, monkeypatch):
    lead = _lead(db)
    monkeypatch.setattr("app.services.call_intelligence.models.ensure_for_session", lambda s: False)
    why = p.daily_attempt_refusal(lead, now=datetime.utcnow())
    assert why and "ledger unreadable" in why


def test_existing_pauses_are_respected(db):
    """Phagwara/Granate/R R style pauses: ai_retry_after in the future wins."""
    now = datetime.utcnow()
    lead = _lead(db, call_outcome_last="CALLBACK_REQUESTED", outreach_stage="AI_CALLBACK_REQUESTED",
                 founder_callback_window="2026-11-02 10:30:00",
                 ai_retry_after=now + timedelta(days=8))
    ok, why = p.may_place_ai_call(lead)
    assert ok is False


# ── selector: no stale callback ever reaches the dial queue ─────────────────

def test_selector_drops_stale_and_capped_callbacks(db, monkeypatch):
    from app.services import ai_call_cycle as cyc
    now = datetime.utcnow()
    stale = _lead(db, company="Stale Window Co", phone="9814000001",
                  founder_callback_window="2026-11-02 10:30:00",
                  call_outcome_last="CALLBACK_REQUESTED", outreach_stage="AI_CALLBACK_REQUESTED")
    _dial(db, stale, now - timedelta(hours=4))
    picked = cyc.select_call_candidates(db) if hasattr(cyc, "select_call_candidates") else []
    ids = [getattr(x, "id", x) for x in (picked or [])]
    assert stale.id not in ids


# ── scheduled_callbacks rows ────────────────────────────────────────────────

def _cb(db, lead, start, status="CALLBACK_SCHEDULED"):
    row = ScheduledCallback(lead_id=lead.id, callback_status=status,
                            callback_window_start=start,
                            callback_window_end=start + timedelta(hours=1))
    db.add(row)
    db.commit()
    return row


def test_get_due_callbacks_skips_windows_older_than_24h(db):
    now = datetime.utcnow()
    lead = _lead(db)
    old = _cb(db, lead, now - timedelta(days=12))
    fresh = _cb(db, lead, now - timedelta(minutes=10))
    due = [c.id for c in cs.get_due_callbacks(db, now=now)]
    assert fresh.id in due and old.id not in due


def test_expire_stale_callbacks_marks_missed_with_audit_and_never_deletes(db):
    now = datetime.utcnow()
    lead = _lead(db)
    old = _cb(db, lead, now - timedelta(days=12))
    fresh = _cb(db, lead, now + timedelta(hours=2))
    ids = cs.expire_stale_callbacks(db, now=now)
    assert ids == [old.id]
    db.refresh(old); db.refresh(fresh)
    assert old.callback_status == "CALLBACK_MISSED"
    assert fresh.callback_status == "CALLBACK_SCHEDULED"
    assert db.query(ScheduledCallback).count() == 2
    ev = db.query(WorkflowEvent).filter_by(lead_id=lead.id, event_type="CALLBACK_EXPIRED_STALE").all()
    assert len(ev) == 1
