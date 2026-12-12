"""2 Dec 2026 funnel fixes (Hiten t372u "fix remaining", t373u/t374u cafes).

Offline only: in-memory SQLite, never dials, never sends.
  1. warm follow-ups jump ahead of cold 0-5 km dials, but DNC / 2-per-day cap /
     180-min gap / callbacks / founder-owned rules still hold; cold leads stay
     radius-ring first + category day.
  2. portal lead normalisation (phone, geocode, canonical category).
  3. festive_priority focus agrees with category_call_days.json; cafes are
     HoReCa (Wed); bean/espresso-only roasters are held; email day gate.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import cold_retry_policy as P
from app.services import founder_call_pipeline as fcp
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm) - IST


WED = (2026, 12, 2)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("AI_CALL_COLD_RETRY_POLICY", raising=False)
    monkeypatch.delenv("AI_CALL_DAY_GATE_FIRST_DIALS", raising=False)
    monkeypatch.delenv("AI_CALL_WARM_FOLLOWUP_PRIORITY", raising=False)
    monkeypatch.delenv("AUTO_SEND_CATEGORY_DAY_GATE", raising=False)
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


def _warm(**kw):
    base = dict(id=1, company="Surinder Karyana", do_not_call=False, outreach_stage="AI_INTEREST_DETECTED",
                call_outcome_last="INTERESTED", ai_interest_level="", founder_callback_window=None,
                callback_retry_count=0, next_followup_date="2026-12-02",
                last_call_date=utc(2026, 12, 1, 15, 19), ai_retry_after=None)
    base.update(kw)
    return NS(**base)


NOW = utc(*WED, 12, 0)


# ── 1. warm follow-up definition ─────────────────────────────────────────────

def test_due_interested_lead_is_warm_followup():
    assert fcp.warm_followup_reason(_warm(), now=NOW)


def test_overdue_whatsapp_optin_is_warm_followup():
    r = fcp.warm_followup_reason(_warm(call_outcome_last="WHATSAPP_OPT_IN", next_followup_date="2026-11-26"), now=NOW)
    assert r and "6 day(s) overdue" in r


@pytest.mark.parametrize("kw", [
    dict(do_not_call=True),                                   # DNC never
    dict(next_followup_date="2026-12-03"),                    # not due yet
    dict(next_followup_date=None),                            # no follow-up on record
    dict(last_call_date=utc(*WED, 9, 45)),                    # already dialled today (IST)
    dict(call_outcome_last="CALLBACK_REQUESTED"),             # callbacks keep their own path
    dict(outreach_stage="FOUNDER_CALL_REQUESTED"),            # stays with Hiten
    dict(founder_callback_window="evening"),                  # vague time -> Hiten
    dict(outreach_stage="AI_NOT_INTERESTED"),                 # terminal
    dict(outreach_stage="AI_NO_ANSWER"),                      # cold retry path
    dict(call_outcome_last="NOT_INTERESTED", outreach_stage="WHATSAPP_SENT"),
    dict(ai_retry_after=utc(*WED, 15, 0)),                    # scheduled later
])
def test_not_a_warm_followup(kw):
    assert fcp.warm_followup_reason(_warm(**kw), now=NOW) is None


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("AI_CALL_WARM_FOLLOWUP_PRIORITY", "0")
    assert fcp.warm_followup_reason(_warm(), now=NOW) is None


def _mk(db, company, cat, phone, dist, **kw):
    kw.setdefault("outreach_stage", "ELIGIBLE")
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat,
                distance_from_origin=dist, **kw)
    db.add(l)
    db.commit()
    return l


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


def test_warm_jumps_ahead_of_cold_ring0_and_cold_stays_ring_then_category(db, monkeypatch):
    _mk(db, "Cold Hotel 12km", "hotel", "+919876500201", 12.0)
    _mk(db, "Cold Hotel 0.4km", "hotel", "+919876500202", 0.4)
    _mk(db, "Cold Distributor 0.2km", "distributor", "+919876500203", 0.2)   # Monday category
    _mk(db, "Cold Cafe 1km", "cafe", "+919876500204", 1.0)                   # cafe = HoReCa (Wed) now
    _mk(db, "Warm Kirana 0.3km", "grocery", "+919876500205", 0.3, outreach_stage="AI_INTEREST_DETECTED",
        call_outcome_last="INTERESTED", next_followup_date="2026-12-02", ai_call_count=1,
        last_call_date=utc(2026, 12, 1, 15, 19))
    _mk(db, "Warm Caterer 225km", "caterer", "+919876500206", 225.0, outreach_stage="AI_INTEREST_DETECTED",
        call_outcome_last="WHATSAPP_OPT_IN", next_followup_date="2026-11-26", ai_call_count=2,
        last_call_date=utc(2026, 11, 25, 9, 53))
    _mk(db, "Warm DNC", "grocery", "+919876500207", 0.1, outreach_stage="AI_INTEREST_DETECTED",
        call_outcome_last="INTERESTED", next_followup_date="2026-12-01", do_not_call=True,
        last_call_date=utc(2026, 11, 30, 11, 0))
    _mk(db, "Warm Called Today", "grocery", "+919876500208", 0.2, outreach_stage="AI_INTEREST_DETECTED",
        call_outcome_last="INTERESTED", next_followup_date="2026-12-02",
        last_call_date=utc(*WED, 10, 0))
    got = _pick(db, monkeypatch, utc(*WED, 12, 0))
    assert got[:2] == ["Warm Kirana 0.3km", "Warm Caterer 225km"]   # urgency, then ring
    assert "Warm DNC" not in got and "Warm Called Today" not in got
    cold = got[2:]
    assert cold.index("Cold Hotel 0.4km") < cold.index("Cold Hotel 12km")
    assert "Cold Cafe 1km" in cold
    assert "Cold Distributor 0.2km" not in cold                      # not its category day


def test_warm_tier_obeys_daily_cap(db, monkeypatch):
    l = _mk(db, "Warm Capped", "grocery", "+919876500209", 0.3, outreach_stage="AI_INTEREST_DETECTED",
            call_outcome_last="INTERESTED", next_followup_date="2026-12-02",
            last_call_date=utc(2026, 12, 1, 15, 0))
    monkeypatch.setattr(fcp, "daily_attempt_refusal", lambda *a, **k: "daily_cap: 2 AI attempts")
    assert "Warm Capped" not in _pick(db, monkeypatch, utc(*WED, 12, 0))
    assert l.id


def test_warm_tier_kill_switch_restores_old_queue(db, monkeypatch):
    _mk(db, "Warm Kirana", "grocery", "+919876500210", 0.3, outreach_stage="AI_INTEREST_DETECTED",
        call_outcome_last="INTERESTED", next_followup_date="2026-12-02",
        last_call_date=utc(2026, 12, 1, 15, 0))
    monkeypatch.setenv("AI_CALL_WARM_FOLLOWUP_PRIORITY", "0")
    assert "Warm Kirana" not in _pick(db, monkeypatch, utc(*WED, 12, 0))


def test_dispatch_gate_warm_followup_dnc_and_gap(db, monkeypatch):
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 12, 0))
    dnc = _mk(db, "Warm DNC", "grocery", "+919876500211", 0.3, outreach_stage="AI_INTEREST_DETECTED",
              call_outcome_last="INTERESTED", next_followup_date="2026-12-02", do_not_call=True)
    ok, why = fcp.may_place_ai_call(dnc)
    assert not ok and "do_not_call" in why
    l = _mk(db, "Warm Gap", "grocery", "+919876500212", 0.3, outreach_stage="AI_INTEREST_DETECTED",
            call_outcome_last="INTERESTED", next_followup_date="2026-12-02",
            last_call_date=utc(2026, 12, 1, 15, 0))
    monkeypatch.setattr(fcp, "daily_attempt_refusal", lambda *a, **k: "min_gap: 20 min; minimum gap is 180 min")
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and ("min_gap" in why)


def test_dispatch_gate_no_longer_refuses_warm_as_once_per_lead(db, monkeypatch):
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*WED, 12, 0))
    l = _mk(db, "Warm Kirana", "grocery", "+919876500213", 0.3, outreach_stage="AI_INTEREST_DETECTED",
            call_outcome_last="INTERESTED", next_followup_date="2026-12-02",
            last_call_date=utc(2026, 12, 1, 15, 0))
    ok, why = fcp.may_place_ai_call(l)
    assert "once per lead" not in why and "COLD_RETRY" not in why
    l2 = _mk(db, "Warm Not Due", "grocery", "+919876500214", 0.3, outreach_stage="AI_INTEREST_DETECTED",
             call_outcome_last="INTERESTED", next_followup_date="2026-12-05",
             last_call_date=utc(2026, 12, 1, 15, 0))
    ok2, why2 = fcp.may_place_ai_call(l2)
    assert not ok2 and "once per lead" in why2


# ── 2. portal lead normalisation ─────────────────────────────────────────────

def test_portal_normalize_today_leads():
    from app.services import portal_lead_normalize as N
    hotel = N.normalize_lead_fields(dict(phone="", whatsapp_number="+91 88375 20853", city="Abohar",
                                         searched_category="hotel (new, independent)", division="horeca",
                                         latitude=30.1347, longitude=74.2091))
    assert hotel["phone"] == "+91-8837520853" and hotel["searched_category"] == "hotel"
    assert hotel["distance_from_origin"] < 5
    cafe = N.normalize_lead_fields(dict(phone="+91 79019 33720 (published on IG)", city="Apra (Phillaur, Jalandhar)",
                                        searched_category="cafe / dessert bar (new, independent)", division="cafe"))
    assert cafe["searched_category"] == "cafe" and 180 < cafe["distance_from_origin"] < 200
    assert cafe["geocode_precision"] == "city_centroid"
    two = N.normalize_lead_fields(dict(phone="+91 91154 73007 (IG bio); alt +91 70091 32099 (FB)", city="Abohar",
                                       searched_category="cafe (new, independent, reopened at new location)"))
    assert two["phone"] == "+91-9115473007" and two["alt_phones"] == ["+91-7009132099"]
    assert N.canonical_category("cafe / restaurant (new, independent)") == "cafe"
    assert N.canonical_category("Cloud kitchen") == "restaurant"
    with pytest.raises(ValueError):
        N.normalize_lead_fields(dict(phone="9876543210", city="Abohar", searched_category="spaceship dealer"))


def test_portal_category_lands_on_its_call_day():
    from app.services import portal_lead_normalize as N
    for raw, day in (("hotel (new, independent)", 2), ("cafe / dessert bar", 2), ("caterer", 2),
                     ("new distributor", 0), ("supermarket", 1)):
        key = N.canonical_category(raw)
        assert P.category_call_day(NS(company="X", searched_category=key))[0] == day, raw


# ── 3. cafes / roasters / festive focus / email gate ─────────────────────────

@pytest.mark.parametrize("name,held", [
    ("Singh's Ice & Brew", False), ("Ohi Armaan Cafe", False), ("Royal Heart Cafe", False),
    ("Theka Coffee Desi", False), ("The Artisan Roasters", True), ("Chandigarh Espresso Bar", True),
    ("Sector 35 Specialty Brews", True), ("Barista", True), ("Blue Tokai Coffee Roasters", True),
])
def test_cafe_hold_only_bean_only(name, held):
    lead = NS(company=name, searched_category="cafe", maps_types="")
    day, why = P.category_call_day(lead)
    assert (day is None) is held
    if not held:
        assert day == 2


def test_roaster_name_on_a_non_cafe_is_not_held():
    assert P.is_bean_only_cafe(NS(company="Punjab Coffee Roasters Agency", searched_category="distributor")) is False
    assert P.is_bean_only_cafe(NS(company="Max Super Speciality Hospital", searched_category="hospital")) is False


@pytest.mark.parametrize("ist_day,focus", [
    ((2026, 11, 30), "distributor"), ((2026, 12, 1), "retail_chains"), ((2026, 12, 2), "horeca"),
    ((2026, 12, 3), "gifting"), ((2026, 12, 4), "exports_institutional"), ((2026, 12, 5), "saturday_focus"),
])
def test_festive_focus_matches_category_call_days(ist_day, focus):
    from datetime import timezone
    from app.services import festive_priority as fp
    now = datetime(*ist_day, 6, 0, tzinfo=timezone.utc)   # 11:30 IST
    assert fp.active_focus_category(now) == focus
    grp = {"gifting": "offices_gifting", "exports_institutional": "exports"}.get(focus, focus)
    assert P.group_day(grp) == datetime(*ist_day).weekday()


def test_cafe_is_horeca_match_for_rotation():
    from app.services import festive_priority as fp
    assert fp.is_category_match(NS(company="X", searched_category="cafe"), "horeca")
    assert fp.is_category_match(NS(company="X", searched_category="bakery"), "saturday_focus")


def test_sql_day_match_uses_category_key_precedence(db):
    from app.services.lead_ordering import ring_category_small_order_clauses
    junk = B2BLead(company="Jantaa battery house", phone="+919876500301", searched_category="battery_shop",
                   division="non_target", segment="horeca", distance_from_origin=2.5)
    hotel = B2BLead(company="Toor Hotel", phone="+919876500302", searched_category="hotel",
                    division="needs_reclassification", segment="horeca", distance_from_origin=2.6)
    db.add_all([junk, hotel]); db.commit()
    rows = db.query(B2BLead).order_by(*ring_category_small_order_clauses(now_utc=utc(*WED, 12))).all()
    assert [r.company for r in rows] == ["Toor Hotel", "Jantaa battery house"]
