"""Category-day cold retries (Hiten, 23 Nov 2026 IST): a cold/unreached lead is
dialled only on its category's rotation day, at most 3 times (morning /
afternoon / evening slot), until a definitive answer; a requested callback
overrides (CALLBACK_OVERRIDES_CATEGORY_DAY); after 2 category days of no answer a number is unreachable
-> next stored number -> needs_enrichment. Offline: in-memory DB, never dials."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from app.services import cold_retry_policy as P
from conftest import memory_engine

IST = timedelta(hours=5, minutes=30)


def utc(y, m, d, hh, mm=0):
    """IST wall clock -> naive UTC."""
    return datetime(y, m, d, hh, mm) - IST


MON = (2026, 11, 23)
TUE = (2026, 11, 24)
WED = (2026, 11, 25)
THU = (2026, 11, 26)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("AI_CALL_COLD_RETRY_POLICY", raising=False)
    monkeypatch.delenv("AI_CALL_DAY_GATE_FIRST_DIALS", raising=False)
    monkeypatch.delenv("AI_CALL_CATEGORY_ROTATION", raising=False)
    monkeypatch.delenv("CALLBACK_OVERRIDES_CATEGORY_DAY", raising=False)
    # 2 Dec 2026: these are the 23 Nov category-day rules, i.e. the behaviour with
    # the time-of-day retry rotation switched off (its own tests:
    # tests/test_tod_retry_rotation_20261202.py).
    monkeypatch.setenv("AI_CALL_TOD_RETRY_ROTATION", "0")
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


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from app.services import preference_registry as pref
    f = tmp_path / "dnd.txt"
    f.write_text("# empty\n", encoding="utf-8")
    monkeypatch.setenv("DND_SUPPRESSION_FILE", str(f))
    pref._cache_key = None
    return f


def _mk(db, company, cat, phone="+919876500015", **kw):
    kw.setdefault("outreach_stage", "AI_NO_ANSWER")
    kw.setdefault("call_outcome_last", "NO_ANSWER")
    kw.setdefault("ai_call_count", 1)
    kw.setdefault("last_call_date", utc(*MON, 16, 47))
    l = B2BLead(company=company, phone=phone, searched_category=cat, segment=cat, division=cat, **kw)
    db.add(l)
    db.commit()
    return l


def _attempt(db, lead, when_utc, outcome="NO_ANSWER", term="NOT_ANSWERED"):
    from app.services.call_intelligence.models import CallResult
    db.add(CallResult(call_id="t-%s-%s" % (lead.id, when_utc.isoformat()), lead_id=lead.id, provider="test",
                      status="completed", started_at=when_utc, outcome=outcome, termination_reason=term))
    lead.last_call_date = when_utc
    lead.call_outcome_last = outcome
    db.commit()


# ── category -> day ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("cat,day", [
    ("distributor", 0), ("wholesaler", 0), ("stockist", 0),
    ("supermarket", 1), ("modern_trade", 1), ("retail_kirana", 1),
    ("hotel", 2), ("restaurant", 2), ("cafe", 2),  # cafe -> HoReCa Wed (Hiten 2 Dec t374u)
    ("caterer", 2), ("banquet_hall", 2),
    ("corporate_gifting", 3), ("gifting", 3), ("corporate_office", 5), ("office_pantry", 5),
    ("export", 4), ("exporter", 4), ("exporters", 4),
])
def test_every_rotation_category_maps_to_its_day(cat, day):
    assert P.category_call_day(NS(company="X", searched_category=cat))[0] == day


def test_unmapped_category_is_held_not_guessed():
    d, why = P.category_call_day(NS(company="Some Clinic", searched_category="pharmacy"))
    assert d is None and "held" in why
    lead = NS(id=1, company="Some Clinic", searched_category="pharmacy", outreach_stage="AI_NO_ANSWER",
              call_outcome_last="NO_ANSWER", call_transcript="", ai_call_count=1,
              last_call_date=utc(*MON, 10), founder_callback_window=None, callback_retry_count=0, phone="+919876500001")
    for day in (MON, TUE, WED, THU):
        assert (P.refusal(lead, now=utc(*day, 10)) or "").startswith("COLD_RETRY_HELD")


def test_unlisted_category_never_guessed_from_name():
    # 1 Dec 2026: Hiten 28 Nov moved hospitals/cafes/corporate offices/office pantry to saturday_focus (config/category_call_days.json _held_note);
    # use a genuinely unlisted category for the "never guessed from the name" check.
    assert P.category_call_day(NS(company="City Distributors Hospital", searched_category="astrology_centre"))[0] is None
    assert P.category_call_day(NS(company="X", searched_category="hospital"))[0] == 5
    assert P.category_call_day(NS(company="City Distributors", searched_category=None))[0] == 0


def test_shipped_config_holds_non_export_friday_keys():
    for k in ("facility_management", "manufacturing"):
        assert P.category_call_day(NS(company="X", searched_category=k))[0] is None
    assert P.category_call_day(NS(company="X", searched_category="institutional_buyer"))[0] == 5  # 28 Nov saturday_focus


def test_config_override_assigns_a_held_category(tmp_path, monkeypatch):
    f = tmp_path / "days.json"
    f.write_text(json.dumps({"overrides": {"pharmacy": "Fri", "hotel": "hold"}}))
    monkeypatch.setattr(P, "CONFIG_FILE", str(f))
    assert P.category_call_day(NS(company="C", searched_category="pharmacy"))[0] == 4
    assert P.category_call_day(NS(company="H", searched_category="hotel"))[0] is None


# ── slots, day gate, 3 a day ─────────────────────────────────────────────────

def test_production_default_is_on_when_unset(monkeypatch):
    monkeypatch.delenv("AI_CALL_COLD_RETRY_POLICY", raising=False)
    monkeypatch.delenv("AI_CALL_DAY_GATE_FIRST_DIALS", raising=False)
    assert P.enabled() and P.first_dial_gate_enabled()


def test_slots():
    assert P.slot_of(datetime(2026, 11, 25, 9, 29)) is None
    assert P.slot_of(datetime(2026, 11, 25, 9, 30)) == 0
    assert P.slot_of(datetime(2026, 11, 25, 12, 30)) == 1
    assert P.slot_of(datetime(2026, 11, 25, 15, 30)) == 2
    assert P.slot_of(datetime(2026, 11, 25, 18, 59)) == 2
    assert P.slot_of(datetime(2026, 11, 25, 19, 0)) is None


def test_horeca_retry_only_on_wednesday_one_per_slot_max_three(db):
    l = _mk(db, "Motel Test", "hotel")
    assert "category day" in P.refusal(l, db, now=utc(*TUE, 10))
    assert "category day" in P.refusal(l, db, now=utc(*THU, 10))
    assert P.refusal(l, db, now=utc(*WED, 10)) is None              # morning
    _attempt(db, l, utc(*WED, 10))
    assert "morning slot" in P.refusal(l, db, now=utc(*WED, 11))
    assert P.refusal(l, db, now=utc(*WED, 13)) is None              # afternoon
    _attempt(db, l, utc(*WED, 13))
    assert P.refusal(l, db, now=utc(*WED, 16)) is None              # evening
    _attempt(db, l, utc(*WED, 16))
    assert "3 attempts" in P.refusal(l, db, now=utc(*WED, 18))
    assert "category day" in P.refusal(l, db, now=utc(*THU, 10))


def test_next_attempt_is_next_category_day_morning(db):
    l = _mk(db, "Motel Test", "hotel")
    when, slot = P.next_attempt(l, db, now=utc(*MON, 17, 20))
    assert when == datetime(2026, 11, 25, 9, 30) and slot == "morning"


def test_first_dials_day_gated_and_switchable(db, monkeypatch):
    l = _mk(db, "New Distributor", "distributor", outreach_stage=None, call_outcome_last=None,
            ai_call_count=0, last_call_date=None)
    assert P.refusal(l, db, now=utc(*MON, 10)) is None
    assert "category day" in P.refusal(l, db, now=utc(*TUE, 10))
    monkeypatch.setenv("AI_CALL_DAY_GATE_FIRST_DIALS", "0")
    assert P.refusal(l, db, now=utc(*TUE, 10)) is None


def test_kill_switch_restores_old_rules(db, monkeypatch):
    l = _mk(db, "Motel Test", "hotel")
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "0")
    assert P.governs(l) is False and P.refusal(l, db, now=utc(*TUE, 10)) is None


# ── stop on a definitive answer; callback overrides ──────────────────────────

@pytest.mark.parametrize("oc", ["INTERESTED", "WHATSAPP_OPT_IN", "NOT_INTERESTED", "DO_NOT_CALL",
                                "DNC", "OPT_OUT", "WRONG_NUMBER"])
def test_definitive_answer_stops_retries(db, oc):
    l = _mk(db, "Motel Test", "hotel", call_outcome_last=oc)
    assert "definitive" in P.refusal(l, db, now=utc(*WED, 10))


@pytest.mark.parametrize("oc", ["NO_ANSWER", "BUSY", "FAILED", "VOICEMAIL", "CALLEE_HUNGUP"])
def test_no_definitive_answer_keeps_retrying(db, oc):
    l = _mk(db, "Motel Test", "hotel", call_outcome_last=oc)
    assert P.refusal(l, db, now=utc(*WED, 10)) is None


def test_requested_callback_overrides_the_day_gate(db):
    l = _mk(db, "Motel Test", "hotel", outreach_stage="AI_CALLBACK_REQUESTED", call_outcome_last="CALLBACK_REQUESTED",
            founder_callback_window="2026-11-24 11:00")
    assert P.governs(l, utc(*TUE, 11)) is False
    assert P.refusal(l, db, now=utc(*TUE, 11)) is None


# ── 2 category days per number -> next number -> needs_enrichment ─────────────

def _seven_wednesdays(db, l, start):
    """No answer on N (= unreachable_after) consecutive Wednesdays, 3 slots each."""
    d = datetime(*start)
    n = P.unreachable_after()
    for k in range(n):
        day = d + timedelta(days=7 * k)
        for hh in (10, 13, 16):
            _attempt(db, l, day - IST + timedelta(hours=hh))
    return d + timedelta(days=7 * n)


def test_named_constants_and_shipped_config():
    assert P.UNREACHABLE_COUNT_MODE == "category_days"
    assert P.UNREACHABLE_AFTER_CATEGORY_DAYS == 2 and P.unreachable_after() == 2
    assert P.MAX_ATTEMPTS_PER_CALLING_DAY == 3
    assert P.config()["unreachable_count_mode"] == "category_days"
    assert P.callback_overrides_category_day() is True


def test_mapping_comes_from_config_not_code(tmp_path, monkeypatch):
    f = tmp_path / "days.json"
    f.write_text(json.dumps({"days": {"horeca": "Fri"}, "categories": {"horeca": ["hotel"]}}))
    monkeypatch.setattr(P, "CONFIG_FILE", str(f))
    assert P.category_call_day(NS(company="H", searched_category="hotel"))[0] == 4
    assert P.category_call_day(NS(company="R", searched_category="restaurant"))[0] is None   # no longer listed
    f.write_text(json.dumps({"categories": {"horeca": ["hotel"], "retail_chains": ["hotel"]}}))
    assert P.category_call_day(NS(company="H", searched_category="hotel"))[0] is None        # two groups: held


def test_number_unreachable_after_two_category_days_not_one(db):
    l = _mk(db, "Motel Test", "hotel")
    for hh in (10, 13, 16):
        _attempt(db, l, utc(*WED, hh))
    assert P.no_answer_days(l, db, now=utc(*WED, 18)) == []            # day not over yet
    assert len(P.no_answer_days(l, db, now=utc(*WED, 19, 5))) == 1
    assert P.refusal(l, db, now=utc(2026, 12, 2, 10)) is None          # 2nd Wednesday still dialled
    for hh in (10, 13, 16):
        _attempt(db, l, utc(2026, 12, 2, hh))
    assert "unreachable" in P.refusal(l, db, now=utc(2026, 12, 9, 10))


def test_monday_off_day_call_does_not_count(db):
    l = _mk(db, "Motel Sunrise test", "hotel")                      # last call Mon 23 Nov 16:47
    _attempt(db, l, utc(*MON, 16, 47))
    assert P.no_answer_days(l, db, now=utc(*WED, 9)) == []
    assert P.next_attempt(l, db, now=utc(*MON, 19, 30))[0] == datetime(2026, 11, 25, 9, 30)


# ── CALLBACK_OVERRIDES_CATEGORY_DAY ─────────────────────────────────────────

def _cb_lead(db):
    # HoReCa (Wed) lead that asked for a callback on Tue 24 Nov 11:00 IST
    return _mk(db, "Callback Hotel", "hotel", outreach_stage="AI_CALLBACK_REQUESTED",
               call_outcome_last="CALLBACK_REQUESTED", founder_callback_window="2026-11-24 11:00")


def test_callback_flag_true_dials_at_requested_time_off_day(db, monkeypatch):
    monkeypatch.delenv("CALLBACK_OVERRIDES_CATEGORY_DAY", raising=False)
    l = _cb_lead(db)
    due = P.callback_due_utc(l, now=utc(*MON, 18))
    assert P.to_ist(due) == datetime(2026, 11, 24, 11, 0)            # Tuesday, as asked
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*TUE, 11, 5))
    ok, why = fcp.may_place_ai_call(l)
    assert "moved to category day" not in why and "COLD_RETRY" not in why


def test_callback_flag_false_moves_to_category_day_nearest_slot(db, monkeypatch):
    monkeypatch.setenv("CALLBACK_OVERRIDES_CATEGORY_DAY", "0")
    l = _cb_lead(db)
    due = P.callback_due_utc(l, now=utc(*MON, 18))
    assert P.to_ist(due) == datetime(2026, 11, 25, 11, 0)            # next Wednesday, same time (morning slot)
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*TUE, 11, 5))
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "moved to category day" in why
    l.founder_callback_window = "2026-11-24 21:00"                   # late request -> evening slot
    assert P.to_ist(P.callback_due_utc(l, now=utc(*MON, 18))) == datetime(2026, 11, 25, 15, 30)
    l.founder_callback_window = "2026-11-24 07:00"                   # early request -> morning slot
    assert P.to_ist(P.callback_due_utc(l, now=utc(*MON, 18))) == datetime(2026, 11, 25, 9, 30)


def test_callback_flag_false_via_config(db, tmp_path, monkeypatch):
    monkeypatch.delenv("CALLBACK_OVERRIDES_CATEGORY_DAY", raising=False)
    f = tmp_path / "days.json"
    f.write_text(json.dumps({"callback_overrides_category_day": False}))
    monkeypatch.setattr(P, "CONFIG_FILE", str(f))
    assert P.callback_overrides_category_day() is False
    monkeypatch.setenv("CALLBACK_OVERRIDES_CATEGORY_DAY", "1")
    assert P.callback_overrides_category_day() is True


def test_non_category_days_do_not_count(db):
    l = _mk(db, "Motel Test", "hotel")
    for k in range(10):
        _attempt(db, l, utc(*TUE, 10) + timedelta(days=7 * k))   # Tuesdays only
    assert P.no_answer_days(l, db, now=utc(2027, 2, 3, 10)) == []


def test_unreachable_switches_number_then_needs_enrichment(db, registry):
    l = _mk(db, "Motel Test", "hotel", phone="+919876500015")
    P.add_number(db, l.id, "+919876500015", position=0, label="record", status="ACTIVE")
    P.add_number(db, l.id, "+919876500061", position=1, label="alt1")
    P.add_number(db, l.id, "+916060500085", position=2, label="dead-series alt")   # blocked: never switched to
    P.add_number(db, l.id, "+919876500085", position=3, label="alt2")
    db.commit()
    nxt = _seven_wednesdays(db, l, WED)                       # 25 Nov + 2 Dec
    assert "unreachable" in P.refusal(l, db, now=nxt - IST + timedelta(hours=10))
    dry = P.maintain(db, now=nxt - IST + timedelta(hours=9), apply=False, leads=[l])
    assert dry["switched"] and l.phone == "+919876500015"   # dry run writes nothing
    P.maintain(db, now=nxt - IST + timedelta(hours=9), leads=[l]); db.commit()
    assert l.phone == "+919876500061"
    st = {p: s for _i, p, _pos, s, _a, _lab in P.numbers(db, l.id)}
    assert st["+919876500015"] == "UNREACHABLE" and st["+919876500061"] == "ACTIVE"
    assert P.refusal(l, db, now=nxt - IST + timedelta(hours=10)) is None   # fresh number, same day
    nxt2 = _seven_wednesdays(db, l, (nxt.year, nxt.month, nxt.day))
    P.maintain(db, now=nxt2 - IST + timedelta(hours=9), leads=[l]); db.commit()
    assert l.phone == "+919876500085"                          # dead-series alt skipped
    nxt3 = _seven_wednesdays(db, l, (nxt2.year, nxt2.month, nxt2.day))
    rep = P.maintain(db, now=nxt3 - IST + timedelta(hours=9), leads=[l]); db.commit()
    assert rep["needs_enrichment"] and P.needs_enrichment(l, db)
    assert "needs_enrichment" in P.refusal(l, db, now=nxt3 - IST + timedelta(hours=10))
    assert [r[0] for r in P.enrichment_list(db)] == [l.id]
    assert P.next_attempt(l, db, now=nxt3 - IST)[0] is None


def test_alternate_on_dnd_registry_is_never_used(db, registry):
    registry.write_text("+919876500061\n", encoding="utf-8")
    from app.services import preference_registry as pref
    pref._cache_key = None
    l = _mk(db, "Motel Test", "hotel", phone="+919876500015")
    P.add_number(db, l.id, "+919876500061", position=1, label="alt1")
    db.commit()
    nxt = _seven_wednesdays(db, l, WED)
    rep = P.maintain(db, now=nxt - IST + timedelta(hours=9), leads=[l]); db.commit()
    assert l.phone == "+919876500015" and rep["needs_enrichment"]


def test_one_day_is_not_unreachable(db):
    l = _mk(db, "Motel Test", "hotel")
    d = datetime(*WED)
    _attempt(db, l, d - IST + timedelta(hours=10))
    assert P.refusal(l, db, now=d - IST + timedelta(days=7, hours=10)) is None


# ── wiring: picker, dispatch gate, idempotency key ───────────────────────────

def test_picker_only_offers_todays_category(db, monkeypatch):
    from tests.cohort_fixture import admit
    from app.services import ai_call_cycle, outbound_cohort
    _mk(db, "Hotel Retry", "hotel", phone="+919876500101")
    _mk(db, "Distributor Retry", "distributor", phone="+919876500102")
    _mk(db, "Fresh Distributor", "distributor", phone="+919876500103", outreach_stage=None,
        call_outcome_last=None, ai_call_count=0, last_call_date=None)
    admit(monkeypatch, db, db.query(B2BLead).all(), calls=False)
    monkeypatch.setattr(outbound_cohort, "call_refusal", lambda *a, **k: None)
    import app.services.ai_call_cycle as acc
    real = acc.datetime

    def pick(now):
        class _D(real):
            @classmethod
            def utcnow(cls):
                return now
        monkeypatch.setattr(acc, "datetime", _D)
        return {c.company for c in ai_call_cycle.select_call_candidates(db, limit=None, rotation_now=now)}
    assert pick(utc(*WED, 10)) == {"Hotel Retry"}
    got = pick(utc(2026, 11, 30, 10))                       # next Monday
    assert got == {"Distributor Retry", "Fresh Distributor"}
    monkeypatch.setattr(acc, "datetime", real)


def test_dispatch_gate_refuses_off_day(db, monkeypatch):
    from app.services import founder_call_pipeline as fcp
    l = _mk(db, "Motel Test", "hotel")
    monkeypatch.setattr(fcp, "_utcnow", lambda: utc(*TUE, 10))
    ok, why = fcp.may_place_ai_call(l)
    assert not ok and "COLD_RETRY" in why


def test_idempotency_key_has_a_slot_suffix(monkeypatch):
    from app.services import voice_router as vr
    import app.services.cold_retry_policy as crp
    monkeypatch.setattr(crp, "slot_of", lambda _ist: 0)
    k0 = vr.idempotency_key(NS(id=42))
    monkeypatch.setattr(crp, "slot_of", lambda _ist: 2)
    k2 = vr.idempotency_key(NS(id=42))
    assert k2 == k0 + "-s2" and "42" in k0
