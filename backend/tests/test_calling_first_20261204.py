"""4 Dec 2026 ~9 PM IST (Hiten 8:57 PM IST via Vrini):
  1) calling-first: the category-day rotation is no longer a refusal for any AI dial (cold first
     dials and retries included); holds, 7-day rule, slots, hours, DNC etc. unchanged.
  2) date-scoped warm-first list (config/warm_first_list.json) for Sat 5 Dec: listed leads first,
     7-day repeat rule lifted for them only.
Offline: in-memory SQLite, never dials, never sends."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import cold_retry_policy as crp
from app.services import founder_call_pipeline as fcp
from app.services import dial_priority_7day as dp7
from app.services.call_intelligence import warm_first_list as wfl
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)
FRI = datetime(2026, 12, 4, 10, 0) - IST          # Fri 4 Dec 10:00 IST (exports day)
SAT10 = datetime(2026, 12, 5, 10, 0) - IST        # Sat 5 Dec 10:00 IST
SAT1230 = datetime(2026, 12, 5, 12, 30) - IST
SAT20 = datetime(2026, 12, 5, 20, 0) - IST
SUN = datetime(2026, 12, 6, 10, 0) - IST
MON = datetime(2026, 12, 7, 10, 0) - IST


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.delenv(crp.LEAD_HUNT_CATDAY_EXEMPT_ENV, raising=False)
    monkeypatch.delenv("AI_DIAL_PRIORITY_7DAY_ENABLED", raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "1")
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")
    monkeypatch.setenv("AI_CATEGORY_DAY_GATE_DISABLED", "1")
    monkeypatch.setenv("AI_WARM_FIRST_LIST_ENABLED", "1")
    monkeypatch.setenv("AI_WARM_FIRST_LIST_FILE", str(tmp_path / "warm_first_list.json"))


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    from app.services.call_intelligence.models import ensure_for_session
    ensure_for_session(s)
    crp.ensure_tables(s)
    s.commit()
    yield s
    s.close()
    eng.dispose()


_n = [0]


def _lead(db, **kw):
    _n[0] += 1
    base = dict(
        company="Lead %d" % _n[0],
        phone="+9198733%05d" % _n[0],
        searched_category="horeca", segment="horeca", division="horeca",
        outreach_stage="ELIGIBLE", consent_status="UNKNOWN", contact_status="CONTACTABLE",
        status="DISCOVERED", ai_call_count=0, distance_from_origin=1.0, lead_source="Google Maps",
    )
    base.update(kw)
    l = B2BLead(**base)
    db.add(l)
    db.commit()
    return l


def _cfg(entries):
    p = os.environ["AI_WARM_FIRST_LIST_FILE"]
    with open(p, "w") as fh:
        json.dump({"entries": entries}, fh)
    st = os.stat(p)
    os.utime(p, (st.st_atime, st.st_mtime + 1 + len(entries)))   # bust the mtime cache
    wfl._cache.update(path=None, mtime=None, data=None)


def _gate(monkeypatch, lead, now=FRI):
    monkeypatch.setattr(fcp, "_utcnow", lambda: now)
    return fcp.may_place_ai_call(lead)


def _pick(db, monkeypatch, now=FRI):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    import app.services.ai_call_cycle as acc
    admit(monkeypatch, db, db.query(B2BLead).all(), calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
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


# ------------------------------------------------------------------ 1. calling-first
def test_switch_default_on_when_unset(monkeypatch):
    monkeypatch.delenv("AI_CATEGORY_DAY_GATE_DISABLED", raising=False)
    assert crp.category_day_gate_disabled() is True


def test_cold_first_dial_off_category_day_is_allowed(db, monkeypatch):
    l = _lead(db, company="Plain Hotel")                       # horeca = Wed, today Fri
    assert crp.skip_category_day(l)
    assert crp.refusal(l, db, now=FRI) is None
    ok, why = _gate(monkeypatch, l)
    assert ok or "category day" not in why, why
    assert "Plain Hotel" in _pick(db, monkeypatch)


def test_saturday_grocery_and_distributor_first_dials_allowed(db, monkeypatch):
    g = _lead(db, company="Kirana One", searched_category="grocery", segment="grocery", division="grocery")
    d = _lead(db, company="Dist One", searched_category="distributor", segment="distributor", division="distributor")
    for l in (g, d):
        assert crp.refusal(l, db, now=SAT10) is None
    names = _pick(db, monkeypatch, now=SAT10)
    assert "Kirana One" in names and "Dist One" in names


def test_kill_switch_restores_category_day_refusal(db, monkeypatch):
    monkeypatch.setenv("AI_CATEGORY_DAY_GATE_DISABLED", "0")
    l = _lead(db, company="Plain Hotel 2")
    why = crp.refusal(l, db, now=FRI)
    assert why and "not this lead's category day" in why
    assert "Plain Hotel 2" not in _pick(db, monkeypatch)


def test_lead_hunt_exemption_still_works_with_switch_off(db, monkeypatch):
    monkeypatch.setenv("AI_CATEGORY_DAY_GATE_DISABLED", "0")
    l = _lead(db, company="LH Hotel", lead_source="lead_hunt_20261203_AM")
    assert crp.refusal(l, db, now=FRI) is None


def test_config_held_category_stays_held(db, monkeypatch):
    l = _lead(db, company="FM Co", searched_category="facility_management", segment="facility_management",
              division="facility_management")
    why = crp.refusal(l, db, now=FRI)
    assert why and why.startswith("COLD_RETRY_HELD"), why
    assert "FM Co" not in _pick(db, monkeypatch)


def test_unmapped_non_lead_hunt_category_stays_held(db, monkeypatch):
    l = _lead(db, company="Weird Co", searched_category="zz_unmapped_xyz", segment="zz_unmapped_xyz",
              division="zz_unmapped_xyz")
    why = crp.refusal(l, db, now=FRI)
    assert why and why.startswith("COLD_RETRY_HELD"), why


def test_sunday_and_after_hours_still_refused(db, monkeypatch):
    l = _lead(db, company="Hours Hotel")
    assert crp.refusal(l, db, now=SUN)
    assert crp.refusal(l, db, now=SAT20)


def test_7day_rule_still_applies_to_general_leads(db, monkeypatch):
    l = _lead(db, company="Recent Hotel", outreach_stage="AI_NO_ANSWER", ai_call_count=1,
              call_outcome_last="CALLBACK_REQUESTED", last_call_date=SAT10 - timedelta(days=2))
    assert dp7.repeat_refusal(l, db, now=SAT10) is not None
    assert "Recent Hotel" not in _pick(db, monkeypatch, now=SAT10)


def test_next_attempt_uses_any_calling_day(db, monkeypatch):
    l = _lead(db, company="Next Hotel", outreach_stage="AI_NO_ANSWER", ai_call_count=1,
              last_call_date=FRI - timedelta(days=8))
    nxt, slot = crp.next_attempt(l, db, now=FRI)
    assert nxt is not None and nxt.date() == (FRI + IST).date(), (nxt, slot)


def test_category_day_still_orders_as_tie_break():
    from app.services.lead_ordering import category_day_rank
    a = B2BLead(company="A", searched_category="horeca", segment="horeca", division="horeca")
    b = B2BLead(company="B", searched_category="exporter", segment="exporter", division="exporter")
    assert category_day_rank(b, now_utc=FRI) < category_day_rank(a, now_utc=FRI)


# ------------------------------------------------------------------ 2. warm-first list
def test_entries_only_on_valid_date_and_enabled(db):
    _cfg([{"lead_id": 11, "valid_date": "2026-12-05"},
          {"lead_id": 12, "valid_date": "2026-12-05", "enabled": False},
          {"lead_id": 13, "valid_date": "2026-12-06"}])
    assert [e["lead_id"] for e in wfl.entries_for_date(SAT10)] == [11]
    assert wfl.entries_for_date(FRI) == []
    assert wfl.entries_for_date(MON) == []


def test_kill_switch_empties_list(monkeypatch):
    _cfg([{"lead_id": 11, "valid_date": "2026-12-05"}])
    monkeypatch.setenv("AI_WARM_FIRST_LIST_ENABLED", "0")
    assert wfl.entries_for_date(SAT10) == []


def test_missing_or_bad_config_is_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_WARM_FIRST_LIST_FILE", str(tmp_path / "nope.json"))
    assert wfl.entries_for_date(SAT10) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    monkeypatch.setenv("AI_WARM_FIRST_LIST_FILE", str(bad))
    wfl._cache.update(path=None, mtime=None, data=None)
    assert wfl.entries_for_date(SAT10) == []


def test_window_not_before(db):
    l = _lead(db, company="Noon Hotel")
    _cfg([{"lead_id": l.id, "valid_date": "2026-12-05", "not_before_ist": "12:00"}])
    assert not wfl.is_active(l, SAT10)
    assert wfl.is_active(l, SAT1230)


def test_listed_lead_skips_7day_only(db, monkeypatch):
    l = _lead(db, company="Warm Hotel", outreach_stage="AI_NO_ANSWER", ai_call_count=1,
              call_outcome_last="CALLBACK_REQUESTED", last_call_date=SAT10 - timedelta(days=3))
    assert dp7.repeat_refusal(l, db, now=SAT10) is not None
    _cfg([{"lead_id": l.id, "valid_date": "2026-12-05"}])
    assert dp7.exempt_reason(l, SAT10) == "warm_first_list"
    assert dp7.repeat_refusal(l, db, now=SAT10) is None
    # not on another day
    assert dp7.exempt_reason(l, MON) != "warm_first_list"


def test_listed_lead_goes_first_in_queue(db, monkeypatch):
    _lead(db, company="Cold A", distance_from_origin=0.5)
    _lead(db, company="Cold B", distance_from_origin=0.6)
    w = _lead(db, company="Warm First", distance_from_origin=90.0, outreach_stage="AI_INTEREST_DETECTED",
              call_outcome_last="INTERESTED", ai_call_count=1, last_call_date=SAT10 - timedelta(days=2),
              next_followup_date="2026-12-20")
    before = _pick(db, monkeypatch, now=SAT10)
    assert "Warm First" not in before[:1]
    _cfg([{"lead_id": w.id, "valid_date": "2026-12-05"}])
    after = _pick(db, monkeypatch, now=SAT10)
    assert after and after[0] == "Warm First", after
    assert after.count("Warm First") == 1


def test_listed_dnc_lead_is_never_picked(db, monkeypatch):
    d = _lead(db, company="DNC Regency", do_not_call=True, status="DO_NOT_CONTACT")
    _cfg([{"lead_id": d.id, "valid_date": "2026-12-05", "not_before_ist": "12:00"}])
    assert "DNC Regency" not in _pick(db, monkeypatch, now=SAT1230)
    ok, why = _gate(monkeypatch, d, now=SAT1230)
    assert not ok


def test_listed_lead_with_3_in_30_still_cooled(db, monkeypatch):
    w = _lead(db, company="Cooled Warm", outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED",
              ai_call_count=3, last_call_date=SAT10 - timedelta(days=2), next_followup_date="2026-12-20")
    from app.services.call_intelligence.models import CallResult
    for k in (2, 5, 9):
        db.add(CallResult(lead_id=w.id, call_id="t-%d-%d" % (w.id, k), started_at=SAT10 - timedelta(days=k),
                          outcome="NO_ANSWER", status="FINAL"))
    db.commit()
    _cfg([{"lead_id": w.id, "valid_date": "2026-12-05"}])
    assert "Cooled Warm" not in _pick(db, monkeypatch, now=SAT10)


def test_founder_waiver_only_when_explicit(db):
    l = _lead(db, company="Toor-like", lead_owner="Hiten")
    _cfg([{"lead_id": l.id, "valid_date": "2026-12-05"}])
    assert not wfl.founder_waived(l, SAT10)
    from app.services.call_intelligence import held_four_release as h4
    os.environ["AI_HELD_FOUR_RELEASE_ENABLED"] = "1"
    try:
        assert not h4.founder_owned_waived(l, SAT10)
        _cfg([{"lead_id": l.id, "valid_date": "2026-12-05", "waive_founder_owned": True}])
        assert wfl.founder_waived(l, SAT10)
        assert h4.founder_owned_waived(l, SAT10)
        assert not h4.founder_owned_waived(l, MON)
    finally:
        os.environ["AI_HELD_FOUR_RELEASE_ENABLED"] = "0"


def test_brief_hint_prepended_and_survives_cut(db):
    from app.services.call_intelligence import brief as B
    l = _lead(db, company="Subhash-like", outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED")
    hint = "WARM FOLLOW-UP: ask one clear yes/no: may we send our catalogue on WhatsApp to this number?"
    _cfg([{"lead_id": l.id, "valid_date": "2026-12-05", "call_brief_hint": hint}])
    b = B.build_call_brief(db, l, now=SAT10)
    assert b["prompt_block"].startswith(hint)
    assert len(b["prompt_block"]) <= 1200
    b2 = B.build_call_brief(db, l, now=MON)
    assert hint not in b2["prompt_block"]


def test_named_slot_lead_waits_for_slot(db, monkeypatch):
    monkeypatch.setenv("AI_NAMED_CALLBACK_SLOT_ENABLED", "1")
    l = _lead(db, company="Evening Fruits", outreach_stage="FOUNDER_CALL_REQUESTED",
              call_outcome_last="CALLBACK_REQUESTED", founder_callback_window="evening",
              last_call_date=SAT10 - timedelta(days=4), ai_call_count=2)
    _cfg([{"lead_id": l.id, "valid_date": "2026-12-05"}])
    picked, skipped = wfl.select(db, (), now=SAT10)
    assert l not in picked and any(s[0] == l.id and "not due until" in s[2] for s in skipped)
    picked, skipped = wfl.select(db, (), now=datetime(2026, 12, 5, 17, 5) - IST)
    assert l in picked


def test_shipped_config_is_valid_and_excludes_2710_and_3108(monkeypatch):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, "config", "warm_first_list.json")
    monkeypatch.setenv("AI_WARM_FIRST_LIST_FILE", path)
    wfl._cache.update(path=None, mtime=None, data=None)
    data = json.load(open(path))
    ids = [e["lead_id"] for e in wfl.entries_for_date(SAT10)]
    assert 2710 not in ids and 3108 not in ids
    assert ids[:3] == [2627, 2823, 2847]
    sr = [e for e in data["entries"] if e["lead_id"] == 2710][0]
    assert sr.get("enabled") is False and sr.get("not_before_ist") == "12:00" and "GM" in sr.get("call_brief_hint", "")
    toor = [e for e in data["entries"] if e["lead_id"] == 2720][0]
    assert toor.get("waive_founder_owned") is False
    assert wfl.entries_for_date(MON) == []
    for e in data["entries"]:
        h = (e.get("call_brief_hint") or "").lower()
        for banned in ("30%", "100%", "sample", "coffee pod", "factory", "moq", "pure"):
            assert banned not in h, (e["lead_id"], banned)
