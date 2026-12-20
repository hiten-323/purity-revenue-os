"""16 Dec 2026 (Hiten t926u "all"): morning call list tier (call_intelligence/morning_call_list.py)."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from app.services.call_intelligence import morning_call_list as mcl

NOW = datetime(2026, 12, 17, 4, 5)        # 09:35 IST, Thu 17 Dec


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "morning_call_list.json"
    p.write_text(json.dumps({"not_before_ist": "09:30", "respect_3in30": True, "lists": [
        {"date": "2026-12-16", "lead_ids": [1, 2]},
        {"date": "2026-12-17", "lead_ids": [3294, 3308, "99", 3294, 3190]},
    ]}))
    monkeypatch.setenv("AI_MORNING_CALL_LIST_FILE", str(p))
    monkeypatch.delenv("AI_MORNING_CALL_LIST_ENABLED", raising=False)
    mcl._cache.update(path=None, mtime=None, data=None)
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setattr(fcp, "is_explicit_callback", lambda lead, now=None: bool(getattr(lead, "_cb", False)))
    from app.services.call_intelligence import named_callback_slot as ncs
    monkeypatch.setattr(ncs, "waiting_reason", lambda lead, now=None: None)
    from app.services import warm_call_policy as wcp
    monkeypatch.setattr(wcp, "_hold_reason", lambda lead: getattr(lead, "_hold", None))
    return p


def lead(i, **kw):
    d = dict(id=i, last_call_date=datetime(2026, 12, 16, 10, 35), ai_retry_after=None, do_not_call=False,
             founder_callback_window=None, callback_retry_count=0, outreach_stage="AI_NO_ANSWER", status="DISCOVERED")
    d.update(kw)
    return NS(**d)


def test_date_scoped_ordered_dedup():
    assert mcl.ids_for_date(NOW) == [3294, 3308, 99, 3190]
    assert mcl.ids_for_date(NOW - timedelta(days=1)) == [1, 2]
    assert mcl.ids_for_date(NOW + timedelta(days=1)) == []


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("AI_MORNING_CALL_LIST_ENABLED", "0")
    assert mcl.ids_for_date(NOW) == []
    assert not mcl.is_active(lead(3294), NOW)


def test_active_first_dial_of_day_only():
    assert mcl.is_active(lead(3294), NOW)
    dialled = lead(3294, last_call_date=NOW - timedelta(minutes=20))
    assert "already dialled today" in mcl.refusal(dialled, NOW)


def test_window_opens_0930_ist():
    assert "opens" in mcl.refusal(lead(3294), datetime(2026, 12, 17, 3, 50))   # 09:20 IST


def test_standard_retry_stamp_lifted_nonstandard_kept():
    last = datetime(2026, 12, 16, 10, 42)
    assert mcl.is_active(lead(3308, last_call_date=last, ai_retry_after=last + timedelta(hours=72)), NOW)
    held = lead(3190, last_call_date=datetime(2026, 12, 15, 4, 52), ai_retry_after=datetime(2026, 12, 22, 8, 30))
    assert "scheduled retry kept" in mcl.refusal(held, NOW)


def test_callbacks_holds_founder_dnc_win():
    assert "callback" in mcl.refusal(lead(3294, _cb=True), NOW)
    assert "callback window" in mcl.refusal(lead(3294, founder_callback_window="tomorrow 4 pm"), NOW)
    assert mcl.refusal(lead(3294, _hold="HOLD: until 2026-12-28"), NOW).startswith("HOLD")
    assert "founder-owned" in mcl.refusal(lead(3294, outreach_stage="FOUNDER_CALL_REQUESTED"), NOW)
    assert mcl.refusal(lead(3294, do_not_call=True), NOW) == "do_not_call"
    assert "not on today's" in mcl.refusal(lead(3228), NOW)


def test_dial_priority_exemption_only_while_active():
    from app.services import dial_priority_7day as dp7
    assert dp7.exempt_reason(lead(3294), NOW) == "morning_call_list"
    assert dp7.exempt_reason(lead(3294, last_call_date=NOW - timedelta(minutes=5)), NOW) != "morning_call_list"
