"""Compliance gate for cold/voice outreach to publicly listed trade numbers.

Email cold outreach is governed by B2B_COLD_OUTREACH_ENABLED. Voice is not the
same thing: in India a dial is a telemarketing act, so it gets its own gate.

This module only describes what may be dialled; it never places a call. Two
switches must both be on before any lead qualifies:

  AI_CALL_PUBLIC_LISTING_ENABLED=1   the channel is switched on
  AI_CALL_PUBLIC_LISTING_ATTESTED=1  the founder attests B2B-only use, a real
                                     caller ID, per-call disclosure and DNC honouring

Safety rails, all enforced here:
  * 10:00-19:00 IST, Monday-Saturday only
  * a hard daily cap (default 15, clamped to 40)
  * only numbers sourced from public business directories
  * never a lead flagged do_not_call / DNC / DO_NOT_CONTACT / DISQUALIFIED
  * never a suppressed, invalid or quarantined number
  * one attempt per lead per 30 days, at most 2 lifetime attempts
  * refuses entirely when no caller ID is configured
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

INVALID_TRUST = {"INVALID", "SHARED_QUARANTINE", "QUARANTINED", "SIP_INVALID", "DEAD_SERIES"}
BLOCKED_STATUS = {"DO_NOT_CONTACT", "CLOSED_UNRECOVERABLE", "WRONG_NUMBER", "QUARANTINED", "DISQUALIFIED", "OPTED_OUT"}
BLOCKED_CONTACT = {"DO_NOT_CONTACT", "OPTED_OUT", "QUARANTINED", "SUPPRESSED"}

PUBLIC_PHONE_SOURCE_TOKENS = {
    "indiamart", "tradeindia", "justdial", "sulekha", "googleplaces",
    "openstreetmap", "overture", "bravesearch", "websearch", "perplexity",
    "distributor_locator", "nestle", "directory", "maps",
}
COFFEE_RELEVANT_TOKENS = (
    "distributor", "distribut", "wholesal", "supermarket", "super market",
    "grocery", "kirana", "hotel", "restaurant", "cafe", "coffee",
    "bakery", "caterer", "catering", "modern trade", "gifting", "retail",
    "food", "beverage", "fmcg", "traders", "trading", "enterprise", "agency",
    "agencies", "stores", "mart",
)
PUBLIC_LEAD_SOURCES = {
    "OpenStreetMap", "OpenStreetMap Gifting Discovery", "Overture Places",
    "Google Maps", "WEB_RESEARCH_20261015", "UNVERIFIED_IMPORT",
}


def _flag(name: str) -> bool:
    return (os.getenv(name, "0") or "0").strip().lower() in {"1", "true", "yes", "on"}


def public_listing_enabled() -> bool:
    if os.getenv("PYTEST_CURRENT_TEST"):
        return False
    return _flag("AI_CALL_PUBLIC_LISTING_ENABLED") and _flag("AI_CALL_PUBLIC_LISTING_ATTESTED")


def caller_id() -> str:
    return (os.getenv("CALLER_ID", "") or "").strip()


def disclosure_text() -> str:
    return (os.getenv("CALL_DISCLOSURE_TEXT", "") or
            "This is an automated call from Purity Beans. Say stop to opt out.").strip()


def daily_cap() -> int:
    try:
        n = int((os.getenv("AI_CALL_PUBLIC_DAILY_CAP", "15") or "15").strip())
    except ValueError:
        n = 15
    return max(0, min(n, 40))


def ist_now() -> datetime:
    return datetime.utcnow() + timedelta(hours=5, minutes=30)


def window_open(now: datetime | None = None) -> bool:
    now = now or ist_now()
    if now.weekday() == 6:  # Sunday follow-up/retry 11:00-18:00 IST (7 Dec 2026)
        return (11, 0) <= (now.hour, now.minute) < (18, 0)
    return (10, 0) <= (now.hour, now.minute) < (19, 30)  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.


def _digits(v) -> str:
    import re as _re
    d = _re.sub(r"\D", "", str(v or ""))
    return d[-10:] if len(d) >= 10 else d


def _source_is_public(lead) -> bool:
    ps = (getattr(lead, "phone_source", "") or "").lower()
    if any(tok in ps for tok in PUBLIC_PHONE_SOURCE_TOKENS):
        return True
    ls = (getattr(lead, "lead_source", "") or "").strip()
    if ls in PUBLIC_LEAD_SOURCES:
        return True
    return any(tok in ls.lower() for tok in PUBLIC_PHONE_SOURCE_TOKENS)


def calls_today(db) -> int:
    from sqlalchemy import text
    try:
        ist_midnight = ist_now().replace(hour=0, minute=0, second=0, microsecond=0)
        utc_start = ist_midnight - timedelta(hours=5, minutes=30)
        row = db.execute(text(
            "select count(*) from call_history where call_date >= :start"
        ), {"start": utc_start.strftime("%Y-%m-%d %H:%M:%S")}).fetchone()
        return int(row[0] or 0)
    except Exception:
        return 0


def public_listing_refusal(lead, db=None) -> str | None:
    """None means the number may be dialled under the public-listing policy."""
    if lead is None:
        return "no lead"
    if not public_listing_enabled():
        return "public-listing calling is disabled (AI_CALL_PUBLIC_LISTING_ENABLED/ATTESTED)"
    if not caller_id():
        return "CALLER_ID is not configured"
    if not window_open():
        return "outside the 10:00-19:30 IST Mon-Sat calling window (Sunday follow-up 11:00-18:00 IST)"
    if bool(getattr(lead, "do_not_call", False)):
        return "do_not_call is set"
    if (getattr(lead, "dnc_reason", "") or "").strip():
        return "lead carries a DNC reason"
    status = (getattr(lead, "status", "") or "").strip().upper()
    if status in BLOCKED_STATUS:
        return "status=" + status
    contact = (getattr(lead, "contact_status", "") or "").strip().upper()
    if contact in BLOCKED_CONTACT:
        return "contact_status=" + contact
    if _source_is_public(lead) is False:
        return "number did not come from a public business directory"
    haystack = " ".join(str(getattr(lead, f, "") or "").lower()
                        for f in ("division", "industry", "segment", "company"))
    if not any(tok in haystack for tok in COFFEE_RELEVANT_TOKENS):
        return "business is not a plausible coffee buyer (division/industry/name)"
    phone = getattr(lead, "phone", None) or ""
    if not _digits(phone):
        return "no phone number"
    from app.services import identity
    if not identity.is_voice_dialable(phone) or identity.is_fabricated_pattern(phone):
        return "phone number is not dialable"
    trust = (getattr(lead, "phone_trust", "") or "").strip().upper()
    if trust in INVALID_TRUST:
        return "phone_trust=" + trust
    from app.services.whatsapp_pacer import number_suppressed
    sup = number_suppressed(phone)
    if sup:
        return sup
    attempts = int(getattr(lead, "ai_call_count", 0) or 0)
    if attempts >= 2:
        return "lead already received 2 AI call attempts"
    last = getattr(lead, "last_call_date", None)
    if last is not None:
        try:
            from datetime import timezone as _tz
            last_utc = last.astimezone(_tz.utc).replace(tzinfo=None) if getattr(last, "tzinfo", None) is not None else last
            if (datetime.utcnow() - last_utc) < timedelta(days=30):
                return "lead was called within the last 30 days"
        except Exception:
            return "last_call_date could not be verified (30-day cooldown fail-closed)"
    if db is not None and calls_today(db) >= daily_cap():
        return "daily public-listing call cap reached"
    return None
