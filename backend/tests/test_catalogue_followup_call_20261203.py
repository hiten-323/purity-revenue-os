"""3 Dec 2026 (Hiten t830u via B-B Conversion): automated AI follow-up CALL for
leads that already received the catalogue.

Offline only: in-memory SQLite, never dials, never sends.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, OutboundWhatsApp, EmailDraft, WorkflowEvent
from app.services import founder_call_pipeline as fcp
from app.services.call_intelligence import catalogue_followup_call as C
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm) - IST


DELIVERED = utc(2026, 12, 2, 12, 10)          # Wed 2 Dec 12:10 IST (Hive Hotel's WA)
SAT_1PM = utc(2026, 12, 5, 13, 0)             # first day it is due (3 days later)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv(C.ENV, raising=False)
    monkeypatch.delenv("AI_CALL_WARM_FOLLOWUP_PRIORITY", raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")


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
    base = dict(company="Hive Hotel %d" % _n[0], phone="+9198784%05d" % _n[0], searched_category="horeca",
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


# ── eligibility ─────────────────────────────────────────────────────────────

def test_whatsapp_sent_lead_is_eligible_three_days_after_delivery(db):
    l = _lead(db, outreach_stage="WHATSAPP_SENT", status="WHATSAPP_SENT", call_outcome_last="WHATSAPP_OPT_IN")
    d = C.evaluate(db, l, now=SAT_1PM)
    assert d.in_program and d.due, d.reason
    assert d.channel == "whatsapp" and d.delivered_at == DELIVERED


def test_ai_interest_detected_with_catalogue_sent_is_eligible(db):
    l = _lead(db)
    assert C.evaluate(db, l, now=SAT_1PM).due


def test_catalogue_email_sent_counts_as_delivery(db):
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_INTEREST_DETECTED")
    from sqlalchemy import text
    db.execute(text("insert into email_drafts (lead_id, follow_up_type, status, recipient, subject, body, sent_at, created_at) "
                    "values (:i, 'catalogue', 'SENT', 'a@b.in', 'Purity Beans catalogue', 'x', :t, :t)"),
               {"i": l.id, "t": DELIVERED})
    db.commit()
    d = C.evaluate(db, l, now=SAT_1PM)
    assert d.due and d.channel == "email"


def test_no_catalogue_on_record_is_not_in_program(db):
    l = _lead(db, wa_sent_at=None)
    d = C.evaluate(db, l, now=SAT_1PM)
    assert not d.in_program and not d.due and "no catalogue" in d.reason


def test_three_day_trigger(db):
    l = _lead(db)
    assert not C.evaluate(db, l, now=utc(2026, 12, 4, 13, 0)).due      # Fri: only 2 days
    d = C.evaluate(db, l, now=utc(2026, 12, 5, 11, 0))                   # Sat 11:00 < 12:10 trigger
    assert not d.due and d.state == "WAITING"
    assert d.next_due_at == utc(2026, 12, 5, 12, 10)
    assert C.evaluate(db, l, now=utc(2026, 12, 5, 12, 15)).due


def test_next_followup_date_is_respected(db):
    l = _lead(db, next_followup_date="2026-12-08")
    assert not C.evaluate(db, l, now=SAT_1PM).due
    assert not C.evaluate(db, l, now=utc(2026, 12, 7, 13, 0)).due
    assert C.evaluate(db, l, now=utc(2026, 12, 8, 10, 0)).due


# ── exclusions ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw,why", [
    (dict(outreach_stage="FOUNDER_CALL_REQUESTED"), "FOUNDER_CALL_REQUESTED"),
    (dict(do_not_call=True), "do_not_call"),
    (dict(contact_status="OPTED_OUT"), "OPTED_OUT"),
    (dict(contact_status="DO_NOT_CONTACT"), "DO_NOT_CONTACT"),
    (dict(consent_status="REVOKED"), "REVOKED"),
    (dict(call_outcome_last="NOT_INTERESTED"), "no"),
    (dict(call_outcome_last="OPT_OUT"), "no"),
    (dict(outreach_stage="AI_NOT_INTERESTED"), "AI_NOT_INTERESTED"),
    (dict(outreach_stage="AI_OPTED_OUT"), "AI_OPTED_OUT"),
    (dict(status="HUMAN_TAKEOVER"), "HUMAN_TAKEOVER"),
    (dict(status="PAID_CONVERSION"), "PAID_CONVERSION"),
    (dict(status="CLOSED_LOST"), "CLOSED_LOST"),
    (dict(founder_callback_window="2026-12-05 11:00"), "callback"),
    (dict(phone="+91 85919 77190"), "8591977190"),
    (dict(phone="08591977190"), "8591977190"),
    (dict(phone="918591977190"), "8591977190"),
])
def test_exclusions(db, kw, why):
    l = _lead(db, **kw)
    d = C.evaluate(db, l, now=SAT_1PM)
    assert not d.due and not d.in_program
    assert why.lower() in d.reason.lower()
    assert C.dispatch_context(db, l, now=SAT_1PM) == {}


def test_never_dial_number_never_selected_or_dialled(db, monkeypatch):
    l = _lead(db, phone="+918591977190", company="Never Dial Co")
    assert l not in C.select_due(db, (), now=SAT_1PM)
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_1PM)
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "never dialled" in why
    l2 = _lead(db, company="WA Never Dial", whatsapp_number="+91 85919 77190")
    assert not C.evaluate(db, l2, now=SAT_1PM).due
    assert C.never_dial("+91-85919-77190") and not C.never_dial("+919878424679")


def test_founder_owned_lead_excluded(db):
    from app.services.warm_call_policy import FOUNDER_OWNED_IDS
    l = _lead(db)
    db.add(WorkflowEvent(lead_id=l.id, event_type="FOUNDER_CALL_REQUESTED", actor="AI", channel="call",
                         payload={}, occurred_at=DELIVERED))
    db.commit()
    d = C.evaluate(db, l, now=SAT_1PM)
    assert not d.due and "founder" in d.reason.lower()
    assert 1859 in FOUNDER_OWNED_IDS


# ── working hours ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("now,due", [
    (utc(2026, 12, 6, 13, 0), False),    # Sunday
    (utc(2026, 12, 7, 9, 29), False),    # Mon 09:29
    (utc(2026, 12, 7, 9, 30), True),     # Mon 09:30
    (utc(2026, 12, 7, 18, 59), True),    # Mon 18:59
    (utc(2026, 12, 7, 19, 0), False),    # Mon 19:00
    (utc(2026, 12, 7, 21, 0), False),
])
def test_mon_sat_0930_1900_ist_window(db, now, due):
    l = _lead(db)
    assert C.evaluate(db, l, now=now).due is due


# ── retry rotation ──────────────────────────────────────────────────────────

def test_unanswered_retries_on_later_day_in_different_slot(db):
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15))          # Sat afternoon slot? 12:15 = morning
    assert C.slot_of(utc(2026, 12, 5, 12, 15)) == "morning"
    assert not C.evaluate(db, l, now=utc(2026, 12, 5, 17, 0)).due   # same IST day
    d = C.evaluate(db, l, now=utc(2026, 12, 7, 10, 0))               # Mon morning = same slot
    assert not d.due and "slot" in d.reason
    assert d.next_due_at == utc(2026, 12, 7, 12, 30)                 # Mon afternoon
    assert C.evaluate(db, l, now=utc(2026, 12, 7, 13, 0)).due        # Mon afternoon
    _dial(db, l, utc(2026, 12, 7, 13, 0))
    d2 = C.evaluate(db, l, now=utc(2026, 12, 8, 13, 0))              # Tue afternoon: used
    assert not d2.due and d2.next_due_at == utc(2026, 12, 8, 16, 0)
    assert C.evaluate(db, l, now=utc(2026, 12, 8, 16, 30)).due       # Tue evening
    _dial(db, l, utc(2026, 12, 8, 16, 30))
    d3 = C.evaluate(db, l, now=utc(2026, 12, 9, 17, 0))              # all 3 used -> not last (evening)
    assert not d3.due
    assert C.evaluate(db, l, now=utc(2026, 12, 9, 10, 0)).due


def test_park_30_days_after_four_unanswered(db):
    l = _lead(db)
    for at in (utc(2026, 12, 5, 10, 0), utc(2026, 12, 7, 13, 0), utc(2026, 12, 8, 17, 0), utc(2026, 12, 9, 10, 0)):
        _dial(db, l, at)
    d = C.evaluate(db, l, now=utc(2026, 12, 10, 13, 0))
    assert d.state == "PARKED" and not d.due
    assert d.parked_until == utc(2026, 12, 9, 10, 0) + timedelta(days=30)
    assert not C.evaluate(db, l, now=utc(2027, 1, 7, 13, 0)).due     # still parked
    d2 = C.evaluate(db, l, now=utc(2027, 1, 8, 13, 0))               # Fri after park end
    assert d2.due and d2.unanswered_in_round == 0


def test_in_flight_dial_blocks_another(db):
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls=None)
    d = C.evaluate(db, l, now=utc(2026, 12, 5, 12, 30))
    assert not d.due and d.state == "IN_FLIGHT"


def test_answered_followup_closes_cadence(db, monkeypatch):
    # 4 Dec 2026: unclear answers now get a bounded retry (test_catalogue_audit_fixes_20261204);
    # the old close-on-answer is the kill-switch path.
    monkeypatch.setenv(C.UNCLEAR_ENV, "0")
    l = _lead(db)
    _dial(db, l, utc(2026, 12, 5, 12, 15), outcome_cls="ANSWERED", outcome="WHATSAPP_OPT_IN")
    d = C.evaluate(db, l, now=utc(2026, 12, 8, 13, 0))
    assert not d.due and not d.in_program and d.state == "CLOSED_ANSWERED"


# ── outcomes through the real outcome path ───────────────────────────────────

def _pending(db, l):
    now = datetime.utcnow()
    db.add(WorkflowEvent(lead_id=l.id, event_type=C.EV_DISPATCHED, actor="AI", channel="call",
                         payload={}, occurred_at=now - timedelta(minutes=3)))
    l.call_status = "CALLING"
    db.commit()


def _ev(db, l, typ):
    return db.query(WorkflowEvent).filter(WorkflowEvent.lead_id == l.id, WorkflowEvent.event_type == typ).all()


@pytest.mark.parametrize("key", ["NOT_INTERESTED", "OPT_OUT"])
def test_stop_immediately_on_no_or_opt_out(db, key):
    l = _lead(db, wa_sent_at=datetime.utcnow() - timedelta(days=5))
    _pending(db, l)
    fcp.record_ai_outcome(l, db, key, summary="nahi chahiye")
    db.commit()
    ev = _ev(db, l, C.EV_OUTCOME)
    assert ev and ev[-1].payload["class"] == "NEGATIVE"
    d = C.evaluate(db, l, now=datetime.utcnow() + timedelta(days=4))
    assert not d.due and not d.in_program
    if key == "OPT_OUT":
        assert l.do_not_call


@pytest.mark.parametrize("stage,key", [
    ("WHATSAPP_SENT", "HUMAN_HANDOFF"),
    ("WHATSAPP_SENT", "INTERESTED"),
    ("AI_INTEREST_DETECTED", "INTERESTED"),
    ("AI_INTEREST_DETECTED", "HUMAN_HANDOFF"),
])
def test_order_pricing_or_founder_ask_moves_to_founder_call_requested(db, stage, key):
    from app.models.models import WorkflowExecution
    l = _lead(db, outreach_stage=stage, wa_sent_at=datetime.utcnow() - timedelta(days=4))
    _pending(db, l)
    fcp.record_ai_outcome(l, db, key, summary="FOUNDER_CALL: wants 2 Variety Box, asked rates")
    db.commit()
    assert l.outreach_stage == "FOUNDER_CALL_REQUESTED"
    assert db.query(WorkflowExecution).filter(WorkflowExecution.lead_id == l.id,
                                              WorkflowExecution.workflow_type == "FOUNDER_CALL",
                                              WorkflowExecution.status == "REQUESTED").count() == 1
    assert _ev(db, l, C.EV_OUTCOME)[-1].payload["class"] == "POSITIVE"
    assert not C.evaluate(db, l, now=datetime.utcnow() + timedelta(days=4)).due


def test_no_answer_books_next_day_retry(db):
    l = _lead(db, wa_sent_at=datetime.utcnow() - timedelta(days=4))
    _pending(db, l)
    fcp.record_ai_outcome(l, db, "NO_ANSWER", summary="not answered")
    db.commit()
    p = _ev(db, l, C.EV_OUTCOME)[-1].payload
    assert p["class"] == "UNANSWERED" and p["unanswered_in_round"] == 1
    ist_now = datetime.utcnow() + IST
    nxt = (ist_now + timedelta(days=1)).date()
    assert l.ai_retry_after == datetime(nxt.year, nxt.month, nxt.day, 9, 30) - IST


def test_fourth_unanswered_parks_lead_30_days(db):
    now = datetime.utcnow()
    l = _lead(db, wa_sent_at=now - timedelta(days=12))
    for k in (9, 7, 5):
        _dial(db, l, now - timedelta(days=k))
    _pending(db, l)
    p = C.on_outcome(db, l, "BUSY", now=now)
    db.commit()
    assert p["class"] == "UNANSWERED" and p["unanswered_in_round"] == 4 and "parked_until" in p
    park = now - timedelta(minutes=3) + timedelta(days=30)
    assert l.next_followup_date == (park + IST).date().isoformat()
    assert C.evaluate(db, l, now=now + timedelta(days=3)).state == "PARKED"


def test_callee_hungup_counts_unanswered():
    assert C.classify("CALLEE_HUNGUP") == "UNANSWERED"
    assert C.classify("NO_ANSWER") == "UNANSWERED"
    assert C.classify("WRONG_PERSON") == "NEGATIVE"
    assert C.classify("MEETING_REQUESTED") == "POSITIVE"


# ── copy guardrails ─────────────────────────────────────────────────────────

FORBIDDEN_SUBSTRINGS = ("sample", "no moq", "moq", "100%", "coffee pod", "factory in punjab",
                        "our own factory", "purica 100", "ultra blend 100", "prima", "in stock")


@pytest.mark.parametrize("channel", ["whatsapp", "email"])
def test_copy_guardrails_prompt_and_opening(db, channel):
    l = _lead(db, contact_name="Ramesh")
    block = C.prompt_block(l, channel, DELIVERED)
    op = C.opening(l, channel)
    for text in (block, op):
        low = text.lower()
        for bad in FORBIDDEN_SUBSTRINGS:
            assert bad not in low, bad
        assert not re.search(r"(?<!up to )\b30\s*%", text), "bare 30%"
        for sentence in re.split(r"[.!?\n।]", text):
            assert not ("ultra blend" in sentence.lower() and re.search(r"\bpure\b", sentence.lower()))
        assert C.copy_violations(text) == []
    assert "Variety Box starter pack" in block and "877" in block
    assert "25% trade discount" in block and "5% cash discount on MRP" in block
    assert "no commission" in block and "factory rates" in block and "Purica 50g" in block
    assert "FOUNDER_CALL" in block and "HUMAN_HANDOFF" in block
    assert "bheij deo" in block and "alternate" in block
    assert fcp.script_discloses(op)[0] and "Ramesh" in op and "catalogue" in op


def test_copy_checker_catches_violations():
    bad = C.copy_violations("Free sample! No MOQ, flat 30% off, 100% pure Ultra Blend, Prima, our own factory")
    for label in ("sample/samples/sampling", "No MOQ", "bare 30%", "100%", "Prima (OOS)",
                  "our own factory", "'pure' with Ultra Blend"):
        assert label in bad
    assert C.copy_violations("up to 30% off") == []


def test_dispatch_context_for_due_lead(db):
    l = _lead(db)
    ctx = C.dispatch_context(db, l, now=SAT_1PM)
    assert ctx["call_mode"] == "catalogue_followup"
    assert ctx["opening"].startswith("नमस्ते") and "catalogue" in ctx["opening"]
    assert C.copy_violations(ctx["followup_block"]) == []
    assert C.dispatch_context(db, l, now=utc(2026, 12, 4, 13, 0)) == {}   # not due


# ── kill switch ─────────────────────────────────────────────────────────────

def test_kill_switch(db, monkeypatch):
    l = _lead(db)
    monkeypatch.setenv(C.ENV, "0")
    d = C.evaluate(db, l, now=SAT_1PM)
    assert not d.due and d.state == "DISABLED"
    assert C.dispatch_context(db, l, now=SAT_1PM) == {}
    assert C.gate(l, now=SAT_1PM, db=db) == (False, False, "kill switch %s=0" % C.ENV)
    assert C.select_due(db, (), now=SAT_1PM) == []
    _pending(db, l)
    assert C.on_outcome(db, l, "NO_ANSWER") is None
    monkeypatch.setenv(C.ENV, "1")
    assert C.evaluate(db, l, now=SAT_1PM).state != "DISABLED"


# ── dispatch gate + picker integration ──────────────────────────────────────

def test_dispatch_gate_refuses_not_due_catalogue_lead(db, monkeypatch):
    l = _lead(db)
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(2026, 12, 3, 13, 0))   # warm nf due, catalogue not
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and why.startswith("catalogue_followup_not_due")


def test_dispatch_gate_allows_due_catalogue_lead_past_once_per_lead(db, monkeypatch):
    l = _lead(db, outreach_stage="WHATSAPP_SENT", status="WHATSAPP_SENT", call_outcome_last="WHATSAPP_OPT_IN")
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_1PM)
    ok, why = fcp.may_place_ai_call(l)
    assert "once per lead" not in why and not why.startswith("catalogue_followup_not_due"), why


def test_mark_dispatched_records_followup_attempt(db, monkeypatch):
    l = _lead(db, outreach_stage="WHATSAPP_SENT", status="WHATSAPP_SENT")
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_1PM)
    l._catalogue_followup_dial = True
    fcp.mark_ai_call_dispatched(l, db)
    db.commit()
    assert l.outreach_stage == "WHATSAPP_SENT" and l.ai_call_count == 2
    ev = _ev(db, l, C.EV_DISPATCHED)
    assert len(ev) == 1 and ev[0].payload["slot"] == "afternoon"


def _pick(db, monkeypatch, now):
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


def test_picker_due_catalogue_followup_goes_first_and_not_due_is_held(db, monkeypatch):
    _lead(db, company="Cold Hotel", outreach_stage="ELIGIBLE", call_outcome_last=None, consent_status="UNKNOWN",
          wa_sent_at=None, last_call_date=None, ai_call_count=0, next_followup_date=None)
    _lead(db, company="Catalogue Due", wa_sent_at=utc(2026, 11, 30, 12, 0))
    _lead(db, company="Catalogue Not Due")            # delivered 2 Dec -> due Sat
    _lead(db, company="Catalogue FCR", outreach_stage="FOUNDER_CALL_REQUESTED")
    got = _pick(db, monkeypatch, utc(2026, 12, 3, 13, 0))
    assert got and got[0] == "Catalogue Due"
    assert "Catalogue Not Due" not in got and "Catalogue FCR" not in got


def test_picker_kill_switch_restores_warm_tier(db, monkeypatch):
    _lead(db, company="Catalogue Not Due")
    monkeypatch.setenv(C.ENV, "0")
    assert "Catalogue Not Due" in _pick(db, monkeypatch, utc(2026, 12, 3, 13, 0))
