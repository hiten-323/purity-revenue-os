"""7 Dec 2026 (Hiten 16:41 IST): Sunday is follow-up only, 11:00-18:00 IST.

No new leads / no cold emails or cold calls on Sunday. Due follow-up emails and
AI call retries (late morning, afternoon, evening) run 11:00-18:00 IST. A
callback the lead asked for at a specific time is above all (TRAI 09:00-21:00).
Monday and Saturday are distributor/wholesaler new-lead days.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")


def _ist(h, m, day=13, month=12, year=2026):
    return datetime(year, month, day, h, m, tzinfo=IST)


# 13 Dec 2026 is a Sunday
def _utc(h, m, day=13):
    return _ist(h, m, day).astimezone(timezone.utc).replace(tzinfo=None)


def test_business_hours_sunday_followup_window():
    from app.services import business_hours as bh
    assert bh.sunday_followup_open(_ist(10, 59)) is False
    assert bh.sunday_followup_open(_ist(11, 0)) is True
    assert bh.sunday_followup_open(_ist(17, 59)) is True
    assert bh.sunday_followup_open(_ist(18, 0)) is False
    assert bh.is_sunday(_ist(12, 0)) is True
    # Monday unchanged
    assert bh.sunday_followup_open(_ist(12, 0, day=7)) is False
    assert bh.is_open(_ist(19, 20, day=7)) is True  # is_open uses <= end 19:30


def test_whatsapp_pacer_sunday_and_weekday():
    from app.services import whatsapp_pacer as wp
    assert wp.in_hours(_ist(12, 0)) is True          # Sunday noon
    assert wp.in_hours(_ist(10, 59)) is False
    assert wp.in_hours(_ist(18, 0)) is False
    assert wp.in_hours(_ist(19, 15, day=7)) is True  # Monday
    assert wp.in_hours(_ist(19, 31, day=7)) is False


def test_auto_send_and_send_queue_sunday_window():
    from app.services import auto_send, send_queue
    assert auto_send.in_window(_ist(12, 0)) is True
    assert auto_send.in_window(_ist(10, 0)) is False
    assert auto_send.in_window(_ist(19, 20, day=7)) is True
    why = send_queue._email_window_hold_reason(_ist(12, 0))
    assert why == ""
    why = send_queue._email_window_hold_reason(_ist(10, 30))
    assert "11:00" in why
    why = send_queue._email_window_hold_reason(_ist(18, 1))
    assert "Sunday" in why
    why = send_queue._email_window_hold_reason(_ist(12, 0, day=7))
    assert why == ""


def test_daily_new_leads_cap_zero_on_sunday():
    from app.services.call_intelligence import daily_new_leads as dnl
    assert dnl.cap(now=_utc(12, 0)) == 0
    # Monday (7 Dec 2026) still 30
    assert dnl.cap(now=_utc(12, 0, day=7)) == 30


def test_human_pace_sunday_blocks_new_allows_followup():
    from app.services import human_pace as hp
    assert hp.sunday_new_lead_blocked(_ist(12, 0).timestamp()) or hp.sunday_new_lead_blocked(_utc(12, 0))
    ok, why = hp.reserve_server_slot(now=_ist(12, 0).timestamp(), kind="")
    assert ok is False and "Sunday" in why and "follow-up only" in why
    # follow-up reservation is allowed even without a box ledger (test mode)
    ok, why = hp.reserve_server_slot(now=_ist(12, 0).timestamp(), kind="followup")
    assert ok is True, why


def test_call_hours_sunday_window_and_callback_priority(monkeypatch):
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setenv("AI_CALL_BUSINESS_HOURS", "1")
    monkeypatch.delenv("AI_CALL_ALLOW_SUNDAY", raising=False)
    # 14 Dec 2026: AI dials are Mon-Sat only; the Sunday window is off unless AI_CALL_SUNDAY_FOLLOWUP=1.
    monkeypatch.delenv("AI_CALL_SUNDAY_FOLLOWUP", raising=False)
    assert fcp.call_hours_open(_utc(12, 0))[0] is False
    monkeypatch.setenv("AI_CALL_SUNDAY_FOLLOWUP", "1")
    assert fcp.call_hours_open(_utc(12, 0))[0] is True
    assert fcp.call_hours_open(_utc(10, 59))[0] is False
    assert fcp.call_hours_open(_utc(18, 0))[0] is False
    # weekday 19:20 still open, 19:40 closed
    assert fcp.call_hours_open(_utc(19, 20, day=7))[0] is True
    assert fcp.call_hours_open(_utc(19, 40, day=7))[0] is False


def test_contact_and_outbound_policy_sunday():
    from app.services import contact_eligibility, outbound_calling_policy as ocp
    lead = SimpleNamespace(phone="+919876501234", do_not_call=False, status="ELIGIBLE",
                           phone_trust="", call_outcome_last=None, ai_call_count=1)
    # contact_eligibility also checks suppression / attempt caps; we only assert the hours branch
    # by using a time outside Sunday window
    ok, why = contact_eligibility.check_voice_eligibility(lead, db=None, now=_ist(10, 0))
    assert ok is False and "Sunday" in why
    assert ocp.window_open(_ist(12, 0)) is True
    assert ocp.window_open(_ist(18, 0)) is False
    assert ocp.window_open(_ist(12, 0, day=7)) is True


def test_catalogue_followup_sunday_window():
    from app.services.call_intelligence import catalogue_followup_call as cfc
    assert cfc.in_window(_utc(12, 0))[0] is True
    assert cfc.in_window(_utc(10, 0))[0] is False
    assert cfc.in_window(_utc(18, 0))[0] is False
    assert cfc.in_window(_utc(12, 0, day=7))[0] is True


def test_cold_retry_distributor_mon_and_sat_not_sunday_first_dial(monkeypatch):
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "1")
    monkeypatch.setenv("AI_CALL_TOD_RETRY_ROTATION", "1")
    from app.services import cold_retry_policy as crp
    lead = SimpleNamespace(searched_category="distributor", division="wholesaler", segment="",
                           company="Test Distributors", maps_types="",
                           call_outcome_last="NO_ANSWER", outreach_stage="AI_NO_ANSWER",
                           phone="+919876501234", ai_call_count=1, last_call_date=datetime.utcnow())
    days, why = crp.category_call_days(lead)
    assert 0 in days and 5 in days, (days, why)   # Mon and Sat
    assert 6 not in days
    # first/cold (non-TOD) Sunday refusal — use a lead tod_governs may or may not accept;
    # the Sunday first-dial message is on the non-tod branch. A never-called lead:
    fresh = SimpleNamespace(searched_category="distributor", division="", segment="",
                            company="Fresh Wholesale", maps_types="",
                            call_outcome_last=None, outreach_stage="ELIGIBLE",
                            phone="+919876501299", ai_call_count=0, last_call_date=None)
    why = crp.refusal(fresh, db=None, now=_utc(12, 0))
    assert why and "Sunday" in why and "no new/cold" in why.lower() or (why and "Sunday" in why)


def test_cold_retry_tod_allows_sunday_slot(monkeypatch):
    from app.services import cold_retry_policy as crp
    # SUNDAY_SLOTS exist and late-morning 11-13 is a bucket
    assert crp._sunday_bucket(_ist(11, 30).replace(tzinfo=None)) == 0
    assert crp._sunday_bucket(_ist(18, 0).replace(tzinfo=None)) is None
    ist_naive = datetime(2026, 12, 13, 12, 0)
    assert crp.slot_of(ist_naive) is not None


def test_callback_scheduler_sunday_window():
    from app.services import callback_scheduler as cs
    assert cs.is_in_business_hours(_ist(12, 0)) is True
    assert cs.is_in_business_hours(_ist(10, 0)) is False
    nxt = cs.next_business_hours_window(_ist(10, 0))
    assert nxt.hour == 11 and nxt.minute == 0 and nxt.weekday() == 6
    nxt = cs.next_business_hours_window(_ist(18, 1))
    assert nxt.weekday() == 0 and nxt.hour == 9  # Monday 09:30
    assert nxt.minute == 30


def test_institutions_thursday_cafes_bakeries_wednesday():
    from app.services import cold_retry_policy as crp
    from types import SimpleNamespace

    def days_for(key, company=""):
        lead = SimpleNamespace(searched_category=key, division=key, segment=key,
                               company=company or key, maps_types="")
        return crp.category_call_days(lead)

    # Thursday = 3
    for key in ("school", "college", "hospital", "institution", "institutional_buyer"):
        days, why = days_for(key)
        assert 3 in days and 5 not in days, (key, days, why)

    # Wednesday = 2 (instant-coffee cafe names must not trip the bean-only hold)
    for key, company in (("bakery", "Sunrise Bakery"), ("cafe", "Quick Cafe Cold Coffee"),
                         ("coffee_shop", "Town Coffee Shop")):
        days, why = days_for(key, company)
        assert 2 in days and 5 not in days, (key, days, why)

    # Mon/Sat distributors unchanged
    days, why = days_for("distributor", "Test Distributors")
    assert days == [0, 5], (days, why)
    days, why = days_for("wholesaler", "Test Wholesale")
    assert 0 in days and 5 in days, (days, why)
    assert crp.group_days("distributor") == [0, 5]
    assert crp.group_days("horeca") == [2]
    assert crp.group_days("offices_gifting") == [3]
    assert crp.group_days("saturday_focus") == []
