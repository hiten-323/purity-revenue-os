"""16 Dec 2026 (Hiten 2:22 PM IST): lead-hunt leads labelled intent=high are high
priority whatever the distance. Offline only: in-memory SQLite, never dials, never sends."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import lead_ordering as lo
from app.services.call_intelligence import daily_new_leads as dnl
from conftest import memory_engine


@pytest.fixture
def db():
    engine = memory_engine()
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()
    engine.dispose()


def _lead(db, **kw):
    kw.setdefault("phone", "+9198765%05d" % (db.query(B2BLead).count() + 100))
    kw.setdefault("company", "Intent Test %s" % kw["phone"][-4:])
    lead = B2BLead(**kw)
    db.add(lead)
    db.commit()
    return lead


def _notes(intent):
    return "[lead_hunt_20261216_PM1400] intent=%s | geocode=explicit | cafe, cold coffee on menu" % intent


@pytest.mark.parametrize("notes,label", [
    (_notes("high"), "high"),
    (_notes("medium"), "medium"),
    (_notes("low"), "low"),
    ("[lead_hunt_x] intent=medium-high | x", "medium-high"),
    ("[28 Nov 2026 lead_hunt PM] intent=high | OPENING SOON", "high"),
    ("called later; customer said intent=high", ""),
    ("", ""),
    (None, ""),
])
def test_label_parsing(notes, label):
    assert lo.hunt_intent_label(SimpleNamespace(qualification_notes=notes)) == label


def test_rank_only_high_and_kill_switch(monkeypatch):
    # 16 Dec 2:36 PM IST widening: 0 = high, 1 = medium + stored coffee evidence, 2 = everyone else.
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    hi = SimpleNamespace(qualification_notes=_notes("high"))
    assert lo.hunt_high_intent_rank(hi) == 0
    # _notes() says "cafe, cold coffee on menu" -> medium with coffee evidence is promoted
    assert lo.hunt_high_intent_rank(SimpleNamespace(qualification_notes=_notes("medium"))) == 1
    for other in ("low", "medium-high"):
        assert lo.hunt_high_intent_rank(SimpleNamespace(qualification_notes=_notes(other))) == 2
    no_coffee = "[lead_hunt_x] intent=medium | geocode=explicit | grocery store, 30 reviews"
    assert lo.hunt_high_intent_rank(SimpleNamespace(qualification_notes=no_coffee)) == 2
    monkeypatch.setenv("HUNT_HIGH_INTENT_FIRST", "0")
    assert lo.hunt_high_intent_rank(hi) == 2
    assert lo.hunt_high_intent_rank(SimpleNamespace(qualification_notes=_notes("medium"))) == 2


def test_daily_new_lead_tier_puts_far_high_intent_first(db, tmp_path, monkeypatch):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    cfg = tmp_path / "dnl.json"
    cfg.write_text(json.dumps({"days": {}}))
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_FILE", str(cfg))
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    monkeypatch.setattr(dnl, "called_today_ids", lambda db, now=None: set())
    near = _lead(db, lead_source="lead_hunt_a", distance_from_origin=5.0, qualification_notes=_notes("medium"))
    mid = _lead(db, lead_source="lead_hunt_a", distance_from_origin=50.0, qualification_notes=_notes("low"))
    far_high = _lead(db, lead_source="lead_hunt_b", distance_from_origin=400.0, qualification_notes=_notes("high"))
    ids = [l.id for l in dnl.select(db, ())]
    assert ids == [far_high.id, near.id, mid.id]
    # kill switch restores nearest-first
    monkeypatch.setenv("HUNT_HIGH_INTENT_FIRST", "0")
    assert [l.id for l in dnl.select(db, ())] == [near.id, mid.id, far_high.id]


def test_daily_new_lead_tier_gates_unchanged_for_high_intent(db, tmp_path, monkeypatch):
    """A high-intent lead that fails the caller's base filter is still excluded."""
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    cfg = tmp_path / "dnl.json"
    cfg.write_text(json.dumps({"days": {}}))
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_FILE", str(cfg))
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    monkeypatch.setattr(dnl, "called_today_ids", lambda db, now=None: set())
    ok = _lead(db, lead_source="lead_hunt_a", distance_from_origin=5.0, do_not_call=False, qualification_notes=_notes("medium"))
    dnc = _lead(db, lead_source="lead_hunt_b", distance_from_origin=400.0, do_not_call=True, qualification_notes=_notes("high"))
    ids = [l.id for l in dnl.select(db, (B2BLead.do_not_call.isnot(True),))]
    assert ids == [ok.id] and dnc.id not in ids


def test_unanswered_retry_order_key_high_intent_before_ring(monkeypatch):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    from app.services.call_intelligence import unanswered_retry_followup as u
    from app.services import dial_priority_7day as dp7
    now = datetime(2026, 12, 16, 9, 0)
    near = SimpleNamespace(id=1, qualification_notes=_notes("medium"), distance_from_origin=2.0, last_call_date=None,
                           lead_source="lead_hunt_a", searched_category="cafe")
    far = SimpleNamespace(id=2, qualification_notes=_notes("high"), distance_from_origin=450.0, last_call_date=None,
                          lead_source="lead_hunt_a", searched_category="cafe")
    assert u._order_key(far, now, {}, dp7) < u._order_key(near, now, {}, dp7)
    monkeypatch.setenv("HUNT_HIGH_INTENT_FIRST", "0")
    assert u._order_key(near, now, {}, dp7) < u._order_key(far, now, {}, dp7)


def test_ingest_stores_high_priority_for_intent_high(tmp_path, monkeypatch):
    import subprocess, sys
    src = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "ingest_portal_leads.py")).read()
    assert 'if str(r.get("intent") or "").strip().lower() == "high":' in src
    assert 'lead.priority = "HIGH"' in src


# ---- 16 Dec 2026 2:36 PM IST (Hiten): medium-intent leads that sell coffee are high priority too ----

def _n(intent, body):
    return "[lead_hunt_20261216_PM1400] intent=%s | geocode=explicit | %s | evidence: https://example.com/x" % (intent, body)


@pytest.mark.parametrize("intent,body,rank", [
    ("high", "opening soon", 0),
    ("medium", "Menu: Cold Coffee, Cappuccino, shakes", 1),
    ("medium", "maps listing mentions: coffee", 1),
    ("medium", "Cafe / Coffee / Shake / Beverages listed.", 1),
    ("medium", "sells cold coffee and shakes (instant-coffee fit).", 1),
    ("medium", "grocery store, 30 reviews", 2),
    ("medium", "Instant coffee fit: hot/cold coffee for a new family restaurant.", 2),
    ("medium", "pre-opening, needs cafe coffee supply", 2),
    ("medium", "pizza/burger menu; no coffee listed yet, so pitch hot/cold coffee as an add-on", 2),
    ("medium", "Coffee/cold coffee is a natural add-on for a new cafe menu.", 2),
    ("medium", "Gift studio: hampers. Coffee jars for hampers.", 2),
    ("low", "Menu: Cold Coffee, Cappuccino, shakes", 2),
    ("medium-high", "Menu: Cold Coffee", 2),
])
def test_medium_coffee_rank(monkeypatch, intent, body, rank):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    assert lo.hunt_high_intent_rank(SimpleNamespace(qualification_notes=_n(intent, body))) == rank


def test_coffee_evidence_from_coffee_buying_evidence_field():
    lead = SimpleNamespace(qualification_notes=_n("medium", "resort"),
                           coffee_buying_evidence="Every room has Tea & Coffee Kettle restocked daily")
    assert lo.stored_coffee_evidence(lead)


def test_daily_new_lead_tier_high_then_medium_coffee_then_distance(db, tmp_path, monkeypatch):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    cfg = tmp_path / "dnl.json"
    cfg.write_text(json.dumps({"days": {}}))
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_FILE", str(cfg))
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    monkeypatch.setattr(dnl, "called_today_ids", lambda db, now=None: set())
    near_grocery = _lead(db, lead_source="lead_hunt_a", distance_from_origin=3.0,
                         qualification_notes=_n("medium", "grocery store, 30 reviews"))
    near_low_coffee = _lead(db, lead_source="lead_hunt_a", distance_from_origin=4.0,
                           qualification_notes=_n("low", "Menu: Cold Coffee, shakes"))
    far_med_coffee = _lead(db, lead_source="lead_hunt_b", distance_from_origin=380.0,
                          qualification_notes=_n("medium", "Menu: Cold Coffee, Cappuccino"))
    far_high = _lead(db, lead_source="lead_hunt_b", distance_from_origin=450.0,
                     qualification_notes=_n("high", "opening soon"))
    ids = [l.id for l in dnl.select(db, ())]
    assert ids == [far_high.id, far_med_coffee.id, near_grocery.id, near_low_coffee.id]
    monkeypatch.setenv("HUNT_HIGH_INTENT_FIRST", "0")
    assert [l.id for l in dnl.select(db, ())] == [near_grocery.id, near_low_coffee.id, far_med_coffee.id, far_high.id]


def test_daily_new_lead_tier_gates_unchanged_for_medium_coffee(db, tmp_path, monkeypatch):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    cfg = tmp_path / "dnl.json"
    cfg.write_text(json.dumps({"days": {}}))
    monkeypatch.setenv("AI_DAILY_NEW_LEADS_FILE", str(cfg))
    monkeypatch.setattr(dnl, "first_dials_today", lambda db, now=None: 0)
    monkeypatch.setattr(dnl, "called_today_ids", lambda db, now=None: set())
    ok = _lead(db, lead_source="lead_hunt_a", distance_from_origin=5.0, do_not_call=False,
               qualification_notes=_n("medium", "grocery store"))
    dnc = _lead(db, lead_source="lead_hunt_b", distance_from_origin=400.0, do_not_call=True,
                qualification_notes=_n("medium", "Menu: Cold Coffee"))
    ids = [l.id for l in dnl.select(db, (B2BLead.do_not_call.isnot(True),))]
    assert ids == [ok.id] and dnc.id not in ids


def test_unanswered_retry_order_key_medium_coffee_before_ring(monkeypatch):
    monkeypatch.delenv("HUNT_HIGH_INTENT_FIRST", raising=False)
    from app.services.call_intelligence import unanswered_retry_followup as u
    from app.services import dial_priority_7day as dp7
    now = datetime(2026, 12, 16, 9, 0)
    near = SimpleNamespace(id=1, qualification_notes=_n("medium", "grocery store"), distance_from_origin=2.0,
                           last_call_date=None, lead_source="lead_hunt_a", searched_category="grocery")
    far_mc = SimpleNamespace(id=2, qualification_notes=_n("medium", "Menu: Cold Coffee"), distance_from_origin=450.0,
                             last_call_date=None, lead_source="lead_hunt_a", searched_category="cafe")
    far_hi = SimpleNamespace(id=3, qualification_notes=_n("high", "opening soon"), distance_from_origin=460.0,
                             last_call_date=None, lead_source="lead_hunt_a", searched_category="cafe")
    assert u._order_key(far_hi, now, {}, dp7) < u._order_key(far_mc, now, {}, dp7) < u._order_key(near, now, {}, dp7)
