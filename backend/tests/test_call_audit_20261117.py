"""17 Nov 2026 22:24 IST (Hiten, call audit, via B-B OUTREACH), verbatim:
  "All the calls should get vrini opener"
  "Call them as per rotation decided bt cro i think"
A) select_opener returns e4_micro (Vrini) on 100% of picks; the split is stopped.
B) AI-call picker: corporate-gifting / office leads go after other eligible leads
   except on Thursday IST, when they lead; today's rotation category is boosted.
Offline only - in-memory DB, never dials."""
from __future__ import annotations

import os
import pathlib
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services.call_intelligence import variants as V
from conftest import memory_engine

ROOT = pathlib.Path(__file__).resolve().parents[1]
TUE = datetime(2026, 11, 17, 6, 0)   # naive UTC -> Tue 11:30 IST
THU = datetime(2026, 11, 19, 6, 0)   # naive UTC -> Thu 11:30 IST


# ── A) opener ───────────────────────────────────────────────────────────────

def _split_env(monkeypatch):
    # The 15 Nov 50% split configuration must no longer change anything.
    monkeypatch.delenv("CALL_OPENER_PINNED", raising=False)
    monkeypatch.setenv("CALL_OPENER_VARIANTS_APPROVED", "e4_micro,e2_stock_check,e3_hook")
    monkeypatch.setenv("CALL_OPENER_PRIMARY", "e4_micro")
    monkeypatch.setenv("CALL_OPENER_PRIMARY_SHARE", "0.5")
    monkeypatch.setenv("CALL_VARIANT_EPSILON", "0.2")


def test_every_pick_is_e4_micro_even_with_split_env(monkeypatch):
    _split_env(monkeypatch)
    picks = [V.select_opener(lead_id=i, attempt=a, rows=[], business_type=bt)
             for i in range(1, 1001) for a in (1, 2) for bt in ("cafe", "grocery")]
    assert len(picks) == 4000
    assert {p["opener_variant"] for p in picks} == {"e4_micro"}
    assert {p["mode"] for p in picks} == {"all_calls_vrini_17nov"}
    assert all(p["candidates"] == ["e4_micro"] for p in picks)


def test_e4_micro_even_when_lead_heard_it_or_env_pins_other(monkeypatch):
    _split_env(monkeypatch)
    monkeypatch.setenv("CALL_OPENER_PINNED", "e3_hook")
    for lid in range(1, 50):
        p = V.select_opener(lead_id=lid, attempt=3, rows=[], business_type="cafe",
                            used_with_lead=["e4_micro"], approved=["e2_stock_check"])
        assert p["opener_variant"] == "e4_micro"


def test_opener_text_unchanged():
    p = V.select_opener(lead_id=1, attempt=1, rows=[], business_type="cafe")
    assert p["opening"] == V.OPENER_VARIANTS["e4_micro"]["opening"]
    assert "Vrini" in p["opening"] and "AI" in p["opening"] and "Purity Beans" in p["opening"]
    assert p["instruction"] == V.OPENER_VARIANTS["e4_micro"]["instruction"]


def test_live_env_has_no_split():
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("CALL_OPENER_"):
            k, _, v = line.partition("=")
            env[k] = v.strip()
    assert env.get("CALL_OPENER_VARIANTS_APPROVED") == "e4_micro"
    assert env.get("CALL_OPENER_PRIMARY") == "e4_micro"
    assert float(env.get("CALL_OPENER_PRIMARY_SHARE")) == 1.0


# ── B) rotation keys (pure) ─────────────────────────────────────────────────

def _ns(cat, company="X"):
    return NS(searched_category=cat, division=cat, segment=cat, company=company)


def test_rotation_day_map_is_ist():
    from app.services import ai_call_cycle as C
    assert C.rotation_day_category(TUE) == "retail_chains"
    assert C.rotation_day_category(THU) == "offices_gifting"
    # 23:00 UTC Wed = 04:30 IST Thu
    assert C.rotation_day_category(datetime(2026, 11, 18, 23, 0)) == "offices_gifting"
    assert C.rotation_day_category(datetime(2026, 11, 16, 6, 0)) == "distributor"
    assert C.rotation_day_category(datetime(2026, 11, 18, 6, 0)) == "horeca"
    assert C.rotation_day_category(datetime(2026, 11, 20, 6, 0)) == "exports"
    assert C.rotation_day_category(datetime(2026, 11, 21, 6, 0)) == ""


def test_gifting_and_office_off_day_vs_thursday(monkeypatch):
    from app.services import ai_call_cycle as C
    monkeypatch.delenv("AI_CALL_CATEGORY_ROTATION", raising=False)
    monkeypatch.delenv("CATEGORY_FOCUS", raising=False)
    for cat in ("corporate_gifting", "gifting", "corporate_office", "corporate", "office_pantry"):
        assert C.rotation_keys(_ns(cat), TUE) == (1, 1), cat
        assert C.rotation_keys(_ns(cat), THU) == (0, 0), cat
    assert C.rotation_keys(_ns("", "Narang Gift House"), TUE)[0] == 1
    assert C.rotation_keys(_ns("supermarket"), TUE) == (0, 0)
    assert C.rotation_keys(_ns("supermarket"), THU) == (0, 1)
    assert C.rotation_keys(_ns("caterer"), datetime(2026, 11, 18, 6, 0)) == (0, 0)
    # a caterer whose segment says "corporate" is not an office lead
    cat = NS(searched_category="caterer", division="caterer", segment="corporate", company="Elite Catering")
    assert C.rotation_keys(cat, TUE)[0] == 0


def test_rotation_kill_switch_restores_old_focus(monkeypatch):
    from app.services import ai_call_cycle as C
    monkeypatch.setenv("AI_CALL_CATEGORY_ROTATION", "0")
    assert C.rotation_keys(_ns("corporate_gifting"), TUE)[0] == 0


# ── B) picker ordering on an in-memory DB (no dials, no reservations) ──────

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


def _mk(db, company, cat, phone):
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat)
    db.add(l)
    db.commit()
    return l


def _order(db, monkeypatch, now):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    leads = db.query(B2BLead).all()
    admit(monkeypatch, db, leads, calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    monkeypatch.setenv("AI_CALL_WARM_ONLY", "0")  # TA-12 18 Nov: isolate this picker rule from the warm-only filter (own tests)
    return [c.company for c in ai_call_cycle.select_call_candidates(db, limit=50, rotation_now=now)]


def test_picker_puts_gifting_last_off_day_and_first_on_thursday(db, registry, monkeypatch):
    monkeypatch.delenv("AI_CALL_CATEGORY_ROTATION", raising=False)
    monkeypatch.delenv("CATEGORY_FOCUS", raising=False)
    _mk(db, "Gift One", "corporate_gifting", "9814012371")
    _mk(db, "Gift Two", "corporate_gifting", "9814012372")
    _mk(db, "Office One", "corporate_office", "9814012373")
    _mk(db, "Hotel One", "hotel", "9814012374")
    _mk(db, "Kirana One", "retail_kirana", "9814012375")
    # 1 Dec 2026: order now follows config/category_call_days.json (Hiten 23 & 28
    # Nov): ring > category day > new/small. Tue = retail_chains (kirana first);
    # Thu = offices_gifting (corporate_gifting); corporate_office moved to Sat.
    tue = _order(db, monkeypatch, TUE)
    assert set(tue) == {"Gift One", "Gift Two", "Office One", "Hotel One", "Kirana One"}
    assert tue[0] == "Kirana One", tue
    assert tue.index("Kirana One") < tue.index("Office One")
    assert tue.index("Kirana One") < min(tue.index("Gift One"), tue.index("Gift Two"))
    thu = _order(db, monkeypatch, THU)
    assert set(thu) == set(tue)   # same eligible set: nothing skipped or admitted
    assert set(thu[:2]) == {"Gift One", "Gift Two"}, thu


def test_picker_never_admits_gated_gifting_on_thursday(db, registry, monkeypatch):
    """Thursday priority does not bypass DND / do_not_call."""
    monkeypatch.delenv("AI_CALL_CATEGORY_ROTATION", raising=False)
    g = _mk(db, "Gift DNC", "corporate_gifting", "9814012376")
    g.do_not_call = True
    db.commit()
    _mk(db, "Hotel Two", "hotel", "9814012377")
    thu = _order(db, monkeypatch, THU)
    assert "Gift DNC" not in thu and "Hotel Two" in thu
