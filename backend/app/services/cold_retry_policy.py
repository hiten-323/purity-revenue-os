"""Category-day cold-call retry policy (Hiten, 23 Nov 2026, IST).

Hiten's words (relayed via HoReCa -> B-B OUTREACH, and directly at 5:10 PM):
  5:02 PM "bot will retry to the cold gate. Daily, more in morning, one in
          afternoon, one in evening. Untill, it has a definitive answer.
          Unless a lead has asked to call on a specific date or time."
  5:05 PM "3 a day: 1 morning, 1 afternoon, 1 evening" /
          "after 7 days mark unreachable this no. and enrich to find another
          mail or phone"
  5:06 PM "Update this logic in the entire server for every category."
  5:10 PM "Rule must be if a lead is in particular category Their turn comes
          for that day. So outreach will. Call on that day only. Three times."

What this module decides (for UNREACHED cold leads only - never called yet,
or at AI_NO_ANSWER with no definitive answer):
  * a lead is dialled ONLY on its category's rotation day (IST weekday):
      Mon distributors | Tue supermarkets & kirana chains | Wed HoReCa &
      caterers | Thu offices & corporate gifting | Fri export importers |
      Sat distributors & wholesalers (2nd weekly day) | Sun follow-up/retry only 11:00-18:00;
      Wed also cafés & bakeries; Thu also institutions (schools, colleges, hospitals);
  * on that day: at most 3 attempts, one per slot - morning 09:30-12:30,
    afternoon 12:30-15:30, evening 15:30-19:00;
  * a lead whose category does not map to a day is HELD (never dialled by
    this path) and listed, so Hiten can assign it - nothing is guessed;
  * a definitive answer (interested/opt-in, not interested, DNC, opt-out,
    wrong number) stops retries;
  * a callback the lead asked for is dialled at its time (CALLBACK_OVERRIDES_CATEGORY_DAY, default on) - (handled by the
    existing explicit-callback path, which this module never blocks);
  * per number: after unreachable_after() (default 2, Hiten 5:31 PM) category days
    with no answer, the number is marked UNREACHABLE and the lead moves to
    its next stored number (lead_phone_numbers); with none left the lead is
    flagged needs_enrichment (lead_retry_state) and retries stop.

It REPLACES the 168 h retry cooldown, the "different calendar day" rule and
the 3-in-30-days cap for unreached leads only. Everyone else keeps them.
It only ever REFUSES or re-orders; DNC, opt-out, quarantine, founder-owned,
supplier, business-hours, in-flight and every other gate are unchanged.

Kill switches (no code change): AI_CALL_COLD_RETRY_POLICY=0 restores the old
retry rules; AI_CALL_DAY_GATE_FIRST_DIALS=0 lets never-called leads be
dialled on any day again (retries stay day-gated). Category -> day overrides
live in config/category_call_days.json.
Rollback: /opt/purity-revenue-os/backups/coldretry-20261123-*/rollback.sh

2 Dec 2026 12:43 PM IST (Hiten t378u "they should till we have a [definite]
ans.") - TIME-OF-DAY RETRY ROTATION for strictly-unanswered cold leads (every
dial that rang ended NO_ANSWER / BUSY / VOICEMAIL / RING_TIMEOUT ..., never a
conversation or a definite answer). See tod_governs() / tod_refusal():
  * buckets (IST, Mon-Sat): morning 09:30-12:30, afternoon 12:30-16:00,
    evening 16:00-19:00;
  * a retry must be in a DIFFERENT bucket than the previous attempt and in one
    of the lead's least-tried buckets (untried buckets first);
  * max 2 attempts per lead per IST day, >= 45 min apart here (the existing
    180-min cold gap in founder_call_pipeline.daily_attempt_refusal still
    applies and is unchanged), max 6 unanswered attempts per number (since the
    number became active / 23 Nov) - then the number is UNREACHABLE -> next
    stored number -> needs_enrichment (maintain());
  * retries may run on any Mon-Sat calling day ("tod_retry_days":
    "calling_days", default) or only on the category day ("category_day");
  * for these leads the 6-unanswered cap replaces the rolling 3-in-30 cooling
    (which counted unanswered rings too); any lead with an answered / hung-up /
    definite outcome on record keeps every old rule incl. 3-in-30.
DNC, opt-out, quarantine, founder-owned, explicit callbacks, warm follow-ups,
held categories and every other gate are unchanged.
Kill switch: AI_CALL_TOD_RETRY_ROTATION=0 restores the exact previous rules.
Rollback: /opt/purity-revenue-os/backups/tod-retry-20261202/rollback.sh
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, time, timedelta

POLICY_ENV = "AI_CALL_COLD_RETRY_POLICY"
FIRST_DIAL_GATE_ENV = "AI_CALL_DAY_GATE_FIRST_DIALS"

# Hiten 5:31 PM IST: "Mark a number unreachable after 2 category days with no answer"
# (replaces the 5:05 PM "after 7 days"). Only the lead's category days count.
UNREACHABLE_COUNT_MODE = "category_days"
UNREACHABLE_AFTER_CATEGORY_DAYS = 2     # default; config "unreachable_after" may change it
MAX_ATTEMPTS_PER_CALLING_DAY = 3        # one per slot
CALLBACK_OVERRIDES_ENV = "CALLBACK_OVERRIDES_CATEGORY_DAY"
RULE_START_IST = date(2026, 11, 23)     # no-answer days before this never count

IST_OFFSET = timedelta(hours=5, minutes=30)
SLOTS = (
    ("morning", time(9, 30), time(12, 30)),
    ("afternoon", time(12, 30), time(15, 30)),
    ("evening", time(15, 30), time(19, 30)),  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.
)

# Rotation (17 Nov 2026, /workspace/crm/category_rotation.md) as call days.
# DEFAULTS ONLY: config/category_call_days.json is the source of truth (read on
# every check), so days / categories change without a code edit or restart.
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DEFAULT_CONFIG = {
    "days": {"distributor": ["Mon", "Sat"], "retail_chains": "Tue", "horeca": "Wed",
             "offices_gifting": "Thu", "exports": "Fri"},
    "categories": {
        "distributor": ["distributor", "wholesaler", "wholesale", "stockist", "super_stockist",
                        "cash_and_carry", "wholesaler_agglo"],
        "retail_chains": ["supermarket", "supermart", "hypermarket", "modern_trade", "grocery_chain",
                          "retail_chain", "retail_kirana", "kirana_store", "grocery", "retail"],
        "horeca": ["hotel", "resort", "guest_house", "hotel_canteen", "caterer", "catering",
                   "catering_contractor", "event_catering", "banquet", "banquet_hall",
                   "restaurant", "bistro", "horeca", "dhaba", "cafe", "coffee_shop", "bakery"],
        "offices_gifting": ["corporate_gifting", "gifting", "hamper", "festive_gifting", "gift",
                            "corporate", "corporate_office", "office_pantry",
                            "institutional_buyer", "institution", "institutions", "school",
                            "college", "university", "institute", "coaching", "clinic",
                            "hospital", "healthcare"],
        "exports": ["export", "exporter", "exporters", "export_importer", "importer"],
    },
    "held": ["facility_management", "manufacturing"],
    "overrides": {},
    "unreachable_count_mode": UNREACHABLE_COUNT_MODE,
    "unreachable_after": UNREACHABLE_AFTER_CATEGORY_DAYS,
    "callback_overrides_category_day": True,
    "tod_max_unanswered_attempts": 6,   # TOD_MAX_UNANSWERED_DEFAULT
    "tod_retry_days": "calling_days",
}

DEFINITIVE_OUTCOMES = frozenset({
    "INTERESTED", "WHATSAPP_OPT_IN", "MEETING_REQUESTED", "SEND_INFO_EMAIL",
    "CATALOGUE_REQUESTED", "SAMPLE_REQUESTED", "HUMAN_HANDOFF",
    "NOT_INTERESTED", "WRONG_NUMBER", "WRONG_PERSON", "OPT_OUT", "OPTED_OUT",
    "DNC", "DO_NOT_CALL", "DND",
    # 2 Dec 2026 (TOD rotation): converted / closed / invalid are definite too.
    "CONVERTED", "ORDER_PLACED", "CLOSED", "PERMANENTLY_CLOSED", "BUSINESS_CLOSED",
    "INVALID", "INVALID_NUMBER", "NUMBER_INVALID", "NOT_A_FIT", "NO_FIT",
})
UNREACHED_STAGES = frozenset({"AI_NO_ANSWER"})
FIRST_DIAL_STAGES = frozenset({"ELIGIBLE", ""})

CONFIG_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "config", "category_call_days.json")


def _on(env: str, default: str = "1") -> bool:
    return (os.getenv(env, default) or default).strip().lower() not in ("0", "off", "false", "no")


def enabled() -> bool:
    return _on(POLICY_ENV)


def first_dial_gate_enabled() -> bool:
    return enabled() and _on(FIRST_DIAL_GATE_ENV)


# 4 Dec 2026 (Hiten, 8:01 AM IST via Vrini): lead_hunt leads skip the
# category-day / HoReCa-Wednesday restriction only (cooling, slots, unreachable,
# DNC, 7-day cap and founder-owned holds still apply). Same source test as
# dial_priority_7day.is_lead_hunt. Kill switch: AI_LEAD_HUNT_CATEGORY_DAY_EXEMPT=0.
LEAD_HUNT_CATDAY_EXEMPT_ENV = "AI_LEAD_HUNT_CATEGORY_DAY_EXEMPT"


def lead_hunt_category_day_exempt_enabled() -> bool:
    return _on(LEAD_HUNT_CATDAY_EXEMPT_ENV)


def is_lead_hunt(lead) -> bool:
    for f in ("lead_source", "acquisition_source"):
        if str(getattr(lead, f, "") or "").strip().lower().startswith("lead_hunt"):
            return True
    return False


def _lead_hunt_skip(lead) -> bool:
    return bool(lead) and lead_hunt_category_day_exempt_enabled() and is_lead_hunt(lead)


# 4 Dec 2026 9 PM IST (Hiten 8:57 PM via Vrini, "calling first", in line with his 3 Dec 21:54 IST
# call-first approval): the category-day rotation is no longer a REFUSAL for any AI dial - the
# regular queue (cold first dials and unanswered retries included) may dial a lead on any calling
# day (Mon-Sat). The 4 Dec review found the day filter refused every lead 10:43 AM-6:30 PM IST.
# Today's category stays a tie-break ORDER weight (lead_ordering.category_day_rank, rotation_keys).
# Unchanged: config holds / overrides "hold" / bean-only cafes / unmapped categories (still HELD
# - only the lead_hunt free-text exemption lifts unmapped), DNC, opt-out, phone trust, supplier
# guard, 2/day + gap, slots, the 7-day repeat rule, 3-in-30, call hours, 18:30 cutoff, standing rules.
# Kill switch: AI_CATEGORY_DAY_GATE_DISABLED=0 restores the category-day refusal (default ON = gate off).
CATEGORY_DAY_GATE_DISABLED_ENV = "AI_CATEGORY_DAY_GATE_DISABLED"


def category_day_gate_disabled() -> bool:
    return _on(CATEGORY_DAY_GATE_DISABLED_ENV)


def skip_category_day(lead) -> bool:
    return bool(lead) and (category_day_gate_disabled() or _lead_hunt_skip(lead))


# 4 Dec 2026 6:28 PM IST (Hiten "All", tweak 6): the lead_hunt category-day exemption must apply BEFORE the
# "held, no rotation day" check, otherwise a lead_hunt lead with a free-text category (#3073 #3074 #3075 #3078
# #3079) is refused as COLD_RETRY_HELD and the exemption never gets consulted. Only the "unmapped" holds
# are lifted (no rotation day / several groups); bean-only cafes and config holds/overrides stay held.
# Kill switch: AI_LEAD_HUNT_FREETEXT_CATEGORY_ENABLED=0 (default on).
FREETEXT_ENV = "AI_LEAD_HUNT_FREETEXT_CATEGORY_ENABLED"


def lead_hunt_freetext_exempt(lead, why: str) -> bool:
    if (os.environ.get(FREETEXT_ENV, "1") or "1").strip().lower() in ("0", "false", "off", "no"):
        return False
    w = (why or "")
    if not ("has no rotation day" in w or "is in several groups" in w):
        return False
    return _lead_hunt_skip(lead)      # 4 Dec 9 PM: lead_hunt only - calling-first does not lift unmapped holds


# ----------------------------------------------------------- TOD rotation
TOD_ENV = "AI_CALL_TOD_RETRY_ROTATION"
TOD_BUCKETS = (
    ("morning", time(9, 30), time(12, 30)),
    ("afternoon", time(12, 30), time(16, 0)),
    ("evening", time(16, 0), time(19, 30)),  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.
)
# 7 Dec 2026 (Hiten 16:41 IST): Sunday retries only, 11:00-18:00 IST, three slots.
SUNDAY_SLOTS = (
    ("late_morning", time(11, 0), time(13, 0)),
    ("afternoon", time(13, 0), time(15, 30)),
    ("evening", time(15, 30), time(18, 0)),
)
SUNDAY_MAX_PER_DAY = 3
TOD_MAX_UNANSWERED_DEFAULT = 6
TOD_MAX_UNANSWERED_CEILING = 6          # config may lower, never raise
TOD_MAX_PER_DAY = 2                     # same as AI_CALL_MAX_ATTEMPTS_PER_DAY ceiling
TOD_MIN_GAP_MIN = 45                    # floor; the 180-min cold gap still applies
TOD_DAYS_MODES = ("calling_days", "category_day")
# Rang but nobody picked up. CALLEE_HUNGUP / INCOMPLETE / anything answered is
# NOT here: such a lead keeps the old rules (3-in-30 etc.).
UNANSWERED_OUTCOMES = frozenset({
    "NO_ANSWER", "AI_NO_ANSWER", "NOT_ANSWERED", "UNANSWERED", "MISSED", "BUSY",
    "VOICEMAIL", "RING_TIMEOUT", "TIMEOUT", "NO_RESPONSE", "TEMPORARILY_UNAVAILABLE",
})


def tod_enabled() -> bool:
    return enabled() and _on(TOD_ENV)


def slots(now=None):
    """Active slot table: TOD buckets when the rotation is on, else the 23 Nov slots.
    Sunday uses the 11:00-18:00 follow-up slots."""
    if now is not None and to_ist(now).weekday() == 6:
        return SUNDAY_SLOTS
    return TOD_BUCKETS if tod_enabled() else SLOTS


def _u(v) -> str:
    return (str(v) if v is not None else "").strip().upper()


def to_ist(utc_naive: datetime) -> datetime:
    return utc_naive + IST_OFFSET


def to_utc(ist_naive: datetime) -> datetime:
    return ist_naive - IST_OFFSET


def mask(phone) -> str:
    d = re.sub(r"\D", "", str(phone or ""))
    return ("xxxxxx" + d[-4:]) if len(d) >= 4 else "(none)"


def norm_phone(phone) -> str:
    d = re.sub(r"\D", "", str(phone or ""))
    if len(d) == 10:
        d = "91" + d
    return "+" + d if d else ""


# ----------------------------------------------------------- config
def config() -> dict:
    """config/category_call_days.json over DEFAULT_CONFIG (missing keys -> default)."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE) as f:
            d = json.load(f)
        if isinstance(d, dict):
            cfg.update({k: v for k, v in d.items() if k in DEFAULT_CONFIG and v is not None})
    except Exception:  # noqa: BLE001 - no file / bad file: defaults
        pass
    return cfg


def _overrides() -> dict:
    o = config().get("overrides") or {}
    return {str(k).strip().lower(): v for k, v in o.items()}


def _day_index(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        i = int(v)
    except (TypeError, ValueError):
        t = str(v).strip()[:3].title()
        i = DAY_NAMES.index(t) if t in DAY_NAMES else -1
    return i if 0 <= i <= 6 else None


def group_days(group: str) -> list[int]:
    """Weekdays (0=Mon..5=Sat) a rotation group may be cold-dialled on."""
    v = (config().get("days") or {}).get(group)
    raw = list(v) if isinstance(v, (list, tuple)) else [v]
    out = []
    for x in raw:
        i = _day_index(x)
        if i is not None and 0 <= i <= 5 and i not in out:
            out.append(i)
    return out


def group_day(group: str) -> int | None:
    """Primary (first) weekday for the group; None if unassigned."""
    days = group_days(group)
    return days[0] if days else None


def unreachable_after() -> int:
    try:
        return max(1, int(config().get("unreachable_after") or UNREACHABLE_AFTER_CATEGORY_DAYS))
    except (TypeError, ValueError):
        return UNREACHABLE_AFTER_CATEGORY_DAYS


def callback_overrides_category_day() -> bool:
    """True (default): a callback the lead asked for is dialled at that time, even
    off the category day. False: it moves to the category's next rotation day,
    requested time of day clamped into the 09:30-19:00 slots.
    Env CALLBACK_OVERRIDES_CATEGORY_DAY beats the config value."""
    v = os.getenv(CALLBACK_OVERRIDES_ENV)
    if v is not None and v.strip():
        return v.strip().lower() not in ("0", "off", "false", "no")
    return bool(config().get("callback_overrides_category_day", True))


def tod_max_unanswered() -> int:
    try:
        v = int(config().get("tod_max_unanswered_attempts") or TOD_MAX_UNANSWERED_DEFAULT)
    except (TypeError, ValueError):
        v = TOD_MAX_UNANSWERED_DEFAULT
    return max(1, min(TOD_MAX_UNANSWERED_CEILING, v))


def tod_days_mode() -> str:
    v = str(config().get("tod_retry_days") or "calling_days").strip().lower()
    return v if v in TOD_DAYS_MODES else "calling_days"


# ----------------------------------------------------------- category day
# 2 Dec 2026 11:57 AM IST (Hiten t374u): keep instant-coffee cafes (cold coffee /
# shakes / quick-service) in HoReCa; skip ONLY bean/espresso-only specialty
# coffee roasters / espresso & brew bars / bean chains. Name/notes evidence only,
# and only for cafe-type (or uncategorised) rows, so e.g. a "Coffee Roasters
# Agency" distributor or a "Multispeciality Hospital" is never caught.
BEAN_ONLY_CAFE_RE = re.compile(
    r"\b(coffee\s+roast\w*|roasters?|roastery|roasting\s+co\w*|espresso\s*bar|"
    r"special(?:i)?ty\s+(?:coffee|cafe|caf\u00e9|brews?)|third[\s-]*wave|brew\s*bar|"
    r"pour[\s-]*over|single[\s-]*origin|blue\s+tokai|starbucks|barista\b|costa\s+coffee|"
    r"third\s+wave\s+coffee|subko|araku)",
    re.I)
BEAN_ONLY_CAFE_KEYS = frozenset({"cafe", "coffee_shop", ""})


def is_bean_only_cafe(lead) -> bool:
    """True for a bean/espresso-only specialty cafe or roaster (not an instant-coffee buyer)."""
    try:
        from app.services.festive_priority import category_key
        key = category_key(lead)
    except Exception:  # noqa: BLE001
        key = (getattr(lead, "searched_category", None) or "").strip().lower()
    if key not in BEAN_ONLY_CAFE_KEYS:
        return False
    text = " ".join(str(getattr(lead, f, None) or "") for f in ("company", "maps_types"))
    return bool(BEAN_ONLY_CAFE_RE.search(text))


def category_call_day(lead) -> tuple[int | None, str]:
    """(IST weekday, group) the lead may be cold-dialled on, or (None, why) when
    its category maps to no day - the lead is then HELD, never guessed."""
    from app.services.festive_priority import (
        GIFTING_NAME_RE, WHOLESALE_NAME_RE, SUPERMARKET_NAME_RE, category_key)
    cfg = config()
    key = category_key(lead)
    # 2 Dec 2026 (Hiten t373u/t374u): instant-coffee cafes are HoReCa (Wed);
    # bean/espresso-only specialty roasters / brew bars are not a fit - HELD.
    if is_bean_only_cafe(lead):
        return None, "bean/espresso-only specialty cafe/roaster - not an instant-coffee fit (Hiten 2 Dec) - held"
    ov = _overrides()
    if key and key in ov:
        v = ov[key]
        if v is None or str(v).strip().lower() in ("", "hold", "none"):
            return None, "category '%s' held by config" % key
        d = _day_index(v)
        if d is None or d > 5:
            return None, "category '%s' override invalid" % key
        return d, "override:" + key
    if key and key in {str(x).lower() for x in (cfg.get("held") or [])}:
        return None, "category '%s' held for Hiten (config)" % key
    if key:
        groups = [g for g, keys in (cfg.get("categories") or {}).items()
                  if key in {str(x).lower() for x in (keys or [])}]
        if len(groups) == 1:
            d = group_day(groups[0])
            if d is None or d > 5:
                return None, "group '%s' has no weekday in config - held" % groups[0]
            return d, groups[0]
        if len(groups) > 1:
            return None, "category '%s' is in several groups %s - held" % (key, groups)
        # A category the rotation does not list is never guessed from the name.
        return None, "category '%s' has no rotation day - held for Hiten" % key
    # No category at all: only an unambiguous name decides.
    name = getattr(lead, "company", None) or ""
    hits = set()
    if GIFTING_NAME_RE.search(name) or re.search(r"\b(gifts?|gifting|hampers?)\b", name, re.I):
        hits.add("offices_gifting")
    if WHOLESALE_NAME_RE.search(name):
        hits.add("distributor")
    if SUPERMARKET_NAME_RE.search(name):
        hits.add("retail_chains")
    if re.search(r"\b(exports?|exporters?|import)\b", name, re.I):
        hits.add("exports")
    if len(hits) == 1:
        g = hits.pop()
        d = group_day(g)
        if d is not None and d <= 5:
            return d, g + "(name)"
    return None, "category '%s' has no rotation day - held for Hiten" % (key or "(none)")



def category_call_days(lead) -> tuple[list[int], str]:
    """All IST weekdays a lead may be cold-dialled on (distributors: Mon and Sat)."""
    day, why = category_call_day(lead)
    if day is None:
        return [], why
    # If the reason is a rotation group, expand to every day assigned to that group.
    group = why.split("(name)")[0] if why else ""
    if group in (config().get("days") or {}) or group in (config().get("categories") or {}):
        days = group_days(group)
        if days:
            return days, why
    if why.startswith("override:"):
        return [day], why
    days = group_days(why) if why else []
    return (days or [day]), why


def on_category_day(lead, weekday: int) -> tuple[bool, str]:
    days, why = category_call_days(lead)
    if not days:
        return False, why
    return weekday in days, why


def callback_due_utc(lead, now: datetime | None = None) -> datetime | None:
    """When an explicitly requested callback may be dialled (UTC naive), or None
    when the lead has no parseable requested time. Flag ON: the requested time.
    Flag OFF: moved to the category's next rotation day (on/after the requested
    date), requested time of day clamped into 09:30-19:00. An unmapped category
    keeps the requested time (the lead asked; there is no day to move it to)."""
    now = now or datetime.utcnow()
    window = (getattr(lead, "founder_callback_window", "") or "").strip()
    if not window:
        return None
    try:
        from app.services.founder_call_pipeline import parse_callback_datetime
        req = parse_callback_datetime(window, now=now)
    except Exception:  # noqa: BLE001
        return None
    if req is None:
        return None
    if req.tzinfo is not None:
        from datetime import timezone as _tz
        req = req.astimezone(_tz.utc).replace(tzinfo=None)
    if callback_overrides_category_day():
        return req
    return move_to_category_day(lead, req)


def move_to_category_day(lead, req: datetime) -> datetime:
    """UTC-naive requested time -> the category's next rotation day (on/after
    that date), time of day clamped into 09:30-19:00. Unmapped: unchanged."""
    day, _g = category_call_day(lead)
    if day is None:
        return req
    ist = to_ist(req)
    lo, hi = SLOTS[0][1], SLOTS[-1][2]
    t = ist.time()
    if t < lo:
        t = lo
    elif t >= hi:
        t = SLOTS[-1][1]          # a late request -> start of the evening slot
    d = ist.date()
    while d.weekday() != day:
        d += timedelta(days=1)
    return to_utc(datetime.combine(d, t))


# ----------------------------------------------------------- lead classes
def is_definitive(lead) -> bool:
    return _u(getattr(lead, "call_outcome_last", None)) in DEFINITIVE_OUTCOMES


def is_unreached_retry(lead) -> bool:
    """At AI_NO_ANSWER with no definitive answer and no real exchange."""
    if _u(getattr(lead, "outreach_stage", None)) not in UNREACHED_STAGES:
        return False
    if is_definitive(lead):
        return False
    oc = _u(getattr(lead, "call_outcome_last", None))
    if oc:
        try:
            from app.services.founder_call_pipeline import classify_meaningful_conversation
            if classify_meaningful_conversation(oc, transcript=getattr(lead, "call_transcript", "") or ""):
                return False
        except Exception:  # noqa: BLE001
            return False
    return True


def is_first_dial(lead) -> bool:
    st = _u(getattr(lead, "outreach_stage", None))
    return (st in FIRST_DIAL_STAGES and not int(getattr(lead, "ai_call_count", 0) or 0)
            and getattr(lead, "last_call_date", None) is None)


def _is_explicit(lead, now) -> bool:
    try:
        from app.services.founder_call_pipeline import is_explicit_callback
        try:
            return bool(is_explicit_callback(lead, now=now))
        except TypeError:
            return bool(is_explicit_callback(lead))
    except Exception:  # noqa: BLE001
        return False


def governs(lead, now: datetime | None = None) -> bool:
    """True when this policy (not the old cooldown/cap) decides the lead."""
    if not enabled() or lead is None:
        return False
    if _is_explicit(lead, now or datetime.utcnow()):
        return False
    if _u(getattr(lead, "outreach_stage", None)) in UNREACHED_STAGES and is_definitive(lead):
        return True          # refusal(): a definitive answer stops retries
    return is_unreached_retry(lead) or (first_dial_gate_enabled() and is_first_dial(lead))


# ----------------------------------------------------------- slots/ledger
def slot_of(ist: datetime) -> int | None:
    t = ist.time()
    table = SUNDAY_SLOTS if ist.weekday() == 6 else slots()
    for i, (_n, lo, hi) in enumerate(table):
        if lo <= t < hi:
            return i
    return None


def _session(lead, db):
    if db is not None:
        return db
    try:
        from sqlalchemy.orm import object_session
        return object_session(lead)
    except Exception:  # noqa: BLE001
        return None


def _dt(v):
    if v is None or isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


# 23 Nov 2026 (TA-13 phantom-attempt fix, Hiten "PAUSE,FIX,RESUME" 8:39 PM IST):
# call_results.started_at is stamped when the backend QUEUES the call with the
# sidecar, not when the phone rings (pacing/business-window holds left calls
# queued for 25 min to overnight; 5 calls queued Mon 18:39-18:59 IST were held to
# Tue 09:30). A row only counts once it has an outcome (it actually rang), and it
# is dated by when it rang (answered_at / ended_at), not when it was queued.
PENDING_RESULT_STATUSES = frozenset({"OPEN", "CANCELLED", "HELD"})


def attempt_times(lead, db=None, since_utc: datetime | None = None) -> list:
    """UTC-naive times of dial attempts that actually rang (call_results ledger),
    plus last_call_date when it matches no ledger row within 5 min (legacy dials
    with no ledger row).

    Not counted: never-rang rows (DISPATCH_FAILED / pre-ring terminations), rows
    still OPEN (queued or in progress, no outcome yet) and CANCELLED/HELD rows
    (queued, never dialled). A counted row is dated by answered_at, else
    ended_at, else started_at - so a call queued Monday evening that rings on
    Tuesday counts on Tuesday. last_call_date is not used while the lead's call is
    still pending (call_status CALLING): mark_ai_call_dispatched stamps it at
    queue time."""
    out = []
    ledger = []          # every ledger timestamp, counted or not (last_call_date dedup)
    s = _session(lead, db)
    lid = getattr(lead, "id", None)
    if s is not None and lid is not None:
        try:
            from sqlalchemy import text
            from app.services.call_intelligence.taxonomy import NEVER_RANG_TERMINATIONS
            rows = s.execute(text(
                "select started_at, answered_at, ended_at, outcome, termination_reason, status from call_results "
                "where lead_id = :i and started_at is not null"), {"i": lid}).fetchall()
            for st, ans, end, oc, term, status in rows:
                st, ans, end = _dt(st), _dt(ans), _dt(end)
                ledger.extend(t for t in (st, ans, end) if t is not None)
                if st is None:
                    continue
                if _u(oc) == "DISPATCH_FAILED" or _u(status) == "DISPATCH_FAILED" or _u(term) in NEVER_RANG_TERMINATIONS:
                    continue
                if _u(status) in PENDING_RESULT_STATUSES or (not _u(oc) and ans is None and end is None):
                    continue          # queued / in progress / cancelled: has not rung (yet)
                when = ans or end or st
                if since_utc is not None and when < since_utc:
                    continue
                out.append((when, _u(oc)))
        except Exception:  # noqa: BLE001
            pass
    last = _dt(getattr(lead, "last_call_date", None))
    pending = _u(getattr(lead, "call_status", None)) == "CALLING"
    if (last is not None and not pending and (since_utc is None or last >= since_utc)
            and not any(abs((last - t).total_seconds()) <= 300 for t in ledger)
            and not any(abs((last - t).total_seconds()) <= 300 for t, _ in out)):
        out.append((last, _u(getattr(lead, "call_outcome_last", None))))
    out.sort(key=lambda x: x[0])
    return out


# ----------------------------------------------------------- numbers table
DDL = (
    """create table if not exists lead_phone_numbers (
        id integer primary key autoincrement,
        lead_id integer not null,
        phone text not null,
        position integer not null default 0,
        label text,
        source text,
        status text not null default 'STANDBY',
        activated_at timestamp,
        unreachable_at timestamp,
        no_answer_days integer default 0,
        note text,
        created_at timestamp default current_timestamp,
        unique (lead_id, phone))""",
    """create table if not exists lead_retry_state (
        lead_id integer primary key,
        needs_enrichment integer not null default 0,
        needs_enrichment_at timestamp,
        reason text,
        category_group text,
        updated_at timestamp default current_timestamp)""",
)


def ensure_tables(db) -> bool:
    try:
        from sqlalchemy import text
        for ddl in DDL:
            db.execute(text(ddl))
        return True
    except Exception:  # noqa: BLE001
        return False


def _rows(db, sql, params):
    try:
        from sqlalchemy import text
        return list(db.execute(text(sql), params).fetchall())
    except Exception:  # noqa: BLE001
        return []


def needs_enrichment(lead, db=None) -> bool:
    s = _session(lead, db)
    if s is None:
        return False
    r = _rows(s, "select needs_enrichment from lead_retry_state where lead_id = :i", {"i": getattr(lead, "id", None)})
    return bool(r and r[0][0])


def numbers(db, lead_id) -> list:
    return _rows(db, "select id, phone, position, status, activated_at, label from lead_phone_numbers "
                     "where lead_id = :i order by position, id", {"i": lead_id})


def add_number(db, lead_id, phone, *, position, label="", source="", status="STANDBY", note=""):
    from sqlalchemy import text
    ensure_tables(db)
    db.execute(text("insert or ignore into lead_phone_numbers (lead_id, phone, position, label, source, status, note) "
                    "values (:l, :p, :pos, :lab, :src, :st, :n)"),
               {"l": lead_id, "p": norm_phone(phone), "pos": position, "lab": label, "src": source, "st": status, "n": note})


def _active_since(db, lead) -> datetime:
    """UTC-naive moment the lead's current number started counting."""
    start = to_utc(datetime.combine(RULE_START_IST, time(0, 0)))
    ph = norm_phone(getattr(lead, "phone", None))
    for _id, p, _pos, st, act, _lab in numbers(db, getattr(lead, "id", None)):
        if p == ph and act:
            a = act if isinstance(act, datetime) else datetime.fromisoformat(str(act))
            return max(start, a)
    return start


def no_answer_days(lead, db=None, now: datetime | None = None, *, completed_only=True) -> list:
    """IST dates (on the lead's category day, from RULE_START_IST, since the current
    number became active) with at least one no-answer attempt and no definitive answer."""
    now = now or datetime.utcnow()
    s = _session(lead, db)
    day, _g = category_call_day(lead)
    since = _active_since(s, lead) if s is not None else to_utc(datetime.combine(RULE_START_IST, time(0, 0)))
    ist_now = to_ist(now)
    today = ist_now.date()
    day_over = ist_now.time() >= SLOTS[-1][2]
    days = set()
    for t, oc in attempt_times(lead, s, since_utc=since):
        d = to_ist(t).date()
        if d < RULE_START_IST or (completed_only and (d > today or (d == today and not day_over))):
            continue
        if day is not None and d.weekday() != day:
            continue
        if oc in DEFINITIVE_OUTCOMES:
            continue
        days.add(d)
    return sorted(days)


# ----------------------------------------------------------- TOD decisions
def _ledger_outcomes(lead, db) -> list | None:
    """Every rang call_results outcome for the lead (all numbers, all time), or
    None when the ledger cannot be read (caller then keeps the old rules)."""
    s = _session(lead, db)
    lid = getattr(lead, "id", None)
    if s is None or lid is None:
        return []
    try:
        from sqlalchemy import text
        from app.services.call_intelligence.taxonomy import NEVER_RANG_TERMINATIONS
        rows = s.execute(text(
            "select outcome, termination_reason, status, answered_at, ended_at from call_results "
            "where lead_id = :i and started_at is not null"), {"i": lid}).fetchall()
    except Exception:  # noqa: BLE001
        return None
    out = []
    for oc, term, status, ans, end in rows:
        if _u(oc) == "DISPATCH_FAILED" or _u(status) == "DISPATCH_FAILED" or _u(term) in NEVER_RANG_TERMINATIONS:
            continue
        if _u(status) in PENDING_RESULT_STATUSES or (not _u(oc) and ans is None and end is None):
            continue
        out.append(_u(oc))
    return out


def tod_window_start(lead, db=None) -> datetime:
    s = _session(lead, db)
    return _active_since(s, lead) if s is not None else to_utc(datetime.combine(RULE_START_IST, time(0, 0)))


def tod_attempts(lead, db=None, now: datetime | None = None) -> list:
    """(utc, outcome) attempts on the CURRENT number since it became active
    (never before 23 Nov 2026) that already happened - these count toward the cap."""
    now = now or datetime.utcnow()
    s = _session(lead, db)
    return [(t, oc) for t, oc in attempt_times(lead, s, since_utc=tod_window_start(lead, s)) if t <= now]


def tod_governs(lead, db=None, now: datetime | None = None) -> bool:
    """True when the time-of-day rotation (not the 3-in-30 / category-day-only
    rule) decides this lead: rotation on, an unreached AI_NO_ANSWER cold lead
    (no explicit callback, no definitive answer, no real exchange) that has
    been dialled, and EVERY rang attempt on record ended unanswered."""
    if not tod_enabled() or lead is None:
        return False
    now = now or datetime.utcnow()
    if not governs(lead, now) or not is_unreached_retry(lead) or is_definitive(lead):
        return False
    if getattr(lead, "do_not_call", False):
        return False
    s = _session(lead, db)
    allt = attempt_times(lead, s)
    if not allt:
        return False
    if any(oc not in UNANSWERED_OUTCOMES for _t, oc in allt):
        return False
    led = _ledger_outcomes(lead, s)
    if led is None or any(oc not in UNANSWERED_OUTCOMES for oc in led):
        return False
    return True


def tod_bucket_counts(lead, db=None, now: datetime | None = None) -> list:
    """Attempts per bucket [morning, afternoon, evening] on the current number."""
    c = [0] * len(TOD_BUCKETS)
    for t, _oc in tod_attempts(lead, db, now):
        b = _bucket(to_ist(t))
        if b is not None:
            c[b] += 1
    return c


def _bucket(ist: datetime) -> int | None:
    t = ist.time()
    table = SUNDAY_SLOTS if ist.weekday() == 6 else TOD_BUCKETS
    for i, (_n, lo, hi) in enumerate(table):
        if lo <= t < hi:
            return i
    return None


def _sunday_bucket(ist: datetime) -> int | None:
    t = ist.time()
    for i, (_n, lo, hi) in enumerate(SUNDAY_SLOTS):
        if lo <= t < hi:
            return i
    return None


def tod_refusal(lead, db=None, now: datetime | None = None) -> str | None:
    """None = the TOD rotation allows a retry NOW (every other gate still applies).
    Call only for a lead tod_governs() accepts; definitive / needs_enrichment /
    held are checked by refusal() before this."""
    now = now or datetime.utcnow()
    s = _session(lead, db)
    ist = to_ist(now)
    if ist.weekday() > 5:
        # 7 Dec 2026: unanswered retries run Sunday 11:00-18:00 (not new/cold first dials).
        try:
            from app.services.business_hours import sunday_followup_open
            if not sunday_followup_open(ist):
                return "TOD_RETRY: Sunday follow-up window is 11:00-18:00 IST"
        except Exception:  # noqa: BLE001
            if not (time(11, 0) <= ist.time() < time(18, 0)):
                return "TOD_RETRY: Sunday follow-up window is 11:00-18:00 IST"
        # category day does not apply on Sunday retries
    elif tod_days_mode() == "category_day":
        days, why = category_call_days(lead)
        if days and ist.weekday() not in days and not skip_category_day(lead):
            names = "/".join(DAY_NAMES[i] for i in days)
            return "TOD_RETRY: not this lead's category day (%s is %s; tod_retry_days=category_day)" % (why, names)
    b = _bucket(ist) if ist.weekday() <= 5 else _sunday_bucket(ist)
    if b is None:
        return "TOD_RETRY: outside the morning/afternoon/evening buckets (09:30-19:00 IST)"
    cur = tod_attempts(lead, s, now)
    cap = tod_max_unanswered()
    if len(cur) >= cap:
        return ("TOD_RETRY: %d unanswered attempts on number %s (max %d) - unreachable, "
                "number switch / enrichment pending" % (len(cur), mask(getattr(lead, "phone", None)), cap))
    today = [t for t, _ in cur if to_ist(t).date() == ist.date()]
    day_cap = SUNDAY_MAX_PER_DAY if ist.weekday() == 6 else TOD_MAX_PER_DAY
    if len(today) >= day_cap:
        return "TOD_RETRY: %d attempts already today (max %d per lead per IST day)" % (len(today), day_cap)
    allt = [t for t, _ in attempt_times(lead, s) if t <= now]
    if allt:
        last = allt[-1]
        if now - last < timedelta(minutes=TOD_MIN_GAP_MIN):
            return "TOD_RETRY: last attempt %d min ago (min %d min)" % (
                int((now - last).total_seconds() // 60), TOD_MIN_GAP_MIN)
        lb = _bucket(to_ist(last))
        if lb == b:
            table = SUNDAY_SLOTS if ist.weekday() == 6 else TOD_BUCKETS
            return "TOD_RETRY: previous attempt was in the %s bucket - retry in a different time of day" % table[b][0]
    table = SUNDAY_SLOTS if ist.weekday() == 6 else TOD_BUCKETS
    counts = [0] * len(table)
    for t, _oc in cur:
        k = _bucket(to_ist(t))
        if k is not None and k < len(counts):
            counts[k] += 1
    if counts[b] > min(counts):
        want = [table[i][0] for i, c in enumerate(counts) if c == min(counts)]
        return "TOD_RETRY: %s already tried %d time(s); waiting for a less-tried bucket (%s)" % (
            table[b][0], counts[b], "/".join(want))
    return None


# ----------------------------------------------------------- decisions
def refusal(lead, db=None, now: datetime | None = None) -> str | None:
    """None = this policy allows a dial NOW (every other gate still applies)."""
    now = now or datetime.utcnow()
    if not governs(lead, now):
        return None
    if is_definitive(lead):
        return "COLD_RETRY: definitive answer on record (%s) - no retry" % _u(lead.call_outcome_last)
    s = _session(lead, db)
    if needs_enrichment(lead, s):
        return "COLD_RETRY: needs_enrichment - every number unreachable, retries stopped"
    day, why = category_call_day(lead)
    if day is None:
        if lead_hunt_freetext_exempt(lead, why):
            day = to_ist(now).weekday()      # lead_hunt: any calling day (weekday check below then passes)
        else:
            return "COLD_RETRY_HELD: " + why
    # 2 Dec 2026 (Hiten t378u): strictly-unanswered retries rotate time of day.
    if tod_governs(lead, s, now):
        return tod_refusal(lead, s, now)
    ist = to_ist(now)
    if ist.weekday() > 5:
        # 7 Dec 2026: first/cold dials stay closed on Sunday; unanswered retries
        # are handled above via tod_governs(). Any remaining cold first-dial is blocked.
        return "COLD_RETRY: no new/cold calls on Sunday (follow-up retries 11:00-18:00 IST only)"
    days, _w = category_call_days(lead)
    if days:
        if ist.weekday() not in days and not skip_category_day(lead):
            names = "/".join(DAY_NAMES[i] for i in days)
            return "COLD_RETRY: not this lead's category day (%s is %s)" % (why, names)
    elif ist.weekday() != day and not skip_category_day(lead):
        return "COLD_RETRY: not this lead's category day (%s is %s)" % (why, DAY_NAMES[day])
    slot = slot_of(ist)
    if slot is None:
        return "COLD_RETRY: outside the morning/afternoon/evening slots (09:30-19:00 IST)"
    if is_unreached_retry(lead) and len(no_answer_days(lead, s, now)) >= unreachable_after():
        return "COLD_RETRY: number %s unreachable after %d category days with no answer - switch pending" % (
            mask(getattr(lead, "phone", None)), unreachable_after())
    today = [t for t, _ in attempt_times(lead, s) if to_ist(t).date() == ist.date()]
    if len(today) >= MAX_ATTEMPTS_PER_CALLING_DAY:
        return "COLD_RETRY: %d attempts already today (max %d)" % (len(today), MAX_ATTEMPTS_PER_CALLING_DAY)
    if any(slot_of(to_ist(t)) == slot for t in today):
        return "COLD_RETRY: already tried in the %s slot today" % slots()[slot][0]
    return None


def next_attempt(lead, db=None, now: datetime | None = None) -> tuple[datetime | None, str]:
    """(IST-naive start of the next slot this policy would allow, slot name)."""
    now = now or datetime.utcnow()
    day, why = category_call_day(lead)
    _free_any = False
    if day is None:
        if lead_hunt_freetext_exempt(lead, why):
            _free_any = True
        else:
            return None, "held: " + why
    s = _session(lead, db)
    if needs_enrichment(lead, s):
        return None, "needs_enrichment"
    ist = to_ist(now)
    _tod_any = (_free_any or skip_category_day(lead)
                or (tod_governs(lead, s, now) and tod_days_mode() == "calling_days"))
    days, _ = category_call_days(lead) if not _free_any else ([], "")
    _retry = _tod_any or is_unreached_retry(lead)
    for k in range(0, 15):
        d = ist.date() + timedelta(days=k)
        if d.weekday() > 5:
            if not _retry:
                continue
        elif not _tod_any:
            if days and d.weekday() not in days:
                continue
            if not days and d.weekday() != day:
                continue
        _probe = datetime.combine(d, time(12, 0)) - IST_OFFSET
        for i, (name, lo, hi) in enumerate(slots(_probe)):
            start = datetime.combine(d, lo)
            end = datetime.combine(d, hi)
            if end <= ist:
                continue
            cand = max(start, ist)
            if refusal(lead, s, to_utc(cand)) is None:
                return cand, name
    return None, "no slot in the next 2 weeks"


def maintain(db, now: datetime | None = None, apply: bool = True, leads=None) -> dict:
    """Per-number unreachable -> next number -> needs_enrichment, for unreached
    leads. apply=False reports only (dry run). Never deletes anything: the old
    number stays in lead_phone_numbers (status UNREACHABLE) for rollback."""
    from sqlalchemy import text
    now = now or datetime.utcnow()
    rep = {"switched": [], "needs_enrichment": [], "checked": 0}
    if not enabled():
        return rep
    if apply:
        ensure_tables(db)
    if leads is None:
        from app.models.models import B2BLead
        leads = db.query(B2BLead).filter(B2BLead.outreach_stage.in_(list(UNREACHED_STAGES))).all()
    for lead in leads:
        if not is_unreached_retry(lead) or _is_explicit(lead, now) or needs_enrichment(lead, db):
            continue
        rep["checked"] += 1
        _tod = tod_governs(lead, db, now)
        if _tod:
            # 2 Dec 2026: TOD rotation - unreachable after tod_max_unanswered() unanswered attempts
            _cur = tod_attempts(lead, db, now)
            if len(_cur) < tod_max_unanswered():
                continue
            days = sorted({to_ist(t).date() for t, _ in _cur})
        else:
            days = no_answer_days(lead, db, now)
            if len(days) < unreachable_after():
                continue
        cur = norm_phone(lead.phone)
        nums = numbers(db, lead.id)
        nxt = None
        for _id, p, pos, st, _a, _lab in nums:
            if p != cur and _u(st) in ("STANDBY", "ACTIVE") and _number_ok(db, lead, p):
                nxt = (p, pos)
                break
        day, grp = category_call_day(lead)
        item = {"lead_id": lead.id, "company": getattr(lead, "company", ""), "group": grp,
                "from": mask(cur), "to": mask(nxt[0]) if nxt else None, "days": [str(d) for d in days]}
        if not apply:
            (rep["switched"] if nxt else rep["needs_enrichment"]).append(item)
            continue
        if not any(p == cur for _i, p, *_r in nums):
            add_number(db, lead.id, cur, position=0, label="record", source="b2b_leads.phone", status="ACTIVE")
        db.execute(text("update lead_phone_numbers set status='UNREACHABLE', unreachable_at=:n, no_answer_days=:d, "
                        "note=coalesce(note,'') || :why where lead_id=:l and phone=:p"),
                   {"n": now, "d": len(days), "l": lead.id, "p": cur,
                    "why": (" unreachable after %d unanswered attempts across morning/afternoon/evening (%s)" % (
                        len(_cur), ",".join(map(str, days)))) if _tod else
                    (" unreachable after %d category days with no answer (%s)" % (len(days), ",".join(map(str, days))))})
        if nxt:
            db.execute(text("update lead_phone_numbers set status='ACTIVE', activated_at=:n where lead_id=:l and phone=:p"),
                       {"n": now, "l": lead.id, "p": nxt[0]})
            lead.phone = nxt[0]
            lead.ai_retry_after = None
            rep["switched"].append(item)
        else:
            db.execute(text("insert into lead_retry_state (lead_id, needs_enrichment, needs_enrichment_at, reason, category_group, updated_at) "
                            "values (:l, 1, :n, :r, :g, :n) on conflict(lead_id) do update set needs_enrichment=1, "
                            "needs_enrichment_at=:n, reason=:r, category_group=:g, updated_at=:n"),
                       {"l": lead.id, "n": now, "g": grp,
                        "r": "every number unreachable after %d category days with no answer - find another email/phone" % unreachable_after()})
            rep["needs_enrichment"].append(item)
        try:
            from app.observability import decision
            decision("ai_call.cold_retry", "SCHEDULED",
                     "number %s unreachable -> %s" % (mask(cur), mask(nxt[0]) if nxt else "needs_enrichment"), lead=lead)
        except Exception:  # noqa: BLE001
            pass
    return rep


def _number_ok(db, lead, phone) -> bool:
    """A stored alternate must pass the same number-level blocks as a record number."""
    try:
        from app.services import identity
        if not identity.is_voice_dialable(phone) or identity.is_fabricated_pattern(phone):
            return False
        from app.services.founder_call_pipeline import predial_block
        if predial_block(phone):
            return False
        from app.services.call_intelligence.standing_rules import call_blocked

        class _P:  # the same lead, seen with the alternate number
            pass
        p = _P()
        p.__dict__.update({k: getattr(lead, k, None) for k in ("id", "company", "city", "do_not_call", "consent_status", "contact_status", "status")})
        p.phone = phone
        if call_blocked(p):
            return False
        from app.services.whatsapp_pacer import number_suppressed
        if number_suppressed(phone):
            return False
        from app.services import preference_registry
        ok, _w = preference_registry.check(phone)
        return bool(ok)
    except Exception:  # noqa: BLE001 - cannot prove the number is safe: do not switch to it
        return False


def enrichment_list(db) -> list:
    return _rows(db, "select s.lead_id, b.company, s.category_group, s.needs_enrichment_at from lead_retry_state s "
                     "join b2b_leads b on b.id = s.lead_id where s.needs_enrichment = 1 order by s.category_group, s.lead_id", {})


# ----------------------------------------------------------- HoReCa report
# 23 Nov 2026 (TA-13, Hiten 5:31 PM "...HoReCa leads are reported to HoReCa"):
# every lead whose numbers are all unreachable is written to a report file the
# HoReCa agent picks up (one per category group; horeca is the one HoReCa reads).
# Phones are masked; nothing is sent from here. Off: COLD_RETRY_ENRICHMENT_REPORT=0.
REPORT_ENV = "COLD_RETRY_ENRICHMENT_REPORT"
REPORT_DIR_ENV = "COLD_RETRY_ENRICHMENT_REPORT_DIR"
REPORT_DIR_DEFAULT = os.path.join(os.path.dirname(CONFIG_FILE), os.pardir, "reports", "needs_enrichment")


def report_dir() -> str:
    return os.path.abspath(os.getenv(REPORT_DIR_ENV) or REPORT_DIR_DEFAULT)


def write_enrichment_reports(db, now: datetime | None = None, groups=("horeca",)) -> dict:
    """Write reports/needs_enrichment/<group>.csv + .json (latest, overwritten) for
    the needs_enrichment leads of each group. Returns {group: (path, rows)}.
    The json/csv are rebuilt from lead_retry_state each time, so a re-run is safe."""
    import csv
    if not _on(REPORT_ENV):
        return {}
    now = now or datetime.utcnow()
    out = {}
    d = report_dir()
    os.makedirs(d, exist_ok=True)
    for g in groups:
        rows = _rows(db, "select s.lead_id, b.company, b.city, b.phone, coalesce(b.searched_category, b.segment, ''), "
                         "s.needs_enrichment_at, s.reason from lead_retry_state s join b2b_leads b on b.id = s.lead_id "
                         "where s.needs_enrichment = 1 and (s.category_group = :g or s.category_group like :gp) "
                         "order by s.needs_enrichment_at, s.lead_id", {"g": g, "gp": g + "(%"})
        items = []
        for lid, company, city, phone, cat, at, why in rows:
            tried = [mask(p) for _i, p, _pos, st, _a, _lab in numbers(db, lid) if _u(st) == "UNREACHABLE"]
            items.append({"lead_id": lid, "company": company or "", "city": city or "", "category": cat or "",
                          "record_phone": mask(phone), "unreachable_numbers": tried,
                          "needs_enrichment_at_utc": str(at or ""), "reason": why or "",
                          "ask": "find another phone or email (owner / purchase / F&B manager)"})
        base = os.path.join(d, g)
        payload = {"group": g, "generated_at_ist": to_ist(now).strftime("%Y-%m-%d %H:%M IST"),
                   "count": len(items), "rule": "every number unreachable after %d category days with no answer" % unreachable_after(),
                   "leads": items}
        tmp = base + ".json.tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, indent=1, default=str)
        os.replace(tmp, base + ".json")
        tmp = base + ".csv.tmp"
        with open(tmp, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["lead_id", "company", "city", "category", "record_phone", "unreachable_numbers", "needs_enrichment_at_utc", "reason"])
            for it in items:
                w.writerow([it["lead_id"], it["company"], it["city"], it["category"], it["record_phone"],
                            " ".join(it["unreachable_numbers"]), it["needs_enrichment_at_utc"], it["reason"]])
        os.replace(tmp, base + ".csv")
        out[g] = (base + ".csv", len(items))
    return out
