"""Standing founder rules that no learning, brief or variant may override.

These can only REFUSE a dial. They are checked in the dial path in addition
to (never instead of) founder_call_pipeline.may_place_ai_call.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

# Founder: never dial this number, under any lead.
NEVER_DIAL_NUMBERS = frozenset({"8591977190"})  # 15 Dec 2026 (Hiten 10:53 PM IST): 7011988348 unblocked

# Founder: explicit do-not-call businesses. A rule matches when ALL name
# tokens appear in the normalised company name and, if the rule has a city,
# the lead's city matches too (or the lead has no city on record).
DO_NOT_CALL_BUSINESSES = (
    {"name": ("saltnpeppr",), "city": None, "label": "Salt'n Peppr, Faridkot"},
    {"name": ("salt", "pep"), "city": "faridkot", "label": "Salt'n Peppr, Faridkot"},
    {"name": ("spoton", "kkresidency"), "city": None,
     "label": "SPOT ON Hotel KK Residency, Muktsar"},
    {"name": ("kkresidency",), "city": "muktsar",
     "label": "SPOT ON Hotel KK Residency, Muktsar"},
)


# 4 Dec 2026 (Hiten via B-B Conversion, 1:48 PM IST): Hiten is calling these four himself TODAY
# only. No AI dial on that IST date; from 5 Dec they are no longer held by this rule.
# {lead_id: (IST date string, label)}
HELD_ON_IST_DATE = {
    2710: ("2026-12-04", "Sethi Regency"),
    2627: ("2026-12-04", "Sethi Fruits Abohar"),
    2823: ("2026-12-04", "Manga Naan Bhandar"),
    2847: ("2026-12-04", "Subhash Fast Food"),
}


def _utcnow() -> datetime:
    return datetime.utcnow()


def ist_date_hold(lead, now=None) -> str | None:
    """Reason when the lead is held for Hiten's own call on this IST date, else None."""
    held = HELD_ON_IST_DATE.get(getattr(lead, "id", None))
    if not held:
        return None
    now = now or _utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    today = (now + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    if today == held[0]:
        return "standing_rule: %s is held on %s IST (Hiten is calling this lead himself)" % (held[1], held[0])
    return None


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _norm(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def number_blocked(phone) -> bool:
    d = _digits(phone)
    return bool(d) and any(d.endswith(n) for n in NEVER_DIAL_NUMBERS)


def business_blocked(company, city=None) -> str | None:
    name = _norm(company)
    c = _norm(city)
    if not name:
        return None
    for rule in DO_NOT_CALL_BUSINESSES:
        if not all(tok in name for tok in rule["name"]):
            continue
        if rule["city"] and c and rule["city"] not in c:
            continue
        return rule["label"]
    return None


def call_blocked(lead, now=None) -> str | None:
    """Reason string if a standing rule forbids calling this lead, else None."""
    held = ist_date_hold(lead, now)
    if held:
        return held
    for field in ("phone", "whatsapp_number", "consent_phone"):
        if number_blocked(getattr(lead, field, None)):
            return f"standing_rule: number {'x' * 6}{_digits(getattr(lead, field, ''))[-4:]} is never dialled"
    label = business_blocked(getattr(lead, "company", None), getattr(lead, "city", None))
    if label:
        return f"standing_rule: {label} is on the founder do-not-call list"
    return None
