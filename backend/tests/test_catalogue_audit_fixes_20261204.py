"""4 Dec 2026 (Hiten 8:09 AM IST "Do all the fixes", TA-50 audit; 21-day cap declined).

1. an unclear ANSWERED follow-up no longer ends the programme: up to 2 more
   tries, each >= 7 days after the unclear call, different slot; a clear no ends it.
2. due catalogue follow-ups may still be queued 18:30-19:00 IST (never at/after 19:00).
3. DONE / COMPLETED / CLOSED founder-callback rows release a lead; PENDING (and
   CANCELLED / DISMISSED) still exclude.
4. one structured log line per catalogue follow-up pick / skip.

Offline only: in-memory SQLite, never dials, never sends.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker
from sqlalchemy import text

from app.models.models import B2BLead, Base, OutboundWhatsApp, WorkflowEvent
from app.services.call_intelligence import catalogue_followup_call as C
from app.services import warm_call_policy as W
from app.services import ai_call_cycle as AC
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm) - IST


DELIVERED = utc(2026, 12, 2, 12, 10)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for e in (C.ENV, C.UNCLEAR_ENV, W.FOUNDER_DONE_RELEASE_ENV, AC.QUEUE_CUTOFF_CATALOGUE_EXEMPT_ENV,
              "AI_CALL_WARM_FOLLOWUP_PRIORITY"):
        monkeypatch.delenv(e, raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")
    C._LOG_SEEN.clear()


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


def _lead(db, *, wa_sent_at=DELIVERED, **kw):
    _n[0] += 1
    base = dict(company="Audit Hotel %d" % _n[0], phone="+9198785%05d" % _n[0], searched_category="horeca",
                segment="horeca", division="horeca", outreach_stage="AI_INTEREST_DETECTED",
                call_outcome_last="WHATSAPP_OPT_IN", consent_status="EXPLICIT", contact_status="CONTACTABLE",
                status="DISCOVERED", next_followup_date="2026-12-03", ai_call_count=1,
                last_call_date=DELIVERED - timedelta(minutes=10), distance_from_origin=1.0)
    base.update(kw)
    l = B2BLead(**base)
    db.add(l)
    db.commit()
    if wa_sent_at is not None:
        db.add(OutboundWhatsApp(lead_id=l.id, recipient=l.phone, message="pb_b2b_fullrange_hinglish",
                                status="SENT", created_at=wa_sent_at, sent_at=wa_sent_at))
        db.commit()
    return l


def _dial(db, lead, at, outcome_cls="UNANSWERED", outcome="NO_ANSWER"):
    db.add(WorkflowEvent(lead_id=lead.id, event_type=C.EV_DISPATCHED, actor="AI", channel="call",
                         payload={"slot": C.slot_of(at)}, occurred_at=at))
    if outcome_cls:
        db.add(WorkflowEvent(lead_id=lead.id, event_type=C.EV_OUTCOME, actor="AI", channel="call",
                             payload={"outcome": outcome, "class": outcome_cls},
                             occurred_at=at + timedelta(minutes=2)))
    lead.last_call_date = at
    db.commit()


# ── 1. unclear ANSWERED -> bounded retry ────────────────────────────────────

def test_unclear_answer_keeps_lead_in_programme_and_waits_seven_days(db):
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 13, 15), outcome_cls="ANSWERED", outcome="OTHER")   # Sat afternoon
    d = C.evaluate(db, l, now=utc(2026, 12, 8, 13, 0))
    assert d.in_program and not d.due, d.reason
    assert d.state == "WAITING"
    # 7 days later, but same (afternoon) slot -> rotate
    d = C.evaluate(db, l, now=utc(2026, 12, 12, 13, 0))
    assert not d.due and "slot" in d.reason
    d = C.evaluate(db, l, now=utc(2026, 12, 12, 10, 0))   # Sat 12 Dec morning
    assert d.due, d.reason


def test_third_unclear_answer_closes_programme(db):
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls="ANSWERED", outcome="OTHER")
    _dial(db, l, utc(2026, 12, 12, 10, 0), outcome_cls="ANSWERED", outcome="INCOMPLETE")
    d = C.evaluate(db, l, now=utc(2026, 12, 21, 17, 0))
    assert d.in_program and d.due, d.reason                      # 2nd retry allowed
    _dial(db, l, utc(2026, 12, 21, 17, 0), outcome_cls="ANSWERED", outcome="OTHER")
    d = C.evaluate(db, l, now=utc(2027, 1, 5, 13, 0))
    assert not d.due and not d.in_program and d.state == "CLOSED_ANSWERED"


def test_unclear_retry_kill_switch_restores_close_on_answer(db, monkeypatch):
    monkeypatch.setenv(C.UNCLEAR_ENV, "0")
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls="ANSWERED", outcome="OTHER")
    d = C.evaluate(db, l, now=utc(2026, 12, 14, 10, 0))
    assert not d.in_program and d.state == "CLOSED_ANSWERED"


def test_clear_no_still_closes_immediately(db):
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls="NEGATIVE", outcome="NOT_INTERESTED")
    d = C.evaluate(db, l, now=utc(2026, 12, 14, 10, 0))
    assert not d.in_program and d.state == "CLOSED_NEGATIVE"


@pytest.mark.parametrize("summary", ["Owner said not interested, already has a supplier",
                                     "Asked us not to call again", "Do not call this number",
                                     "Stop calling us", "Bola nahi chahiye"])
def test_refusal_in_summary_is_negative_not_unclear(summary):
    assert C.classify("OTHER", summary=summary) == "NEGATIVE"


def test_unclear_summary_stays_answered():
    assert C.classify("OTHER", summary="Call got cut after greeting") == "ANSWERED"
    assert C.classify("INCOMPLETE", summary="") == "ANSWERED"


def _pending(db, l, now):
    db.add(WorkflowEvent(lead_id=l.id, event_type=C.EV_DISPATCHED, actor="AI", channel="call",
                         payload={}, occurred_at=now - timedelta(minutes=3)))
    db.commit()


def test_on_outcome_unclear_books_retry_seven_days_out(db):
    now = utc(2026, 12, 5, 12, 20)
    l = _lead(db)
    _pending(db, l, now)
    p = C.on_outcome(db, l, "OTHER", summary="line dropped", now=now)
    db.commit()
    assert p["class"] == "ANSWERED" and p["unclear_try"] == 1 and p["unclear_retry"] is True
    nxt = ((now + IST) + timedelta(days=7)).date()
    assert l.ai_retry_after == datetime(nxt.year, nxt.month, nxt.day, 9, 30) - IST


def test_on_outcome_third_unclear_closes(db):
    now = utc(2026, 12, 21, 17, 5)
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls="ANSWERED", outcome="OTHER")
    _dial(db, l, utc(2026, 12, 12, 10, 0), outcome_cls="ANSWERED", outcome="OTHER")
    _pending(db, l, now)
    p = C.on_outcome(db, l, "OTHER", summary="unclear", now=now)
    db.commit()
    assert p["unclear_try"] == 3 and p["unclear_retry"] is False
    assert l.ai_retry_after is None


# ── 2. 18:30 queue cutoff vs the 19:00 catalogue slot ──────────────────────

def test_due_catalogue_lead_exempt_from_1830_cutoff_until_1900(db):
    l = _lead(db)
    assert AC.catalogue_cutoff_exempt(db, l, now_utc=utc(2026, 12, 5, 18, 45))       # Sat 18:45
    assert not AC.catalogue_cutoff_exempt(db, l, now_utc=utc(2026, 12, 5, 19, 0))    # 19:00 closed
    assert not AC.catalogue_cutoff_exempt(db, l, now_utc=utc(2026, 12, 5, 19, 30))


def test_cutoff_exemption_kill_switch_and_non_due_lead(db, monkeypatch):
    l = _lead(db)
    other = _lead(db, wa_sent_at=None, outreach_stage="NEW", call_outcome_last=None)
    assert not AC.catalogue_cutoff_exempt(db, other, now_utc=utc(2026, 12, 5, 18, 45))
    monkeypatch.setenv(AC.QUEUE_CUTOFF_CATALOGUE_EXEMPT_ENV, "0")
    assert not AC.catalogue_cutoff_exempt(db, l, now_utc=utc(2026, 12, 5, 18, 45))


def test_cutoff_exemption_never_on_sunday(db):
    l = _lead(db)
    assert not AC.catalogue_cutoff_exempt(db, l, now_utc=utc(2026, 12, 6, 18, 45))


# ── 3. DONE founder rows release; active holds keep excluding ──────────────

def _fa(db, lid, status, typ="FOUNDER_CALLBACK_TODAY"):
    db.execute(text("insert into action_queue (lead_id, action_type, status, created_at) "
                    "values (:l, :t, :s, :c)"), {"l": lid, "t": typ, "s": status, "c": datetime.utcnow()})
    db.commit()


@pytest.mark.parametrize("status", ["DONE", "done", "COMPLETED", "CLOSED"])
def test_done_founder_row_releases_lead(db, status):
    l = _lead(db, outreach_stage="WHATSAPP_SENT")
    _fa(db, l.id, status)
    assert W.founder_owned_reason(l, db) is None
    assert l.id not in W.WarmIndex(db).founder_ids


@pytest.mark.parametrize("status", ["PENDING", None, "", "CANCELLED", "DISMISSED"])
def test_active_or_unclear_founder_row_still_excludes(db, status):
    l = _lead(db, outreach_stage="WHATSAPP_SENT")
    _fa(db, l.id, status, typ="FOUNDER_CALLBACK")
    assert W.founder_owned_reason(l, db)
    assert l.id in W.WarmIndex(db).founder_ids


def test_done_plus_pending_row_still_excludes(db):
    l = _lead(db, outreach_stage="WHATSAPP_SENT")
    _fa(db, l.id, "DONE")
    _fa(db, l.id, "PENDING")
    assert W.founder_owned_reason(l, db)
    assert l.id in W.WarmIndex(db).founder_ids


def test_done_release_kill_switch(db, monkeypatch):
    monkeypatch.setenv(W.FOUNDER_DONE_RELEASE_ENV, "0")
    l = _lead(db, outreach_stage="WHATSAPP_SENT")
    _fa(db, l.id, "DONE")
    assert W.founder_owned_reason(l, db)
    assert l.id in W.WarmIndex(db).founder_ids


def test_founder_request_event_still_excludes_after_done_row(db):
    l = _lead(db, outreach_stage="WHATSAPP_SENT")
    _fa(db, l.id, "DONE")
    db.add(WorkflowEvent(lead_id=l.id, event_type="FOUNDER_CALL_REQUESTED", actor="AI", channel="call",
                         payload={}, occurred_at=datetime.utcnow()))
    db.commit()
    assert W.founder_owned_reason(l, db)


# ── 4. observability ────────────────────────────────────────────────────────

def test_select_due_logs_one_structured_line_per_pick_and_skip(db, caplog):
    due = _lead(db)
    skip = _lead(db, do_not_call=True)
    with caplog.at_level(logging.INFO, logger=C.log.name):
        out = C.select_due(db, [], now=utc(2026, 12, 5, 13, 0))
    assert [l.id for l in out] == [due.id]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("CATALOGUE_FOLLOWUP ")]
    assert any('"decision": "PICK"' in m and '"lead_id": %d' % due.id in m for m in lines), lines
    assert any('"decision": "SKIP"' in m and '"lead_id": %d' % skip.id in m and '"reason"' in m for m in lines), lines
    assert all(C._digits10(due.phone) not in m for m in lines)       # no phone numbers in logs


def test_repeat_skip_is_not_relogged_every_tick(db, caplog):
    _lead(db, do_not_call=True)
    with caplog.at_level(logging.INFO, logger=C.log.name):
        C.select_due(db, [], now=utc(2026, 12, 5, 13, 0))
        C.select_due(db, [], now=utc(2026, 12, 5, 13, 5))
    lines = [r.getMessage() for r in caplog.records if '"decision": "SKIP"' in r.getMessage()]
    assert len(lines) == 1
