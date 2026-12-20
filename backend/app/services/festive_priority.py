"""Festive outreach priority (mid-Oct through mid-Nov 2026).

Category-first, then city density / fit. Used by BOTH channels independently:
  - AI call cycle (category_focus_rank & festive_rank in the merge; PRIORITY_SEGMENT_CASE
    mirrors it for SQL-side ordering)
  - Email sequence due_now ranking

Fast-cash festive encashment order:
  1 Gifting & Hampers (curators, corporate festive gifting, aesthetic glass jars)
    & Distributors / Wholesalers / Stockists / Cash & Carry (20% trade + 5% cash (25% total on MRP) on jars, no commission)
  2 Supermarkets / Supermarts / Hypermarkets / Modern Trade
  3 Banquets & Caterers (wedding & festive party season)
  4 Hotels & Hospitality
  5 Corporates / Pantry
  6 Cafes / Restaurants
  7 Kirana / General Retail
  9 Everything else

Hybrid Daily Category Focus:
  Mon: Distributors & Wholesalers
  Tue: Retail Chains & Supermarkets
  Wed: Gifting & Festive Hampers
  Thu: HORECA (Hotels, Banquets, Caterers)
  Fri: Exporters & Institutional Buyers
  Sat: Corporate Pantries & General Retail
  Sun: Closed (no calls)

Override:
  Set CATEGORY_FOCUS=gifting (or distributor, retail_chains, horeca, exports_institutional)
  Set CATEGORY_FOCUS=auto for automatic day-of-week rotation (default)
  Set CATEGORY_FOCUS=off for pure festive tier ranking without single-category boost.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Lower = higher priority.
FESTIVE_CATEGORY_RANK: dict[str, int] = {
    # 1 Institutions & Small New Businesses (27 Nov 2026, Hiten founder pivot: higher conversion, direct DMs, fast cash)
    "institutional_buyer": 1, "education": 1, "college": 1, "school": 1, "university": 1,
    "institute": 1, "academy": 1, "coaching": 1, "hospital": 1, "clinic": 1, "healthcare": 1,
    "diagnostic": 1, "facility_management": 1, "office_pantry": 1,
    "cafe": 1, "bakery": 1, "coffee_shop": 1, "restaurant": 1, "bistro": 1, "dhaba": 1,
    "corporate_office": 1,
    # 2 Gifting & Hampers
    "corporate_gifting": 2, "gifting": 2, "hamper": 2, "festive_gifting": 2, "corporate": 2,
    # 3 Banquets, Caterers & Hotels
    "caterer": 3, "catering": 3, "catering_contractor": 3, "event_catering": 3, "banquet": 3, "banquet_hall": 3,
    "hotel": 3, "resort": 3, "guest_house": 3, "hotel_canteen": 3, "horeca": 3,
    # 4 Distributors & Wholesalers
    "distributor": 4, "wholesaler": 4, "wholesale": 4, "stockist": 4, "super_stockist": 4,
    "wholesaler_agglo": 4, "cash_and_carry": 4,
    # 5 Supermarkets & Modern Trade
    "supermarket": 5, "supermart": 5, "hypermarket": 5, "modern_trade": 5,
    "grocery_chain": 5, "retail_chain": 5,
    # 6 Kirana / General Retail
    "retail_kirana": 6, "kirana_store": 6, "grocery": 6, "retail": 6,
}

FESTIVE_DEFAULT_RANK = 9

# Daily Category Focus Mapping (Mon=0 to Sat=5, Asia/Kolkata):
DAY_OF_WEEK_CATEGORY: dict[int, str] = {
    0: "distributor",          # Monday: distributors
    1: "retail_chains",        # Tuesday: supermarkets and kirana chains
    2: "horeca",               # Wednesday: HoReCa and caterers
    3: "gifting",              # Thursday: offices and corporate gifting
    4: "exports_institutional",# Friday: export importers
    5: "saturday_focus",       # Saturday: institutions/schools/clinics/bakeries/offices & warm follow-ups
}

# 2 Dec 2026 (Hiten t372u, funnel fix 3): the auto focus follows
# config/category_call_days.json (the same file the calling day-gate uses), so
# calling, email and focus boosts cannot drift. Group -> focus-category name:
_CALL_DAYS_GROUP_TO_FOCUS = {
    "distributor": "distributor", "retail_chains": "retail_chains", "horeca": "horeca",
    "offices_gifting": "gifting", "exports": "exports_institutional",
    "saturday_focus": "saturday_focus",
}


def _call_days_focus_for_weekday(weekday: int) -> str | None:
    """Focus category for an IST weekday from category_call_days.json, or None."""
    try:
        from app.services import cold_retry_policy as _crp
        for grp in (_crp.config().get("days") or {}):
            if _crp.group_day(grp) == weekday:
                return _CALL_DAYS_GROUP_TO_FOCUS.get(grp)
    except Exception:  # noqa: BLE001 - fall back to the static map
        return None
    return None


def _call_days_keys(group: str) -> set[str]:
    try:
        from app.services import cold_retry_policy as _crp
        return {str(k).strip().lower() for k in ((_crp.config().get("categories") or {}).get(group) or [])}
    except Exception:  # noqa: BLE001
        return set()

CATEGORY_KEYWORDS: dict[str, set[str]] = {
    "institutions": {
        "institutional_buyer", "education", "college", "school", "university",
        "institute", "academy", "coaching", "hospital", "clinic", "healthcare",
        "facility_management", "office_pantry"
    },
    "small_business": {
        "cafe", "bakery", "coffee_shop", "restaurant", "bistro", "dhaba",
        "corporate_office"
    },
    "gifting": {
        "corporate_gifting", "gifting", "hamper", "festive_gifting", "gift",
        "corporate_office", "corporate", "office_pantry"
    },
    "distributor": {
        "distributor", "wholesaler", "wholesale", "stockist", "super_stockist",
        "cash_and_carry", "wholesaler_agglo"
    },
    "retail_chains": {
        "supermarket", "supermart", "hypermarket", "modern_trade", "grocery_chain", "retail_chain",
        "retail_kirana", "kirana_store", "grocery", "retail"
    },
    "horeca": {
        "hotel", "resort", "guest_house", "hotel_canteen", "caterer", "catering",
        "catering_contractor", "event_catering", "banquet", "banquet_hall",
        "cafe", "restaurant", "horeca", "dhaba"
    },
    "exports_institutional": {
        "export", "exporter", "exporters", "institutional_buyer", "facility_management", "manufacturing"
    },
    "other_corporate": {
        "corporate_office", "corporate", "office_pantry", "retail_kirana",
        "kirana_store", "grocery", "retail", "general", "other"
    },
    # 2 Dec 2026: Saturday group of category_call_days.json (merged with the
    # live config keys in is_category_match).
    "saturday_focus": {
        "institutional_buyer", "institution", "institutions", "school", "college",
        "university", "institute", "coaching", "clinic", "hospital", "healthcare",
        "bakery", "corporate_office", "office_pantry", "warm_followup"
    },
}

GIFTING_NAME_RE = re.compile(
    r"\b(gifts?|gifting|hampers?|festive\s*gifts?|gift\s*gallery|gift\s*palace|gift\s*house|gift\s*centre)\b", re.I)
WHOLESALE_NAME_RE = re.compile(
    r"\b(wholesale|wholesalers?|super\s*stockists?|stockists?|distributors?|"
    r"distribution|cash\s*(?:&|and|n)\s*carry)\b", re.I)
SUPERMARKET_NAME_RE = re.compile(
    r"\b(super\s*markets?|hyper\s*markets?|super\s*marts?|mega\s*marts?|marts?)\b", re.I)


def category_key(lead) -> str:
    for attr in ("searched_category", "division", "segment"):
        v = (getattr(lead, attr, None) or "").strip().lower()
        if v and v != "unknown":
            return v
    return ""


def name_rank(name: str | None) -> int | None:
    n = name or ""
    if GIFTING_NAME_RE.search(n):
        return 1
    if WHOLESALE_NAME_RE.search(n):
        return 1
    if SUPERMARKET_NAME_RE.search(n):
        return 2
    return None


def festive_rank(lead_or_key) -> int:
    if isinstance(lead_or_key, str):
        return FESTIVE_CATEGORY_RANK.get(lead_or_key.strip().lower(), FESTIVE_DEFAULT_RANK)
    key = category_key(lead_or_key)
    rank = FESTIVE_CATEGORY_RANK.get(key, FESTIVE_DEFAULT_RANK)
    if rank >= 5 or key == "":
        nr = name_rank(getattr(lead_or_key, "company", None))
        if nr is not None:
            return nr
    return rank


def active_focus_category(now=None) -> str:
    """Return the active focus category:
    1. Reads environment variable CATEGORY_FOCUS (e.g. 'gifting', 'distributor', 'horeca', 'retail_chains', 'exports_institutional').
    2. If 'auto' (default), maps the current IST day of week through config/category_call_days.json
       (Monday=distributor, Tuesday=retail_chains, Wednesday=horeca, Thursday=gifting,
       Friday=exports_institutional, Saturday=saturday_focus; static DAY_OF_WEEK_CATEGORY fallback).
    3. If 'none' or 'off', returns empty string (no daily single-category boost; standard festive order applies).
    """
    cfg = (os.getenv("CATEGORY_FOCUS", "auto") or "auto").strip().lower()
    if cfg in ("none", "off", "0", "all"):
        return ""
    if cfg in CATEGORY_KEYWORDS:
        return cfg
    if cfg == "exports":
        return "exports_institutional"
    if cfg in ("supermarket", "supermarkets", "retail"):
        return "retail_chains"
    if cfg in ("wholesaler", "wholesalers", "distributors"):
        return "distributor"
    if cfg == "auto":
        ist_now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata"))
        weekday = ist_now.weekday()
        return _call_days_focus_for_weekday(weekday) or DAY_OF_WEEK_CATEGORY.get(weekday, "distributor")
    return ""


def is_category_match(lead, category_name: str) -> bool:
    """Check if lead belongs to the target category."""
    if not category_name:
        return False
    kw_set = set(CATEGORY_KEYWORDS.get(category_name, set()))
    # keep in step with category_call_days.json (e.g. cafe moved to horeca 2 Dec)
    _grp = {v: k for k, v in _CALL_DAYS_GROUP_TO_FOCUS.items()}.get(category_name)
    if _grp:
        kw_set |= _call_days_keys(_grp)
    key = category_key(lead)
    if key in kw_set:
        return True
    cname = getattr(lead, "company", "") or ""
    if category_name == "gifting" and GIFTING_NAME_RE.search(cname):
        return True
    if category_name == "distributor" and WHOLESALE_NAME_RE.search(cname):
        return True
    if category_name == "retail_chains" and SUPERMARKET_NAME_RE.search(cname):
        return True
    if category_name == "exports_institutional" and re.search(r"\b(exports?|exporters?|import)\b", cname, re.I):
        return True
    return False


def category_focus_rank(lead) -> int:
    """0 = matches today's focus category (highest priority for today's conversions);
    1 = does not match (dialed after today's focus leads)."""
    target = active_focus_category()
    if target and is_category_match(lead, target):
        return 0
    return 1


_COFFEE_FIT_RE = re.compile(r"\[INSTANT_COFFEE_FIT [^\]]*\]\s*(CONFIRMED|LIKELY|UNLIKELY)")
COFFEE_FIT_ORDER: dict[str, int] = {"CONFIRMED": 0, "LIKELY": 1, "UNLIKELY": 2}


def coffee_fit_rank(lead) -> int:
    """0 = CONFIRMED, 1 = LIKELY / not assessed, 2 = UNLIKELY."""
    for attr in ("coffee_buying_evidence", "qualification_notes"):
        hits = _COFFEE_FIT_RE.findall(getattr(lead, attr, None) or "")
        if hits:
            return COFFEE_FIT_ORDER.get(hits[-1], 1)
    return 1


def coffee_fit_tier(lead) -> str:
    """14 Oct fit gate: CONFIRMED / LIKELY (assessed) / UNASSESSED / UNLIKELY."""
    for attr in ("coffee_buying_evidence", "qualification_notes"):
        hits = _COFFEE_FIT_RE.findall(getattr(lead, attr, None) or "")
        if hits:
            return hits[-1]
    return "UNASSESSED"


def fit_gate_rank(lead) -> int:
    """Primary AI-call queue key when AI_CALL_FIT_GATE=1 (default):
    0 = CONFIRMED/LIKELY, 1 = not assessed, 2 = UNLIKELY. Nothing is
    removed - lower tiers are dialled only after the higher ones."""
    if os.getenv("AI_CALL_FIT_GATE", "1").strip() == "0":
        return 0
    t = coffee_fit_tier(lead)
    return 0 if t in ("CONFIRMED", "LIKELY") else (2 if t == "UNLIKELY" else 1)


def festive_label(rank: int) -> str:
    return {
        1: "gifting_distributors_wholesalers",
        2: "supermarkets_modern_trade",
        3: "banquets_caterers",
        4: "hotels",
        5: "corporates_pantry",
        6: "cafes_restaurants",
        7: "kirana",
    }.get(rank, "other")
