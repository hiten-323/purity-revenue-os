"""Gatekeeper alternate-contact capture (Hiten via B-B Conversion t821u, 3 Dec 2026).

When a receptionist / staff member refers the AI call to the GM, owner or purchase
head, the voice agent asks for that person's direct or an alternate / WhatsApp number.
This module turns what was said into a stored contact:

  * the agent's explicit ``alt_contact_number`` wins; otherwise the lead's own turns in
    the transcript/summary are scanned, but only when the call shows a referral cue
    (GM / owner / manager / purchase head / "alternate number" ...);
  * Indian 10-digit mobiles (plain, +91, 0-prefixed, spaced or dashed, Devanagari and
    Gurmukhi digits) and 10-digit STD landlines are accepted;
  * Purity Beans' own numbers (...8495, ...3323), the forbidden test number and the
    lead's own numbers are never stored; duplicates are skipped by last-10 digits;
  * it is saved in lead_phone_numbers (label 'GM / Alternate contact', source
    'call_gatekeeper_alt', status STANDBY - the normal gated rotation decides if it is
    ever dialled), noted on the lead and logged as a WorkflowEvent.

It NEVER writes consent_*, whatsapp_number or do_not_call, never creates
WHATSAPP_OPT_IN, and skips DNC / opted-out leads and numbers on the block list.
Kill switch: AI_CALL_GATEKEEPER_ALT=0.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

LABEL = "GM / Alternate contact"
SOURCE = "call_gatekeeper_alt"
OWN_SUFFIXES = ("8495", "3323")          # Purity Beans' own numbers
FORBIDDEN = "8591977190"                  # never stored, never dialled
FORBIDDEN_ALL = frozenset({FORBIDDEN})  # 15 Dec 2026 (Hiten 10:53 PM IST): 7011988348 unblocked everywhere; only 8591977190 stays hard-blocked
SKIP_OUTCOMES = {"OPT_OUT", "WRONG_NUMBER", "INVALID_NUMBER"}

_DIGITS = str.maketrans("०१२३४५६७८९੦੧੨੩੪੫੬੭੮੯", "01234567890123456789")

_CUE_RE = re.compile(
    r"(\bgm\b|general\s*manager|\bowner\b|\bmanager\b|\bmanagement\b|purchase|purchasing|procure|"
    r"decision|direct\s*(number|no\b|line)|alternate|alternative|other\s*number|another\s*number|"
    r"\bmalik\b|\bsethji?\b|\bsahab\b|"
    r"मालिक|सेठ|जीएम|जी\.?\s*एम|मैनेजर|पर्चेज|खरीद|दूसरा\s*नंबर|दूसरे\s*नंबर|डायरेक्ट|"
    r"ਮਾਲਕ|ਮੈਨੇਜਰ|ਜੀਐਮ|ਪਰਚੇਜ਼|ਦੂਜਾ\s*ਨੰਬਰ|ਡਾਇਰੈਕਟ)", re.I)

_NUM_RE = re.compile(r"(?<!\d)(?:\+?\s*91[\s\-.]*|0)?((?:\d[\s\-.]?){9}\d)(?!\d)")


def enabled() -> bool:
    return (os.getenv("AI_CALL_GATEKEEPER_ALT", "1") or "1").strip() != "0"


def _ten(raw: str) -> str:
    d = re.sub(r"\D", "", str(raw or "").translate(_DIGITS))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    return d.lstrip("0") if len(d) == 11 and d.startswith("0") else d


def excluded_reason(ten: str) -> str:
    if (ten or "")[-10:] in FORBIDDEN_ALL:
        return "forbidden number"
    if any(ten.endswith(s) for s in OWN_SUFFIXES):
        return "Purity Beans' own number"
    return ""


def _valid_shape(ten: str) -> bool:
    if len(ten) != 10 or not ten.isdigit():
        return False
    return ten[0] in "6789" or ten[0] in "12345"   # mobile, or STD landline (leading 0 stripped)


def extract_numbers(text: str) -> list[str]:
    """Distinct valid 10-digit Indian numbers in order of appearance, own/forbidden removed."""
    t = str(text or "").translate(_DIGITS)
    out: list[str] = []
    for m in _NUM_RE.finditer(t):
        whole = m.group(0).lstrip()
        ten = re.sub(r"\D", "", m.group(1))
        if ten[0] in "12345" and not whole.startswith("0"):
            continue                              # a landline needs its STD 0
        if not _valid_shape(ten) or excluded_reason(ten):
            continue
        if ten not in out:
            out.append(ten)
    return out


def _user_text(transcript: str) -> str:
    """Only the lead's own words (role-prefixed transcripts); whole text when unprefixed."""
    lines = str(transcript or "").splitlines()
    if not any(re.match(r"\s*(user|lead|customer|caller|assistant|agent)\s*:", l, re.I) for l in lines):
        return str(transcript or "")
    out, mine = [], False
    for l in lines:
        m = re.match(r"\s*(user|lead|customer|caller|assistant|agent)\s*:(.*)", l, re.I)
        if m:
            mine = m.group(1).lower() in ("user", "lead", "customer", "caller")
            if mine:
                out.append(m.group(2))
        elif mine:
            out.append(l)
    return "\n".join(out)


def _turns_text(turns) -> str:
    return "\n".join(f"{t.get('role')}: {t.get('text') or ''}" for t in (turns or [])
                     if isinstance(t, dict) and str(t.get("role")) in ("user", "assistant"))


def find_alt_number(*, explicit: str = "", transcript: str = "", summary: str = "", turns=None) -> tuple[str, str]:
    """-> (ten_digit_number, how) or ("", reason)."""
    if (explicit or "").strip():
        nums = extract_numbers(explicit)
        if nums:
            return nums[-1], "given to the agent on the call"
    text = transcript or _turns_text(turns)
    cue = _CUE_RE.search(f"{text}\n{summary or ''}")
    if not cue:
        return "", "no GM/owner referral cue on the call"
    mine = extract_numbers(_user_text(text))
    if mine:
        return mine[-1], "number said by the lead in the transcript"
    sm = extract_numbers(summary or "") if _CUE_RE.search(summary or "") else []
    if sm:
        return sm[-1], "number noted in the call summary"
    return "", "no valid number said"


def _mask(ten: str) -> str:
    return "XXXXXX" + ten[-4:]


def _existing_tens(db, lead) -> set[str]:
    from sqlalchemy import text
    have = {_ten(getattr(lead, "phone", "")), _ten(getattr(lead, "whatsapp_number", ""))}
    try:
        for (p,) in db.execute(text("select phone from lead_phone_numbers where lead_id=:l"), {"l": lead.id}).fetchall():
            have.add(_ten(p))
    except Exception:  # noqa: BLE001
        pass
    have.discard("")
    return have


def store_alt_contact(db, lead, ten: str, *, name: str = "", window: str = "", call_ref: str = "",
                      how: str = "", now: datetime | None = None) -> dict:
    """Save the contact. Returns {stored, reason, ...}. Never touches consent or DNC."""
    from sqlalchemy import text
    from app.models.models import WorkflowEvent
    from app.services import cold_retry_policy as P
    from app.services import whatsapp_pacer

    why = excluded_reason(ten)
    if why:
        return {"stored": False, "reason": why}
    if getattr(lead, "do_not_call", False):
        return {"stored": False, "reason": "lead is do-not-call"}
    blocked = whatsapp_pacer.number_suppressed(ten)
    if blocked:
        return {"stored": False, "reason": f"number is {blocked}"}
    if ten in _existing_tens(db, lead):
        return {"stored": False, "reason": "already on record for this lead", "number": _mask(ten)}

    now = now or datetime.utcnow()
    P.ensure_tables(db)
    rows = P.numbers(db, lead.id)
    pos = (max([r[2] or 0 for r in rows]) + 1) if rows else 1
    name = (name or "").strip()[:80]
    window = (window or "").strip()[:80]
    note = "; ".join(x for x in (f"call {call_ref}" if call_ref else "", f"contact: {name}" if name else "",
                                 f"best time: {window}" if window else "", how) if x)[:240]
    P.add_number(db, lead.id, ten, position=pos, label=LABEL, source=SOURCE, status="STANDBY", note=note)
    ist = (now + timedelta(hours=5, minutes=30)).strftime("%d %b %Y %H:%M IST")
    line = (f"[{ist}] Gatekeeper referral: GM/decision-maker alternate contact +91{ten}"
            f"{' (' + name + ')' if name else ''}{', best time ' + window if window else ''}"
            " - contact only, not WhatsApp consent.")
    cur = getattr(lead, "qualification_notes", None) or ""
    if ten not in cur:
        lead.qualification_notes = (cur + ("\n" if cur else "") + line)[-4000:]
    db.add(WorkflowEvent(lead_id=lead.id, event_type="GATEKEEPER_ALT_CONTACT_SAVED", actor="ai_voice_agent",
                         channel="call",
                         payload={"number": _mask(ten), "label": LABEL, "source": SOURCE, "name": name,
                                  "best_time": window, "call_ref": call_ref, "how": how,
                                  "consent": "NOT granted - contact only"},
                         occurred_at=now))
    return {"stored": True, "number": _mask(ten), "position": pos}


def capture_from_outcome(db, lead, body) -> dict:
    """Hook used by POST /ai-call-outcome after the outcome is recorded (never raises into it)."""
    if not enabled():
        return {"stored": False, "reason": "disabled"}
    if (getattr(body, "outcome", "") or "").strip().upper() in SKIP_OUTCOMES:
        return {"stored": False, "reason": "outcome excludes contact capture"}
    ten, how = find_alt_number(explicit=getattr(body, "alt_contact_number", "") or "",
                               transcript=getattr(body, "transcript", "") or "",
                               summary=getattr(body, "summary", "") or "",
                               turns=getattr(body, "turns", None))
    if not ten:
        return {"stored": False, "reason": how}
    try:
        with db.begin_nested():
            res = store_alt_contact(db, lead, ten, name=getattr(body, "alt_contact_name", "") or "",
                                    window=getattr(body, "callback_window", "") or "",
                                    call_ref=getattr(body, "call_ref", "") or "", how=how)
    except Exception as e:  # noqa: BLE001
        log.warning("gatekeeper alt-contact not stored lead=%s: %s", getattr(lead, "id", None), e)
        return {"stored": False, "reason": "error"}
    log.info("gatekeeper alt-contact lead=%s %s", getattr(lead, "id", None), res)
    return res
