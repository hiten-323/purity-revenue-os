"""Allow-list and the check that runs immediately before a provider call.

The reviewed leads are the only ids the environment is allowed to name.
An environment value can shrink that set. It cannot add a lead.
WhatsApp opt-in is not permission to place another automatic call.
"""
from __future__ import annotations

import json
import os

REVIEWED_ALLOW_LIST = frozenset({550, 1795, 2255, 2259, 2289, 2286, 1043, 2302, 289, 2221, 1589, 1739, 1804, 1803, 1831, 2179, 1897, 1894})
WHATSAPP_OPT_IN_SOURCES = frozenset({
    "AI_CALL_WHATSAPP_REQUEST",
    "WHATSAPP_INBOUND",
    "EMAIL_REPLY",
    "EMAIL_REPLY_WHATSAPP_REQUEST",
    "AI_CALL_NO_OBJECTION",  # 7 Dec 2026: WhatsApp no-objection is not a call authorization either
})
CALL_AUTHORIZATION_EVENT = "CALL_AUTHORIZATION_RECORDED"
FAILED_OR_BLOCKED = frozenset({
    "FAILED",
    "BLOCKED_NO_PROVIDER_EVENT",
    "BLOCKED_PROVIDER_CONSENT",
    "BLOCKED_DNC",
})


def allow_list_ids() -> frozenset[int]:
    raw = os.getenv("OUTREACH_ALLOW_LIST", "")
    if not str(raw).strip():
        return REVIEWED_ALLOW_LIST
    requested = set()
    for part in str(raw).split(","):
        part = part.strip()
        if part.isdigit():
            requested.add(int(part))
    return frozenset(requested & set(REVIEWED_ALLOW_LIST))


def _cold_outreach_enabled() -> bool:
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return (os.getenv("B2B_COLD_OUTREACH_ENABLED", "0") or "0").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _call_cold_enabled() -> bool:
    """Voice is stricter than email: cold dialling needs its own opt-in.

    B2B_COLD_OUTREACH_ENABLED authorises cold *email*. Reusing it for voice
    silently made AI_CALLING_ENABLED mean 'ring every cold lead', which no
    consent record covers. Default OFF: calls stay consent-gated unless an
    operator deliberately sets AI_CALL_COLD_ENABLED=1.
    """
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return (os.getenv("AI_CALL_COLD_ENABLED", "0") or "0").strip().lower() in {
        "1", "true", "yes", "on"
    }


_DNC_REASON_BLOCK_TOKENS = (
    "SYNTHETIC", "NON_COFFEE", "SHARED_DIRECTORY", "INVALID_NUMBER",
    "DEAD_SERIES", "WRONG_NUMBER", "SUPPLIER", "HOLD", "ASKED TO STOP",
    "FOUNDER_BLOCK", "CARRIER_REJECTED", "FABRICATED", "ORPHAN",
)


def _cold_lead_safety_refusal(lead) -> str | None:
    """Common safety, DNC, supplier, and fixture checks for cold B2B outreach."""
    if lead is None:
        return "lead not found"
    if bool(getattr(lead, "do_not_call", False)):
        return "do_not_call"
    consent = (getattr(lead, "consent_status", "") or "UNKNOWN").upper()
    if consent in {"REVOKED", "OPT_OUT", "REFUSED", "UNSUBSCRIBED"}:
        return f"consent_status={consent}"
    status = (getattr(lead, "status", "") or "").upper()
    if status in {
        "DO_NOT_CONTACT", "CLOSED_UNRECOVERABLE", "CLOSED_LOST", "WRONG_NUMBER",
        "BAD_NUMBER", "DISQUALIFIED", "QUARANTINED", "ORDER_CREATED", "PAID_CONVERSION",
    }:
        return "status=" + status
    contact = (getattr(lead, "contact_status", "") or "").upper()
    if contact in {"DO_NOT_CONTACT", "OPTED_OUT", "QUARANTINED", "SUPPRESSED"}:
        return "contact_status=" + contact
    dnc_reason = (getattr(lead, "dnc_reason", "") or "").upper()
    if any(tok in dnc_reason for tok in _DNC_REASON_BLOCK_TOKENS):
        return f"dnc_reason={getattr(lead, 'dnc_reason', '')}"
    from app.services.supplier_guard import is_supplier
    sup, why = is_supplier(lead)
    if sup:
        return f"supplier/vendor ({why})"
    return None


def on_allow_list(lead) -> bool:
    # 27 Nov 2026 (Vrini, approved by Hiten): reverted to the committed HEAD behaviour. The widened bypass
    # (lead_source contains indiamart/b2b_portal/buy_lead/inbound/rfq, or Hot with score>=90) let fabricated
    # harvester leads and 105+ 'inbound' leads past the allow-list.
    return getattr(lead, "id", None) in allow_list_ids()


def _queryable(db) -> bool:
    return db is not None and hasattr(db, "query")


def _payload(row) -> dict:
    payload = getattr(row, "payload", None)
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return {}
    return payload if isinstance(payload, dict) else {}


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _whatsapp_number_reverified_after_failure(db, lead, failed_at) -> bool:
    """Founder-audited recovery path for a number previously rejected as invalid."""
    from app.models.models import WorkflowEvent
    current = _digits(
        getattr(lead, "consent_phone", None)
        or getattr(lead, "whatsapp_number", None)
        or getattr(lead, "phone", None)
    )
    if not current:
        return False
    rows = db.query(WorkflowEvent).filter(
        WorkflowEvent.lead_id == lead.id,
        WorkflowEvent.event_type == "WHATSAPP_NUMBER_REVERIFIED",
    ).all()
    for event in rows:
        payload = _payload(event)
        event_at = getattr(event, "occurred_at", None)
        if not event_at:
            continue
        if event_at.tzinfo is not None:
            event_at = event_at.astimezone(__import__("datetime").timezone.utc).replace(tzinfo=None)
        if failed_at and event_at <= failed_at:
            continue
        recorded = _digits(payload.get("consent_phone") or payload.get("phone"))
        evidence_hash = str(payload.get("evidence_sha256") or "")
        verified_by = str(payload.get("verified_by") or "").strip()
        if (
            recorded
            and recorded[-10:] == current[-10:]
            and payload.get("whatsapp_active") is True
            and verified_by
            and len(evidence_hash) == 64
            and all(ch in "0123456789abcdefABCDEF" for ch in evidence_hash)
        ):
            return True
    return False


def failed_or_blocked_whatsapp(lead, db) -> bool:
    """Suppress repeat failures by both lead and normalized destination number."""
    if not _queryable(db) or not getattr(lead, "id", None):
        return True
    from datetime import datetime, timedelta, timezone
    from app.models.models import B2BLead, OutboundWhatsApp

    current_phone = _digits(
        getattr(lead, "consent_phone", None)
        or getattr(lead, "whatsapp_number", None)
        or getattr(lead, "phone", None)
    )
    if len(current_phone) < 10:
        return True
    current_suffix = current_phone[-10:]

    try:
        hours = max(0, int((os.getenv("WA_BLOCK_COOLDOWN_HOURS") or "72").strip()))
    except ValueError:
        hours = 72
    try:
        throttle_days = max(1, int((os.getenv("WA_131049_COOLDOWN_DAYS") or "16").strip()))
    except ValueError:
        throttle_days = 16

    rows = db.query(OutboundWhatsApp).filter(
        OutboundWhatsApp.status.in_(tuple(FAILED_OR_BLOCKED)),
    ).all()
    now = datetime.utcnow()
    generic_fresh = now - timedelta(hours=hours)
    throttle_fresh = now - timedelta(days=throttle_days)

    for row in rows:
        same_lead = row.lead_id == lead.id
        row_phone = _digits(getattr(row, "recipient", None))
        same_phone = len(row_phone) >= 10 and row_phone[-10:] == current_suffix
        if not same_lead and not same_phone:
            continue

        if row.status == "BLOCKED_PROVIDER_CONSENT" and same_lead:
            return True
        if row.status == "BLOCKED_DNC":
            return True

        try:
            response = json.loads(row.whatsapp_response or "{}") if isinstance(row.whatsapp_response, str) else (row.whatsapp_response or {})
        except Exception:
            response = {}
        code = str(
            response.get("vendor_error_code")
            or response.get("error_code")
            or response.get("Vendor Error Code")
            or ""
        ).strip()
        failed_at = getattr(row, "failed_at", None) or getattr(row, "created_at", None)
        if failed_at and getattr(failed_at, "tzinfo", None) is not None:
            failed_at = failed_at.astimezone(timezone.utc).replace(tzinfo=None)

        # Meta 131026 is a destination-level invalid/inactive-number signal.
        # Suppress every lead sharing that number until same-number re-verification.
        if code == "131026":
            failure_lead = lead if same_lead else db.get(B2BLead, row.lead_id)
            if not failure_lead or not _whatsapp_number_reverified_after_failure(db, failure_lead, failed_at):
                return True
            continue

        # Meta 131049 is per-user marketing throttling: 16 days, across duplicate leads.
        if code == "131049":
            if failed_at and failed_at >= throttle_fresh:
                return True
            continue

        # DNC is number-level; other transient failures are also cooled down by recipient.
        if row.status in {"FAILED", "BLOCKED_NO_PROVIDER_EVENT"}:
            if hours > 0 and failed_at and failed_at >= generic_fresh:
                return True
    return False


def _separate_call_authorization(lead, db) -> bool:
    if not _queryable(db) or not getattr(lead, "id", None):
        return False
    from app.models.models import WorkflowEvent
    from app.services.gate1_holds import _hash_ok
    destination = _digits(getattr(lead, "phone", None))
    rows = db.query(WorkflowEvent).filter(
        WorkflowEvent.lead_id == lead.id,
        WorkflowEvent.event_type == CALL_AUTHORIZATION_EVENT,
    ).all()
    for row in rows:
        payload = _payload(row)
        source = str(payload.get("source") or "").strip()
        if not source or source in WHATSAPP_OPT_IN_SOURCES:
            continue
        if not _hash_ok(payload.get("evidence_sha256")):
            continue
        recorded = _digits(payload.get("consent_phone") or payload.get("phone"))
        if destination and recorded == destination:
            return True
    return False


def call_refusal(lead, db=None) -> str | None:
    """Why this lead must not be dialled. None means the dial may proceed."""
    if _cold_outreach_enabled() and _call_cold_enabled():
        bad = _cold_lead_safety_refusal(lead)
        if bad:
            return bad
        phone = getattr(lead, "phone", None) or ""
        from app.services import identity
        if not identity.is_voice_dialable(phone) or identity.is_fabricated_pattern(phone):
            return "phone number is not dialable"
        phone_trust = (getattr(lead, "phone_trust", "") or "").strip().upper()
        if phone_trust in {"INVALID", "SHARED_QUARANTINE", "QUARANTINED", "SIP_INVALID", "DEAD_SERIES"}:
            return f"phone_trust={phone_trust}"
        from app.services.whatsapp_pacer import number_suppressed
        sup = number_suppressed(phone)
        if sup:
            return sup
        return None
    from app.services.outbound_calling_policy import public_listing_enabled, public_listing_refusal
    if public_listing_enabled() and not on_allow_list(lead):
        return public_listing_refusal(lead, db)
    if not on_allow_list(lead):
        return "lead is outside the calling allow-list"
    from app.services.gate1_holds import nudge_blocked
    held = nudge_blocked(lead, db)
    if held:
        return held
    status = (getattr(lead, "status", "") or "").upper()
    contact = (getattr(lead, "contact_status", "") or "").upper()
    if status in {"DO_NOT_CONTACT", "CLOSED_UNRECOVERABLE", "WRONG_NUMBER", "QUARANTINED", "ORDER_CREATED", "PAID_CONVERSION"}:
        return "status=" + status
    if contact in {"DO_NOT_CONTACT", "OPTED_OUT", "QUARANTINED"}:
        return "contact_status=" + contact
    if not _separate_call_authorization(lead, db):
        source = (getattr(lead, "consent_source", "") or "").strip() or "empty"
        if source in WHATSAPP_OPT_IN_SOURCES:
            return ("consent_source " + source
                    + " records a WhatsApp request, not a call authorization")
        return "no separate call-authorizing consent record"
    # A founder's approval is not proof that the destination number is correct.
    # Only an explicitly verified number may enter the voice channel.
    phone_verified = (
        bool(getattr(lead, "phone_verified", False))
        and bool(getattr(lead, "phone_verified_at", None))
    )
    phone_trust = (getattr(lead, "phone_trust", "") or "").strip().upper()
    if not phone_verified and phone_trust not in {"VERIFIED", "FOUNDER_VERIFIED"}:
        return "phone number lacks independent verification evidence for voice outreach"
    return None


def whatsapp_refusal(lead, db=None) -> str | None:
    """Local WhatsApp gate. Does not subscribe and does not update a flow."""
    if lead is None:
        return "lead is outside the WhatsApp allow-list"
    if not _cold_outreach_enabled() and not on_allow_list(lead):
        return "lead is outside the WhatsApp allow-list"
    if getattr(lead, "whatsapp_verified", None) is False:
        return "WhatsApp destination is marked as not being on WhatsApp"
    from app.services.gate1_holds import (
        evidence_gaps, later_unbound_consent, lead_has_evidence_hash,
        uncleared_blocked_no_provider_event, uncleared_blocked_provider_consent,
    )
    gaps = evidence_gaps(
        lead,
        evidence_hash_present=lead_has_evidence_hash(lead, db),
        provider_allows=True,
        later_unbound=later_unbound_consent(lead, db),
        blocked_provider_consent=uncleared_blocked_provider_consent(lead, db),
        blocked_no_provider_event=uncleared_blocked_no_provider_event(lead, db),
    )
    if gaps:
        return "; ".join(gaps)
    if not _queryable(db):
        return "WhatsApp eligibility cannot be checked"
    if failed_or_blocked_whatsapp(lead, db):
        return "a failed or blocked WhatsApp row must not be retried"
    from app.services.whatsapp_pacer import eligible, in_hours, slot_free
    ok, why = eligible(db, lead)
    if not ok:
        return why
    if not in_hours():
        return "outside 09:30-19:30 IST Mon-Sat (Sunday follow-up 11:00-18:00 IST)"
    ok, why = slot_free(db)
    if not ok:
        return why
    return None


def before_aisensy(lead, db=None) -> str | None:
    if lead is None:
        return "AiSensy refused before the provider call: no allow-list lead"
    return whatsapp_refusal(lead, db)


def email_refusal(email, db=None) -> str | None:
    """Refuse a prospect email that is not an eligible allow-list lead."""
    lead_id = getattr(email, "lead_id", None)
    if not _cold_outreach_enabled() and lead_id not in allow_list_ids():
        return "lead is outside the email allow-list"
    if not _queryable(db):
        return "email eligibility cannot be checked"
    from app.models.models import B2BLead
    from app.services.gate1_holds import nudge_blocked
    lead = db.query(B2BLead).filter(B2BLead.id == lead_id).first()
    if lead is None:
        return "lead is outside the email allow-list"
    if _cold_outreach_enabled():
        bad = _cold_lead_safety_refusal(lead)
        if bad:
            return bad
        source = (getattr(lead, "consent_source", "") or "").strip().upper()
        if source in {
            "AI_CALL_WHATSAPP_REQUEST",
            "EMAIL_REPLY_WHATSAPP_REQUEST",
            "FOUNDER_CALL",
            "AI_CALL",
        }:
            return "WhatsApp/call consent does not authorize email"
        email_address = str(getattr(email, "to_email", "") or "").strip().lower()
        lead_email = str(getattr(lead, "email", "") or "").strip().lower()
        if not email_address or email_address != lead_email:
            return "outbound email address does not match the verified CRM address"
        email_trust = (getattr(lead, "email_trust", "UNKNOWN") or "UNKNOWN").strip().upper()
        if email_trust not in {"TRUSTED", "VERIFIED", "VALIDATED"}:
            return f"email_trust={email_trust} is not verified for cold email"
        return None
    held = nudge_blocked(lead, db)
    if held:
        return held
    consent = (getattr(lead, "consent_status", "") or "").upper()
    if consent != "EXPLICIT":
        return "consent_status=" + (consent or "UNKNOWN")
    source = (getattr(lead, "consent_source", "") or "").strip().upper()
    if source in {
        "AI_CALL_WHATSAPP_REQUEST",
        "EMAIL_REPLY_WHATSAPP_REQUEST",
        "FOUNDER_CALL",
        "AI_CALL",
    }:
        return "WhatsApp/call consent does not authorize email"

    email_address = str(getattr(email, "to_email", "") or "").strip().lower()
    lead_email = str(getattr(lead, "email", "") or "").strip().lower()
    if not email_address or email_address != lead_email:
        return "outbound email address does not match the verified CRM address"
    email_trust = (getattr(lead, "email_trust", "UNKNOWN") or "UNKNOWN").strip().upper()
    verified_email = (
        bool(getattr(lead, "email_verified", False))
        and bool(getattr(lead, "email_verified_at", None))
    ) or email_trust in {"VERIFIED", "FOUNDER_VERIFIED", "REPLIED"}
    if not verified_email:
        return "email address lacks independent verification evidence"

    from app.models.models import WorkflowEvent
    from app.services.gate1_holds import _hash_ok
    event_rows = db.query(WorkflowEvent).filter(
        WorkflowEvent.lead_id == lead_id,
        WorkflowEvent.event_type == "EMAIL_AUTHORIZATION_RECORDED",
    ).all()
    email_consent = False
    for row in event_rows:
        payload = _payload(row)
        bound_email = str(payload.get("consent_email") or "").strip().lower()
        if bound_email == email_address and _hash_ok(payload.get("evidence_sha256")):
            email_consent = True
            break
    if not email_consent:
        return "no separate, evidence-backed email consent bound to this address"
    return None


def warm_refusal(lead, db=None) -> str | None:
    if not on_allow_list(lead):
        return "lead is outside the allow-list"
    from app.services.gate1_holds import nudge_blocked
    return nudge_blocked(lead, db)
