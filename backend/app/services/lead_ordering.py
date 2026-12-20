"""Shared lead ordering: ring > category > new/small businesses first.

Follows Hiten's targeting priority without duplicating ranking logic across
smart_outreach, auto_send, and ai_call_cycle. Only real recorded signals on
B2BLead are used for 'new' and 'small'.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from sqlalchemy import case, func, or_

IST_OFFSET = timedelta(hours=5, minutes=30)

_NEW_BIZ_EVIDENCE_RE = re.compile(
    r"\b(newly\s+opened|recently\s+opened|opened\s+(?:in\s+)?202[56]|"
    r"opened\s+(?:within|last)\s+(?:12\s+months?|year)|new\s+business)\b",
    re.I,
)
_CHAIN_NAME_RE = re.compile(
    r"\b(dmart|d-mart|vishal\s+mega\s*mart|metro\s+wholesale|reliance|"
    r"spencer|big\s+bazaar|more\s+megastore|starbucks|cafe\s+coffee\s+day|"
    r"barista|costa\s+coffee|haldiram|super\s*stockist)\b",
    re.I,
)
_PERSONAL_EMAIL_RE = re.compile(
    r"@(gmail\.com|yahoo\.(?:com|co\.in|in)|rediffmail\.com|hotmail\.com|outlook\.com)$",
    re.I,
)
_SMALL_BIZ_CATS = frozenset({
    "cafe", "coffee_shop", "bakery", "kirana_store", "retail_kirana",
    "grocery", "retail", "restaurant", "bistro", "dhaba",
})
_INSTITUTION_CATS = frozenset({
    "institutional_buyer", "institution", "institutions", "school", "college",
    "university", "institute", "coaching", "clinic", "hospital", "healthcare",
    "office_pantry", "corporate_office",
})
_LARGE_CATS = frozenset({
    "super_stockist", "modern_trade", "grocery_chain", "retail_chain",
    "hypermarket",
})


def radius_ring(lead) -> int:
    """Return distance ring from Abohar (0=0-5km .. 5=100+km, 6=unknown)."""
    d = getattr(lead, "distance_from_origin", None)
    if d is not None:
        if d <= 5:
            return 0
        if d <= 15:
            return 1
        if d <= 30:
            return 2
        if d <= 50:
            return 3
        if d <= 100:
            return 4
        return 5
    try:
        from app.services import territory as _terr
        terr = _terr.territory_of(lead)
        return {
            "R1_0_5": 0, "R2_5_15": 1, "R3_15_30": 2,
            "R4_30_50": 3, "R5_50_100": 4, "PUNJAB_BELT": 5, "DELHI_NCR": 5,
        }.get(terr, 6)
    except Exception:
        return 6


def distance_val(lead) -> float:
    d = getattr(lead, "distance_from_origin", None)
    return float(d) if d is not None else 999999.0


def category_day_rank(lead, now_utc: datetime | None = None) -> tuple[int, int]:
    """(0 if matches today's category_call_days.json day else 1/2, sub-rank)."""
    from app.services import cold_retry_policy as crp
    ist_day = ((now_utc or datetime.utcnow()) + IST_OFFSET).weekday()
    day, _grp = crp.category_call_day(lead)
    if day == ist_day:
        day_match = 0
    elif day is not None:
        day_match = 1
    else:
        day_match = 2
    cat = (
        getattr(lead, "searched_category", None)
        or getattr(lead, "division", None)
        or getattr(lead, "segment", None)
        or ""
    ).strip().lower()
    sub = 0 if cat else 1
    return (day_match, sub)


def new_small_rank(lead) -> tuple[int, int]:
    """Order 0: new (<12m recorded), 1: small independent, 2: small institution,
    3: unclassified/mid, 4: larger chains & big distributors.
    Uses only real recorded fields (never guesses)."""
    notes = " ".join(
        str(getattr(lead, f, None) or "")
        for f in ("qualification_notes", "coffee_buying_evidence")
    )
    reviews = getattr(lead, "maps_reviews_count", None)
    size = (getattr(lead, "company_size", None) or "").strip().lower()
    company = (getattr(lead, "company", None) or "").strip()
    email = (getattr(lead, "email", None) or "").strip()
    cat = (
        getattr(lead, "searched_category", None)
        or getattr(lead, "division", None)
        or getattr(lead, "segment", None)
        or ""
    ).strip().lower()

    rev_tie = int(reviews) if reviews is not None else 999999

    if _CHAIN_NAME_RE.search(company) or size in ("enterprise", "large") or (reviews is not None and reviews > 200) or cat in _LARGE_CATS:
        return (4, rev_tie)
    # "New" only with recorded evidence (<12 months / newly opened). Review
    # counts alone are not a recorded source (Hiten 28 Nov).
    if _NEW_BIZ_EVIDENCE_RE.search(notes):
        return (0, rev_tie)
    if (reviews is not None and 1 <= reviews <= 50) or size in ("smb", "small") or _PERSONAL_EMAIL_RE.search(email) or cat in _SMALL_BIZ_CATS:
        return (1, rev_tie)
    if cat in _INSTITUTION_CATS:
        return (2, rev_tie)
    return (3, rev_tie)


def learned_tiebreak(lead, now_utc: datetime | None = None, channel: str | None = None) -> int:
    """1 Dec 2026 (Hiten t368u, Daily Sales Learning Loop): bounded tie-break from
    data/learning/next_day_adaptation.json, applied AFTER ring > category-day >
    new/small and before distance. 0 (neutral) when the file is missing, stale,
    corrupt or LEARNING_ADAPTATION=0. Never adds/removes a lead or touches a gate.
    Rollback: /opt/purity-revenue-os/backups/learning-loop-20261201/rollback.sh"""
    try:
        from app.services import learning_adaptation as _la
        return _la.learned_rank(lead, now_utc=now_utc, channel=channel)
    except Exception:  # noqa: BLE001 - fail open to the pre-loop order
        return 0


# 16 Dec 2026 (Hiten 2:22 PM IST, replying to the 2 PM lead hunt): "If any of them
# has ... high buying coffee intent, no matter the distance, that is in the high
# priority." A lead whose lead-hunt label is intent=high (stored by
# scripts/ingest_portal_leads.py as "[<source>] intent=high | ..." at the start of
# qualification_notes) ranks ahead of every distance key: daily new-lead tier,
# ring > category > new/small order, unanswered-retry ring order. Ordering only:
# no gate (DNC / opt-out / do_not_call / wrong number / windows / caps / 7-day /
# hard blocks) is changed and no lead is added to or removed from any queue.
# Only the explicit hunt label counts; "medium-high", medium and low do not.
# Kill switch: HUNT_HIGH_INTENT_FIRST=0. Rollback:
# /opt/purity-revenue-os/backups/ta-intent-priority-20261216-1429/rollback.sh
_HUNT_INTENT_RE = re.compile(r"^\s*\[[^\]\n]{0,120}\]\s*intent\s*=\s*([a-z][a-z_-]*)", re.I)


def hunt_high_intent_first_enabled() -> bool:
    import os
    return (os.getenv("HUNT_HIGH_INTENT_FIRST", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def hunt_intent_label(lead) -> str:
    """Lead-hunt intent label ('high' / 'medium' / 'low' / ...) or '' when absent."""
    m = _HUNT_INTENT_RE.match(str(getattr(lead, "qualification_notes", None) or ""))
    return m.group(1).strip().lower() if m else ""


# 16 Dec 2026 2:36 PM IST (Hiten): "Treat medium-intent leads that sell coffee as high
# priority too, regardless of distance". Leads labelled intent=medium whose STORED
# evidence (qualification_notes lead-hunt part + coffee_buying_evidence) shows they sell
# or serve coffee rank right after intent=high and ahead of every distance key. Low and
# medium-high labels are not promoted. "Sells coffee" = a stored menu / listing / review
# mention of coffee (or cappuccino, latte, mocha, espresso, frappe, barista...); the
# hunt's own pitch wording ("fit =", "needs coffee supply", "pitch ...", "add-on",
# "shelf fit", "coffee jars for hampers") and explicit "no coffee" notes do not count.
# Ordering only; gates unchanged. Same kill switch HUNT_HIGH_INTENT_FIRST=0.
# Rollback: /opt/purity-revenue-os/backups/ta-intent-priority-medium-20261216-1441/rollback.sh
_COFFEE_WORD_RE = re.compile(
    r"coffee|cappuccino|latte|mocha|espresso|frappe|frappuccino|barista|coffy|americano|caffeine", re.I)
_URL_RE = re.compile(r"https?://\S+")
_COFFEE_NEG_RE = re.compile(r"\bno coffee\b|only serve tea|do not (use or )?sell|does not sell", re.I)
_PITCH_RE = re.compile(
    r"\bpitch|\bfit\b|\bneeds?\b|\bneeding\b|will need|add-on|shelf|hampers?|coffee use|"
    r"coffee jars|buyer|instant[- ]coffee (for|fit)", re.I)
_PITCH_CARRY_RE = re.compile(r"\b(pitch|fit|buyer|needs?)\b[^.;]{0,20}:?\s*$", re.I)
_ADDON_RE = re.compile(r"add-on", re.I)
_FIT_PHRASE_RE = re.compile(r"tea-coffee fit|cold-coffee fit|coffee fit", re.I)
_SEG_SPLIT_RE = re.compile(r"(?<=[.;:!?])\s+|\s\|\s|\n+|->|→")


def _hunt_notes_part(notes) -> str:
    """Lead-hunt portion of qualification_notes (stops before later appended '[date ...]' notes)."""
    t = str(notes or "")
    m = re.search(r"\n\s*\[", t)
    return t[:m.start()] if m else t


def stored_coffee_evidence(lead):
    """Short stored-evidence snippet showing the lead sells/serves coffee, or None."""
    text = _URL_RE.sub(" ", _hunt_notes_part(getattr(lead, "qualification_notes", None))
                       + " || " + str(getattr(lead, "coffee_buying_evidence", None) or ""))
    if _COFFEE_NEG_RE.search(text):
        return None
    prev = ""
    for seg in _SEG_SPLIT_RE.split(text):
        s = seg.strip()
        carried = bool(_PITCH_CARRY_RE.search(prev))
        prev = s
        if not s or not _COFFEE_WORD_RE.search(s):
            continue
        if carried or _ADDON_RE.search(s):
            continue
        fm = _FIT_PHRASE_RE.search(s)
        if fm and not _COFFEE_WORD_RE.search(s[:fm.start()]):
            continue
        pm = _PITCH_RE.search(s)
        if pm:
            if _COFFEE_WORD_RE.search(s[:pm.start()]):
                return s[:160]
            continue
        return s[:160]
    return None


def hunt_high_intent_rank(lead) -> int:
    """0 = lead-hunt intent=high; 1 = intent=medium with stored coffee-selling evidence
    (16 Dec 2:36 PM IST); 2 = everyone else. Lower goes first, regardless of distance."""
    try:
        if not hunt_high_intent_first_enabled():
            return 2
        label = hunt_intent_label(lead)
        if label == "high":
            return 0
        if label == "medium" and stored_coffee_evidence(lead):
            return 1
        return 2
    except Exception:  # noqa: BLE001 - never break ordering
        return 2


def ring_category_small_key(lead, now_utc: datetime | None = None, channel: str | None = None) -> tuple:
    """Canonical ring > category > new/small sort key for Python lead lists
    (then the learned tie-break, then distance)."""
    return (
        radius_ring(lead),
        category_day_rank(lead, now_utc=now_utc),
        new_small_rank(lead),
        learned_tiebreak(lead, now_utc=now_utc, channel=channel),
        distance_val(lead),
    )


def ring_category_small_order_clauses(now_utc: datetime | None = None) -> list:
    """SQLAlchemy ORDER BY clauses for ring > category > new/small."""
    from app.models.models import B2BLead
    from app.services import cold_retry_policy as crp
    from app.services.ai_call_cycle import PRIORITY_SEGMENT_CASE

    ist_day = ((now_utc or datetime.utcnow()) + IST_OFFSET).weekday()
    cfg = crp.config()
    day_cats: list[str] = []
    for grp, keys in (cfg.get("categories") or {}).items():
        if crp.group_day(grp) == ist_day:
            day_cats.extend(str(k).lower() for k in (keys or []))

    ring_case = case(
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin <= 5), 0),
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin <= 15), 1),
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin <= 30), 2),
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin <= 50), 3),
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin <= 100), 4),
        ((B2BLead.distance_from_origin.isnot(None)) & (B2BLead.distance_from_origin > 100), 5),
        else_=6,
    )
    if day_cats:
        # 2 Dec 2026 (Hiten t372u, funnel fix 3): same precedence as
        # festive_priority.category_key / cold_retry_policy.category_call_day
        # (first non-blank, non-"unknown" of searched_category > division >
        # segment), so a row re-classified out of a day (e.g. a battery shop with
        # a stale segment=horeca) no longer sorts as today's category in email.
        def _norm(col):
            low = func.lower(func.trim(func.coalesce(col, "")))
            return func.nullif(func.nullif(low, ""), "unknown")
        _key = func.coalesce(_norm(B2BLead.searched_category), _norm(B2BLead.division),
                             _norm(B2BLead.segment), "")
        day_match_case = case((_key.in_(day_cats), 0), else_=1)
    else:
        day_match_case = case((B2BLead.id.isnot(None), 1), else_=1)

    low_company = func.lower(func.coalesce(B2BLead.company, ""))
    low_email = func.lower(func.coalesce(B2BLead.email, ""))
    low_cat = func.lower(func.coalesce(
        func.nullif(B2BLead.searched_category, ""),
        func.nullif(B2BLead.division, ""),
        B2BLead.segment,
        "",
    ))
    new_small_case = case(
        (or_(
            low_company.like("%dmart%"),
            low_company.like("%vishal mega%"),
            low_company.like("%metro wholesale%"),
            low_company.like("%reliance%"),
            low_cat.in_(list(_LARGE_CATS)),
            (B2BLead.maps_reviews_count.isnot(None) & (B2BLead.maps_reviews_count > 200)),
        ), 4),
        (or_(
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%newly opened%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%recently opened%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%new business%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%opened in 2025%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%opened in 2026%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%opened last year%"),
            func.lower(func.coalesce(B2BLead.qualification_notes, "")).like("%opened within 12%"),
        ), 0),
        (or_(
            (B2BLead.maps_reviews_count.isnot(None) & (B2BLead.maps_reviews_count <= 50)),
            low_email.like("%@gmail.com"),
            low_email.like("%@yahoo.%"),
            low_cat.in_(list(_SMALL_BIZ_CATS)),
        ), 1),
        (low_cat.in_(list(_INSTITUTION_CATS)), 2),
        else_=3,
    )

    clauses = [
        ring_case.asc(),
        day_match_case.asc(),
        PRIORITY_SEGMENT_CASE.asc(),
        new_small_case.asc(),
    ]
    # 1 Dec 2026 (Hiten t368u): learned tie-break (buyer type / city / lead source
    # weights from next_day_adaptation.json) AFTER Hiten's priority keys. Omitted
    # entirely when neutral, so the ORDER BY is byte-identical to before.
    try:
        from app.services import learning_adaptation as _la
        _learned = _la.sql_learned_rank_clause(now_utc=now_utc)
    except Exception:  # noqa: BLE001
        _learned = None
    if _learned is not None:
        clauses.append(_learned)
    clauses += [
        B2BLead.maps_reviews_count.asc().nullslast(),
        B2BLead.distance_from_origin.asc().nullslast(),
    ]
    return clauses
