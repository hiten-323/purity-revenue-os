"""19 Dec 2026 (Hiten daily-conversion audit): FAILED-WA WARM RECOVERY ENGINE.

When a warm lead (AI_INTEREST_DETECTED / WHATSAPP_QUEUED / WHATSAPP_SENT /
FOUNDER_CALL_REQUESTED, or last call outcome WHATSAPP_OPT_IN / CATALOGUE_REQUESTED /
INTERESTED) has a FAILED automated WhatsApp catalogue send (e.g. Meta 131049, 130472,
131026) and NO subsequent SENT/DELIVERED/READ WhatsApp or SENT catalogue email,
catalogue_followup_call marks it EXCLUDED (no delivery proof) and the lead goes cold.

This module closes that dead-end idempotently:
  1. Inserts a high-priority FOUNDER_CALLBACK_TODAY row (priority_score=98.0,
     status='PENDING') in action_queue if one is not already PENDING/DONE for the lead.
  2. Logs a structured summary so the worker & Founder Action Queue surface it for
     immediate 1:1 WhatsApp (+91 98555 93323) + founder call (+91 90849 58495).

Never auto-sends WhatsApp or email. Kill switch: FAILED_WA_WARM_RECOVERY_ENABLED=0.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

log = logging.getLogger("failed_wa_warm_recovery")
ENV = "FAILED_WA_WARM_RECOVERY_ENABLED"

WARM_STAGES = (
    "AI_INTEREST_DETECTED",
    "WHATSAPP_QUEUED",
    "WHATSAPP_SENT",
    "FOUNDER_CALL_REQUESTED",
    "AI_CALLBACK_REQUESTED",
)
WARM_OUTCOMES = ("WHATSAPP_OPT_IN", "CATALOGUE_REQUESTED", "INTERESTED")
EXCLUDED_STATUSES = (
    "DISQUALIFIED",
    "CLOSED_LOST",
    "DO_NOT_CONTACT",
    "WRONG_NUMBER",
    "CLOSED_UNRECOVERABLE",
    "NOT_A_FIT",
    "PAID_CONVERSION",
    "CLOSED_WON",
    "WON",
    "CUSTOMER",
)


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def find_unrecovered_warm_leads(db) -> list[dict]:
    """Return active warm leads whose latest outbound_whatsapp failed with no recovery."""
    from sqlalchemy import text

    rows = db.execute(
        text(
            """
            SELECT l.id, l.company, l.city, l.outreach_stage, l.call_outcome_last,
                   l.distance_from_origin, ow.id AS wa_id, ow.status AS wa_status
            FROM b2b_leads l
            JOIN outbound_whatsapp ow ON ow.id = (
                SELECT MAX(ow2.id) FROM outbound_whatsapp ow2 WHERE ow2.lead_id = l.id
            )
            WHERE upper(coalesce(ow.status, '')) = 'FAILED'
              AND coalesce(l.do_not_call, 0) = 0
              AND upper(coalesce(l.status, '')) NOT IN (
                  'DISQUALIFIED','CLOSED_LOST','DO_NOT_CONTACT','WRONG_NUMBER',
                  'CLOSED_UNRECOVERABLE','NOT_A_FIT','PAID_CONVERSION','CLOSED_WON','WON','CUSTOMER'
              )
              AND (
                  upper(coalesce(l.outreach_stage, '')) IN (
                      'AI_INTEREST_DETECTED','WHATSAPP_QUEUED','WHATSAPP_SENT',
                      'FOUNDER_CALL_REQUESTED','AI_CALLBACK_REQUESTED'
                  )
                  OR upper(coalesce(l.call_outcome_last, '')) IN (
                      'WHATSAPP_OPT_IN','CATALOGUE_REQUESTED','INTERESTED'
                  )
              )
              AND NOT EXISTS (
                  SELECT 1 FROM outbound_whatsapp okw
                  WHERE okw.lead_id = l.id
                    AND upper(coalesce(okw.status, '')) IN ('SENT','DELIVERED','READ')
                    AND okw.id > ow.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM email_drafts ed
                  WHERE ed.lead_id = l.id
                    AND ed.follow_up_type = 'catalogue'
                    AND upper(coalesce(ed.status, '')) = 'SENT'
              )
            ORDER BY l.distance_from_origin ASC NULLS LAST, l.id DESC
            """
        )
    ).mappings().all()
    return [dict(r) for r in rows]


def run(db, now: datetime | None = None) -> dict:
    """Idempotently escalate unrecovered failed-WA warm leads to Founder Action Queue."""
    if not enabled():
        return {"enabled": False, "checked": 0, "escalated": 0, "lead_ids": []}
    now = now or datetime.utcnow()
    from sqlalchemy import text

    candidates = find_unrecovered_warm_leads(db)
    escalated_ids: list[int] = []
    for row in candidates:
        lid = int(row["id"])
        existing = db.execute(
            text(
                "SELECT 1 FROM action_queue WHERE lead_id = :lid "
                "AND action_type = 'FOUNDER_CALLBACK_TODAY' "
                "AND upper(coalesce(status, '')) IN ('PENDING', 'DONE') LIMIT 1"
            ),
            {"lid": lid},
        ).fetchone()
        if existing:
            continue
        db.execute(
            text(
                "INSERT INTO action_queue "
                "(lead_id, action_type, priority_score, expected_margin, due_date, status, created_at) "
                "VALUES (:lid, 'FOUNDER_CALLBACK_TODAY', 98.0, 0.0, :now, 'PENDING', :now)"
            ),
            {"lid": lid, "now": now},
        )
        escalated_ids.append(lid)

    if escalated_ids:
        db.commit()
        log.info(
            "failed_wa_warm_recovery escalated %d warm lead(s) to FOUNDER_CALLBACK_TODAY: %s",
            len(escalated_ids),
            escalated_ids,
        )
    return {
        "enabled": True,
        "checked": len(candidates),
        "escalated": len(escalated_ids),
        "lead_ids": escalated_ids,
    }
