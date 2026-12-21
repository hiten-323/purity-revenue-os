"""TA-12, 18 Nov 2026 (Hiten 11:23 PM IST "Do all 5", plan step 5, via CRO):
AI caller auto-dials WARM leads only; founder-owned leads never; every existing
gate kept; category rotation still orders the warm leads. Offline: in-memory DB,
never dials."""
from __future__ import annotations

import os
from datetime import datetime
from types import SimpleNamespace as NS

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, WorkflowEvent, ActionQueue, LeadInteraction
from conftest import memory_engine

THU = datetime(2026, 11, 19, 4, 30)   # naive UTC -> Thu 10:00 IST
TUE = datetime(2026, 11, 17, 6, 0)


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()
    eng.dispose()


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from app.services import preference_registry as pref
    f = tmp_path / "dnd.txt"
    f.write_text("# empty\n", encoding="utf-8")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(f))
    pref._cache_key = None
    return f


def _mk(db, company, cat, phone, **kw):
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat, **kw)
    db.add(l)
    db.commit()
    return l


def _order(db, monkeypatch, now):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    leads = db.query(B2BLead).all()
    admit(monkeypatch, db, leads, calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    return [c.company for c in ai_call_cycle.select_call_candidates(db, limit=None, rotation_now=now)]


# ── pure policy ──────────────────────────────────────────────────────────────

def test_kill_switch_default_on_and_env_off(monkeypatch):
    from app.services import warm_call_policy as W
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    assert W.warm_only_enabled() is True
    for v in ("0", "off", "false", "no"):
        monkeypatch.setenv("AI_CALL_WARM_ONLY", v)
        assert W.warm_only_enabled() is False
    monkeypatch.setenv("AI_CALL_WARM_ONLY", "1")
    assert W.warm_only_enabled() is True


def test_cold_lead_refused_warm_signals_allowed(monkeypatch):
    from app.services import warm_call_policy as W
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    cold = NS(id=5001, company="Cold Kirana", city="Patiala")
    assert W.auto_dial_refusal(cold).startswith("WARM_ONLY")
    for kw in ({"consent_status": "EXPLICIT"}, {"consent_source": "AI_CALL_WHATSAPP_REQUEST"},
               {"call_outcome_last": "WHATSAPP_OPT_IN"}, {"call_outcome_last": "CALLBACK_REQUESTED"},
               {"call_outcome_last": "INTERESTED"}, {"outreach_stage": "AI_CALLBACK_REQUESTED"},
               {"status": "REPLIED"}, {"lead_source": "inbound_website_form"}, {"intent_tier": "Warm"}):
        lead = NS(id=5002, company="Warm Co", city="Patiala", **kw)
        assert W.auto_dial_refusal(lead) is None, kw
    # a not-interested / no-answer history is not warm
    for oc in ("NOT_INTERESTED", "NO_ANSWER", "BUSY", "CALLEE_HUNGUP"):
        assert W.auto_dial_refusal(NS(id=5003, company="C", call_outcome_last=oc)).startswith("WARM_ONLY")


@pytest.mark.parametrize("lead", [
    NS(id=1859, company="Fides Tea Impex Private Limited", consent_status="EXPLICIT"),
    NS(id=521, company="Satinder Traders (Balli)", consent_status="EXPLICIT"),
    NS(id=1091, company="SAYONARA ENTERPRISES", consent_status="EXPLICIT"),
    NS(id=511, company="Radhey Shyam Enterprises", consent_status="EXPLICIT"),
    NS(id=1059, company="Head Post Office Phagwara", consent_status="EXPLICIT"),
    NS(id=947, company="Janta confectionery and cold drinks", city="Moga", consent_status="EXPLICIT"),
    NS(id=9001, company="Fides Tea (duplicate row)", consent_status="EXPLICIT"),
    NS(id=9002, company="Head Post Office", city="Phagwara", consent_status="EXPLICIT"),
    NS(id=9003, company="Janta Sweets", city="Moga", consent_status="EXPLICIT"),
    NS(id=9004, company="Any Co", outreach_stage="FOUNDER_CALL_REQUESTED", consent_status="EXPLICIT"),
    NS(id=9005, company="Any Co", status="HUMAN_TAKEOVER", consent_status="EXPLICIT"),
])
def test_founder_owned_never_auto_dialled_even_if_warm_or_switch_off(lead, monkeypatch):
    from app.services import warm_call_policy as W
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    assert W.auto_dial_refusal(lead).startswith("FOUNDER_OWNED")
    monkeypatch.setenv("AI_CALL_WARM_ONLY", "0")
    assert W.auto_dial_refusal(lead).startswith("FOUNDER_OWNED")


def test_other_post_office_and_janta_not_founder():
    from app.services import warm_call_policy as W
    assert W.founder_owned_reason(NS(id=559, company="Head Post Office Patiala", city="Patiala")) is None
    assert W.founder_owned_reason(NS(id=150, company="JANTA TRADERS", city="Bathinda")) is None


def test_db_signals(db):
    from app.services import warm_call_policy as W
    a = _mk(db, "Replied Co", "hotel", "9814012301")
    b = _mk(db, "Consent Co", "hotel", "9814012302")
    c = _mk(db, "Cold Co", "hotel", "9814012303")
    d = _mk(db, "Founder CB Co", "hotel", "9814012304", consent_status="EXPLICIT")
    db.add(LeadInteraction(lead_id=a.id, method="email", outcome="replied", remark="Inbound email reply: x"))
    db.add(WorkflowEvent(lead_id=b.id, event_type="WHATSAPP_CONSENT_RECORDED", payload={}))
    db.add(ActionQueue(lead_id=d.id, action_type="FOUNDER_CALLBACK_TODAY", status="DISMISSED"))
    db.commit()
    assert W.auto_dial_refusal(a, db) is None
    assert W.auto_dial_refusal(b, db) is None
    assert W.auto_dial_refusal(c, db).startswith("WARM_ONLY")
    assert W.auto_dial_refusal(d, db).startswith("FOUNDER_OWNED")
    wi = W.WarmIndex(db)
    assert [wi.refusal(x) is None for x in (a, b, c, d)] == [True, True, False, False]


def test_founder_approval_is_not_lead_consent_and_latest_no_wins(db, monkeypatch):
    """CALL_AUTHORIZATION_RECORDED (Hiten approving a prospect) is not the lead's own opt-in; and an older
    opt-in never outweighs the lead's latest WRONG_NUMBER / NOT_INTERESTED / OPT_OUT / revoked consent."""
    from app.services import warm_call_policy as W
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    a = _mk(db, "Approved Only Co", "hotel", "9814012311")
    db.add(WorkflowEvent(lead_id=a.id, event_type="CALL_AUTHORIZATION_RECORDED", payload={}))
    b = _mk(db, "Opt-in Then Wrong No", "hotel", "9814012312", call_outcome_last="WRONG_NUMBER")
    db.add(LeadInteraction(lead_id=b.id, method="phone", outcome="WHATSAPP_OPT_IN"))
    c = _mk(db, "Explicit Then Revoked", "hotel", "9814012313", consent_status="REVOKED",
            call_outcome_last="WHATSAPP_OPT_IN")
    e = _mk(db, "Catalogue Co", "hotel", "9814012314", call_outcome_last="CATALOGUE_REQUESTED")
    db.commit()
    wi = W.WarmIndex(db)
    for x in (a, b, c):
        assert W.auto_dial_refusal(x, db).startswith("WARM_ONLY"), x.company
        assert wi.refusal(x).startswith("WARM_ONLY"), x.company
    for oc in ("WRONG_PERSON", "NOT_INTERESTED", "OPT_OUT"):
        assert W.auto_dial_refusal(NS(id=5010, company="X", consent_status="EXPLICIT", call_outcome_last=oc)).startswith("WARM_ONLY")
    assert W.auto_dial_refusal(e, db) is None and wi.refusal(e) is None


# ── picker + dispatch gate ──────────────────────────────────────────────────

def _fleet(db):
    _mk(db, "Gift Warm", "corporate_gifting", "9814012381", consent_status="EXPLICIT")
    _mk(db, "Gift Cold", "corporate_gifting", "9814012382")
    _mk(db, "Hotel Warm", "hotel", "9814012383", call_outcome_last="WHATSAPP_OPT_IN")
    _mk(db, "Hotel Cold", "hotel", "9814012384")
    _mk(db, "Kirana Warm", "retail_kirana", "9814012385", lead_source="inbound_meta_lead_ad")
    _mk(db, "Satinder Traders (Balli)", "distributor", "9814012386", consent_status="EXPLICIT")


def test_picker_warm_only_keeps_rotation_order(db, registry, monkeypatch):
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    monkeypatch.delenv("AI_CALL_CATEGORY_ROTATION", raising=False)
    monkeypatch.delenv("CATEGORY_FOCUS", raising=False)
    _fleet(db)
    thu = _order(db, monkeypatch, THU)
    assert set(thu) == {"Gift Warm", "Hotel Warm", "Kirana Warm"}, thu
    assert thu[0] == "Gift Warm"          # Thursday = offices & gifting first
    tue = _order(db, monkeypatch, TUE)
    assert set(tue) == set(thu) and tue[-1] == "Gift Warm"   # off-day: gifting last


def test_picker_kill_switch_restores_cold_but_not_founder(db, registry, monkeypatch):
    monkeypatch.setenv("AI_CALL_WARM_ONLY", "0")
    _fleet(db)
    thu = _order(db, monkeypatch, THU)
    assert set(thu) == {"Gift Warm", "Gift Cold", "Hotel Warm", "Hotel Cold", "Kirana Warm"}, thu


def test_picker_never_admits_gated_warm_lead(db, registry, monkeypatch):
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    g = _mk(db, "Warm DNC", "hotel", "9814012391", consent_status="EXPLICIT")
    g.do_not_call = True
    db.commit()
    _mk(db, "Warm OK", "hotel", "9814012392", consent_status="EXPLICIT")
    assert _order(db, monkeypatch, THU) == ["Warm OK"]


def test_dispatch_gate_refuses_cold_and_founder(monkeypatch):
    from app.services import voice_router
    monkeypatch.delenv("AI_CALL_WARM_ONLY", raising=False)
    monkeypatch.setattr(voice_router, "kill_switch_engaged", lambda: False)
    monkeypatch.setattr(voice_router, "calling_switched_on", lambda: True)
    from app.services import founder_call_pipeline as P
    monkeypatch.setattr(P, "call_hours_open", lambda lead=None: (True, "test"))
    monkeypatch.setattr(P, "duplicate_phone_reason", lambda lead: None)
    from app.services.call_intelligence import standing_rules
    monkeypatch.setattr(standing_rules, "call_blocked", lambda lead: None)
    from app.services import contact_coordinator
    monkeypatch.setattr(contact_coordinator, "is_cross_channel_suppressed", lambda *a, **k: (False, ""))
    monkeypatch.setattr(voice_router, "config_status", lambda: (True, "test"))
    from app.services import outbound_cohort
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    from app.services.call_intelligence import six_series_hold
    monkeypatch.setattr(six_series_hold, "hold_reason", lambda *a, **k: None)
    placed = []
    monkeypatch.setattr(voice_router, "_adapter", lambda name: NS(place_call=lambda *a, **k: placed.append(a) or NS(placed=True)))
    cold = NS(id=7001, company="Cold Co", phone="+919814012399")
    r = voice_router.place_call(cold, dry_run=True)
    assert r.placed is False and r.error.startswith("WARM_ONLY")
    fdr = NS(id=947, company="Janta confectionery and cold drinks", city="Moga", consent_status="EXPLICIT", phone="+919814012398")
    r = voice_router.place_call(fdr, dry_run=True)
    assert r.placed is False and r.error.startswith("FOUNDER_OWNED")
    assert placed == []
    warm = NS(id=7002, company="Warm Co", consent_status="EXPLICIT", phone="+919814012397")
    r = voice_router.place_call(warm, dry_run=True)
    assert r.placed is True and len(placed) == 1     # a warm lead still reaches the provider (dry run)
