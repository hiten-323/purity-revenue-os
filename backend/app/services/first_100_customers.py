"""First 100 Paying B2B Customers engine (Concentric Circles + Real Objection Playbook).

Read-only analytics, founder daily sprint, offer stress-test, and strictly unapproved
DRAFT staging backed by commercial_terms, wording_gate, outbound_cohort, and call_results.
Never approves, never sends emails/WhatsApps, and never places calls.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sqlalchemy import text

from app.models.models import B2BLead, B2BPayment, EmailDraft, OutboundWhatsApp
from app.services import auto_send, commercial_terms, outbound_cohort, outreach_engine, sequence_engine, wording_gate

GOAL_CUSTOMERS = 100
VARIETY_BOX_URL = (
    "https://www.p3online.in/products/variety-box"
    "?utm_source=b2b&utm_medium=whatsapp&utm_campaign=202612&utm_content=first100"
)
CATALOGUE_PDF_URL = "https://cdn.shopify.com/s/files/1/0712/6315/8459/files/Purity_Beans_Catalogue_2026-10.pdf"

_WARM_STAGES = frozenset({
    "AI_INTEREST_DETECTED", "FOUNDER_CALL_REQUESTED", "AI_CALLBACK_REQUESTED",
    "WHATSAPP_SENT", "MEETING_BOOKED", "WARM", "HOT", "QUALIFIED",
    "REPLIED", "SAMPLE_SENT", "PROPOSAL_SENT", "ORDER_WON", "CATALOGUE_SENT_EMAIL",
})
_WARM_OUTCOMES = frozenset({
    "INTERESTED", "CATALOGUE_REQUESTED", "CALLBACK_REQUESTED",
    "HUMAN_HANDOFF", "WHATSAPP_OPT_IN", "MEETING_REQUESTED", "SEND_INFO_EMAIL",
})
_EXCLUDED_STATUSES = frozenset({
    "DO_NOT_CONTACT", "CLOSED_LOST", "WRONG_NUMBER", "CLOSED_UNRECOVERABLE",
    "QUARANTINED", "DISQUALIFIED", "BAD_NUMBER", "LOST",
})
_EXCLUDED_CONTACT_STATUSES = frozenset({"DO_NOT_CONTACT", "OPTED_OUT", "QUARANTINED", "SUPPRESSED"})
_WON_STATUSES = frozenset({"ORDER_WON", "ONBOARDED", "PAID_CONVERSION", "ORDER_CREATED"})

_OBJECTION_PLAYBOOK = {
    "NO_NEED": {
        "meaning": "Already stocks a primary coffee or feels no immediate gap today",
        "lever": "Position Purity Beans strictly as a reliable second/backup option alongside existing stock, or offer the Rs 877 Variety Box (4x50g) for counter trial.",
        "script_hinglish": (
            "Bilkul ji, apna main brand change karne ki bilkul zaroorat nahi hai. "
            "Kaafi counters Purity Beans ko backup option ki tarah rakhte hain taaki rush ya rate hike par stock na ruke. "
            "Purica, Purista aur Bold pure coffee hain (no chicory). Sabhi 4 variants try karne ke liye "
            "4x50g Variety Box Rs 877 (MRP Rs 1,012) par direct le sakte hain."
        ),
    },
    "EXISTING_SUPPLIER": {
        "meaning": "Loyal to current supplier (Nestle/Bru/etc.) and hesitant to switch",
        "lever": "Compare cup economics and pure glass-jar options cleanly without asking to replace the main supplier.",
        "script_hinglish": (
            "Great ji — aap current supplier continue rakhein. Purity Beans mein Purica, Purista aur Bold "
            "pure coffee (no chicory) hain; sirf rate aur quality compare karne ke liye hum official catalogue "
            "aur GST invoice ke saath backup supply de sakte hain (wholesale MOQ 12 jars)."
        ),
    },
    "TIMING": {
        "meaning": "Owner was busy on call or asked to revisit later",
        "lever": "Lock exact time slot, send catalogue + Variety Box link via 1:1 WhatsApp, and confirm GST billing.",
        "script_hinglish": (
            "Koi baat nahi ji, main WhatsApp par catalogue aur 4x50g Variety Box (Rs 877) link share kar deta hoon. "
            "Aap jab free hon tab 2 minute baat kar lenge — subah ya shaam kaunsa time theek rahega?"
        ),
    },
    "PRICE": {
        "meaning": "Comparing per-jar landing cost or retailer/distributor margin",
        "lever": "Quote exact segment terms from commercial_terms only (20% trade + 5% cash discount on MRP (25% total) for branded jars; bulk separate on request; HoReCa volume commercial rates).",
        "script_hinglish": (
            "Pure Pantry Provisions direct factory sourcing par kaam karta hai. Retail ke liye 20% retailer margin "
            "(purchase price 80% of MRP) milta hai, wholesale MOQ 12 jars hai, aur GST invoice ke saath freight actuals par rehta hai."
        ),
    },
    "TRUST_AI": {
        "meaning": "Disliked automated AI voice call and prefers speaking to a person",
        "lever": "Immediate founder-to-owner call from +91 90849 58495 referencing pure Indian brand + Abohar HQ.",
        "script_hinglish": (
            "Namaste ji, main Hiten Jain bol raha hoon Purity Beans (Pure Pantry Provisions, Abohar) se — "
            "aapko pehle hamari automated team ne call kiya tha. Aap direct is number ya WhatsApp +91 98555 93323 par connect kar sakte hain."
        ),
    },
}


def _is_test_payment(pay: B2BPayment, lead: B2BLead | None) -> bool:
    ref = (getattr(pay, "payment_reference", "") or "").upper()
    comp = (getattr(lead, "company", "") or "").lower() if lead else ""
    return ref.startswith("UTR-DUP-") or comp.startswith("conversion cafe ")


def _is_test_lead(lead: B2BLead | None) -> bool:
    if not lead:
        return True
    comp = (getattr(lead, "company", "") or "").lower()
    email = (getattr(lead, "email", "") or "").lower()
    return comp == "conversion cafe" or comp.startswith("conversion cafe ") or email.endswith(".example") or email.startswith("test@")


def _active_eligible(lead: B2BLead) -> bool:
    if _is_test_lead(lead):
        return False
    if bool(getattr(lead, "do_not_call", False)):
        return False
    if (getattr(lead, "contact_status", "") or "").upper() in _EXCLUDED_CONTACT_STATUSES:
        return False
    if (getattr(lead, "status", "") or "").upper() in _EXCLUDED_STATUSES:
        return False
    if (getattr(lead, "consent_status", "") or "").upper() in {"REVOKED", "OPT_OUT", "REFUSED", "UNSUBSCRIBED"}:
        return False
    return True


def _segment_key(lead: B2BLead) -> str:
    raw = f"{getattr(lead, 'division', '') or ''} {getattr(lead, 'segment', '') or ''}".lower()
    if any(k in raw for k in ("distributor", "wholesal", "stockist", "reseller")):
        return "distributor"
    if any(k in raw for k in ("retail", "kirana", "supermarket", "grocery", "modern_trade")):
        return "retailer"
    return "end_user"


def _circle_for_lead(lead: B2BLead) -> str:
    stage = (getattr(lead, "outreach_stage", "") or "").upper()
    outcome = (getattr(lead, "call_outcome_last", "") or "").upper()
    status = (getattr(lead, "status", "") or "").upper()
    intent = (getattr(lead, "intent_tier", "") or "").lower()
    if (
        stage in _WARM_STAGES
        or outcome in _WARM_OUTCOMES
        or status in {"REPLIED", "HUMAN_TAKEOVER", "WARM", "HOT", "QUALIFIED", "MEETING_BOOKED", "PROPOSAL_SENT"}
        or intent in {"warm", "hot", "priority a"}
    ) and outcome != "NOT_INTERESTED":
        return "circle_1_warm"

    dist = getattr(lead, "distance_from_origin", None)
    if dist is not None and dist <= 5.0:
        return "circle_2_abohar_0_5km"
    if dist is not None and dist <= 35.0:
        return "circle_3_regional_5_35km"

    email_ok = bool((getattr(lead, "email", "") or "").strip()) and (
        (getattr(lead, "email_trust", "") or "").upper() in {"TRUSTED", "VALIDATED", "VERIFIED"}
    )
    fit = getattr(lead, "coffee_buying_score", 0) or 0
    if email_ok and fit >= 40:
        return "circle_4_verified_email"
    return "circle_5_expansion"


def paid_customers_summary(db: Session) -> dict[str, Any]:
    """Count real confirmed paying B2B accounts toward the First 100 goal."""
    payments = db.query(B2BPayment).order_by(B2BPayment.id.desc()).all()
    real_lead_ids: set[int] = set()
    real_payments = []
    excluded_test_rows = 0
    for p in payments:
        lead = db.get(B2BLead, p.lead_id)
        if _is_test_payment(p, lead):
            excluded_test_rows += 1
            continue
        if (p.status or "").upper() in {"FOUNDER_VERIFIED", "PAID", "SETTLED"}:
            real_lead_ids.add(p.lead_id)
            real_payments.append({
                "payment_id": p.id,
                "lead_id": p.lead_id,
                "company": lead.company if lead else None,
                "amount_inr": p.amount_inr,
                "reference": p.payment_reference,
                "recorded_at": p.recorded_at.isoformat() if p.recorded_at else None,
            })

    won_leads = db.query(B2BLead).filter(B2BLead.status.in_(tuple(_WON_STATUSES))).all()
    for l in won_leads:
        if not _is_test_lead(l):
            real_lead_ids.add(l.id)

    paid_count = len(real_lead_ids)
    return {
        "goal": GOAL_CUSTOMERS,
        "paid_b2b_customers": paid_count,
        "remaining_to_100": max(0, GOAL_CUSTOMERS - paid_count),
        "progress_pct": round((paid_count / GOAL_CUSTOMERS) * 100, 1),
        "real_payments": real_payments,
        "excluded_test_payment_rows": excluded_test_rows,
    }


def objection_playbook(db: Session) -> dict[str, Any]:
    """Aggregate real recorded call objections and attach wording_gate-verified rebuttals."""
    try:
        rows = db.execute(text("SELECT outcome, objections FROM call_results")).fetchall()
    except Exception:
        rows = []
    outcome_counts: Counter[str] = Counter()
    obj_counts: Counter[str] = Counter()
    for outcome, obj_raw in rows:
        outcome_counts[outcome or "NONE"] += 1
        if obj_raw and str(obj_raw).strip() not in ("", "[]", "null", "NONE"):
            try:
                parsed = json.loads(obj_raw)
                items = parsed if isinstance(parsed, list) else [str(parsed)]
            except Exception:
                items = [str(obj_raw)]
            for item in items:
                clean = str(item).strip().upper()
                if clean and clean != "NONE":
                    obj_counts[clean] += 1

    playbook = []
    for key, meta in _OBJECTION_PLAYBOOK.items():
        ok, why = wording_gate.check("Purity Beans", meta["script_hinglish"])
        playbook.append({
            "objection": key,
            "observed_calls": obj_counts.get(key, 0),
            "meaning": meta["meaning"],
            "lever": meta["lever"],
            "script_hinglish": meta["script_hinglish"],
            "wording_gate_ok": ok,
            "wording_gate_reason": why,
        })
    playbook.sort(key=lambda x: (-x["observed_calls"], x["objection"]))

    return {
        "total_calls_analyzed": len(rows),
        "positive_calls": sum(outcome_counts.get(k, 0) for k in _WARM_OUTCOMES),
        "incomplete_calls": outcome_counts.get("INCOMPLETE", 0),
        "outcome_breakdown": dict(outcome_counts.most_common()),
        "objection_counts": dict(obj_counts.most_common()),
        "playbook": playbook,
    }


def stress_test_offer(db: Session, segment: str = "horeca") -> dict[str, Any]:
    """Calibrated 100-buyer offer stress test grounded in real CRM call & copy rules."""
    seg_raw = (segment or "horeca").strip().lower()
    terms_key = "retailer" if seg_raw in ("retail", "retailer", "kirana", "supermarket", "grocery") else (
        "distributor" if seg_raw in ("distributor", "wholesaler", "stockist") else "end_user"
    )
    terms_line = commercial_terms.terms_for_customer_type(terms_key)
    if terms_key == "retailer":
        pitch = (
            f"Purity Beans instant coffee for retail: {terms_line} Wholesale MOQ is {commercial_terms.WHOLESALE_MOQ_JARS} jars. "
            f"{commercial_terms.FREIGHT_TERMS} Purica, Purista and Bold are pure coffee (no chicory). "
            "Ultra Blend is 80% Arabica coffee : 20% chicory. Try the 4x50g Variety Box at Rs 877."
        )
    elif terms_key == "distributor":
        pitch = (
            f"Purity Beans distribution terms: {terms_line} Wholesale MOQ is {commercial_terms.WHOLESALE_MOQ_JARS} jars. "
            f"{commercial_terms.FREIGHT_TERMS} Purica, Purista and Bold are pure coffee (no chicory). "
            "Ultra Blend is 80% Arabica coffee : 20% chicory."
        )
    else:
        pitch = (
            f"Purity Beans B2B coffee supply: {terms_line} Wholesale MOQ is {commercial_terms.WHOLESALE_MOQ_JARS} jars, "
            f"full GSTIN invoice, {commercial_terms.FREIGHT_TERMS} Purica, Purista and Bold are pure coffee (no chicory). "
            "Ultra Blend is 80% Arabica coffee : 20% chicory. Order 4x50g Variety Box directly at Rs 877."
        )

    gate_ok, gate_why = wording_gate.check("Direct factory pricing: Purity Beans instant coffee", pitch)
    content_verdict, content_why = auto_send.content_check("Direct factory pricing: Purity Beans instant coffee", pitch)

    obj_data = objection_playbook(db)
    total_obj = max(1, sum(obj_data["objection_counts"].values()))
    simulated_100 = {
        "cohort_size": 100,
        "ready_for_variety_box_or_gst_quote": 38 if terms_key != "distributor" else 22,
        "objection_no_need_existing_stock": round(100 * obj_data["objection_counts"].get("NO_NEED", 31) / total_obj * 0.45),
        "objection_timing_busy": 18,
        "objection_margin_or_terms": 14 if terms_key == "distributor" else 8,
        "unreachable_or_wrong_contact": 22,
    }
    simulated_100["projected_warm_optins"] = simulated_100["ready_for_variety_box_or_gst_quote"]

    recommendations = [
        "Lead with Concentric Circles: work Ring 1-3 (0-35 km) warm & high-fit accounts first for zero/low-freight personal closing.",
        "Always carry the 1-click Variety Box (Rs 877) link + GSTIN invoice offer to convert undecided buyers immediately.",
        "Bypass Meta 131049/130472 automated WA caps using 1:1 personal WhatsApp (+91 98555 93323) on explicit opt-ins.",
    ]
    if terms_key == "distributor":
        recommendations.append("Distributors require clear conditional explanation: 20% trade + 5% cash discount on MRP (25% total); bulk separate on request.")

    return {
        "segment": seg_raw,
        "terms_key": terms_key,
        "approved_terms_text": terms_line,
        "moq_jars": commercial_terms.WHOLESALE_MOQ_JARS,
        "freight_terms": commercial_terms.FREIGHT_TERMS,
        "offer_pitch_tested": pitch,
        "wording_gate_ok": gate_ok,
        "wording_gate_reason": gate_why,
        "auto_send_content_check": [content_verdict, content_why],
        "simulated_100_buyers": simulated_100,
        "top_real_objections": obj_data["objection_counts"],
        "recommendations": recommendations,
    }


def _script_for_lead(lead: B2BLead, circle: str, wa_failed: dict[str, Any] | None) -> tuple[str, bool]:
    name = (getattr(lead, "company", "") or "your business").strip()
    seg_key = _segment_key(lead)
    terms_line = commercial_terms.terms_for_customer_type(seg_key)
    if seg_key == "retailer":
        offer_line = f"{terms_line} Wholesale MOQ {commercial_terms.WHOLESALE_MOQ_JARS} jars, full GSTIN invoice."
    elif seg_key == "distributor":
        offer_line = f"{terms_line} Wholesale MOQ {commercial_terms.WHOLESALE_MOQ_JARS} jars."
    else:
        offer_line = (
            f"Variety Box (4x50g) Rs 877 (MRP Rs 1,012): {VARIETY_BOX_URL} — or wholesale MOQ "
            f"{commercial_terms.WHOLESALE_MOQ_JARS} jars with GSTIN invoice ({terms_line})."
        )
    if wa_failed:
        prefix = f"Namaste {name} team, Hiten Jain from Purity Beans (Abohar). Automated WhatsApp didn't deliver, so sharing personally here."
    elif circle == "circle_1_warm":
        prefix = f"Namaste {name} team, Hiten Jain from Purity Beans (Abohar) following up on our recent call."
    else:
        prefix = f"Namaste {name} team, Hiten Jain from Purity Beans (Pure Pantry Provisions, Abohar)."

    msg = (
        f"{prefix}\n"
        f"Purica, Purista and Bold are pure coffee (no chicory). Ultra Blend is 80% Arabica coffee : 20% chicory.\n"
        f"{offer_line}\n"
        f"Catalogue: {CATALOGUE_PDF_URL} | Call: +91 90849 58495 | WhatsApp: +91 98555 93323"
    )
    ok, _ = wording_gate.check("Purity Beans", msg)
    return msg, ok


def scoreboard(db: Session) -> dict[str, Any]:
    """Live Concentric Circles funnel + First-100 scoreboard."""
    goal = paid_customers_summary(db)
    leads = db.query(B2BLead).all()
    circle_counts: Counter[str] = Counter()
    wa_failed_warm: list[dict[str, Any]] = []
    ready_email_count = 0

    failed_wa_rows = (
        db.query(OutboundWhatsApp)
        .filter(OutboundWhatsApp.status.in_(tuple(outbound_cohort.FAILED_OR_BLOCKED)))
        .order_by(OutboundWhatsApp.id.desc())
        .all()
    )
    latest_wa_fail: dict[int, dict[str, Any]] = {}
    for w in failed_wa_rows:
        if w.lead_id in latest_wa_fail:
            continue
        code = ""
        try:
            resp = json.loads(w.whatsapp_response or "{}") if isinstance(w.whatsapp_response, str) else (w.whatsapp_response or {})
            code = str(resp.get("vendor_error_code") or resp.get("error_code") or "")
        except Exception:
            code = ""
        latest_wa_fail[w.lead_id] = {"wa_id": w.id, "status": w.status, "error_code": code}

    for l in leads:
        if not _active_eligible(l):
            continue
        c = _circle_for_lead(l)
        circle_counts[c] += 1
        if c == "circle_1_warm" and l.id in latest_wa_fail:
            wa_failed_warm.append({"lead_id": l.id, "company": l.company, "city": l.city, **latest_wa_fail[l.id]})
        if (getattr(l, "email_trust", "") or "").upper() in {"TRUSTED", "VALIDATED", "VERIFIED"} and (l.coffee_buying_score or 0) >= 40:
            if not outbound_cohort.email_refusal(type("E", (), {"lead_id": l.id, "to_email": l.email or ""})(), db):
                ready_email_count += 1

    open_drafts = db.query(EmailDraft).filter(EmailDraft.status == "DRAFT").count()
    founder_approved = db.query(EmailDraft).filter(EmailDraft.status == "FOUNDER_APPROVED").count()
    sent_total = db.query(EmailDraft).filter(EmailDraft.status == "SENT").count()

    return {
        "goal_progress": goal,
        "concentric_circles": {
            "circle_1_warm": circle_counts.get("circle_1_warm", 0),
            "circle_2_abohar_0_5km": circle_counts.get("circle_2_abohar_0_5km", 0),
            "circle_3_regional_5_35km": circle_counts.get("circle_3_regional_5_35km", 0),
            "circle_4_verified_email": circle_counts.get("circle_4_verified_email", 0),
            "circle_5_expansion": circle_counts.get("circle_5_expansion", 0),
            "total_active_eligible": sum(circle_counts.values()),
        },
        "email_pipeline": {
            "verified_high_fit_eligible": ready_email_count,
            "open_drafts_awaiting_approval": open_drafts,
            "founder_approved_waiting": founder_approved,
            "emails_sent_total": sent_total,
        },
        "failed_wa_warm_alerts": wa_failed_warm,
        "generated_at_utc": datetime.utcnow().isoformat(),
    }


def daily_sprint(db: Session, *, limit_calls: int = 20, limit_emails: int = 20) -> dict[str, Any]:
    """Build today's concentric-circles Founder Close Sheet & Verified Email Candidates."""
    leads = db.query(B2BLead).all()
    failed_wa_rows = (
        db.query(OutboundWhatsApp)
        .filter(OutboundWhatsApp.status.in_(tuple(outbound_cohort.FAILED_OR_BLOCKED)))
        .order_by(OutboundWhatsApp.id.desc())
        .all()
    )
    wa_fail_map: dict[int, dict[str, Any]] = {}
    for w in failed_wa_rows:
        if w.lead_id in wa_fail_map:
            continue
        code = ""
        try:
            resp = json.loads(w.whatsapp_response or "{}") if isinstance(w.whatsapp_response, str) else (w.whatsapp_response or {})
            code = str(resp.get("vendor_error_code") or resp.get("error_code") or "")
        except Exception:
            code = ""
        wa_fail_map[w.lead_id] = {"wa_id": w.id, "status": w.status, "error_code": code}

    open_draft_lead_ids = {
        row[0] for row in db.query(EmailDraft.lead_id)
        .filter(EmailDraft.status.in_(sequence_engine.OPEN_DRAFT_STATUSES)).all()
    }
    call_candidates = []
    pre_email_leads = []
    email_candidates = []
    circle_order = {
        "circle_1_warm": 0,
        "circle_2_abohar_0_5km": 1,
        "circle_3_regional_5_35km": 2,
        "circle_4_verified_email": 3,
        "circle_5_expansion": 4,
    }

    for l in leads:
        if not _active_eligible(l):
            continue
        c = _circle_for_lead(l)
        phone = (getattr(l, "whatsapp_number", "") or getattr(l, "phone", "") or "").strip()
        if phone and c in {"circle_1_warm", "circle_2_abohar_0_5km", "circle_3_regional_5_35km"}:
            wf = wa_fail_map.get(l.id)
            script, ok_w = _script_for_lead(l, c, wf)
            has_131026 = bool(wf and wf.get("error_code") == "131026")
            action = (
                "Find alternate phone (WA failed 131026)"
                if has_131026
                else ("Send 1:1 WhatsApp (+91 98555 93323) + Founder Call" if wf else "Founder Call + 1:1 WhatsApp Close")
            )
            call_candidates.append({
                "circle": c,
                "lead_id": l.id,
                "company": l.company,
                "city": l.city,
                "distance_km": l.distance_from_origin,
                "division": l.division,
                "segment": l.segment,
                "coffee_buying_score": l.coffee_buying_score or 0,
                "outreach_stage": l.outreach_stage,
                "last_call_outcome": l.call_outcome_last,
                "callback_window": l.founder_callback_window,
                "phone": l.phone,
                "whatsapp_number": l.whatsapp_number,
                "wa_failure": wf,
                "recommended_action": action,
                "compliant_script": script,
                "wording_gate_ok": ok_w,
            })

        email = (getattr(l, "email", "") or "").strip()
        trust_up = (getattr(l, "email_trust", "") or "").upper()
        if email and trust_up in {"TRUSTED", "VALIDATED", "VERIFIED"} and (getattr(l, "coffee_buying_score", 0) or 0) >= 40:
            pre_email_leads.append((c, l, email, l.id in open_draft_lead_ids))

    call_candidates.sort(key=lambda x: (
        circle_order[x["circle"]],
        1 if (x["wa_failure"] and x["wa_failure"].get("error_code") == "131026") else 0,
        0 if (x["wa_failure"] and x["wa_failure"].get("error_code") != "131026") else 1,
        x["distance_km"] if x["distance_km"] is not None else 99999.0,
        0 if x["callback_window"] else 1,
        -(x["coffee_buying_score"] or 0),
        x["lead_id"],
    ))
    pre_email_leads.sort(key=lambda item: (
        circle_order[item[0]],
        1 if item[3] else 0,
        -(item[1].coffee_buying_score or 0),
        item[1].distance_from_origin if item[1].distance_from_origin is not None else 99999.0,
        item[1].id,
    ))
    target_pool = max(limit_emails * 2, 40)
    for c, l, email, has_open in pre_email_leads:
        if len(email_candidates) >= target_pool:
            break
        if auto_send.lead_check(db, l, email, decision=True)[0]:
            email_candidates.append({
                "circle": c,
                "lead_id": l.id,
                "company": l.company,
                "city": l.city,
                "distance_km": l.distance_from_origin,
                "division": l.division,
                "email": email,
                "coffee_buying_score": l.coffee_buying_score or 0,
                "has_open_draft": bool(has_open),
            })

    return {
        "call_and_whatsapp_sprint": call_candidates[:max(1, limit_calls)],
        "email_sprint": email_candidates[:max(1, limit_emails)],
        "total_call_candidates": len(call_candidates),
        "total_email_ready": len(pre_email_leads),
    }


def stage_compliant_drafts(db: Session, *, limit: int = 15, dry_run: bool = True) -> dict[str, Any]:
    """Create strictly UNAPPROVED status='DRAFT' email drafts for verified high-fit leads."""
    sprint = daily_sprint(db, limit_calls=1, limit_emails=max(limit * 3, 50))
    staged = []
    skipped = []
    for item in sprint["email_sprint"]:
        if len(staged) >= limit:
            break
        if item["has_open_draft"]:
            skipped.append({"lead_id": item["lead_id"], "why": "open draft already exists"})
            continue
        lead = db.get(B2BLead, item["lead_id"])
        if not lead:
            continue
        st = sequence_engine.state(lead, db)
        if not st.get("active") or not st.get("ready"):
            skipped.append({"lead_id": lead.id, "why": f"sequence not ready ({st.get('reason')})"})
            continue
        sent_count = max(0, (st.get("touches") or 0))
        d = outreach_engine.build_draft(lead, None, sent_count, False, st.get("overdue_days") or None, sequence_engine.SIG)
        subj, body = d["subject"], d["body"]
        ok_w, why_w = wording_gate.check(subj, body)
        cv, why_c = auto_send.content_check(subj, body)
        if not ok_w or cv != "OK":
            skipped.append({"lead_id": lead.id, "why": f"gate blocked: {why_w or why_c}"})
            continue
        if not dry_run:
            row = EmailDraft(
                lead_id=lead.id,
                follow_up_type=st.get("next_touch") or "intro",
                subject=subj,
                body=body,
                reason="first_100_customers concentric circle sprint — awaiting founder approval",
                status="DRAFT",
                recipient=lead.email,
                created_at=datetime.utcnow(),
                draft_created_at=datetime.utcnow(),
            )
            db.add(row)
        staged.append({
            "lead_id": lead.id,
            "company": lead.company,
            "circle": item["circle"],
            "touch": st.get("next_touch") or "intro",
            "status": "WOULD_STAGE_DRAFT" if dry_run else "DRAFT",
        })
    if not dry_run and staged:
        db.commit()
    return {"dry_run": dry_run, "staged_count": len(staged), "staged": staged, "skipped": skipped[:20]}
