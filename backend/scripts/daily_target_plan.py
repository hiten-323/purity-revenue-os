"""Morning outreach plan: what today's ONE conversion requires, and who to close.

Read-only. Computes the funnel from the last N days, turns the target into a
required-dials number, lists the leads that asked for a next step, and reports
the follow-up queue + send room. Writes one AgentLog row and prints the plan.

Never dials, never sends, never approves.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func

from app.database.database import SessionLocal
from app.models.models import AgentLog, B2BLead, EmailDraft
from app.services.call_intelligence.models import CallResult
from app.services.call_intelligence.taxonomy import (
    NOT_CONNECTED_OUTCOMES,
    POSITIVE_OUTCOMES,
    STOP_OUTCOMES,
)
from app.services.daily_target_controller import check_daily_b2b_conversion_target

IST = ZoneInfo("Asia/Kolkata")
TARGET = 1
WINDOW_DAYS = int(os.getenv("DAILY_PLAN_WINDOW_DAYS", "7") or 7)
# Assumption for planning only: of the buyers who ask for a next step, roughly
# one in N turns into a first order once the catalogue/quote follows up.
ASSUMED_CLOSE_RATE = float(os.getenv("DAILY_PLAN_CLOSE_RATE", "0.20") or 0.20)
TERMINAL = {
    "DO_NOT_CONTACT", "OPTED_OUT", "WRONG_NUMBER", "CLOSED_UNRECOVERABLE",
    "PAID_CONVERSION", "DISQUALIFIED", "CLOSED_LOST",
}


def _funnel(db, days: int) -> dict:
    since = datetime.utcnow() - timedelta(days=days)
    rows = (db.query(CallResult.outcome)
              .filter(CallResult.started_at >= since).all())
    outcomes = [str(r[0] or "").upper() for r in rows]
    dials = len(outcomes)
    connects = sum(1 for o in outcomes if o and o not in NOT_CONNECTED_OUTCOMES)
    interests = sum(1 for o in outcomes if o in POSITIVE_OUTCOMES)
    return {
        "days": days,
        "dials": dials,
        "connects": connects,
        "interests": interests,
        "connect_rate": round(connects / dials, 4) if dials else 0.0,
        "interest_rate": round(interests / connects, 4) if connects else 0.0,
    }


def _required_dials(f: dict) -> dict:
    per_dial = f["connect_rate"] * f["interest_rate"]
    needed_interests = max(1, math.ceil(TARGET / ASSUMED_CLOSE_RATE))
    needed_dials = max(1, math.ceil(needed_interests / per_dial)) if per_dial else None
    return {
        "assumed_close_rate": ASSUMED_CLOSE_RATE,
        "needed_interested_buyers": needed_interests,
        "needed_dials": needed_dials,
        "per_dial_interest": round(per_dial, 5),
    }


def _close_list(db, limit: int = 10) -> list[dict]:
    since = datetime.utcnow() - timedelta(days=WINDOW_DAYS)
    rows = (db.query(CallResult)
              .filter(CallResult.started_at >= since)
              .order_by(CallResult.started_at.desc()).limit(400).all())
    seen, out = set(), []
    for r in rows:
        outcome = str(r.outcome or "").upper()
        if outcome not in POSITIVE_OUTCOMES or r.lead_id in seen:
            continue
        lead = db.get(B2BLead, r.lead_id)
        if lead is None:
            continue
        if (lead.status or "").upper() in TERMINAL or lead.do_not_call:
            continue
        seen.add(r.lead_id)
        out.append({
            "lead_id": lead.id,
            "company": lead.company,
            "status": lead.status,
            "last_outcome": outcome,
            "email": (lead.email or "").strip() or None,
            "phone": (lead.phone or "").strip() or None,
            "next_followup_date": lead.next_followup_date,
            "action": {
                "CALLBACK_REQUESTED": "call back in the promised window",
                "INTERESTED": "send catalogue + price card, then call again in 48h",
                "SAMPLE_REQUESTED": "confirm shipping address, dispatch, then call",
                "CATALOGUE_REQUESTED": "send catalogue + rates, ask for MOQ",
            }.get(outcome, "follow up"),
        })
        if len(out) >= limit:
            break
    return out


def main() -> int:
    db = SessionLocal()
    try:
        f = _funnel(db, WINDOW_DAYS)
        req = _required_dials(f)
        target = check_daily_b2b_conversion_target(db=db)
        due = (db.query(B2BLead)
                 .filter(B2BLead.next_followup_date.isnot(None),
                         B2BLead.next_followup_date <= datetime.now(IST).strftime("%Y-%m-%d"))
                 .count())
        draft_counts = {}
        for status, n in (db.query(EmailDraft.status, func.count(EmailDraft.id))
                            .group_by(EmailDraft.status).all()):
            draft_counts[str(status)] = n
        try:
            from app.services import human_pace
            send_room = human_pace.effective_daily_cap() - human_pace.daily_count()
        except Exception:
            send_room = None
        close = _close_list(db)

        plan = {
            "generated_at": datetime.now(IST).isoformat(),
            "date_ist": datetime.now(IST).strftime("%Y-%m-%d"),
            "target": TARGET,
            "target_met": bool(target.target_met),
            "paid_today": target.paid_orders_count,
            "funnel": f,
            "requirement": req,
            "due_followups": due,
            "drafts": draft_counts,
            "email_room": send_room,
            "close_list": close,
            "bottleneck": target.top_bottleneck,
        }
        db.add(AgentLog(agent_name="worker", action="DAILY_TARGET_PLAN", payload=plan))
        db.commit()

        print(f"PLAN {plan['date_ist']} | target {TARGET}/day | paid today {plan['paid_today']}")
        print(f"  funnel {f['days']}d: dials={f['dials']} connects={f['connects']} "
              f"interests={f['interests']} (connect {f['connect_rate']:.1%}, interest {f['interest_rate']:.1%})")
        if req["needed_dials"]:
            print(f"  to reach {TARGET}: ~{req['needed_interested_buyers']} interested buyers "
                  f"(assumed {req['assumed_close_rate']:.0%} close) => ~{req['needed_dials']} dials")
        else:
            print("  not enough connected calls yet to size the day")
        print(f"  follow-ups due: {due} | drafts: {draft_counts} | email room: {send_room}")
        print(f"  bottleneck: {plan['bottleneck']}")
        print("  close list:")
        for c in close:
            print(f"   - {c['lead_id']} {c['company']} [{c['last_outcome']}] "
                  f"{(c['email'] or c['phone'] or 'no channel')} -> {c['action']}")
        if not close:
            print("    (none yet - interested calls create this list)")
        return 0
    finally:
        db.close()
        logging_shutdown()


def logging_shutdown() -> None:
    import logging
    logging.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())

