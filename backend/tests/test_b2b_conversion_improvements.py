"""Regression coverage for the seven domestic B2B conversion fixes.

Safety controls (DNC, business hours, caps, approval, AI calling and
WhatsApp arming) stay in force. These tests lock the commercial corrections
around them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.models import (
    B2BLead,
    Base,
    EmailDraft,
    LearnedPattern,
    WorkflowEvent,
)
from app.services.b2b_terms import (
    DOMESTIC_B2B_TERMS,
    buyer_copy_blocks,
    buyer_product_facts,
    sample_offer_allowed,
)
from app.services.email_sender import validate_email_quality
from app.services.lead_discovery import classify_business
from app.services.lead_quality import LOW_FIT_BELOW, morning_queue_verified
from app.services.opportunity_intelligence import score_commercial_fit
from app.services.outreach_engine import SKUS, build_draft
from app.services.sequence_engine import CADENCE
from conftest import memory_engine


def _db():
    import app.services.outreach_intelligence.models  # noqa: F401
    import app.services.smart_outreach  # noqa: F401
    engine = memory_engine()
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def _lead(db, company, **kw):
    lead = B2BLead(company=company, status=kw.pop("status", "DISCOVERED"), **kw)
    db.add(lead)
    db.commit()
    return lead


# ── 1. Shared terms and the quality gate ─────────────────────────────────────

def test_shared_terms_are_the_only_domestic_offer():
    assert "25% trade" in DOMESTIC_B2B_TERMS
    assert "5% cash" in DOMESTIC_B2B_TERMS
    assert "up to 30%" in DOMESTIC_B2B_TERMS
    assert "direct factory rates" in DOMESTIC_B2B_TERMS
    assert "no MOQ" in DOMESTIC_B2B_TERMS
    facts = buyer_product_facts().lower()
    assert "80% arabica / 20% chicory" in facts
    assert "not a pure coffee" in facts
    assert "₹3 a cup" in facts
    assert "₹877" in facts
    assert "not a sample" in facts
    # The terms themselves must clear the gate (MRP is named, not priced).
    gate = validate_email_quality("Trade terms", DOMESTIC_B2B_TERMS + "\n" + buyer_product_facts())
    assert gate["passed"], gate["blocks"]


@pytest.mark.parametrize("body", [
    "Bold 100 g glass jar, MRP Rs 369",
    "see mrp rs 209 for the jar",
    "mrp ₹309 on the shelf",
    "mrp₹209 packed",
    "M.R.P. Rs 559",
])
def test_quality_gate_blocks_mrp_currency_variants(body):
    gate = validate_email_quality("Price", body)
    assert gate["passed"] is False
    assert any(b["id"] == "mrp_shown" for b in gate["blocks"])


@pytest.mark.parametrize("body", [
    "We offer 100% coffee",
    "MOQ 100 kg",
    "minimum order is 20 kg",
    "Visit our factory in Punjab",
    "Roasted at our own factory",
    "Happy to send a free sample kit",
    "Would a free tasting kit help?",
])
def test_quality_gate_blocks_stale_buyer_claims(body):
    gate = validate_email_quality("Hello", body)
    assert gate["passed"] is False, body


def test_sample_offer_is_allowed_only_after_the_buyer_asked():
    blocked = validate_email_quality("Hello", "I can send a free sample kit this week.")
    assert blocked["passed"] is False
    for outcome in ("need_sample", "SAMPLE_REQUESTED"):
        allowed = validate_email_quality(
            "Hello", "I can send a free sample kit this week.", last_outcome=outcome,
        )
        assert allowed["passed"] is True, outcome
        assert sample_offer_allowed(outcome)
    assert sample_offer_allowed("interested") is False
    assert buyer_copy_blocks("no MOQ, any quantity") == []


def test_sku_lines_do_not_leak_mrp_amounts_and_ultra_blend_is_not_pure():
    for sku in SKUS.values():
        for pack in ("50", "100", "both"):
            line = sku.line(pack)
            gate = validate_email_quality("Range", line)
            assert gate["passed"], (sku.name, pack, line, gate["blocks"])
            assert "MRP" not in line.upper()
    ultra = SKUS["ultra_blend"]
    assert "pure" not in ultra.kind.lower()
    assert "80% arabica" in ultra.kind.lower()
    assert "20% chicory" in ultra.kind.lower()
    assert "100%" not in ultra.line().lower()


def test_buyer_facing_drafts_use_the_shared_terms():
    engine, db = _db()
    try:
        lead = _lead(
            db, "Fairdeal Distributors",
            division="distributor", segment="distributor",
            city="Delhi", email="buyer@fairdeal.example",
            email_trust="VERIFIED", email_confidence=80,
            whatsapp_number="+919876543210",
            coffee_buying_score=75,
        )
        draft = build_draft(lead, {}, 0, False, None, "Hiten Jain")
        blob = (draft["subject"] + "\n" + draft["body"]).lower()
        assert "25% trade" in blob
        assert "5% cash" in blob
        assert "100%" not in blob
        assert "free sample" not in blob
        assert "35%" not in blob
        assert "28%" not in blob
        gate = validate_email_quality(draft["subject"], draft["body"])
        assert gate["passed"], gate["blocks"]

        from app.services.email_sender import generate_b2b_pitch_email
        subject, body = generate_b2b_pitch_email(lead)
        assert "25% trade" in body
        assert validate_email_quality(subject, body)["passed"]

        from app.services.outreach_templates import get_templates
        templates = get_templates("distributor", "Kapil", "Delhi")
        joined = " ".join([
            templates["whatsapp_message"],
            templates["linkedin_message"],
            templates["facebook_message"],
            templates["instagram_message"],
            " ".join(s["text"] for s in templates["ai_script"]),
        ])
        assert "25% trade" in joined
        assert "35-42" not in joined
        assert "35–42" not in joined
        assert "100%" not in joined.lower()
        assert "free sample" not in joined.lower()

        from app.services.outreach_orchestrator import manual_whatsapp_queue
        row = manual_whatsapp_queue(db, limit=5, journal=False)[0]
        assert "25% trade" in row["message"]
        assert "100%" not in row["message"]
        assert "tasting kit" not in row["message"].lower()
        assert "free sample" not in row["message"].lower()
    finally:
        db.close()
        engine.dispose()


# ── 2. Send queue ranks commercial score, coffee score only gates ────────────

def test_select_candidates_ranks_revenue_not_cafe_fit():
    from app.services.smart_outreach import select_candidates

    engine, db = _db()
    try:
        _lead(
            db, "Reachable Cafe",
            coffee_buying_score=95, final_score=20,
            email="cafe@example.in", email_trust="VERIFIED", email_confidence=90,
            division="cafe",
        )
        _lead(
            db, "Reachable Distributor",
            coffee_buying_score=75, final_score=88,
            email="dist@example.in", email_trust="VERIFIED", email_confidence=90,
            division="distributor",
        )
        _lead(
            db, "Unclassified But Verified",
            coffee_buying_score=0, final_score=99,
            email="zero@example.in", email_trust="VERIFIED", email_confidence=90,
        )
        _lead(
            db, "Low Fit Kirana",
            coffee_buying_score=LOW_FIT_BELOW - 1, final_score=99,
            email="low@example.in", email_trust="VERIFIED", email_confidence=90,
        )
        names = [l.company for l in select_candidates(db, limit=10)]
        assert names[0] == "Reachable Distributor"
        assert "Reachable Cafe" in names
        assert names.index("Reachable Distributor") < names.index("Reachable Cafe")
        assert "Unclassified But Verified" not in names
        assert "Low Fit Kirana" not in names
    finally:
        db.close()
        engine.dispose()


def test_due_now_uses_commercial_score_and_gates_low_fit():
    from app.services.sequence_engine import due_now

    engine, db = _db()
    try:
        _lead(
            db, "Cafe Due",
            coffee_buying_score=95, final_score=15,
            email="cafe-due@example.in", email_trust="VERIFIED", email_confidence=90,
            division="cafe",
        )
        _lead(
            db, "Gifting Due",
            coffee_buying_score=70, final_score=80,
            email="gift-due@example.in", email_trust="VERIFIED", email_confidence=40,
            division="gifting",
        )
        _lead(
            db, "No Fit Due",
            coffee_buying_score=0, final_score=100,
            email="nofit@example.in", email_trust="VERIFIED", email_confidence=90,
        )
        rows = due_now(db)
        names = [r["company"] for r in rows]
        assert names[0] == "Gifting Due"
        assert "Cafe Due" in names
        assert "No Fit Due" not in names
        ask = next(step for step in CADENCE if step[0] == 12)
        assert "sample" not in ask[2].lower()
    finally:
        db.close()
        engine.dispose()


# ── 3. No invented 20 kg penalty ─────────────────────────────────────────────

def _fit_lead(**kw):
    defaults = dict(
        division="distributor", city="ludhiana",
        expected_monthly_consumption_kg=0, estimated_value=0,
    )
    defaults.update(kw)
    return SimpleNamespace(**defaults)


def test_small_distributors_are_not_penalised_for_a_missing_moq():
    small = score_commercial_fit(_fit_lead(expected_monthly_consumption_kg=2))
    large = score_commercial_fit(_fit_lead(expected_monthly_consumption_kg=200))
    assert small[0] == large[0]
    notes = " ".join(small[1]).lower()
    assert "minimum" not in notes
    assert "20 kg" not in notes


def test_repeat_trade_and_distance_score_without_a_kilogram_floor():
    distributor = score_commercial_fit(_fit_lead(division="distributor", city="abohar"))
    supermarket = score_commercial_fit(_fit_lead(division="supermarket", city="abohar"))
    horeca = score_commercial_fit(_fit_lead(division="hotel", city="abohar"))
    gifting = score_commercial_fit(_fit_lead(division="gifting", city="abohar"))
    unknown = score_commercial_fit(_fit_lead(division="unknown", city="abohar"))
    far = score_commercial_fit(_fit_lead(division="distributor", city="mumbai"))
    for scored in (distributor, supermarket, horeca, gifting):
        assert scored[0] > unknown[0]
    assert distributor[0] > far[0]
    assert "repeat" in " ".join(gifting[1]).lower()


# ── 4. Morning queue accepts published distributors ──────────────────────────

def _queue_lead(**kw):
    base = dict(
        maps_rating=None, maps_reviews_count=None,
        website="", place_id="", phone_source="", email_source="", lead_source="",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_morning_queue_accepts_published_proof_and_keeps_maps_for_seeders():
    assert morning_queue_verified(_queue_lead(website="https://coffeeplus.in/"))
    assert morning_queue_verified(_queue_lead(phone_source="NESTLE_DISTRIBUTOR_LOCATOR"))
    assert morning_queue_verified(_queue_lead(place_id="ChIJpublished"))
    assert morning_queue_verified(_queue_lead(maps_rating=4.4))
    assert morning_queue_verified(_queue_lead(maps_reviews_count=12))
    assert not morning_queue_verified(_queue_lead(phone_source="SEEDER"))
    assert not morning_queue_verified(_queue_lead(phone_source="SEED", lead_source="manual seed"))
    assert not morning_queue_verified(_queue_lead())
    # A seeder row that also carries the business's own site is published proof.
    assert morning_queue_verified(_queue_lead(
        phone_source="SEED", website="https://fidesteaimpex.com/",
    ))


# ── 5. Generic names are not distributors ────────────────────────────────────

@pytest.mark.parametrize("name", [
    "Sheetal Enterprises",
    "North Agency",
    "R K & Co",
    "City Store",
])
def test_generic_names_stay_unscored_until_maps_or_the_site_confirms(name):
    guessed = classify_business([], name)
    assert guessed["coffee_buying_score"] == 0, name
    assert guessed["division"] == "unknown"
    confirmed = classify_business(["supermarket"], name)
    assert confirmed["coffee_buying_score"] >= 70
    assert confirmed["source"] == "Google Maps Types"


def test_generic_name_does_not_outrank_an_office_pantry():
    generic = classify_business([], "SODHI Enterprises")
    office = classify_business([], "Acme Office Pantry")
    assert generic["coffee_buying_score"] == 0
    assert office["coffee_buying_score"] == 45
    assert office["coffee_buying_score"] > generic["coffee_buying_score"]
    named = classify_business([], "Fairdeal Distributors")
    assert named["division"] == "distributor"
    assert named["coffee_buying_score"] > office["coffee_buying_score"]
    site = classify_business(
        [], "SODHI Enterprises",
        website_content="wholesale distributor of packaged foods",
    )
    assert site["division"] == "distributor"
    assert site["coffee_buying_score"] > 0


# ── 6. Follow-up ladder and the post-WhatsApp dead end ───────────────────────

def test_meeting_completed_sends_the_rate_card_unless_a_sample_was_asked():
    from app.api.endpoints import _CONVERSION_LADDER, conversion_step_for

    channel, wait, reason = _CONVERSION_LADDER["MEETING_COMPLETED"]
    assert channel == "proposal"
    assert wait == 1
    assert "sample" not in reason.lower()
    assert "pricing" in reason.lower() or "rate card" in reason.lower()

    asked = SimpleNamespace(status="MEETING_COMPLETED", call_outcome_last="SAMPLE_REQUESTED")
    assert conversion_step_for(asked)[0] == "sample"
    asked_lower = SimpleNamespace(status="MEETING_COMPLETED", call_outcome_last="need_sample")
    assert conversion_step_for(asked_lower)[0] == "sample"
    plain = SimpleNamespace(status="MEETING_COMPLETED", call_outcome_last="interested")
    step = conversion_step_for(plain)
    assert step[0] == "proposal"
    assert step[1] == 1


def _decision(**kw):
    from app.services.decision_engine import LeadDecision
    base = dict(
        id=1, company="After WhatsApp", city="Delhi", contact_name="Asha",
        status="WHATSAPP_SENT", aps=40, rrs=40, fps=40.0,
        estimated_value=100000, margin_rs=30000, division="distributor",
        email="asha@example.in", phone="9876543210", whatsapp_number="9876543210",
        next_followup_date=None, days_stalled=3,
    )
    base.update(kw)
    return LeadDecision(**base)


def _callable(**kw):
    base = dict(
        do_not_call=False, dnc_reason=None, call_attempts=0, last_call_date=None,
        call_outcome_last=None, status="WHATSAPP_SENT",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_whatsapp_silence_routes_to_a_founder_call_when_ai_calling_is_off(monkeypatch):
    from app.services import business_policies
    from app.services.decision_engine import classify_action

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 6, 1, 11, 0, 0)

    monkeypatch.setattr(business_policies, "datetime", Frozen)
    monkeypatch.setenv("AI_CALLING_ENABLED", "0")

    routed = classify_action(_decision(), lead=_callable())
    assert routed["action_type"] == "founder_call"

    held_dnc = classify_action(_decision(), lead=_callable(do_not_call=True))
    assert held_dnc["action_type"] != "founder_call"
    assert held_dnc["action_type"] != "ai_call"

    held_cap = classify_action(_decision(), lead=_callable(call_attempts=5))
    assert held_cap["action_type"] != "founder_call"
    assert held_cap["action_type"] != "ai_call"

    class Night(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 6, 1, 22, 0, 0)

    monkeypatch.setattr(business_policies, "datetime", Night)
    held_hours = classify_action(_decision(), lead=_callable())
    assert held_hours["action_type"] != "founder_call"
    assert held_hours["action_type"] != "ai_call"

    monkeypatch.setenv("AI_CALLING_ENABLED", "1")
    monkeypatch.setattr(business_policies, "datetime", Frozen)
    ai = classify_action(_decision(), lead=_callable())
    assert ai["action_type"] == "ai_call"


def test_meeting_completed_action_is_the_rate_card_not_an_automatic_sample(monkeypatch):
    from app.services.decision_engine import classify_action

    monkeypatch.setenv("AI_CALLING_ENABLED", "0")
    pricing = classify_action(
        _decision(status="MEETING_COMPLETED", days_stalled=0),
        lead=_callable(status="MEETING_COMPLETED", call_outcome_last="interested"),
    )
    assert pricing["action_type"] != "sample"
    assert pricing["action_type"] == "proposal"

    sample = classify_action(
        _decision(status="MEETING_COMPLETED", days_stalled=0),
        lead=_callable(status="MEETING_COMPLETED", call_outcome_last="need_sample"),
    )
    assert sample["action_type"] == "sample"


# ── 7. Learning-loop key and same-day hot replies ────────────────────────────

def test_learned_reply_rate_pct_reaches_the_copy_advisor():
    from app.services.outreach_intelligence.event_ledger import record_event
    from app.services.outreach_intelligence.learning_loop import on_outreach_event
    from app.services.outreach_learning import MIN_EVIDENCE, _learned_reply_rate, build_learning_context
    from app.services.smart_outreach import OutreachProfile

    engine, db = _db()
    try:
        leads = []
        for n in range(MIN_EVIDENCE):
            lead = _lead(
                db, f"Learn Dist {n}",
                division="distributor", email=f"d{n}@example.in",
                phone=f"98100000{n:02d}", city="Delhi",
                coffee_buying_score=75,
            )
            db.add(OutreachProfile(
                lead_id=lead.id, category="DISTRIBUTOR",
                category_confidence=90, warmth="CONTACTED",
            ))
            db.commit()
            ev = record_event(
                db, event_type="EMAIL_REPLY_RECEIVED", lead_id=lead.id,
                channel="email", outcome="PRICING_REQUESTED", confidence="OBSERVED",
                response_status="REPLIED", idempotency_key=f"rate-{n}",
            )
            db.commit()
            on_outreach_event(db, ev)
            db.commit()
            leads.append(lead)

        rate, sample = _learned_reply_rate(db, "DISTRIBUTOR")
        assert rate is not None
        assert sample >= MIN_EVIDENCE
        row = db.query(LearnedPattern).filter(
            LearnedPattern.key == "DISTRIBUTOR:email",
            LearnedPattern.metric == "reply_rate_pct",
        ).one()
        assert row.sample_size >= MIN_EVIDENCE

        ctx = build_learning_context(db, leads[-1])
        assert ctx["reply_rate_pct"] is not None
        assert "reply rate" in ctx["summary"]
    finally:
        db.close()
        engine.dispose()


def test_price_reply_is_drafted_at_the_top_of_the_approval_inbox_the_same_day():
    from app.services.decision_engine import evaluate_next_action
    from app.services.founder_actions import pending_for_founder
    from app.services.sequence_engine import state

    engine, db = _db()
    try:
        hot = _lead(
            db, "Hot Buyer Traders",
            division="distributor", email="buyer@hot.example",
            email_trust="VERIFIED", email_confidence=90,
            coffee_buying_score=75, score=10, city="Delhi",
        )
        cold = _lead(
            db, "Older Cold Draft",
            division="cafe", email="cafe@cold.example",
            email_trust="VERIFIED", email_confidence=90,
            coffee_buying_score=95, score=99, city="Delhi",
        )
        db.add(EmailDraft(
            lead_id=cold.id, follow_up_type="intro", status="PENDING",
            subject="Older", body="An older cold draft without terms.",
            created_at=datetime.utcnow() - timedelta(days=2),
            recipient=cold.email,
        ))
        db.add(WorkflowEvent(
            lead_id=hot.id, event_type="EMAIL_REPLY_RECEIVED", actor="BUYER",
            channel="email",
            payload={
                "intent": "PRICING", "intents": ["PRICING"],
                "polarity": "positive", "next_action": "SEND_PRICING",
                "confidence": 90, "sla_minutes": 60,
            },
            occurred_at=datetime.utcnow(),
        ))
        db.commit()

        decision = evaluate_next_action(hot, db)
        db.commit()
        assert decision["action"] == "DRAFT_ONLY"
        assert decision["action"] != "SEND"
        assert decision.get("hot_reply") == "pricing"
        st = state(hot, db)
        assert st["active"] is False and st["reason"] == "replied"

        draft = db.query(EmailDraft).filter(EmailDraft.lead_id == hot.id).one()
        assert "25% trade" in draft.body
        assert "5% cash" in draft.body
        assert draft.follow_up_type == "hot_reply_pricing"
        assert (datetime.utcnow() - draft.created_at).total_seconds() < 86400
        gate = validate_email_quality(draft.subject or "", draft.body or "")
        assert gate["passed"], gate["blocks"]

        from app.api.endpoints import _approval_inbox_rows
        rows = _approval_inbox_rows(db)
        assert rows[0][0].lead_id == hot.id
        pending = pending_for_founder(db, limit=10)
        assert pending["items"][0]["lead_id"] == hot.id
    finally:
        db.close()
        engine.dispose()


def test_catalogue_reply_is_also_fast_tracked_with_terms():
    from app.services.decision_engine import evaluate_next_action

    engine, db = _db()
    try:
        lead = _lead(
            db, "Catalogue Ask",
            email="cat@example.in", email_trust="VERIFIED", email_confidence=80,
            coffee_buying_score=70, division="supermarket",
        )
        db.add(WorkflowEvent(
            lead_id=lead.id, event_type="EMAIL_REPLY_RECEIVED", actor="BUYER",
            channel="email",
            payload={"intent": "CATALOGUE", "next_action": "SEND_CATALOGUE", "confidence": 88},
            occurred_at=datetime.utcnow(),
        ))
        db.commit()
        decision = evaluate_next_action(lead, db)
        db.commit()
        assert decision.get("hot_reply") == "catalogue"
        draft = db.query(EmailDraft).filter(EmailDraft.lead_id == lead.id).one()
        assert "25% trade" in draft.body
        assert "no MOQ" in draft.body
    finally:
        db.close()
        engine.dispose()

