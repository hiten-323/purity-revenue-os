"""7 Dec 2026 (Hiten t875u, 3:26 PM IST): "if you have to send WhatsApp through Klaviyo,
it should not be delayed."

Before: a recorded WhatsApp consent became a PENDING draft within ~1 minute, but the
Klaviyo event ("PB WhatsApp Outreach Ready") only left on the next cron pacer tick
(every 10 minutes) and then only after a random 5-15 minute gap since the last send.
Lead 2925 (Fazilka): consent 15:22:09, event 15:30:03.

Now the thread that verifies the Klaviyo subscription (klaviyo_sync.sync_and_follow)
hands the new draft straight to dispatch_for_lead(), which runs the SAME gates the
tick runs and sends the one Klaviyo event at once:

  * auto_send.evaluate_whatsapp  - template Meta-approved, not on hold list, no founder
    flags, whatsapp_pacer.eligible (consent EXPLICIT / NO_OBJECTION from an authorised
    source bound to the number, not declined / revoked / opted out / DND / hard-blocked,
    7-day no-contact, same-phone dedupe, cross-channel suppression)
  * one draft per lead (queue_first_whatsapp dedupe) + the draft must still be APPROVED
    when the send lock is held, so nobody gets the intro twice
  * whatsapp_klaviyo.send_one_recipient - valid Indian mobile, Klaviyo profile SUBSCRIBED
  * 09:30-19:30 IST Mon-Sat (outside it the draft waits; the cron tick sends it at the
    first tick after 09:30 on the next working day)
  * daily cap, hourly cap and ONE send at a time (process-wide lock). The random 5-15
    minute gap is replaced by a short fixed gap (WA_MIN_GAP_SECONDS, default 45 s).

The cron tick stays as a safety net (every 2 minutes). Kill switch: WA_INSTANT_SEND=0.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("whatsapp_instant")

OPTIN_SOURCE = "AI_CALL_WHATSAPP_OPT_IN"
DEFAULT_MIN_GAP_SECONDS = 45
MAX_WAIT_SECONDS = 150            # how long the thread waits for the gap / lock / consent commit
_ENV = Path(__file__).resolve().parents[2] / ".env"


def _flag(name: str, default: str) -> str:
    v = os.getenv(name)
    if v is None or not str(v).strip():
        try:
            from dotenv import dotenv_values
            v = dotenv_values(_ENV).get(name)
        except Exception:  # noqa: BLE001
            v = None
    return (v if v is not None and str(v).strip() else default).strip()


def enabled() -> bool:
    if os.getenv("PYTEST_CURRENT_TEST") and not os.getenv("WA_INSTANT_TEST"):
        return False
    return _flag("WA_INSTANT_SEND", "1").lower() not in ("0", "off", "false", "no")


def min_gap_seconds():
    """Fixed gap between two WhatsApp sends, or None to keep the old random 5-15 min gap."""
    if not enabled():
        return None
    try:
        return max(0, int(_flag("WA_MIN_GAP_SECONDS", str(DEFAULT_MIN_GAP_SECONDS))))
    except ValueError:
        return DEFAULT_MIN_GAP_SECONDS


def send_approved_draft(db, did: str, draft: dict, lead):
    """Send one APPROVED draft through the single-recipient Klaviyo path and record it.
    The one place this is done (the cron tick calls it too). Caller holds pacer.OneAtATime."""
    from app.models.models import WorkflowEvent
    from app.services import whatsapp_drafts, whatsapp_klaviyo, whatsapp_pacer as pacer
    result = whatsapp_klaviyo.send_one_recipient(
        lead, db, draft_id=str(did),
        template_key=draft.get("template_key") or "",
        params=draft.get("params") or {})
    if result.status in ("queued_to_klaviyo", "failed") and result.message_id:
        db.add(WorkflowEvent(
            lead_id=lead.id,
            event_type=("WHATSAPP_QUEUED_TO_KLAVIYO" if result.status == "queued_to_klaviyo"
                        else "WHATSAPP_SEND_UNCONFIRMED"),
            actor="SYSTEM", channel="whatsapp",
            payload={"to": pacer.mask(getattr(lead, "consent_phone", "")),
                     "provider": "klaviyo", "draft_id": str(did),
                     "template_key": draft.get("template_key"),
                     "unique_id": result.message_id, "reason": (result.reason or "")[:200]},
            occurred_at=datetime.utcnow()))
        db.commit()
        whatsapp_drafts.mark_sent(str(did), result.message_id)
    return result


def _lead_drafts(lead_id: int) -> list:
    from app.services import whatsapp_drafts
    return [(k, v) for k, v in whatsapp_drafts.all_drafts().items()
            if v.get("lead_id") in (lead_id, str(lead_id)) and v.get("status") in ("PENDING", "APPROVED")]


def dispatch_for_lead(lead_id: int, *, max_wait: int = MAX_WAIT_SECONDS, sleep=time.sleep,
                      now_fn=None) -> dict:
    """Send this lead's first WhatsApp NOW if every gate passes. Never raises.
    {'sent': bool, 'status': ..., 'reason': ...}; anything not sent stays a PENDING/APPROVED
    draft that the cron safety-net tick picks up."""
    out = {"lead_id": lead_id, "sent": False}
    try:
        if not enabled():
            out["reason"] = "WA_INSTANT_SEND is off"
            return out
        from app.database.database import SessionLocal
        from app.models.models import B2BLead
        from app.services import auto_send, whatsapp_drafts, whatsapp_pacer as pacer
        deadline = time.monotonic() + max_wait
        db = SessionLocal()
        try:
            drafts = _lead_drafts(int(lead_id))
            if not drafts:
                out["reason"] = "no pending WhatsApp draft for this lead"
                return out
            did = drafts[0][0]
            out["draft_id"] = did
            if not pacer.in_hours(now_fn() if now_fn else None):
                out["reason"] = "outside 09:30-19:30 IST Mon-Sat; sends at the first tick after the window opens"
                return out
            # 1. approve through the same gates as the tick (this draft only). The consent row
            #    may still be uncommitted when the email-reply path starts this thread: retry.
            while True:
                db.expire_all()
                d = whatsapp_drafts.all_drafts().get(did) or {}
                if d.get("status") == "APPROVED":
                    break
                if d.get("status") != "PENDING":
                    out["reason"] = "draft is %s" % d.get("status")
                    return out
                rep = auto_send.evaluate_whatsapp(db, dry_run=False, only_source=OPTIN_SOURCE, only_ids={did})
                if did in rep["approved"]:
                    break
                why = next((w for (i, w) in rep["blocked"] if i == did), "not approved")
                out["reason"] = why
                retryable = any(k in why.lower() for k in ("consent", "opt-in", "no opt"))
                if not retryable or time.monotonic() >= deadline:
                    return out
                sleep(5)
            # 2. send under the one-at-a-time lock, after the short gap
            while True:
                reason = ""
                try:
                    with pacer.OneAtATime():
                        db.expire_all()
                        d = whatsapp_drafts.approved_for(did, int(lead_id))
                        if not d:
                            out["reason"] = "draft already sent or no longer approved"
                            return out
                        lead = db.query(B2BLead).filter(B2BLead.id == int(lead_id)).first()
                        ok, why = pacer.eligible(db, lead)
                        if not ok:
                            out["reason"] = why
                            return out
                        free, why = pacer.slot_free(db, now_fn() if now_fn else None)
                        if free:
                            res = send_approved_draft(db, did, d, lead)
                            out.update(sent=res.status == "queued_to_klaviyo", status=res.status,
                                       reason=res.reason, unique_id=res.message_id)
                            log.info("instant WhatsApp lead %s -> %s (%s)", lead_id, res.status, res.reason)
                            return out
                        reason = why
                except BlockingIOError:
                    reason = "another WhatsApp send is in progress"
                out["reason"] = reason
                waitable = ("gap" in reason) or ("in progress" in reason)
                if not waitable or time.monotonic() >= deadline:
                    return out          # hour / day cap or window: the tick sends it later
                sleep(5)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - never breaks the consent path
        log.warning("instant WhatsApp lead %s failed: %s", lead_id, type(exc).__name__)
        out["reason"] = "instant dispatch error %s" % type(exc).__name__
        return out
