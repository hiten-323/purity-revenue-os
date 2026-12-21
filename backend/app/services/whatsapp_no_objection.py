"""7 Dec 2026 (Hiten 2:35 PM IST, accepted the Meta opt-in risk after one warning):
WhatsApp after an AI call for a lead who was REACHED on a connected call, spoke
with the agent, and gave NO clear no to WhatsApp.

Recorded as its own provenance, never as EXPLICIT:
    consent_status = NO_OBJECTION, consent_source = AI_CALL_NO_OBJECTION,
    consent_timestamp = now, consent_phone = the number we spoke on,
    plus the immutable WHATSAPP_CONSENT_RECORDED evidence row (call_ref inside).

Never for: unanswered / busy / voicemail / failed / hung-up-early calls, wrong
number / wrong person, not interested / rejected / other, opt-out, do_not_call,
a revoked or opted-out consent, any earlier WHATSAPP_DECLINED or
WHATSAPP_CONSENT_REVOKED event, a WhatsApp "no" in the call details or in the
transcript/summary, a landline or suppressed number, or a call with no call id.
An explicit yes (WHATSAPP_OPT_IN) keeps its own EXPLICIT path and wins.

Kill switch: WA_NO_OBJECTION_ENABLED=0 (default on).
"""
from __future__ import annotations

import os
import re
from datetime import datetime

SOURCE = "AI_CALL_NO_OBJECTION"
STATUS = "NO_OBJECTION"
ENV = "WA_NO_OBJECTION_ENABLED"
# Connected calls where the lead spoke and the outcome is not a no.
OUTCOMES = frozenset({"INTERESTED", "MEETING_REQUESTED", "CALLBACK_REQUESTED",
                      "HUMAN_HANDOFF", "SEND_INFO_EMAIL"})
_BLOCKING_CONSENT = frozenset({"REVOKED", "OPT_OUT", "REFUSED", "UNSUBSCRIBED"})
_WA = r"(?:whats\s?app|watsapp|whatsap|\bwa\b|व्हाट्सएप|व्हाट्सऐप|वॉट्सऐप|ਵਟਸਐਪ|ਵ੍ਹਾਟਸਐਪ)"
_NO = (r"(?:\bno\b|\bnot\b|\bnahi\b|\bnahin\b|\bnai\b|\bnah\b|\bmat\b|\bdon'?t\b|\bdo not\b|\bnever\b|"
       r"\bstop\b|\bband\b|\bmana\b|नहीं|नही|मत|ਨਹੀਂ|ਨਹੀ|ਨਾ\b)")
_WA_NO = re.compile(_WA + r".{0,60}?" + _NO + "|" + _NO + r".{0,40}?" + _WA, re.IGNORECASE | re.DOTALL)


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def said_no_to_whatsapp(*texts: str) -> bool:
    return any(_WA_NO.search(t or "") for t in texts)


def _lead_spoke(db, call_meta: dict, transcript: str) -> bool:
    cm = call_meta or {}
    for k in ("user_turns", "user_turn_count"):
        try:
            if int(cm.get(k) or 0) >= 1:
                return True
        except (TypeError, ValueError):
            pass
    ref = cm.get("call_ref")
    if ref is not None and db is not None:
        try:
            from sqlalchemy import text
            row = db.execute(text("SELECT user_turn_count, connected FROM call_results WHERE call_id=:c "
                                  "ORDER BY id DESC LIMIT 1"), {"c": str(ref)}).first()
            if row is not None and ((row[0] or 0) >= 1 or bool(row[1])):
                return True
        except Exception:  # noqa: BLE001
            pass
    # The outcomes above are only reported after a conversation; a transcript
    # with any words is the last proof the person spoke.
    return len((transcript or "").strip()) >= 20


def refusal(lead, db, outcome: str, *, transcript: str = "", summary: str = "",
            details: dict | None = None, call_meta: dict | None = None) -> str | None:
    """Why no-objection WhatsApp consent must NOT be recorded, or None."""
    if not enabled():
        return "WA_NO_OBJECTION_ENABLED=0"
    key = (outcome or "").strip().upper()
    if key not in OUTCOMES:
        return "outcome %s is not a connected no-objection outcome" % (key or "-")
    if not (call_meta or {}).get("call_ref"):
        return "no call id for this call"
    if getattr(lead, "do_not_call", False):
        return "lead is do_not_call"
    consent = (getattr(lead, "consent_status", "") or "").upper()
    if consent in _BLOCKING_CONSENT:
        return "consent_status=%s blocks WhatsApp" % consent
    if consent in ("EXPLICIT", "OPTED_IN"):
        return "explicit consent already on record"
    status = (getattr(lead, "status", "") or "").upper()
    if status in ("OPT_OUT", "DO_NOT_CONTACT", "UNSUBSCRIBED", "WRONG_NUMBER", "DISQUALIFIED"):
        return "status=%s" % status
    if (getattr(lead, "contact_status", "") or "").upper() in ("OPTED_OUT", "DO_NOT_CONTACT", "SUPPRESSED"):
        return "contact suppressed"
    if getattr(lead, "whatsapp_verified", None) is False:
        return "number is marked as not on WhatsApp"
    if str((details or {}).get("wa_consent") or "").upper() == "NO":
        return "said no to WhatsApp on the call"
    if said_no_to_whatsapp(transcript, summary):
        return "a no to WhatsApp appears in the call transcript/summary"
    if db is not None:
        from app.models.models import WorkflowEvent
        hit = (db.query(WorkflowEvent.id)
               .filter(WorkflowEvent.lead_id == lead.id,
                       WorkflowEvent.event_type.in_(("WHATSAPP_DECLINED", "WHATSAPP_CONSENT_REVOKED")))
               .first())
        if hit is not None:
            return "an earlier WhatsApp decline / revocation is on record"
    if not _lead_spoke(db, call_meta or {}, transcript):
        return "no evidence the lead spoke on this call"
    return None


def apply(lead, db, outcome: str, *, transcript: str = "", summary: str = "",
          details: dict | None = None, call_meta: dict | None = None,
          destination_fn=None) -> dict:
    """Record AI_CALL_NO_OBJECTION consent and queue the Klaviyo sync. Never raises."""
    try:
        why = refusal(lead, db, outcome, transcript=transcript, summary=summary,
                      details=details, call_meta=call_meta)
        if why:
            return {"recorded": False, "reason": why}
        dest, how, ref = ("", "", "no destination resolver")
        if destination_fn is not None:
            dest, how, ref = destination_fn(lead, "", transcript=transcript, summary=summary)
        if ref or not dest:
            return {"recorded": False, "reason": ref or "no WhatsApp-reachable number"}
        from app.services.whatsapp_pacer import number_suppressed
        sup = number_suppressed(dest)
        if sup:
            return {"recorded": False, "reason": "number %s" % sup}
        cm = call_meta or {}
        call_ref = str(cm.get("call_ref"))
        lead.whatsapp_number = dest
        from app.services import whatsapp_consent
        res = whatsapp_consent.record(
            lead, db, source=SOURCE, status=STATUS, message_id=call_ref,
            evidence=("Connected AI call; the lead spoke and gave no clear no to WhatsApp "
                      "(outcome %s). %s | WhatsApp destination: %s (%s) | call_ref: %s"
                      % (outcome, (summary or "")[:600], ("XXXXXX" + re.sub(r"\D", "", dest)[-4:]), how, call_ref)))
        if res.get("recorded"):
            try:
                from app.services import klaviyo_sync
                klaviyo_sync.schedule(lead, call_ref=call_ref,
                                      consented_at=(cm.get("ended_at") or cm.get("answered_at")
                                                    or getattr(lead, "consent_timestamp", None)),
                                      consent_source=SOURCE)
            except Exception:  # noqa: BLE001
                pass
        return res
    except Exception as exc:  # noqa: BLE001 - never breaks the call outcome
        return {"recorded": False, "reason": "no-objection step failed (%s)" % type(exc).__name__}
