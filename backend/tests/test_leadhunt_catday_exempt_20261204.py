"""4 Dec 2026 (Hiten 8:01 AM IST via Vrini): lead_hunt leads are exempt from the
category-day / HoReCa-Wednesday rule only. Offline: in-memory SQLite, never dials."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import cold_retry_policy as crp
from app.services import founder_call_pipeline as fcp
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)
FRI = datetime(2026, 12, 4, 10, 0) - IST          # Fri 4 Dec 10:00 IST
WED = datetime(2026, 12, 9, 10, 0) - IST          # Wed 9 Dec 10:00 IST


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv(crp.LEAD_HUNT_CATDAY_EXEMPT_ENV, raising=False)
    monkeypatch.delenv("AI_DIAL_PRIORITY_7DAY_ENABLED", raising=False)
    monkeypatch.setenv("CATEGORY_FOCUS", "auto")
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "1")
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")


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
        phone="+9198722%05d" % _n[0],
        searched_category="horeca",
        segment="horeca",
        division="horeca",
        outreach_stage="ELIGIBLE",
        consent_status="UNKNOWN",
        contact_status="CONTACTABLE",
        status="DISCOVERED",
        ai_call_count=0,
        distance_from_origin=1.0,
        lead_source="Google Maps",
    )
    base.update(kw)
    l = B2BLead(**base)
    db.add(l)
    db.commit()
    return l


def _gate(monkeypatch, lead, now=FRI):
    monkeypatch.setattr(fcp, "_utcnow", lambda: now)
    return fcp.may_place_ai_call(lead)


def _pick(db, monkeypatch, now=FRI):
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


def test_lead_hunt_horeca_is_dialable_on_friday(db, monkeypatch):
    l = _lead(db, company="New Leaf Hotel", lead_source="lead_hunt_20261203_AM")
    assert crp.skip_category_day(l) and crp.is_lead_hunt(l)
    assert crp.refusal(l, db, now=FRI) is None
    ok, why = _gate(monkeypatch, l)
    assert ok or "COLD_RETRY: not this lead's category day" not in why, why
    assert "New Leaf Hotel" in _pick(db, monkeypatch)


def test_lead_hunt_via_acquisition_source_too(db, monkeypatch):
    l = _lead(db, company="Hill N Grill", lead_source="Portal",
              acquisition_source="lead_hunt_20261203_PM1400")
    assert crp.is_lead_hunt(l)
    assert crp.refusal(l, db, now=FRI) is None
    assert "Hill N Grill" in _pick(db, monkeypatch)


def test_non_lead_hunt_horeca_still_held_on_friday(db, monkeypatch):
    l = _lead(db, company="Plain Hotel", lead_source="Google Maps")
    why = crp.refusal(l, db, now=FRI)
    assert why and "not this lead's category day" in why and "Wed" in why
    ok, gwhy = _gate(monkeypatch, l)
    assert not ok and "COLD_RETRY" in gwhy
    assert "Plain Hotel" not in _pick(db, monkeypatch)
    # On Wednesday the same lead is offered
    assert crp.refusal(l, db, now=WED) is None
    assert "Plain Hotel" in _pick(db, monkeypatch, now=WED)


def test_lead_hunt_still_blocked_by_dnc(db, monkeypatch):
    a = _lead(db, company="DNC Hunt", lead_source="lead_hunt_20261203_AM", do_not_call=True)
    b = _lead(db, company="Status Hunt", lead_source="lead_hunt_20261203_AM", status="DO_NOT_CONTACT")
    for l in (a, b):
        ok, why = _gate(monkeypatch, l)
        assert not ok, why
    got = _pick(db, monkeypatch)
    assert "DNC Hunt" not in got and "Status Hunt" not in got


def test_lead_hunt_still_blocked_by_founder_hold(db, monkeypatch):
    from sqlalchemy import text
    l = _lead(db, company="Founder Hunt", lead_source="lead_hunt_20261203_AM")
    db.execute(text(
        "insert into action_queue (lead_id, action_type, priority_score, due_date, status, created_at) "
        "values (:i,'FOUNDER_CALLBACK_TODAY',100,:t,'PENDING',:t)"),
        {"i": l.id, "t": FRI})
    db.commit()
    assert "Founder Hunt" not in _pick(db, monkeypatch)


def test_lead_hunt_still_blocked_by_7day_cap(db, monkeypatch):
    l = _lead(db, company="Recent Hunt", lead_source="lead_hunt_20261203_AM",
              outreach_stage="AI_NO_ANSWER", call_outcome_last="NO_ANSWER",
              ai_call_count=1, last_call_date=FRI - timedelta(days=2))
    ok, why = _gate(monkeypatch, l)
    assert not ok and why.startswith("repeat_7day"), why
    assert "Recent Hunt" not in _pick(db, monkeypatch)


def test_kill_switch_off_restores_category_day(db, monkeypatch):
    monkeypatch.setenv(crp.LEAD_HUNT_CATDAY_EXEMPT_ENV, "0")
    l = _lead(db, company="Hunt Off", lead_source="lead_hunt_20261203_AM")
    assert not crp.skip_category_day(l)
    why = crp.refusal(l, db, now=FRI)
    assert why and "not this lead's category day" in why
    ok, gwhy = _gate(monkeypatch, l)
    assert not ok and "COLD_RETRY" in gwhy
    assert "Hunt Off" not in _pick(db, monkeypatch)
