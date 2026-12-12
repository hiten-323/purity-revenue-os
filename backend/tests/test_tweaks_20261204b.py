"""4 Dec 2026, Hiten 6:28 PM IST "All": six tweaks to the founder-include-all package. Offline (in-memory SQLite);
never dials, never sends. Each tweak has its own AI_* kill switch (default ON)."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

os.environ["AI_CALLING_ENABLED"] = "0"
os.environ["AUTO_AI_CALLING_ENABLED"] = "0"

import pytest
from sqlalchemy import text

from app.models.models import B2BLead, EmailDraft, OutboundWhatsApp
from app.services import ai_call_cycle as ACC
from app.services import cold_retry_policy as crp
from app.services import founder_call_pipeline as fcp
from app.services.call_intelligence import catalogue_followup_call as C
from app.services.call_intelligence import interested_catalogue_draft as ICD
from app.services.call_intelligence import unanswered_retry_followup as U
from tests.test_founder_include_all_20261204 import (  # noqa: F401  (fixtures + helpers)
    SAT_10, SAT_1430, SAT_18, _cold, _cr, _env as _base_env, _lead, _pick, db, utc)

NEW_SWITCHES = (U.RING_ORDER_ENV, U.CAP_ENABLED_ENV, U.CAP_ENV, ACC.SLOT_MIX_ENV, C.PROOF_ENV,
                ICD.ENV, crp.FREETEXT_ENV)


@pytest.fixture(autouse=True)
def _on(monkeypatch, _base_env):
    # conftest pins every new behaviour OFF for legacy suites; this file turns them ON (= production default)
    for e in NEW_SWITCHES:
        monkeypatch.delenv(e, raising=False)
    monkeypatch.setenv("AI_CALL_COLD_RETRY_POLICY", "1")


def _unans(db, name, *, dist, dials):
    """A tier-C lead: `dials` = list of (IST-naive-utc time) earlier unanswered dials."""
    l = _cold(db, company=name, distance_from_origin=dist)
    for t in dials:
        _cr(db, l, t, "NO_ANSWER", sip=480)
    return l


MORNING = lambda d: utc(2026, 12, d, 10, 5)      # noqa: E731
AFTERNOON = lambda d: utc(2026, 12, d, 13, 5)    # noqa: E731


# ── tweak 1: ring order, 3+ unanswered to the back (still retried) ─────────────────────────────
def _tier_c_set(db):
    far = _unans(db, "FAR ring3", dist=40.0, dials=[MORNING(1)])
    back = _unans(db, "BACK ring0 4x", dist=1.0, dials=[MORNING(1), AFTERNOON(1), MORNING(2), AFTERNOON(2)])
    near = _unans(db, "NEAR ring0", dist=1.0, dials=[MORNING(3)])
    # old order = oldest last call first: make BACK the oldest, FAR next, NEAR newest
    return far, back, near


def test_tier_c_order_is_ring_then_back_for_three_plus(db):
    _tier_c_set(db)
    got = [l.company for l in U.select_due(db, [], now=SAT_18)]
    assert got == ["NEAR ring0", "FAR ring3", "BACK ring0 4x"], got        # back of the line, but still present


def test_tier_c_order_kill_switch_restores_old_order(db, monkeypatch):
    _tier_c_set(db)
    monkeypatch.setenv(U.RING_ORDER_ENV, "0")
    got = [l.company for l in U.select_due(db, [], now=SAT_18)]
    assert got == ["FAR ring3", "BACK ring0 4x", "NEAR ring0"], got        # oldest last call first, as before


def test_three_unanswered_lead_is_never_parked(db):
    _unans(db, "TEN tries", dist=1.0, dials=[MORNING(1 + i % 3) for i in range(10)])
    assert [l.company for l in U.select_due(db, [], now=SAT_18)] == ["TEN tries"]
    l = db.query(B2BLead).filter(B2BLead.company == "TEN tries").one()
    d = U.evaluate(db, l, now=SAT_18)
    assert d.in_class and d.due and d.state == "DUE" and d.attempts_total == 10


# ── tweak 2: daily cap on tier C ─────────────────────────────────────────────────────────────
def test_cap_counts_todays_tier_c_dials_and_holds_the_rest(db, monkeypatch):
    monkeypatch.setenv(U.CAP_ENV, "3")
    x = _unans(db, "DIALLED today", dist=1.0, dials=[MORNING(3), MORNING(5)])   # 2nd dial today = tier C dial
    for i in range(4):
        _unans(db, "DUE %d" % i, dist=1.0 + i, dials=[MORNING(3)])
    kept, over = U.select_due(db, [], now=SAT_18, return_capped=True)
    assert U.dials_today({x.id: U._lead_rows(db, x)}, SAT_18) == 1
    assert len(kept) == 2 and len(over) == len(kept + over) - 2, (len(kept), len(over))
    assert {l.id for l in kept}.isdisjoint({l.id for l in over})
    assert isinstance(U.select_due(db, [], now=SAT_18), list)                # legacy signature unchanged


def test_cap_default_is_fifty_and_switch_off_means_uncapped(db, monkeypatch):
    assert U.daily_cap() == 50 and U.cap_enabled()
    monkeypatch.setenv(U.CAP_ENV, "1")
    for i in range(3):
        _unans(db, "C%d" % i, dist=1.0, dials=[MORNING(3)])
    kept, over = U.select_due(db, [], now=SAT_18, return_capped=True)
    assert len(kept) == 1 and len(over) == 2
    monkeypatch.setenv(U.CAP_ENABLED_ENV, "0")
    kept, over = U.select_due(db, [], now=SAT_18, return_capped=True)
    assert len(kept) == 3 and over == []


def test_defer_cap_returns_the_full_ordered_list_and_the_room_left(db, monkeypatch):
    monkeypatch.setenv(U.CAP_ENV, "3")
    _unans(db, "DIALLED today", dist=1.0, dials=[MORNING(3), MORNING(5)])
    for i in range(4):
        _unans(db, "DUE %d" % i, dist=1.0 + i, dials=[MORNING(3)])
    allx, room = U.select_due(db, [], now=SAT_18, defer_cap=True)
    assert room == 2 and len(allx) == 5
    monkeypatch.setenv(U.CAP_ENABLED_ENV, "0")
    assert U.select_due(db, [], now=SAT_18, defer_cap=True)[1] is None
    monkeypatch.setenv(U.ENV, "0")
    assert U.select_due(db, [], now=SAT_18, defer_cap=True) == ([], None)


def test_capped_leads_do_not_leak_through_the_general_retry_path(db, monkeypatch):
    monkeypatch.setenv(U.CAP_ENV, "1")
    for i in range(3):
        _unans(db, "UNANSWERED %d" % i, dist=1.0, dials=[utc(2026, 12, 4, 17, 0)])
    got = _pick(db, monkeypatch, SAT_1430)
    assert len([g for g in got if g.startswith("UNANSWERED")]) == 1, got
    monkeypatch.setenv(U.CAP_ENABLED_ENV, "0")
    assert len([g for g in _pick(db, monkeypatch, SAT_1430) if g.startswith("UNANSWERED")]) == 3


# ── tweak 3: slot mix ────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("h,m,want", [
    (9, 30, "OTHERS_FIRST"), (10, 0, "OTHERS_FIRST"), (12, 59, "OTHERS_FIRST"),
    (13, 0, "C_FIRST"), (14, 30, "C_FIRST"), (15, 59, "C_FIRST"),
    (16, 0, None), (16, 59, None),
    (17, 0, "OTHERS_FIRST"), (18, 0, "OTHERS_FIRST"), (18, 29, "OTHERS_FIRST"), (18, 30, None)])
def test_slot_mix_windows(h, m, want):
    assert ACC.tier_c_slot_mix(utc(2026, 12, 5, h, m)) == want


def test_slot_mix_kill_switch(monkeypatch):
    monkeypatch.setenv(ACC.SLOT_MIX_ENV, "0")
    assert ACC.tier_c_slot_mix(utc(2026, 12, 5, 10, 0)) is None and ACC.tier_c_slot_mix(SAT_1430) is None


def _mix_fixture(db):
    u = _unans(db, "UNANSWERED retry", dist=1.0, dials=[utc(2026, 12, 4, 17, 0)])  # noqa: F841
    _lead(db, company="HUNT fresh", wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None,
          consent_status="UNKNOWN", next_followup_date=None, ai_call_count=0, last_call_date=None,
          lead_source="lead_hunt_20261204_AM")
    _lead(db, company="FRESH cold", wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None,
          consent_status="UNKNOWN", next_followup_date=None, ai_call_count=0, last_call_date=None,
          lead_source="Google Maps")


def test_picker_morning_puts_first_dials_ahead_of_tier_c_and_midday_puts_tier_c_ahead(db, monkeypatch):
    _mix_fixture(db)
    am = _pick(db, monkeypatch, SAT_10)
    assert "UNANSWERED retry" in am, am                                 # idle capacity is still filled (no dead air)
    assert "HUNT fresh" in am and am.index("HUNT fresh") < am.index("UNANSWERED retry")
    if "FRESH cold" in am:
        assert am.index("FRESH cold") < am.index("UNANSWERED retry")
    mid = _pick(db, monkeypatch, SAT_1430)
    assert mid.index("UNANSWERED retry") < mid.index("HUNT fresh")      # 13:00-16:00: tier C preferred
    monkeypatch.setenv(ACC.SLOT_MIX_ENV, "0")
    old = _pick(db, monkeypatch, SAT_1430)
    assert old.index("HUNT fresh") < old.index("UNANSWERED retry")      # legacy order


def test_picker_interested_stays_ahead_of_tier_c_midday(db, monkeypatch):
    _mix_fixture(db)
    _lead(db, company="INTERESTED lead", wa_sent_at=None, outreach_stage="AI_INTEREST_DETECTED",
          call_outcome_last="INTERESTED", consent_status="UNKNOWN", next_followup_date=None, ai_call_count=1,
          last_call_date=utc(2026, 11, 20, 11, 0))
    got = _pick(db, monkeypatch, SAT_1430)
    if "INTERESTED lead" in got:
        assert got.index("INTERESTED lead") < got.index("UNANSWERED retry")


# ── tweak 4: catalogue follow-up needs a real send / delivery row ────────────────────────────
def _sent_draft(db, lead):
    """A catalogue email that really went out (the insert-time admission gate would rewrite a SENT row for an
    unverified address, so the status is set after the insert, as the sender does)."""
    d = EmailDraft(lead_id=lead.id, follow_up_type="catalogue", status="DRAFT", recipient="x@example-x.com",
                   subject="s", body="b")
    db.add(d)
    db.commit()
    db.execute(text("update email_drafts set status='SENT', sent_at=:t where id=:i"),
               {"t": utc(2026, 12, 1, 12, 5), "i": d.id})
    db.commit()


def _stage_only(db, **kw):
    base = dict(wa_sent_at=None, outreach_stage="CATALOGUE_SENT_EMAIL", call_outcome_last="SEND_INFO_EMAIL",
                consent_status="UNKNOWN", outreach_stage_at=utc(2026, 12, 1, 12, 0))
    base.update(kw)
    return _lead(db, **base)


def test_stage_only_sent_is_not_proof_and_the_call_waits(db):
    l = _stage_only(db)
    assert C.delivery(db, l)[0] is None
    d = C.evaluate(db, l, now=SAT_1430)
    assert not d.due and not d.in_program
    assert C.unproven_catalogue_claim(db, l)
    assert C.due_reason(db, l, now=SAT_1430) is None


def test_status_whatsapp_sent_without_a_row_is_not_proof(db):
    l = _lead(db, wa_sent_at=None, outreach_stage="AI_INTEREST_DETECTED", status="WHATSAPP_SENT")
    assert C.delivery(db, l)[0] is None and C.unproven_catalogue_claim(db, l)


def test_a_whatsapp_send_row_or_a_sent_catalogue_email_is_proof(db):
    a = _lead(db)                                                   # helper adds an outbound_whatsapp SENT row
    assert C.delivery(db, a)[0] is not None and not C.unproven_catalogue_claim(db, a)
    b = _stage_only(db)
    _sent_draft(db, b)
    got = C.delivery(db, b)
    assert got[0] is not None and got[1] == "email" and not C.unproven_catalogue_claim(db, b)


def test_a_failed_or_draft_whatsapp_row_is_not_proof(db):
    l = _stage_only(db, outreach_stage="WHATSAPP_SENT")
    for st in ("FAILED", "DRAFT", "QUEUED_TO_KLAVIYO"):
        db.add(OutboundWhatsApp(lead_id=l.id, recipient=l.phone, message="m", status=st, created_at=utc(2026, 12, 1, 12, 0)))
    db.commit()
    assert C.delivery(db, l)[0] is None and C.unproven_catalogue_claim(db, l)


def test_proof_kill_switch_restores_stage_only_behaviour(db, monkeypatch):
    l = _stage_only(db)
    monkeypatch.setenv(C.PROOF_ENV, "0")
    assert C.delivery(db, l)[0] is not None


# ── tweak 5: INTERESTED -> catalogue email DRAFT ───────────────────────────────────────────────
def _interested(db, **kw):
    base = dict(wa_sent_at=None, outreach_stage="AI_INTEREST_DETECTED", call_outcome_last="INTERESTED",
                consent_status="UNKNOWN", email="owner@bakery-example.in", next_followup_date=None,
                email_trust="VERIFIED", email_verified=True, email_confidence=0.95, email_verification_status="VALID", email_mx_valid=True)
    base.update(kw)
    return _lead(db, **base)


def test_interested_creates_one_draft_never_sent_and_no_whatsapp(db):
    l = _interested(db)
    r = ICD.on_outcome(db, l, "INTERESTED", summary="wants rates")
    db.commit()
    assert r == {"draft": "DRAFT"}
    rows = db.query(EmailDraft).filter(EmailDraft.lead_id == l.id).all()
    assert len(rows) == 1 and rows[0].status == "DRAFT" and rows[0].follow_up_type == "catalogue"
    assert rows[0].sent_at is None and "INTERESTED" in (rows[0].reason or "")
    assert C.copy_violations(rows[0].body) == [] and C.copy_violations(rows[0].subject) == []
    assert db.query(OutboundWhatsApp).filter(OutboundWhatsApp.lead_id == l.id).count() == 0
    assert (l.consent_status or "") == "UNKNOWN"                      # no consent implied
    assert ICD.on_outcome(db, l, "INTERESTED")["skipped"] == "draft_exists"
    assert db.query(EmailDraft).filter(EmailDraft.lead_id == l.id).count() == 1


@pytest.mark.parametrize("kw,key,why", [
    (dict(email=None), "INTERESTED", "no_email"),
    (dict(do_not_call=True), "INTERESTED", "do_not_call"),
    (dict(phone="+918591977190"), "INTERESTED", "never-dial number"),
    (dict(), "NOT_INTERESTED", "not INTERESTED"),
    (dict(), "CALLBACK_REQUESTED", "not INTERESTED"),
])
def test_interested_draft_is_skipped_when_it_should_be(db, kw, key, why):
    l = _interested(db, **kw)
    assert ICD.on_outcome(db, l, key)["skipped"] == why
    assert db.query(EmailDraft).filter(EmailDraft.lead_id == l.id).count() == 0


def test_unverified_address_is_created_but_blocked_by_the_admission_gate_and_reported_as_such(db):
    l = _interested(db, email_trust="UNKNOWN", email_verified=False, email_verification_status="UNVERIFIED")
    r = ICD.create_draft(db, l)
    db.commit()
    assert r.get("blocked") and r["draft"].startswith("BLOCKED")
    row = db.query(EmailDraft).filter(EmailDraft.lead_id == l.id).one()
    assert row.status.startswith("BLOCKED") and row.sent_at is None


def test_interested_draft_skipped_when_catalogue_already_sent_and_kill_switch(db, monkeypatch):
    l = _interested(db)
    _sent_draft(db, l)
    assert ICD.on_outcome(db, l, "INTERESTED")["skipped"] == "catalogue email already sent"
    m = _interested(db)
    monkeypatch.setenv(ICD.ENV, "0")
    assert ICD.on_outcome(db, m, "INTERESTED")["skipped"] == "disabled"


def test_record_ai_outcome_hook_makes_the_draft_for_interested(db, monkeypatch):
    seen = []
    real = ICD.on_outcome

    def spy(*a, **k):
        r = real(*a, **k)
        seen.append((a[2], r))
        return r
    monkeypatch.setattr(ICD, "on_outcome", spy)
    l = _interested(db, outreach_stage="AI_NO_ANSWER", call_outcome_last=None, ai_call_count=1)
    fcp.record_ai_outcome(l, db, "INTERESTED", summary="wants to know rates")
    db.commit()
    assert seen == [("INTERESTED", {"draft": "DRAFT"})], seen
    assert [(r.status, r.follow_up_type) for r in db.query(EmailDraft).filter(EmailDraft.lead_id == l.id)] == [("DRAFT", "catalogue")]
    assert db.query(EmailDraft).filter(EmailDraft.lead_id == l.id, EmailDraft.status == "DRAFT").count() == 1


def test_record_ai_outcome_other_outcomes_make_no_interested_draft(db):
    l = _interested(db, outreach_stage="AI_NO_ANSWER", call_outcome_last=None, ai_call_count=1)
    fcp.record_ai_outcome(l, db, "NOT_INTERESTED", summary="no thanks")
    db.commit()
    assert db.query(EmailDraft).filter(EmailDraft.lead_id == l.id).count() == 0


# ── tweak 6: lead_hunt exemption applies before the "held, no rotation day" check ──────────────
FREE = "cloud kitchen & dessert parlour xyz"
SAT = utc(2026, 12, 5, 10, 0)


def _hunt(db, **kw):
    base = dict(wa_sent_at=None, outreach_stage="ELIGIBLE", call_outcome_last=None, consent_status="UNKNOWN",
                next_followup_date=None, ai_call_count=0, last_call_date=None, searched_category=FREE,
                segment="horeca", lead_source="lead_hunt_20261204_AM")
    base.update(kw)
    return _lead(db, **base)


def test_free_text_category_lead_hunt_is_dialable_and_cold_one_stays_held(db, monkeypatch):
    h = _hunt(db)
    day, why = crp.category_call_day(h)
    assert day is None and ("no rotation day" in why or "several groups" in why), (day, why)
    assert crp.refusal(h, db, now=SAT) is None
    cold = _hunt(db, lead_source="Google Maps")
    assert (crp.refusal(cold, db, now=SAT) or "").startswith("COLD_RETRY_HELD")
    assert crp.next_attempt(h, db, now=SAT)[0] is not None
    monkeypatch.setenv(crp.FREETEXT_ENV, "0")
    assert (crp.refusal(h, db, now=SAT) or "").startswith("COLD_RETRY_HELD")


def test_bean_only_and_config_holds_are_not_lifted(db, monkeypatch):
    h = _hunt(db)
    for why in ("bean/espresso-only specialty cafe/roaster - not an instant-coffee fit (Hiten 2 Dec) - held",
                "category 'x' held by config", "category 'x' override invalid", "category 'x' held for Hiten (config)"):
        assert not crp.lead_hunt_freetext_exempt(h, why), why
    assert crp.lead_hunt_freetext_exempt(h, "category 'x' has no rotation day - held for Hiten")
    assert crp.lead_hunt_freetext_exempt(h, "category 'x' is in several groups ['a', 'b'] - held")


def test_exemption_env_off_for_lead_hunt_still_holds(db, monkeypatch):
    h = _hunt(db)
    monkeypatch.setenv(crp.LEAD_HUNT_CATDAY_EXEMPT_ENV, "0")
    assert (crp.refusal(h, db, now=SAT) or "").startswith("COLD_RETRY_HELD")


def test_free_text_lead_hunt_reaches_the_picker(db, monkeypatch):
    h = _hunt(db, company="Hunt Freetext Cafe")
    assert "Hunt Freetext Cafe" in _pick(db, monkeypatch, SAT)


# ── post-deploy backfill: drafts only ──────────────────────────────────────────────────────────
def test_backfill_report_only_writes_nothing_and_apply_drafts_only_when_an_email_exists(db):
    import post_deploy_backfill as PB
    a = _interested(db, lead_id=2823)                                  # email on file -> draft
    b = _interested(db, lead_id=2847, email=None)                      # no email -> reported, no draft
    c = _stage_only(db, lead_id=2296, email="s@example-s.com", email_trust="VERIFIED", email_verified=True,
                    email_confidence=0.95, email_verification_status="VALID", email_mx_valid=True)   # stage-only, email on file -> re-send draft
    d = _stage_only(db, lead_id=1252, email=None)                      # no email
    rep = PB.run(db, apply=False)
    assert db.query(EmailDraft).count() == 0
    by = {r["lead_id"]: r for r in rep}
    assert by[2823]["action"].startswith("WOULD") and by[2847]["action"].startswith("NO DRAFT")
    assert by[2296]["unproven_claim"] and by[1252]["action"].startswith("NO DRAFT")
    assert all("phone" in r and not any(ch.isdigit() for ch in r["phone"].replace("...", "")[:-4]) for r in rep if r.get("phone"))
    rep = PB.run(db, apply=True)
    ids = {x.lead_id for x in db.query(EmailDraft).all()}
    assert ids == {a.id, c.id}
    assert all(x.status == "DRAFT" and x.sent_at is None for x in db.query(EmailDraft).all())
    assert db.query(OutboundWhatsApp).count() == 0
    PB.run(db, apply=True)                                             # idempotent
    assert db.query(EmailDraft).count() == 2
    resend = db.query(EmailDraft).filter(EmailDraft.lead_id == c.id).one()
    assert "RE-SEND" in resend.reason and C.copy_violations(resend.body) == []
