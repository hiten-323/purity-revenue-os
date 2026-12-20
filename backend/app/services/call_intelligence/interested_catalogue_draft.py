"""INTERESTED call outcome -> catalogue EMAIL draft (4 Dec 2026, Hiten 6:28 PM IST "All", tweak 5).

When a call ends INTERESTED, a catalogue email DRAFT (status DRAFT, follow_up_type 'catalogue') is created in
the approval queue - the same draft a CATALOGUE_REQUESTED outcome makes (catalogue_followup.on_catalogue_outcome).
  * email only: no WhatsApp consent is needed or implied; nothing is sent here, ever (a human approves);
  * needs an email on file (or one spoken on the call); with no email nothing is created and the reason is returned;
  * never for do-not-call / opted-out / never-dial leads, never twice (an open or SENT catalogue email suppresses it);
  * copy is the existing catalogue body; it is linted with catalogue_followup_call.copy_violations before saving.
Backend only - no voice / agent.js change.
Kill switch: AI_INTERESTED_CATALOGUE_DRAFT_ENABLED=0 (default on).
"""
from __future__ import annotations

import logging
import os

ENV = "AI_INTERESTED_CATALOGUE_DRAFT_ENABLED"
REASON = ("INTERESTED on an AI call - catalogue email DRAFT for approval (never auto-sent; no WhatsApp consent "
          "implied). Confirm the address before sending.")
log = logging.getLogger("interested_catalogue_draft")


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _u(v) -> str:
    return (str(v or "")).strip().upper()


def _blocked(lead) -> str | None:
    try:
        from app.services.call_intelligence import catalogue_followup_call as C
        if C.never_dial(getattr(lead, "phone", None)) or C.never_dial(getattr(lead, "whatsapp_number", None)):
            return "never-dial number"
        if _u(getattr(lead, "contact_status", None)) in C.OPT_OUT_CONTACT:
            return "contact_status " + _u(lead.contact_status)
        if _u(getattr(lead, "consent_status", None)) in C.OPT_OUT_CONSENT:
            return "consent " + _u(lead.consent_status)
    except Exception:  # noqa: BLE001
        return "policy check unavailable"
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    if _u(getattr(lead, "outreach_stage", None)) in ("AI_OPTED_OUT", "AI_NOT_INTERESTED", "DISQUALIFIED",
                                                      "CLOSED_NO_FIT", "CLOSED_UNRECOVERABLE", "AI_WRONG_NUMBER"):
        return "stage " + _u(lead.outreach_stage)
    return None


def create_draft(db, lead, *, summary=None, transcript=None, details=None) -> dict:
    """Create (at most) one catalogue email DRAFT for this lead. Returns {'draft': 'DRAFT'} or {'skipped': why}."""
    if not enabled():
        return {"skipped": "disabled"}
    why = _blocked(lead)
    if why:
        return {"skipped": why}
    from app.models.models import EmailDraft
    from app.services.call_intelligence import catalogue_followup as CF
    from app.services.call_intelligence import catalogue_followup_call as C
    sent = db.query(EmailDraft).filter(EmailDraft.lead_id == lead.id, EmailDraft.follow_up_type == CF.TYPE_CATALOGUE,
                                       EmailDraft.status == "SENT").first()
    if sent:
        return {"skipped": "catalogue email already sent"}
    if C.copy_violations(CF._body(lead.company or "your business")):
        return {"skipped": "copy lint"}
    before = {r.id for r in db.query(EmailDraft).filter(EmailDraft.lead_id == lead.id,
                                                        EmailDraft.follow_up_type == CF.TYPE_CATALOGUE).all()}
    res = CF.on_catalogue_outcome(db, lead, summary=summary, transcript=transcript, details=details) or {}
    if res.get("draft") == "DRAFT":
        db.flush()   # runs the existing draft-admission gate (an unverified address becomes BLOCKED_*, not DRAFT)
        made = [r for r in db.query(EmailDraft).filter(EmailDraft.lead_id == lead.id,
                                                       EmailDraft.follow_up_type == CF.TYPE_CATALOGUE).all()
                if r.id not in before]
        for r in made:
            r.reason = REASON + ((" [" + (r.reason or "").split("| admission:")[-1].strip() + "]")
                                 if "| admission:" in (r.reason or "") else "")
        st = made[0].status if made else "DRAFT"
        return {"draft": st} if st == "DRAFT" else {"draft": st, "blocked": True}
    return {"skipped": res.get("skipped") or "no draft"}


def on_outcome(db, lead, key, *, summary=None, transcript=None, details=None) -> dict:
    """Hook for founder_call_pipeline.record_ai_outcome. Never raises."""
    try:
        if _u(key) != "INTERESTED":
            return {"skipped": "not INTERESTED"}
        return create_draft(db, lead, summary=summary, transcript=transcript, details=details)
    except Exception as exc:  # noqa: BLE001
        log.warning("interested catalogue draft failed for lead %s: %s", getattr(lead, "id", None), exc)
        return {"skipped": "error"}
