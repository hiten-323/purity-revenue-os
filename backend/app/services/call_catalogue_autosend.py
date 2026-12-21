"""Catalogue on WhatsApp right after an AI call, for EVERY call that asks for it.

15 Dec 2026 (Hiten, own words, pt441u): "When AI called and WhatsApp catalog is
positive or WhatsApp is consented, then the lead should get the catalog on
WhatsApp after the call itself."

What already did this (unchanged): founder_call_pipeline.record_ai_outcome ->
WHATSAPP_OPT_IN -> whatsapp_consent.record -> klaviyo_sync.schedule ->
sync_and_follow -> queue_first_whatsapp -> whatsapp_instant.dispatch_for_lead.
That path sends the catalogue template ONCE PER LEAD, ever: queue_first_whatsapp
skips a lead with any SENT draft and sync_lead skips an already-synced profile.
So a lead who asks again on a LATER call (e.g. a catalogue follow-up call:
leads 3194 on 12 Dec and 3180 on 13 Dec) got nothing, and nothing recorded why.

This module closes that gap, and only that gap:
  * trigger: the call's outcome key is WHATSAPP_OPT_IN (the only key that is
    WhatsApp consent; "catalogue requested" in call_results is the label the
    same outcome gets) AND consent for this call was bound (no
    WHATSAPP_CONSENT_UNBOUND for this call_ref);
  * first request from a lead (no earlier draft): left to the existing
    klaviyo_sync path above (no second writer, no race);
  * repeat request: ONE draft per (lead, call_ref), source AI_CALL_WHATSAPP_OPT_IN,
    followup_type "call_catalogue_request", the same Meta-approved template the
    first message uses; then whatsapp_instant.dispatch_for_lead, i.e. every
    existing gate: auto_send.evaluate_whatsapp (template approved, hold list,
    founder flags), whatsapp_pacer.eligible (EXPLICIT bound consent, DNC/DND
    file, opt-out/revoked, declined, cross-channel suppression, 7-day one
    marketing template per lead, provider-failure cooldown, same-phone dedupe),
    09:30-19:30 IST Mon-Sat, hourly/daily caps, one-at-a-time lock. A held
    draft stays PENDING and the cron tick sends it when the gate opens.
  * idempotent: the (lead, call_ref) check and the create run under the
    whatsapp_drafts file lock; a retry / restart / duplicate outcome for the
    same call finds the draft and does nothing.
  * recorded: WorkflowEvent WHATSAPP_CATALOGUE_AUTOSEND (call_ref, draft_id,
    result, reason). Sends are recorded by whatsapp_instant (WHATSAPP_QUEUED_TO_KLAVIYO)
    and Meta failures (vendor_error_code) by the Klaviyo delivery reconciliation.
Never messages 8591977190. Never sends under pytest.
Kill switch: WA_CALL_CATALOGUE_AUTOSEND=0.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import datetime

log = logging.getLogger("call_catalogue_autosend")

EVENT = "WHATSAPP_CATALOGUE_AUTOSEND"
FOLLOWUP_TYPE = "call_catalogue_request"
OPTIN_SOURCE = "AI_CALL_WHATSAPP_OPT_IN"
NEVER_MESSAGE = frozenset({"8591977190"})  # 15 Dec 2026 (Hiten 10:53 PM IST): 7011988348 unblocked everywhere; only 8591977190 stays hard-blocked
SETTLE_SECONDS = 20          # let the outcome request commit the consent / unbound rows first


def enabled() -> bool:
    if os.getenv("PYTEST_CURRENT_TEST") and not os.getenv("WA_CALL_CATALOGUE_TEST"):
        return False
    from app.services.whatsapp_instant import _flag
    return _flag("WA_CALL_CATALOGUE_AUTOSEND", "1").lower() not in ("0", "off", "false", "no")


def _ten(num) -> str:
    d = "".join(ch for ch in str(num or "") if ch.isdigit())
    return d[-10:] if len(d) >= 10 else d


def _same_lead(v: dict, lead_id: int) -> bool:
    return v.get("lead_id") in (lead_id, str(lead_id))


def plan(drafts: dict, lead_id: int, call_ref: str) -> tuple[str, str | None]:
    """Pure decision: ('create'|'skip', reason or existing draft id)."""
    if not call_ref:
        return "skip", "no call_ref: no idempotency key, not queued"
    mine = [(k, v) for k, v in drafts.items() if _same_lead(v, lead_id)]
    for k, v in mine:
        if (v.get("params") or {}).get("call_ref") == call_ref:
            return "skip", "draft %s already exists for this call (%s)" % (k, v.get("status"))
    for k, v in mine:
        if v.get("status") in ("PENDING", "APPROVED"):
            return "skip", "draft %s already %s for this lead" % (k, v.get("status"))
    if not any(v.get("status") == "SENT" for _, v in mine):
        return "skip", "first catalogue for this lead: sent by the klaviyo_sync consent path"
    return "create", None


def _create_for_call(lead_id: int, call_ref: str, template_key: str, params: dict) -> tuple[str, str | None]:
    """Check + create under the whatsapp_drafts lock. Returns (draft_id or '', skip reason)."""
    from app.services import whatsapp_drafts as wd

    @wd._locked
    def _inner():
        d = wd._load()
        action, why = plan(d, lead_id, call_ref)
        if action != "create":
            return "", why
        did = uuid.uuid4().hex[:10]
        d[did] = {"lead_id": lead_id, "template_key": template_key, "params": params,
                  "status": "PENDING", "created_at": datetime.utcnow().isoformat()}
        wd._save(d)
        return did, None
    return _inner()


def _event(db, lead_id: int, payload: dict) -> None:
    from app.models.models import WorkflowEvent
    try:
        db.add(WorkflowEvent(lead_id=lead_id, event_type=EVENT, actor="SYSTEM", channel="whatsapp",
                             payload=payload, occurred_at=datetime.utcnow()))
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("catalogue autosend lead %s: event not written (%s)", lead_id, type(exc).__name__)


def _unbound_for_call(db, lead_id: int, call_ref: str) -> bool:
    from app.models.models import WorkflowEvent
    rows = db.query(WorkflowEvent.payload).filter(
        WorkflowEvent.lead_id == lead_id,
        WorkflowEvent.event_type == "WHATSAPP_CONSENT_UNBOUND").all()
    for (p,) in rows:
        if isinstance(p, dict) and (p.get("call_ref") == call_ref or call_ref in str(p.get("evidence") or "")):
            return True
    return False


def run(lead_id: int, call_ref: str, *, settle: float = SETTLE_SECONDS, sleep=time.sleep,
        dispatch=None, session_factory=None) -> dict:
    """Queue + send the catalogue for this call if it is a repeat request. Never raises."""
    out = {"lead_id": lead_id, "call_ref": call_ref, "queued": False, "sent": False}
    try:
        if not enabled():
            out["reason"] = "WA_CALL_CATALOGUE_AUTOSEND is off"; return out
        if settle:
            sleep(settle)
        from app.services import whatsapp_drafts as wd
        action, why = plan(wd.all_drafts(), int(lead_id), call_ref)
        if action != "create":
            out["reason"] = why; return out          # nothing to record: first send / duplicate
        if session_factory is None:
            from app.database.database import SessionLocal as session_factory
        from app.models.models import B2BLead
        db = session_factory()
        try:
            lead = db.query(B2BLead).filter(B2BLead.id == int(lead_id)).first()
            why = None
            if lead is None:
                why = "lead not found"
            elif getattr(lead, "do_not_call", False):
                why = "lead is do_not_call"
            elif getattr(lead, "whatsapp_verified", None) is False:
                why = "number is marked as not on WhatsApp"
            elif _ten(getattr(lead, "consent_phone", "") or getattr(lead, "whatsapp_number", "")) in NEVER_MESSAGE:
                why = "never-message number"
            elif (getattr(lead, "consent_status", "") or "").upper() != "EXPLICIT":
                why = "no EXPLICIT WhatsApp consent on record"
            elif _unbound_for_call(db, int(lead_id), call_ref):
                why = "WhatsApp ask on this call was not bound to a reachable number (UNBOUND)"
            if why:
                out["reason"] = why
                _event(db, int(lead_id), {"call_ref": call_ref, "result": "NOT_QUEUED", "reason": why})
                return out
            from app.services.klaviyo_sync import lead_snapshot
            from app.services.wa_template_router import template_for
            snap = lead_snapshot(lead, call_ref=call_ref)
            tpl = ((os.getenv("WA_AUTO_TEMPLATES", "pb_b2b_fullrange_hinglish") or "").split(",")[0].strip()
                   or "pb_b2b_fullrange_hinglish")
            tpl = template_for(snap, tpl)
            did, skip = _create_for_call(int(lead_id), call_ref, tpl, {
                "name": (snap.get("contact_name") or "").strip(), "company": snap.get("company") or "",
                "followup_type": FOLLOWUP_TYPE, "flags": [], "source": OPTIN_SOURCE,
                "consent_source": snap.get("consent_source"), "call_ref": call_ref})
            if not did:
                out["reason"] = skip; return out
            out.update(queued=True, draft_id=did)
            if dispatch is None:
                from app.services.whatsapp_instant import dispatch_for_lead as dispatch
            res = dispatch(int(lead_id)) or {}
            out.update(sent=bool(res.get("sent")), status=res.get("status"), reason=res.get("reason"))
            _event(db, int(lead_id), {
                "call_ref": call_ref, "draft_id": did, "template_key": tpl,
                "result": "QUEUED_TO_KLAVIYO" if res.get("sent") else "HELD",
                "reason": (res.get("reason") or "")[:300], "unique_id": res.get("unique_id")})
            log.info("catalogue autosend lead %s call %s draft %s -> %s (%s)", lead_id, call_ref, did,
                     "sent" if res.get("sent") else "held", res.get("reason"))
            return out
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - never breaks the call path
        log.warning("catalogue autosend lead %s failed: %s", lead_id, type(exc).__name__)
        out["reason"] = "error %s" % type(exc).__name__
        return out


def schedule(lead, call_ref=None) -> None:
    """Fire-and-forget from record_ai_outcome's WHATSAPP_OPT_IN branch. Never raises."""
    try:
        if not enabled() or not call_ref or getattr(lead, "id", None) is None:
            return
        threading.Thread(target=run, args=(int(lead.id), str(call_ref)), daemon=True,
                         name="wa-catalogue-%s" % lead.id).start()
    except Exception as exc:  # noqa: BLE001
        log.warning("catalogue autosend schedule failed: %s", type(exc).__name__)
