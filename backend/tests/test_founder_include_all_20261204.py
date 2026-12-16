"""4 Dec 2026, 1:48-1:52 PM IST (Hiten "include all till u have a definite answer"; "or a founder call or
something else"; "do NOT park or pause leads after 4 unanswered tries"; "follow up on leads who don't have
catalog ... busy / not reachable / disconnected").

Part 1  catalogue-sent leads: a FOUNDER_CALLBACK row of ANY status no longer excludes them (that path only).
Part 2  exclusions hold (DNC / disqualified / never-dial / founder stage / events), next_followup_date, 7-day.
Part 3  #2710 #2627 #2823 #2847 are never AI-dialled on 4 Dec 2026 IST (date hold). From 5 Dec the date hold lifts;
        #2710 is not in the release list (3:24 PM: stop Sethi Regency).
Part A  terminal outcomes end the catalogue loop (incl. founder request -> FOUNDER_CALL_REQUESTED stage).
Part B  non-terminal outcomes keep the lead in the loop with no attempt cap, no park; kill switch restores 8:19 AM.
Part C  unanswered-retry follow-up for leads with no catalogue (own module, own kill switch).
Part D  #3110: a shared social/profile host (instagram.com) is not "the same business".
Part E  2:23 PM / 3:24 PM: from 5 Dec, founder-owned waived for #2627 #2823 #2847 only; 4 Dec hold stays;
        definite outcomes on/after 4 Dec refuse at pick time; #2710 is not released (DO_NOT_CONTACT beats every inclusion).
Part F  2:25 PM: keep-retrying only when unanswered/busy/disconnected AND no named callback slot;
        a named day/time becomes a scheduled_callbacks due-callback; unanswered retries the same window next working day.
Offline only: in-memory SQLite, never dials, never sends.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, CallHistory, EmailDraft, OutboundWhatsApp, WorkflowEvent, ScheduledCallback
from app.services.call_intelligence import catalogue_followup_call as C
from app.services.call_intelligence import unanswered_retry_followup as U
from app.services.call_intelligence import standing_rules as SR
from app.services.call_intelligence import held_four_release as H4
from app.services.call_intelligence import named_callback_slot as NCS
from app.services.call_intelligence import brief as BRIEF
from app.services import warm_call_policy as W
from app.services import founder_call_pipeline as fcp
from app.services import dial_priority_7day as DP
from app.services import domain_rule as DR
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    """IST wall-clock -> naive UTC."""
    return datetime(y, m, d, hh, mm) - IST


DELIVERED = utc(2026, 12, 1, 12, 10)          # Tue 1 Dec: catalogue sent
FRI_10 = utc(2026, 12, 4, 10, 0)
FRI_1935 = utc(2026, 12, 4, 19, 35)
SAT_10 = utc(2026, 12, 5, 10, 0)
SAT_1230 = utc(2026, 12, 5, 12, 30)
SAT_1430 = utc(2026, 12, 5, 14, 30)
SAT_18 = utc(2026, 12, 5, 18, 0)
SUN_11 = utc(2026, 12, 6, 11, 0)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for e in (C.ENV, C.UNCLEAR_ENV, W.FOUNDER_DONE_RELEASE_ENV, "AI_CALL_WARM_FOLLOWUP_PRIORITY",
              "AI_DIAL_PRIORITY_7DAY_ENABLED", U.MAX_PER_DAY_ENV, H4.ENV, NCS.ENV):
        monkeypatch.delenv(e, raising=False)
    # the three new behaviours + the shared-host fix are ON by default in production
    monkeypatch.setenv(C.FOUNDER_INCLUDE_ENV, "1")
    monkeypatch.setenv(C.KEEP_TRYING_ENV, "1")
    monkeypatch.setenv(U.ENV, "1")
    monkeypatch.setenv("AI_SHARED_HOST_MATCH_FIX_ENABLED", "1")
    monkeypatch.setenv(H4.ENV, "1")
    monkeypatch.setenv(NCS.ENV, "1")
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")
    C._LOG_SEEN.clear()
    U._LOG_SEEN.clear()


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


def _lead(db, *, wa_sent_at=DELIVERED, lead_id=None, **kw):
    _n[0] += 1
    base = dict(company="Inc Hotel %d" % _n[0], phone="+9198711%05d" % _n[0], searched_category="horeca",
                segment="horeca", division="horeca", outreach_stage="AI_INTEREST_DETECTED",
                call_outcome_last="WHATSAPP_OPT_IN", consent_status="EXPLICIT", contact_status="CONTACTABLE",
                status="DISCOVERED", next_followup_date="2026-12-03", ai_call_count=1,
                last_call_date=DELIVERED - timedelta(minutes=10), distance_from_origin=1.0)
    if lead_id is not None:
        base["id"] = lead_id
    base.update(kw)
    l = B2BLead(**base)
    db.add(l)
    db.commit()
    if wa_sent_at is not None:
        db.add(OutboundWhatsApp(lead_id=l.id, recipient=l.phone, message="pb_b2b_fullrange_hinglish",
                                status="SENT", created_at=wa_sent_at, sent_at=wa_sent_at))
        db.commit()
    return l


def _action(db, lead, status, action="FOUNDER_CALLBACK_TODAY"):
    db.execute(text("insert into action_queue (lead_id, action_type, priority_score, due_date, status, created_at) "
                    "values (:i,:a,100,:t,:s,:t)"), {"i": lead.id, "a": action, "t": DELIVERED, "s": status})
    db.commit()


def _dial(db, lead, at, outcome_cls="UNANSWERED", outcome="NO_ANSWER"):
    db.add(WorkflowEvent(lead_id=lead.id, event_type=C.EV_DISPATCHED, actor="AI", channel="call",
                         payload={"slot": C.slot_of(at)}, occurred_at=at))
    if outcome_cls:
        db.add(WorkflowEvent(lead_id=lead.id, event_type=C.EV_OUTCOME, actor="AI", channel="call",
                             payload={"outcome": outcome, "class": outcome_cls}, occurred_at=at + timedelta(minutes=2)))
    lead.last_call_date = at
    db.commit()


# ── Part 1: any founder-callback row status no longer excludes a catalogue-sent lead ─────────────

@pytest.mark.parametrize("status", ["PENDING", "DONE", "CANCELLED", "DISMISSED", "", "COMPLETED", "OPEN"])
def test_any_founder_row_status_is_included_on_the_catalogue_path(db, status):
    l = _lead(db)
    _action(db, l, status)
    d = C.evaluate(db, l, now=SAT_10)
    assert d.in_program and d.due, (status, d.state, d.reason)


def test_both_action_types_are_included(db):
    a = _lead(db); _action(db, a, "PENDING", "FOUNDER_CALLBACK_TODAY")
    b = _lead(db); _action(db, b, "CANCELLED", "FOUNDER_CALLBACK")
    assert C.evaluate(db, a, now=SAT_10).due and C.evaluate(db, b, now=SAT_10).due


def test_include_all_kill_switch_restores_exclusion(db, monkeypatch):
    monkeypatch.setenv(C.FOUNDER_INCLUDE_ENV, "0")
    l = _lead(db); _action(db, l, "PENDING")
    d = C.evaluate(db, l, now=SAT_10)
    assert not d.due and d.state == "EXCLUDED" and "founder-owned" in d.reason


def test_dispatch_gate_and_picker_index_agree(db):
    l = _lead(db); _action(db, l, "PENDING")
    assert W.auto_dial_refusal(l, db, now=SAT_10) is None
    assert W.WarmIndex(db).refusal(l, now=SAT_10) is None


def test_other_paths_still_treat_the_row_as_founder_owned(db):
    # not catalogue-sent (no delivery evidence, cold stage): the row still holds the lead
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER",
              consent_status="UNKNOWN", status="DISCOVERED")
    _action(db, l, "PENDING")
    assert (W.auto_dial_refusal(l, db, now=SAT_10) or "").startswith("FOUNDER_OWNED")
    assert (W.WarmIndex(db).refusal(l, now=SAT_10) or "").startswith("FOUNDER_OWNED")
    assert not C.evaluate(db, l, now=SAT_10).due


def test_kill_switch_off_gate_refuses_row_again(db, monkeypatch):
    monkeypatch.setenv(C.FOUNDER_INCLUDE_ENV, "0")
    l = _lead(db); _action(db, l, "PENDING")
    assert (W.auto_dial_refusal(l, db, now=SAT_10) or "").startswith("FOUNDER_OWNED")
    assert (W.WarmIndex(db).refusal(l, now=SAT_10) or "").startswith("FOUNDER_OWNED")


@pytest.mark.parametrize("kw,why", [
    ({"outreach_stage": "FOUNDER_CALL_REQUESTED"}, "FOUNDER_CALL_REQUESTED"),
    ({"status": "HUMAN_TAKEOVER"}, "status HUMAN_TAKEOVER"),
    ({"do_not_call": True}, "do_not_call"),
    ({"status": "DO_NOT_CONTACT"}, "status DO_NOT_CONTACT"),
    ({"status": "DISQUALIFIED"}, "status DISQUALIFIED"),
    ({"outreach_stage": "DISQUALIFIED"}, "stage DISQUALIFIED"),
    ({"contact_status": "OPTED_OUT"}, "contact_status"),
    ({"consent_status": "REVOKED"}, "consent"),
    ({"phone": "+918591977190"}, "never-dial"),
    ({"phone_trust": "SIP_INVALID"}, "phone_trust"),
])
def test_exclusions_hold_even_with_a_founder_row(db, kw, why):
    l = _lead(db, **kw)
    _action(db, l, "DONE")
    d = C.evaluate(db, l, now=SAT_10)
    assert not d.due and why in d.reason, (d.state, d.reason)


def test_founder_events_and_id_list_still_exclude(db):
    l = _lead(db)
    db.add(WorkflowEvent(lead_id=l.id, event_type="FOUNDER_CALL_REQUESTED", actor="AI", channel="call",
                         payload={}, occurred_at=DELIVERED))
    db.commit()
    d = C.evaluate(db, l, now=SAT_10)
    assert not d.due and "founder-owned" in d.reason
    m = _lead(db, lead_id=1859)    # on FOUNDER_OWNED_IDS
    assert not C.evaluate(db, m, now=SAT_10).due


def test_next_followup_date_is_respected(db):
    vishal = _lead(db, next_followup_date="2026-12-06")     # due 6 Dec (Sunday) -> first window Mon 7 Dec
    _action(db, vishal, "PENDING")
    assert not C.evaluate(db, vishal, now=SAT_10).due
    assert not C.evaluate(db, vishal, now=SUN_11).due        # Sunday: never
    assert C.evaluate(db, vishal, now=utc(2026, 12, 7, 10, 0)).due


def test_status_whatsapp_sent_without_send_row_counts_as_catalogue_sent(db):
    tb = _lead(db, wa_sent_at=None, status="WHATSAPP_SENT", outreach_stage="AI_INTEREST_DETECTED",
               call_outcome_last="INTERESTED", consent_status="UNKNOWN", next_followup_date="2026-12-06",
               outreach_stage_at=utc(2026, 12, 2, 15, 25))
    _action(db, tb, "PENDING")
    d = C.evaluate(db, tb, now=SAT_10)
    assert d.in_program and d.source.startswith("status WHATSAPP_SENT") and not d.due
    assert C.evaluate(db, tb, now=utc(2026, 12, 7, 10, 0)).due
    # without WHATSAPP_SENT status and no send row there is no catalogue evidence
    other = _lead(db, wa_sent_at=None, status="DISCOVERED", outreach_stage="AI_INTEREST_DETECTED")
    assert C.evaluate(db, other, now=SAT_10).state == "EXCLUDED"


def test_seven_day_cap_still_holds_after_a_dial(db):
    l = _lead(db); _action(db, l, "PENDING")
    _dial(db, l, utc(2026, 12, 5, 9, 40))                    # unanswered dial this morning
    assert not C.evaluate(db, l, now=utc(2026, 12, 5, 14, 30)).due        # one dial per IST day
    assert C.evaluate(db, l, now=utc(2026, 12, 7, 14, 30)).due


# ── Part 3: same-day holds for Hiten's own four calls ────────────────────────────────────────────

@pytest.mark.parametrize("lid", [2710, 2627, 2823, 2847])
def test_four_leads_blocked_on_4_dec_and_free_on_5_dec(db, lid):
    l = _lead(db, lead_id=lid)
    assert SR.call_blocked(l, FRI_10) and "held on 2026-12-04" in SR.call_blocked(l, FRI_10)
    assert SR.call_blocked(l, FRI_1935)                       # 19:35 IST Fri is still 4 Dec
    assert SR.call_blocked(l, utc(2026, 12, 4, 0, 5))         # 00:05 IST
    assert not SR.call_blocked(l, SAT_10)
    assert not SR.call_blocked(l, utc(2026, 12, 3, 23, 55))   # 3 Dec 23:55 IST
    d4 = C.evaluate(db, l, now=FRI_10)
    assert not d4.due and "standing_rule" in d4.reason
    d5 = C.evaluate(db, l, now=SAT_10)
    assert "held on 2026-12-04" not in (d5.reason or "")
    assert "standing_rule" not in (d5.reason or "")
    assert "12:00" not in (d5.reason or "")


def test_hold_applies_at_the_dispatch_gate_for_any_path(db, monkeypatch):
    l = _lead(db, lead_id=2710, wa_sent_at=None, outreach_stage="AI_NO_ANSWER", consent_status="UNKNOWN",
              call_outcome_last="NO_ANSWER")
    monkeypatch.setattr(fcp, "_utcnow", lambda: FRI_10)
    monkeypatch.setattr(SR, "_utcnow", lambda: FRI_10)
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "standing_rule" in why and "2026-12-04" in why


# ── Part A: terminal outcomes ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,summary,want", [
    ("NOT_INTERESTED", "", "NEGATIVE"), ("OPT_OUT", "", "NEGATIVE"), ("DNC", "", "NEGATIVE"),
    ("WRONG_NUMBER", "", "NEGATIVE"), ("BUSINESS_CLOSED", "", "NEGATIVE"), ("INVALID_NUMBER", "", "NEGATIVE"),
    ("NOT_A_FIT", "", "NEGATIVE"), ("ALREADY_HAS_SUPPLIER", "", "NEGATIVE"), ("DISQUALIFIED", "", "NEGATIVE"),
    ("OTHER", "Owner said the shop is permanently closed", "NEGATIVE"),
    ("OTHER", "wrong number, this is a school", "NEGATIVE"),
    ("OTHER", "They already have a firm supplier", "NEGATIVE"),
    ("OTHER", "Owner said not interested", "NEGATIVE"),
    ("INTERESTED", "", "POSITIVE"), ("HUMAN_HANDOFF", "", "POSITIVE"), ("CALLBACK_REQUESTED", "", "POSITIVE"),
    ("MEETING_REQUESTED", "", "POSITIVE"), ("ORDER_PLACED", "", "POSITIVE"), ("CONVERTED", "", "POSITIVE"),
    ("OTHER", "FOUNDER_CALL: wants rates", "POSITIVE"),
])
def test_terminal_outcomes_map_to_a_closing_class(key, summary, want):
    assert C.classify(key, summary=summary) == want


@pytest.mark.parametrize("key,summary", [
    ("NO_ANSWER", ""), ("BUSY", ""), ("VOICEMAIL", ""), ("CALLEE_HUNGUP", ""), ("FAILED", ""),
    ("OTHER", "Picked up, said send details on WhatsApp, will think"),
    ("OTHER", "They buy from a local supplier but are open to other options"),
    ("INCOMPLETE", "call cut off"),
])
def test_non_terminal_signals_never_close_the_loop(key, summary):
    assert C.classify(key, summary=summary) in ("UNANSWERED", "ANSWERED")


def test_kill_switch_off_keeps_the_8_19_mapping(monkeypatch):
    monkeypatch.setenv(C.KEEP_TRYING_ENV, "0")
    assert C.classify("ORDER_PLACED") == "ANSWERED"
    assert C.classify("BUSINESS_CLOSED") == "ANSWERED"
    assert C.classify("OTHER", summary="the shop is permanently closed") == "ANSWERED"
    assert C.classify("NOT_INTERESTED") == "NEGATIVE"


def test_founder_call_request_sets_the_stage_and_ends_the_loop(db):
    l = _lead(db, next_followup_date="2026-12-03")
    at = utc(2026, 12, 5, 10, 5)
    C.on_dispatched(db, l, now=at)
    db.commit()
    p = C.on_outcome(db, l, "HUMAN_HANDOFF", summary="FOUNDER_CALL: wants rates for 2 cartons", now=at + timedelta(minutes=3))
    db.commit()
    assert p and p["class"] == "POSITIVE" and p["to"] == fcp.FOUNDER_CALL_REQUESTED
    assert l.outreach_stage == fcp.FOUNDER_CALL_REQUESTED
    d = C.evaluate(db, l, now=utc(2026, 12, 12, 10, 0))
    assert not d.due and not d.in_program or d.state in ("EXCLUDED", "CLOSED_POSITIVE")
    assert db.query(WorkflowEvent).filter(WorkflowEvent.lead_id == l.id,
                                          WorkflowEvent.event_type == "FOUNDER_CALL_REQUESTED").count() >= 1


@pytest.mark.parametrize("key", ["NOT_INTERESTED", "BUSINESS_CLOSED", "WRONG_NUMBER", "ALREADY_HAS_SUPPLIER", "OPT_OUT"])
def test_definite_stop_outcome_ends_the_loop_for_good(db, key):
    l = _lead(db)
    at = utc(2026, 12, 5, 10, 5)
    C.on_dispatched(db, l, now=at); db.commit()
    C.on_outcome(db, l, key, now=at + timedelta(minutes=2)); db.commit()
    d = C.evaluate(db, l, now=utc(2026, 12, 20, 10, 0))
    assert not d.due and not d.in_program and d.state == "CLOSED_NEGATIVE", (key, d.state, d.reason)


def test_lead_with_definite_last_outcome_is_excluded(db):
    for k in ("BUSINESS_CLOSED", "INVALID_NUMBER", "NO_FIT", "ALREADY_HAS_SUPPLIER"):
        l = _lead(db, call_outcome_last=k)
        d = C.evaluate(db, l, now=SAT_10)
        assert not d.due and d.state == "EXCLUDED", (k, d.reason)


# ── Part B: non-terminal -> keep trying, no cap, no park ────────────────────────────────────────

def test_ten_unanswered_tries_are_never_parked(db):
    l = _lead(db)
    days = [(12, 5, 10), (12, 7, 13), (12, 8, 17), (12, 9, 10), (12, 10, 13), (12, 11, 17), (12, 12, 10),
            (12, 14, 13), (12, 15, 17), (12, 16, 10)]
    for m, d_, h in days:
        _dial(db, l, utc(2026, m, d_, h))
    d = C.evaluate(db, l, now=utc(2026, 12, 17, 13, 0))
    assert d.in_program and d.due and d.state == "DUE", (d.state, d.reason)
    assert d.attempts_total == 10 and d.parked_until is None
    assert "try 11" in d.reason


def test_slot_rotation_never_repeats_the_last_slot(db):
    l = _lead(db)
    for m, d_, h in [(12, 5, 10), (12, 7, 13), (12, 8, 17), (12, 9, 10)]:
        _dial(db, l, utc(2026, m, d_, h))
    assert not C.evaluate(db, l, now=utc(2026, 12, 10, 10, 0)).due          # last was morning
    assert C.evaluate(db, l, now=utc(2026, 12, 10, 13, 0)).due or C.evaluate(db, l, now=utc(2026, 12, 10, 17, 0)).due


def test_kill_switch_off_parks_after_four_again(db, monkeypatch):
    monkeypatch.setenv(C.KEEP_TRYING_ENV, "0")
    l = _lead(db)
    for m, d_, h in [(12, 5, 10), (12, 7, 13), (12, 8, 17), (12, 9, 10)]:
        _dial(db, l, utc(2026, m, d_, h))
    d = C.evaluate(db, l, now=utc(2026, 12, 10, 13, 0))
    assert d.state == "PARKED" and not d.due


def test_unclear_answers_have_no_cap_but_stay_seven_days_apart(db):
    l = _lead(db)
    t = utc(2026, 12, 5, 10, 0)
    for _ in range(5):                                                       # five unclear conversations
        _dial(db, l, t, outcome_cls="ANSWERED", outcome="OTHER")
        assert not C.evaluate(db, l, now=t + timedelta(days=3, hours=3)).due          # inside 7 days
        t = t + timedelta(days=7)
        t = t.replace(hour=(utc(2026, 12, 5, 15, 0)).hour)                  # rotate slot
        d = C.evaluate(db, l, now=t)
        assert d.in_program and d.due is True or d.state == "WAITING", (d.state, d.reason)
    d = C.evaluate(db, l, now=utc(2027, 2, 1, 16, 30))
    assert d.in_program and d.state != "CLOSED_ANSWERED"


def test_unclear_answers_kill_switch_restores_the_cap(db, monkeypatch):
    monkeypatch.setenv(C.KEEP_TRYING_ENV, "0")
    l = _lead(db)
    for at in (utc(2026, 12, 5, 12, 15), utc(2026, 12, 12, 10, 0), utc(2026, 12, 21, 17, 0)):
        _dial(db, l, at, outcome_cls="ANSWERED", outcome="OTHER")
    assert C.evaluate(db, l, now=utc(2027, 1, 5, 13, 0)).state == "CLOSED_ANSWERED"


def test_on_outcome_unanswered_never_parks_when_keep_trying(db):
    l = _lead(db)
    for i, (m, d_, h) in enumerate([(12, 5, 10), (12, 7, 13), (12, 8, 17), (12, 9, 10), (12, 10, 13)]):
        at = utc(2026, m, d_, h)
        C.on_dispatched(db, l, now=at); db.commit()
        p = C.on_outcome(db, l, "NO_ANSWER", now=at + timedelta(minutes=1)); db.commit()
        assert p and "parked_until" not in p and p["attempts_total"] == i + 1
    assert l.next_followup_date == "2026-12-03"           # untouched: no park date written


def test_attempt_count_is_in_the_log_line(db, caplog):
    l = _lead(db)
    for at in (utc(2026, 12, 5, 10, 0), utc(2026, 12, 7, 13, 0), utc(2026, 12, 8, 17, 0)):
        _dial(db, l, at)
    with caplog.at_level(logging.INFO, logger="catalogue_followup_call"):
        C.select_due(db, (), now=utc(2026, 12, 9, 10, 0))
    recs = [json.loads(r.getMessage().split("CATALOGUE_FOLLOWUP ", 1)[1]) for r in caplog.records
            if r.getMessage().startswith("CATALOGUE_FOLLOWUP ")]
    mine = [r for r in recs if r["lead_id"] == l.id]
    assert mine and mine[-1]["attempts"] == 3 and mine[-1]["decision"] == "PICK"


# ── Part C: unanswered-retry follow-up (no catalogue) ───────────────────────────────────────────

def _cr(db, lead, at, outcome, *, term=None, sip=None, dur=None, connected=None, turns=None, summary=None,
        status="FINAL"):
    from app.services.call_intelligence.models import CallResult
    _n[0] += 1
    db.add(CallResult(call_id="t-%d" % _n[0], lead_id=lead.id, status=status, started_at=at, outcome=outcome,
                      termination_reason=term, sip_status_code=sip, duration_seconds=dur, connected=connected,
                      user_turn_count=turns, summary=summary))
    lead.last_call_date = at
    lead.ai_call_count = (lead.ai_call_count or 0) + 1
    db.commit()


def _cold(db, **kw):
    base = dict(wa_sent_at=None, outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER",
                consent_status="UNKNOWN", status="DISCOVERED", next_followup_date=None, ai_call_count=0,
                last_call_date=None, lead_source="Google Maps")
    base.update(kw)
    return _lead(db, **base)


@pytest.mark.parametrize("kw,want", [
    (dict(outcome="BUSY", term="BUSY", sip=486), "UNREACHED"),
    (dict(outcome="NO_ANSWER", sip=480), "UNREACHED"),
    (dict(outcome="FAILED", term="PRE_RING_FAILURE", sip=503), "UNREACHED"),
    (dict(outcome="FAILED", term="PRE_RING_FAILURE", sip=400), "UNREACHED"),
    (dict(outcome="FAILED", term="PRE_RING_FAILURE"), "UNREACHED"),
    (dict(outcome="VOICEMAIL"), "UNREACHED"),
    (dict(outcome="UNKNOWN", term="HANGUP_NO_OUTCOME", dur=4, connected=True, turns=0), "UNREACHED"),
    (dict(outcome="CALLEE_HUNGUP", dur=6, connected=True, turns=0), "UNREACHED"),
    (dict(outcome="CALLEE_HUNGUP", dur=9, connected=True, turns=1), "UNREACHED"),
    (dict(outcome="CALLEE_HUNGUP", dur=51, connected=True, turns=6), "CONNECTED"),
    (dict(outcome="INCOMPLETE", dur=40, connected=True, turns=4), "CONNECTED"),
    (dict(outcome="CALLBACK_REQUESTED", dur=51, connected=True, turns=6), "DEFINITE"),
    (dict(outcome="NOT_INTERESTED", dur=30, connected=True, turns=5), "DEFINITE"),
    (dict(outcome="UNKNOWN", dur=30, connected=True, turns=3, summary="Owner said not interested"), "DEFINITE"),
    (dict(outcome="DISPATCH_FAILED"), "NOT_A_DIAL"),
    (dict(outcome="FAILED", term="DISPATCH_ERROR"), "NOT_A_DIAL"),
])
def test_row_labels(kw, want):
    row = {"outcome": kw.get("outcome"), "termination_reason": kw.get("term"), "sip_status_code": kw.get("sip"),
           "duration_seconds": kw.get("dur"), "connected": kw.get("connected"), "user_turn_count": kw.get("turns"),
           "summary": kw.get("summary"), "status": "FINAL"}
    assert U.label_row(row) == want


def test_unanswered_lead_is_due_in_a_new_slot_and_not_capped(db):
    l = _cold(db)
    _cr(db, l, utc(2026, 12, 3, 10, 5), "BUSY", sip=486)
    _cr(db, l, utc(2026, 12, 3, 13, 5), "NO_ANSWER", sip=480)
    d = U.evaluate(db, l, now=SAT_18)
    assert d.in_class and d.due, (d.state, d.reason)            # evening: the least-tried slot
    assert not U.evaluate(db, l, now=SAT_10).due                # morning already tried
    for i in range(12):                                         # many more unanswered tries: still never parked
        _cr(db, l, utc(2026, 11, 20 + i % 8, [10, 13, 17][i % 3]), "NO_ANSWER", sip=480)
    d = U.evaluate(db, l, now=utc(2026, 12, 8, 17, 0))
    assert d.in_class and d.attempts_total == 14 and d.state in ("DUE", "WAITING") and "park" not in d.reason.lower() \
        or d.due


def test_working_hours_sunday_and_daily_cap(db):
    l = _cold(db)
    _cr(db, l, utc(2026, 12, 4, 10, 0), "NO_ANSWER", sip=480)
    assert not U.evaluate(db, l, now=SUN_11).due and "Sunday" in U.evaluate(db, l, now=SUN_11).reason
    assert not U.evaluate(db, l, now=utc(2026, 12, 5, 8, 0)).due
    assert not U.evaluate(db, l, now=utc(2026, 12, 5, 19, 5)).due
    # same-day cap of 2: two dials today -> no third
    m = _cold(db)
    _cr(db, m, utc(2026, 12, 5, 9, 40), "BUSY", sip=486)
    _cr(db, m, utc(2026, 12, 5, 13, 0), "BUSY", sip=486)
    d = U.evaluate(db, m, now=utc(2026, 12, 5, 17, 0))
    assert not d.due and "max 2" in d.reason


def test_not_blocked_by_seven_day_rule_while_connected_leads_are(db, monkeypatch):
    unans = _cold(db)
    _cr(db, unans, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)       # Fri evening, inside 7 days
    assert DP.last_call_at(unans, db, now=SAT_1430) is not None
    assert DP.repeat_refusal(unans, db, now=SAT_1430) is None                    # exempt: unanswered class
    assert DP.exempt_reason(unans, SAT_1430) == "unanswered_retry"
    conn = _cold(db, call_outcome_last="CALLEE_HUNGUP")
    _cr(db, conn, SAT_10 - timedelta(days=2), "CALLEE_HUNGUP", dur=51, connected=True, turns=6)
    assert (DP.repeat_refusal(conn, db, now=SAT_1430) or "").startswith("repeat_7day")
    # kill switch -> the 7-day rule applies to the unanswered lead again
    monkeypatch.setenv(U.ENV, "0")
    assert (DP.repeat_refusal(unans, db, now=SAT_1430) or "").startswith("repeat_7day")


def test_next_followup_date_respected(db):
    l = _cold(db, next_followup_date="2026-12-09")
    _cr(db, l, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    d = U.evaluate(db, l, now=SAT_1430)
    assert not d.due and "next_followup_date" in d.reason
    assert U.evaluate(db, l, now=utc(2026, 12, 9, 14, 30)).due


@pytest.mark.parametrize("kw", [
    dict(do_not_call=True), dict(status="DO_NOT_CONTACT"), dict(status="DISQUALIFIED"), dict(contact_status="OPTED_OUT"),
    dict(consent_status="REVOKED"), dict(phone="+918591977190"), dict(phone_trust="SIP_INVALID"),
    dict(phone_trust="QUARANTINED"), dict(phone_trust="DEAD_SERIES"),
    dict(call_outcome_last="NOT_INTERESTED"), dict(call_outcome_last="WRONG_NUMBER"),
    dict(call_outcome_last="WHATSAPP_OPT_IN"), dict(call_outcome_last="CATALOGUE_REQUESTED"),
    dict(consent_status="EXPLICIT"), dict(founder_callback_window="after 5 PM"), dict(outreach_stage="FOUNDER_CALL_REQUESTED"),
    dict(outreach_stage="DISQUALIFIED"),
])
def test_class_exclusions_hold(db, kw):
    l = _cold(db, **kw)
    _cr(db, l, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    d = U.evaluate(db, l, now=SAT_1430)
    assert not d.due and not d.in_class, (kw, d.state, d.reason)


def test_named_dnc_style_ids_and_day_holds(db):
    for lid in (3088, 3089, 3090, 3091, 3092):
        l = _cold(db, lead_id=lid, do_not_call=lid in (3088, 3089), status="DO_NOT_CONTACT" if lid == 3090 else
                  ("DISQUALIFIED" if lid in (3091, 3092) else "DISCOVERED"))
        _cr(db, l, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
        assert not U.evaluate(db, l, now=SAT_1430).due, lid
    for lid in (2710, 2627, 2823, 2847):
        l = _cold(db, lead_id=lid)
        _cr(db, l, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
        assert not U.evaluate(db, l, now=FRI_10 + timedelta(hours=3)).due
        assert U.evaluate(db, l, now=SAT_1430).due, lid


def test_founder_rows_and_catalogue_sent_leads_are_not_in_the_class(db):
    f = _cold(db); _cr(db, f, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480); _action(db, f, "CANCELLED")
    assert "founder-owned" in U.evaluate(db, f, now=SAT_1430).reason
    c = _cold(db, wa_sent_at=DELIVERED); _cr(db, c, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    assert U.evaluate(db, c, now=SAT_1430).state == "EXCLUDED" and "catalogue" in U.evaluate(db, c, now=SAT_1430).reason


def test_a_connected_or_definite_dial_leaves_the_class(db):
    l = _cold(db)
    _cr(db, l, utc(2026, 12, 2, 10, 0), "BUSY", sip=486)
    _cr(db, l, utc(2026, 12, 3, 10, 0), "CALLEE_HUNGUP", dur=51, connected=True, turns=6)
    d = U.evaluate(db, l, now=SAT_1430)
    assert not d.in_class and d.state == "NOT_CLASS"


def test_dispatch_faults_alone_do_not_make_a_lead_unanswered(db):
    l = _cold(db)
    _cr(db, l, utc(2026, 12, 3, 10, 0), "DISPATCH_FAILED", term="DISPATCH_ERROR")
    assert U.evaluate(db, l, now=SAT_1430).state == "NOT_CLASS"


def test_unanswered_kill_switch(db, monkeypatch):
    monkeypatch.setenv(U.ENV, "0")
    l = _cold(db); _cr(db, l, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    assert U.evaluate(db, l, now=SAT_1430).state == "DISABLED"
    assert U.select_due(db, (), now=SAT_1430) == []


def test_gate_unanswered_not_blocked_by_category_day_or_3_in_30(db, monkeypatch, tmp_path):
    """HoReCa cold leads are held to Wednesdays and 3 AI attempts / 30 days; the unanswered class is not."""
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "1")
    _dnd = tmp_path / "dnd.txt"
    _dnd.write_text("")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(_dnd))
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_1430)
    monkeypatch.setattr(SR, "_utcnow", lambda: SAT_1430)
    l = _cold(db, lead_id=4501)
    for at in (utc(2026, 11, 28, 10, 0), utc(2026, 12, 1, 13, 0), utc(2026, 12, 3, 10, 0), utc(2026, 12, 4, 17, 0)):
        _cr(db, l, at, "BUSY", sip=486)
        db.add(CallHistory(lead_id=l.id, call_date=at, status="NO_ANSWER"))
    db.commit()
    l.last_call_date = utc(2026, 12, 4, 17, 0)
    l.ai_retry_after = utc(2026, 12, 9, 10, 0)           # old category-day scheduler value: not read by this class
    db.commit()
    ok, why = fcp.may_place_ai_call(l)
    assert ok, why
    monkeypatch.setenv(U.ENV, "0")
    ok2, why2 = fcp.may_place_ai_call(l)
    assert not ok2, why2                                   # old gates (7-day / category day / 3-in-30) come back


def test_gate_unanswered_still_refused_when_not_due(db, monkeypatch):
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_1430)
    monkeypatch.setattr(SR, "_utcnow", lambda: SAT_1430)
    l = _cold(db)
    _cr(db, l, utc(2026, 12, 5, 13, 0), "BUSY", sip=486)           # same (afternoon) slot an hour ago
    ok, why = fcp.may_place_ai_call(l)
    assert not ok, why        # not due (same slot / 180-min gap): refused, whichever gate says so first


# ── Part D: #3110 shared-host false match ───────────────────────────────────────────────────────

def test_instagram_profile_is_not_the_same_business(db):
    new = _cold(db, lead_id=3110, outreach_stage="ELIGIBLE", call_outcome_last=None, company="Shivpur Head Cafe & Resort",
                website="https://www.instagram.com/p/DeYeFTtzFo-/", lead_source="lead_hunt_20261204_AM")
    other = _cold(db, company="Eat and out Muktsar", website="https://www.instagram.com/eat_and_out_restaurant_mkt")
    db.add(CallHistory(lead_id=other.id, call_date=FRI_10 - timedelta(days=1), status="NO_ANSWER"))
    db.commit()
    assert DR.recent_business_touch(db, new, now=FRI_10) is None
    assert W._same_business_touch(new, db, now=FRI_10) is None


def test_kill_switch_restores_shared_host_match(db, monkeypatch):
    monkeypatch.setenv("AI_SHARED_HOST_MATCH_FIX_ENABLED", "0")
    new = _cold(db, company="Shivpur Head Cafe & Resort", website="https://www.instagram.com/p/DeYeFTtzFo-/")
    other = _cold(db, company="Eat and out Muktsar", website="https://www.instagram.com/eat_and_out_restaurant_mkt")
    db.add(CallHistory(lead_id=other.id, call_date=FRI_10 - timedelta(days=1), status="NO_ANSWER"))
    db.commit()
    assert DR.recent_business_touch(db, new, now=FRI_10) == "call"


def test_genuine_same_business_still_blocks(db):
    a = _cold(db, company="Hotel Real Palace", website="https://www.hotelrealpalace.com/", phone="+919872200111")
    b = _cold(db, company="Hotel Real Palace Bathinda", website="https://hotelrealpalace.com", phone="+919872200222")
    c = _cold(db, company="Different Name", website="https://instagram.com/x", phone="+919872200111")   # same phone as a
    db.add(CallHistory(lead_id=b.id, call_date=FRI_10 - timedelta(days=1), status="NO_ANSWER"))
    db.commit()
    assert DR.recent_business_touch(db, a, now=FRI_10) == "call"          # same domain: genuine
    db.add(CallHistory(lead_id=a.id, call_date=FRI_10 - timedelta(days=1), status="NO_ANSWER"))
    db.commit()
    assert DR.recent_business_touch(db, c, now=FRI_10) == "call"          # same phone: genuine


def test_email_domain_rule_unchanged_by_shared_host_fix(db):
    # the email 7-day rule keeps keying on the website host (shared_hosts is only passed by the AI caller)
    a = _cold(db, company="IG one", website="https://instagram.com/one", email="ig1@example-ig1.com")
    ids = DR._related_ids(db, [a])
    assert a.id in ids


# ── picker integration (select_call_candidates) ─────────────────────────────────────────────────

def _pick(db, monkeypatch, now):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    import app.services.ai_call_cycle as acc
    admit(monkeypatch, db, db.query(B2BLead).all(), calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    monkeypatch.setattr(SR, "_utcnow", lambda: now)
    monkeypatch.setattr(fcp, "_utcnow", lambda: now)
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


def test_picker_order_catalogue_then_unanswered_then_cold_and_exclusions(db, monkeypatch):
    cat = _lead(db, company="CATALOGUE incl", next_followup_date="2026-12-03"); _action(db, cat, "PENDING")
    un = _cold(db, company="UNANSWERED retry")
    _cr(db, un, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    fresh = _lead(db, company="FRESH cold", wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None,
                  consent_status="UNKNOWN", next_followup_date=None, ai_call_count=0, last_call_date=None,
                  lead_source="Google Maps")
    dnc = _cold(db, company="UNANSWERED dnc", do_not_call=True); _cr(db, dnc, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    never = _cold(db, company="UNANSWERED never", phone="+918591977190"); _cr(db, never, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    quar = _cold(db, company="UNANSWERED quarantined", phone_trust="QUARANTINED"); _cr(db, quar, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    sethi = _cold(db, company="UNANSWERED sethi", lead_id=2710); _cr(db, sethi, utc(2026, 12, 3, 17, 0), "BUSY", sip=486)
    conn = _cold(db, company="CONNECTED 7day"); _cr(db, conn, utc(2026, 12, 3, 10, 0), "CALLEE_HUNGUP", dur=50, connected=True, turns=5)
    got = _pick(db, monkeypatch, SAT_1430)
    assert "CATALOGUE incl" in got and "UNANSWERED retry" in got
    assert got.index("CATALOGUE incl") < got.index("UNANSWERED retry")
    if "FRESH cold" in got:
        assert got.index("UNANSWERED retry") < got.index("FRESH cold")
    for bad in ("UNANSWERED dnc", "UNANSWERED never", "UNANSWERED quarantined", "CONNECTED 7day"):
        assert bad not in got, bad
    # 4 Dec: the Sethi lead (Hiten calls it himself) is never picked; from 5 Dec it can be
    got_fri = _pick(db, monkeypatch, utc(2026, 12, 4, 17, 0))
    assert "UNANSWERED sethi" not in got_fri
    got_sat = _pick(db, monkeypatch, SAT_1430)
    assert "UNANSWERED sethi" in got_sat


def test_picker_unanswered_kill_switch_restores_old_filtering(db, monkeypatch):
    un = _cold(db, company="UNANSWERED retry"); _cr(db, un, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    assert "UNANSWERED retry" in _pick(db, monkeypatch, SAT_1430)
    monkeypatch.setenv(U.ENV, "0")
    assert "UNANSWERED retry" not in _pick(db, monkeypatch, SAT_1430)       # 7-day drop again


def test_3110_style_lead_hunt_lead_is_dialable_and_not_seven_day_blocked(db, monkeypatch, tmp_path):
    _dnd = tmp_path / "dnd.txt"; _dnd.write_text("")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(_dnd))
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "1")
    new = _lead(db, lead_id=3110, company="Shivpur Head Cafe & Resort", wa_sent_at=None, outreach_stage="ELIGIBLE",
                call_outcome_last=None, consent_status="UNKNOWN", next_followup_date=None, ai_call_count=0,
                last_call_date=None, lead_source="lead_hunt_20261204_AM", website="https://www.instagram.com/p/DeYeFTtzFo-/")
    other = _cold(db, company="Eat and out", website="https://www.instagram.com/eat_and_out_restaurant_mkt")
    db.add(CallHistory(lead_id=other.id, call_date=FRI_10 - timedelta(days=1), status="NO_ANSWER")); db.commit()
    assert W.auto_dial_refusal(new, db, now=FRI_10) is None
    monkeypatch.setenv("AI_SHARED_HOST_MATCH_FIX_ENABLED", "0")
    assert (W.auto_dial_refusal(new, db, now=FRI_10) or "").startswith("SEVEN_DAY")


def test_picker_fresh_lead_hunt_lead_is_not_starved_behind_retries(db, monkeypatch):
    for i in range(5):
        u = _cold(db, company="UNANSWERED %d" % i); _cr(db, u, utc(2026, 12, 4, 17, 0), "BUSY", sip=486)
    hunt = _lead(db, company="HUNT fresh", wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None,
                 consent_status="UNKNOWN", next_followup_date=None, ai_call_count=0, last_call_date=None,
                 lead_source="lead_hunt_20261204_AM")
    got = _pick(db, monkeypatch, SAT_1430)
    assert "HUNT fresh" in got and "UNANSWERED 0" in got
    assert got.index("HUNT fresh") < got.index("UNANSWERED 0")


# ── Part E: 2:23 PM — release the four leads from founder-owned from 5 Dec ──────

def _four(db, lid, **kw):
    """A release-lead shaped like the live rows (pre-4-Dec founder/interest state)."""
    defaults = dict(
        wa_sent_at=None, lead_id=lid, outreach_stage="FOUNDER_CALL_REQUESTED",
        call_outcome_last="CALLBACK_REQUESTED", consent_status="UNKNOWN",
        status="DISCOVERED", contact_status="CONTACTABLE",
        last_call_date=utc(2026, 12, 2, 15, 39), ai_call_count=1,
        next_followup_date="2026-12-03", founder_callback_window=None,
    )
    if lid == 2710:
        defaults.update(company="Sethi Regency", founder_callback_window="after 12 PM",
                        call_outcome_last="HUMAN_HANDOFF",
                        call_summary="Prospect asked to speak with GM sir. Callback window after 12 PM.")
    elif lid == 2627:
        defaults.update(company="Sethi Fruits", founder_callback_window="evening",
                        last_call_date=utc(2026, 12, 1, 15, 48))
    elif lid == 2823:
        defaults.update(company="Manga Naan", outreach_stage="AI_INTEREST_DETECTED",
                        call_outcome_last="INTERESTED")
    elif lid == 2847:
        defaults.update(company="Subhash Fast Food", outreach_stage="AI_INTEREST_DETECTED",
                        call_outcome_last="INTERESTED", last_call_date=utc(2026, 12, 3, 11, 24),
                        next_followup_date="2026-12-04")
    defaults.update(kw)
    return _lead(db, **defaults)


@pytest.mark.parametrize("lid", [2710, 2627, 2823, 2847])
def test_four_still_held_on_4_dec_after_the_release(db, lid):
    l = _four(db, lid)
    assert SR.call_blocked(l, FRI_10) and "held on 2026-12-04" in SR.call_blocked(l, FRI_10)
    assert SR.call_blocked(l, FRI_1935)
    # founder-owned waiver is not active on 4 Dec
    assert not H4.release_active(l, FRI_10)
    _action(db, l, "PENDING")
    assert W.founder_owned_reason(l, db, now=FRI_10) is not None


@pytest.mark.parametrize("lid", [2627, 2823, 2847])
def test_three_founder_owned_is_waived_from_5_dec(db, lid):
    l = _four(db, lid)
    _action(db, l, "PENDING")
    db.add(WorkflowEvent(lead_id=l.id, event_type="FOUNDER_CALL_REQUESTED", actor="AI",
                         channel="call", payload={}, occurred_at=utc(2026, 12, 2, 15, 39)))
    db.commit()
    assert H4.release_active(l, SAT_1230)
    assert W.founder_owned_reason(l, db, now=SAT_1230) is None
    why = W.auto_dial_refusal(l, db, now=SAT_1230)
    assert why is None or not (why or "").startswith("FOUNDER_OWNED"), why


def test_release_kill_switch_restores_founder_owned_from_5_dec(db, monkeypatch):
    monkeypatch.setenv(H4.ENV, "0")
    l = _four(db, 2823)
    _action(db, l, "PENDING")
    assert not H4.release_active(l, SAT_1230)
    assert (W.auto_dial_refusal(l, db, now=SAT_1230) or "").startswith("FOUNDER_OWNED")


def test_other_founder_owned_leads_are_untouched(db):
    l = _lead(db, wa_sent_at=None, lead_id=1859, outreach_stage="FOUNDER_CALL_REQUESTED",
              call_outcome_last="CALLBACK_REQUESTED", consent_status="UNKNOWN")
    assert (W.founder_owned_reason(l, db, now=SAT_1230) or "").find("stays with Hiten") >= 0
    assert (W.auto_dial_refusal(l, db, now=SAT_1230) or "").startswith("FOUNDER_OWNED")


def test_pre_cutover_founder_request_does_not_block_the_released_three(db):
    l = _four(db, 2627)
    # last_call_date is 1 Dec — before the 4 Dec cutover
    assert H4.definite_outcome_since_cutover(l, db, now=SAT_1230) is None
    # 12:30 is before the evening slot, so auto_dial may still be clean of founder-owned
    assert W.founder_owned_reason(l, db, now=SAT_1230) is None


def test_definite_outcome_on_or_after_4_dec_blocks_at_pick_time(db):
    l = _four(db, 2823, last_call_date=FRI_10, call_outcome_last="NOT_INTERESTED",
              outreach_stage="AI_NOT_INTERESTED")
    why = H4.definite_outcome_since_cutover(l, db, now=SAT_1230)
    assert why and "NOT_INTERESTED" in why
    assert "NOT_INTERESTED" in (W.auto_dial_refusal(l, db, now=SAT_1230) or "")


def test_definite_call_result_on_4_dec_blocks_even_if_fields_were_old(db):
    l = _four(db, 2847)  # fields still say INTERESTED from 3 Dec
    _cr(db, l, FRI_10, "WRONG_NUMBER", connected=True)
    why = H4.definite_outcome_since_cutover(l, db, now=SAT_1230)
    assert why and "WRONG_NUMBER" in why


def test_2710_is_not_in_the_release_list_and_has_no_noon_rule_or_gm_hint(db):
    assert 2710 not in H4.RELEASE_IDS
    assert H4.RELEASE_IDS == frozenset({2627, 2823, 2847})
    l = _four(db, 2710)  # pre-DNC shape: founder-requested, "after 12 PM"
    assert not H4.release_active(l, SAT_10)
    assert not H4.release_active(l, SAT_1230)
    assert not H4.release_active(l, SAT_18)
    # 4 Dec date hold still applies; from 5 Dec standing_rules is silent (no noon rule)
    assert SR.call_blocked(l, FRI_10) and "2026-12-04" in SR.call_blocked(l, FRI_10)
    assert not SR.call_blocked(l, SAT_10)
    assert not SR.call_blocked(l, SAT_1230)
    assert not SR.call_blocked(l, SAT_18)
    assert not hasattr(H4, "GM_HINT")
    brief = BRIEF.build_call_brief(db, l, now=SAT_1230, rows=[])
    text = (brief.get("prompt_block") or "") + " " + (BRIEF.dispatch_fields(brief, "ref-2710").get("call_brief") or "")
    assert "GM's direct number" not in text and "best time to reach the GM" not in text
    # without DNC it is still founder-owned from 5 Dec (not released)
    _action(db, l, "PENDING")
    assert W.founder_owned_reason(l, db, now=SAT_1230) is not None
    assert (W.auto_dial_refusal(l, db, now=SAT_1230) or "").startswith("FOUNDER_OWNED")


@pytest.mark.parametrize("stop,needle", [
    (dict(status="DO_NOT_CONTACT"), "DO_NOT_CONTACT"),
    (dict(do_not_call=True), "do_not_call"),
    (dict(status="DISQUALIFIED"), "DISQUALIFIED"),
])
def test_dnc_beats_every_new_inclusion_rule(db, monkeypatch, stop, needle):
    """DO_NOT_CONTACT / do_not_call / disqualified beat every new inclusion path."""
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_18)
    monkeypatch.setattr(SR, "_utcnow", lambda: SAT_18)
    monkeypatch.setattr(H4, "_utcnow", lambda: SAT_18)
    monkeypatch.setattr(NCS, "_utcnow", lambda: SAT_18)

    # 1. founder-include-all + keep-trying (catalogue-sent, founder-callback row, unanswered)
    cat = _lead(db, **stop)
    _action(db, cat, "PENDING")
    _dial(db, cat, utc(2026, 12, 3, 10, 0), "UNANSWERED", "NO_ANSWER")
    dcat = C.evaluate(db, cat, now=SAT_18)
    assert not dcat.due, (stop, dcat.state, dcat.reason)
    assert needle.lower() in (dcat.reason or "").lower() or dcat.state == "EXCLUDED"

    # 2. tier C (no catalogue, unanswered)
    cold = _cold(db, **stop)
    _cr(db, cold, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    dcold = U.evaluate(db, cold, now=SAT_18)
    assert not dcold.due and not dcold.in_class, (stop, dcold.state, dcold.reason)

    # 3. held-release: a released lead (#2823) still cannot be dialled
    rel = _four(db, 2823, **stop)
    _action(db, rel, "PENDING")
    ok, why = fcp.may_place_ai_call(rel)
    assert not ok and needle.lower() in (why or "").lower(), (stop, ok, why)
    wr = W.auto_dial_refusal(rel, db, now=SAT_18) or why
    assert wr  # refused on at least one gate

    # 4. named callback slot cannot lift the stop
    slot = _lead(db, wa_sent_at=None, outreach_stage="AI_NO_ANSWER",
                 call_outcome_last="NO_ANSWER", consent_status="UNKNOWN",
                 founder_callback_window="after 5 PM", **stop)
    NCS.ensure_scheduled_callback(db, slot, "after 5 PM", now=SAT_10)
    ok, why = fcp.may_place_ai_call(slot)
    assert not ok and needle.lower() in (why or "").lower(), (stop, ok, why)

    # 5. shared-host fix cannot lift the stop (instagram URL is not "same business")
    insta = _lead(db, wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None,
                  consent_status="UNKNOWN", website="https://www.instagram.com/p/DeYeFTtzFo-/",
                  ai_call_count=0, last_call_date=None, **stop)
    ok, why = fcp.may_place_ai_call(insta)
    assert not ok and needle.lower() in (why or "").lower(), (stop, ok, why)


def test_2710_like_do_not_contact_is_refused_on_saturday(db, monkeypatch):
    """Live shape after 3:24 PM IST: #2710 Sethi Regency is DO_NOT_CONTACT,
    still FOUNDER_CALL_REQUESTED with window 'after 12 PM', no scheduled_callbacks."""
    l = _four(db, 2710, status="DO_NOT_CONTACT")
    assert 2710 not in H4.RELEASE_IDS
    assert not H4.release_active(l, SAT_18)
    assert db.query(ScheduledCallback).filter(ScheduledCallback.lead_id == 2710).count() == 0
    for now in (SAT_10, SAT_1230, SAT_18):
        monkeypatch.setattr(fcp, "_utcnow", lambda now=now: now)
        monkeypatch.setattr(SR, "_utcnow", lambda now=now: now)
        monkeypatch.setattr(H4, "_utcnow", lambda now=now: now)
        assert not SR.call_blocked(l, now)  # date hold and noon rule are both off on 5 Dec
        ok, why = fcp.may_place_ai_call(l)
        assert not ok and "DO_NOT_CONTACT" in why, (now, ok, why)
        assert not C.evaluate(db, l, now=now).due
        assert not U.evaluate(db, l, now=now).due
    brief = BRIEF.build_call_brief(db, l, now=SAT_1230, rows=[])
    assert "best time to reach the GM" not in (brief.get("prompt_block") or "")


def test_2627_is_not_in_tier_c_because_last_attempt_was_a_callback_request(db):
    """Live #2627 last outcome is CALLBACK_REQUESTED (connected), not unanswered.
    Tier C does not cover it; the named-slot / explicit-callback path does, and
    that path is already 7-day exempt. We do not add a #2627-only 7-day bypass."""
    l = _four(db, 2627)
    d = U.evaluate(db, l, now=SAT_18)
    assert not d.in_class
    assert fcp.is_explicit_callback(l, now=SAT_18)
    assert DP.exempt_reason(l, now=SAT_18) == "explicit_callback"
    assert DP.repeat_refusal(l, db, now=SAT_18) is None


# ── Part F: 2:25 PM — named callback slots vs keep-retrying ─────────────────────

def test_named_slot_parser_accepts_day_time_and_windows():
    # "call Monday" from Saturday 5 Dec 10:00 IST -> Monday 7 Dec 10:00 (Sun skipped for due-at if needed,
    # but Monday is a working day).
    slot = NCS.parse_slot("call Monday", now=SAT_10)
    assert slot and slot["date"] == "2026-12-07" and slot["start_ist"].hour == 10
    slot = NCS.parse_slot("after 5 PM", now=SAT_10)
    assert slot and slot["start_ist"].hour == 17 and slot["date"] == "2026-12-05"
    slot = NCS.parse_slot("evening", now=SAT_10)
    assert slot and slot["start_ist"].hour == 17 and slot["end_ist"].hour == 19
    slot = NCS.parse_slot("after 12 PM", now=SAT_10)
    assert slot and slot["start_ist"].hour == 12 and slot["date"] == "2026-12-05"
    # at 18:00, "after 12 PM" is still in the window (until 19:00)
    slot = NCS.parse_slot("after 12 PM", now=SAT_18)
    assert slot and slot["date"] == "2026-12-05" and slot["start_ist"].hour == 12
    # after close, next working day (Sunday 6 Dec is skipped -> Monday)
    slot = NCS.parse_slot("after 12 PM", now=utc(2026, 12, 5, 19, 5))
    assert slot and slot["date"] == "2026-12-07" and slot["start_ist"].hour == 12


def test_vague_later_is_not_a_named_slot():
    assert not NCS.is_named_slot("later")
    assert not NCS.is_named_slot("call back later")
    assert not NCS.is_named_slot("call me sometime")
    assert NCS.parse_slot("later", now=SAT_10) is None
    assert NCS.parse_slot("call back later", now=SAT_10) is None


def test_ensure_scheduled_callback_writes_a_row_and_does_not_change_founder_stage(db):
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER",
              consent_status="UNKNOWN", founder_callback_window="call Monday")
    stage = l.outreach_stage
    row = NCS.ensure_scheduled_callback(db, l, "call Monday", now=SAT_10)
    assert row is not None and row.callback_status == "CALLBACK_SCHEDULED"
    assert row.callback_date == "2026-12-07"
    assert l.ai_retry_after == row.callback_window_start
    assert l.outreach_stage == stage  # never rewritten to CALLBACK / FOUNDER_CALL_REQUESTED
    # idempotent: same statement refreshes rather than stacking open rows
    NCS.ensure_scheduled_callback(db, l, "call Monday", now=SAT_10)
    open_rows = db.query(ScheduledCallback).filter(
        ScheduledCallback.lead_id == l.id,
        ScheduledCallback.callback_status.in_(["CALLBACK_SCHEDULED", "CALLBACK_DUE", "CALLBACK_REQUESTED"]),
    ).all()
    assert len(open_rows) == 1


def test_vague_later_does_not_get_a_scheduled_row_and_stays_founder_requested(db):
    l = _lead(db, wa_sent_at=None, lead_id=3108, company="New Leaf Hotel",
              outreach_stage="FOUNDER_CALL_REQUESTED", call_outcome_last="CALLBACK_REQUESTED",
              consent_status="UNKNOWN", founder_callback_window="later",
              last_call_date=FRI_10, call_summary="asked to call back later. No specific time given, just 'later'.")
    assert NCS.ensure_scheduled_callback(db, l, "later", now=SAT_10) is None
    assert db.query(ScheduledCallback).filter(ScheduledCallback.lead_id == l.id).count() == 0
    assert l.outreach_stage == "FOUNDER_CALL_REQUESTED"
    assert not fcp.is_explicit_callback(l, now=SAT_10)
    # catalogue / tier C do not keep retrying it
    assert not C.evaluate(db, l, now=SAT_10).due
    assert not U.evaluate(db, l, now=SAT_10).in_class


def test_named_slot_leaves_the_keep_trying_loops_and_is_a_due_callback_at_the_slot(db):
    l = _lead(db, wa_sent_at=DELIVERED, outreach_stage="AI_INTEREST_DETECTED",
              call_outcome_last="WHATSAPP_OPT_IN", consent_status="EXPLICIT",
              founder_callback_window="after 5 PM")
    # catalogue loop does not retry before (or instead of) the slot
    d = C.evaluate(db, l, now=SAT_10)
    assert not d.due and "callback" in (d.reason or "").lower()
    # at 10:00 the slot is not due; at 17:00 it is a due explicit callback
    assert fcp.is_explicit_callback(l, now=SAT_10)
    due = fcp.callback_due_at(l, now=SAT_10)
    assert due == utc(2026, 12, 5, 17, 0)
    assert due > SAT_10
    assert fcp.callback_due_at(l, now=SAT_18) <= SAT_18
    # tier C also refuses (window on record)
    cold = _cold(db, founder_callback_window="evening")
    _cr(db, cold, utc(2026, 12, 3, 10, 0), "NO_ANSWER", sip=480)
    assert not U.evaluate(db, cold, now=SAT_1430).due
    assert "callback" in U.evaluate(db, cold, now=SAT_1430).reason


def test_unanswered_at_the_slot_retries_same_window_next_working_day(db):
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_CALLBACK_REQUESTED",
              call_outcome_last="CALLBACK_REQUESTED", consent_status="UNKNOWN",
              founder_callback_window="after 5 PM")
    NCS.ensure_scheduled_callback(db, l, "after 5 PM", now=SAT_10)
    still = NCS.roll_after_unanswered(db, l, now=SAT_18)
    assert still and still["date"] == "2026-12-05"  # still inside today's window
    rolled = NCS.roll_after_unanswered(db, l, now=utc(2026, 12, 5, 19, 5), force_next=True)
    assert rolled and rolled["date"] == "2026-12-07"
    assert rolled["start_ist"].hour == 17
    assert l.ai_retry_after == rolled["start_utc"]


def test_record_ai_outcome_rolls_named_slot_not_72h(db, monkeypatch):
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_CALLBACK_REQUESTED",
              call_outcome_last="CALLBACK_REQUESTED", consent_status="UNKNOWN",
              founder_callback_window="after 5 PM", callback_retry_count=1)
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(2026, 12, 5, 19, 5))
    monkeypatch.setattr(NCS, "_utcnow", lambda: utc(2026, 12, 5, 19, 5))
    fcp.record_ai_outcome(l, db, "NO_ANSWER", summary="no reply")
    assert l.founder_callback_window == "after 5 PM"  # window kept
    assert l.ai_retry_after == utc(2026, 12, 7, 17, 0)


def test_record_ai_outcome_schedules_evening_and_leaves_later_to_founder(db, monkeypatch):
    monkeypatch.setattr(fcp, "_utcnow", lambda: SAT_10)
    monkeypatch.setattr(NCS, "_utcnow", lambda: SAT_10)
    ev = _lead(db, wa_sent_at=None, outreach_stage="ELIGIBLE",
               call_outcome_last="", consent_status="UNKNOWN", ai_call_count=0)
    fcp.record_ai_outcome(ev, db, "CALLBACK_REQUESTED",
                          summary="Prospect requested a callback in the evening.",
                          callback_window="evening",
                          call_meta={"call_ref": "t-evening"})
    rows = db.query(ScheduledCallback).filter(ScheduledCallback.lead_id == ev.id).all()
    assert rows and rows[0].callback_status == "CALLBACK_SCHEDULED"
    assert ev.ai_retry_after == utc(2026, 12, 5, 17, 0)
    # vague later: no row, automated calling held; existing path sets FOUNDER_CALL_REQUESTED
    later = _lead(db, wa_sent_at=None, outreach_stage="ELIGIBLE",
                  call_outcome_last="", consent_status="UNKNOWN", ai_call_count=0)
    fcp.record_ai_outcome(later, db, "CALLBACK_REQUESTED",
                          summary="asked to call back later. No specific time given, just 'later'.",
                          callback_window="later",
                          call_meta={"call_ref": "t-later"})
    assert db.query(ScheduledCallback).filter(ScheduledCallback.lead_id == later.id).count() == 0
    assert later.ai_retry_after is None
    assert later.founder_callback_window == "later"
    assert later.outreach_stage == "FOUNDER_CALL_REQUESTED"


def test_named_slot_kill_switch_disables_evening_as_explicit(db, monkeypatch):
    monkeypatch.setenv(NCS.ENV, "0")
    l = _four(db, 2627)
    assert not NCS.is_named_slot("evening") or not NCS.enabled()
    assert NCS.parse_slot("evening", now=SAT_18) is None
    assert not fcp.is_explicit_callback(l, now=SAT_18) or fcp.parse_callback_datetime("evening", SAT_18)
    # parse_callback_datetime("evening") is None, so is_explicit_callback is False when switch is off
    assert not fcp.is_explicit_callback(l, now=SAT_18)
