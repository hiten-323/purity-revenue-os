r"""The worker's optional AI-call phase: candidate selector + one cycle.

This is the ONLY place that dials on a schedule. It is a separate, explicit
arm (AUTO_AI_CALLING_ENABLED), entirely independent of AI_CALLING_ENABLED —
so the production worker can run with AI_CALLING_ENABLED=1 (the gate every
dial path checks) while the scheduler STILL never dials until the founder
turns on the arm. That decoupling is the whole point: wiring the worker to
the scheduler must be a deliberate step, not a side effect of flipping the
per-call switch.

Whatever selects candidates here, the dial itself still goes through
CallingAgentService.trigger_vapi_call and therefore through every gate
(arming, business hours, may_place_ai_call). The selector is a queue; it is
not permission. There is NO fleet-wide volume ceiling — every eligible
candidate is dialled inside the business-hours window, bounded only by the
per-lead gates (max 3 attempts, cooldown, calendar day).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from sqlalchemy import or_, and_, case, func


def _calling_window_open() -> bool:
    try:
        from app.services import founder_call_pipeline as _fcp
        return bool(_fcp.call_hours_open()[0])
    except Exception:
        return False

from app.models.models import B2BLead
from app.services.founder_call_pipeline import (
    AI_NO_ANSWER,
    ELIGIBLE,
    AI_CALL_RETRY_COOLDOWN_HOURS,
    MAX_AI_CALL_ATTEMPTS_PER_LEAD,
    is_explicit_callback,
    recent_ai_attempt_count,
)

AUTO_AI_CALLING_ENABLED_ENV = "AUTO_AI_CALLING_ENABLED"

# Festive outreach priority (founder change Oct 7 2026 16:36 IST): category-first.
# distributors/wholesalers -> supermarkets/modern trade -> hotels -> caterers ->
# corporates/pantry -> cafes/restaurants -> kirana. Mirrors festive_priority.py
# (which is the primary sort key in select_call_candidates and email due_now).
# Kirana/untagged rows whose NAME says wholesale/stockist/distributor rank 1;
# supermarket/hypermarket/supermart/mart rank 2.
_LOWER_NAME = func.lower(func.coalesce(B2BLead.company, ""))
_KIRANA_OR_UNTAGGED = or_(
    B2BLead.searched_category.in_(["retail_kirana", "kirana_store", "grocery", "retail", ""]),
    B2BLead.searched_category.is_(None),
)
PRIORITY_SEGMENT_CASE = case(
    (or_(
        B2BLead.searched_category.in_(["institutional_buyer", "education", "college", "school", "university", "institute", "academy", "coaching", "hospital", "clinic", "healthcare", "facility_management", "government", "administrative", "office_pantry"]),
        B2BLead.segment.in_(["institutional_buyer", "education", "college", "school", "university", "institute", "hospital", "clinic", "facility_management"]),
        B2BLead.division.in_(["institutional_buyer", "education", "college", "hospital", "clinic", "facility_management", "office_pantry"]),
        _LOWER_NAME.like("%college%"), _LOWER_NAME.like("%school%"), _LOWER_NAME.like("%university%"),
        _LOWER_NAME.like("%institute%"), _LOWER_NAME.like("%academy%"), _LOWER_NAME.like("%hospital%"),
        _LOWER_NAME.like("%clinic%"), _LOWER_NAME.like("%campus%"), _LOWER_NAME.like("%coaching%"),
        _LOWER_NAME.like("%education%"), _LOWER_NAME.like("%medical%"),
    ), 1),
    (or_(
        B2BLead.searched_category.in_(["cafe", "bakery", "coffee_shop", "restaurant", "bistro", "dhaba", "corporate_office", "pantry"]),
        B2BLead.segment.in_(["cafe", "bakery", "coffee_shop", "restaurant", "corporate_office"]),
        B2BLead.division.in_(["cafe", "bakery", "coffee_shop", "restaurant", "corporate_office"]),
        _LOWER_NAME.like("%cafe%"), _LOWER_NAME.like("%bakery%"), _LOWER_NAME.like("%bistro%"),
        _LOWER_NAME.like("%coffee%"), _LOWER_NAME.like("%brew%"), _LOWER_NAME.like("%roaster%"),
    ), 2),
    (or_(
        B2BLead.searched_category.in_(["hotel", "resort", "guest_house", "hotel_canteen", "caterer", "catering", "catering_contractor", "event_catering", "banquet", "banquet_hall"]),
        B2BLead.segment.in_(["hotel", "hotel_canteen", "guest_house", "catering_contractor", "event_catering"]),
        B2BLead.division.in_(["hotel", "resort", "guest_house", "hotel_canteen", "catering", "caterer", "catering_contractor", "banquet"]),
    ), 3),
    (or_(
        B2BLead.searched_category.in_(["corporate_gifting", "gifting", "hamper", "festive_gifting", "corporate"]),
        B2BLead.segment.in_(["corporate", "gifting", "corporate_gifting", "hamper", "festive_gifting"]),
        B2BLead.division.in_(["corporate", "corporate_gifting", "gifting", "hamper", "festive_gifting"]),
    ), 4),
    (or_(
        B2BLead.searched_category.in_(["distributor", "wholesaler", "wholesale", "stockist", "super_stockist", "wholesaler_agglo", "cash_and_carry"]),
        B2BLead.segment.in_(["distributor", "wholesaler", "stockist", "wholesaler_agglo"]),
        B2BLead.division.in_(["distributor", "wholesaler", "stockist"]),
        and_(_KIRANA_OR_UNTAGGED, or_(
            _LOWER_NAME.like("%wholesale%"), _LOWER_NAME.like("%stockist%"),
            _LOWER_NAME.like("%distribut%"), _LOWER_NAME.like("%cash & carry%"),
            _LOWER_NAME.like("%cash and carry%"), _LOWER_NAME.like("%cash n carry%"),
        )),
    ), 5),
    (or_(
        B2BLead.searched_category.in_(["supermarket", "supermart", "hypermarket", "modern_trade", "grocery_chain", "retail_chain"]),
        B2BLead.segment.in_(["supermarket", "modern_trade", "retail_chain"]),
        B2BLead.division.in_(["supermarket", "modern_trade", "grocery_chain"]),
        and_(_KIRANA_OR_UNTAGGED, or_(
            _LOWER_NAME.like("%supermarket%"), _LOWER_NAME.like("%super market%"),
            _LOWER_NAME.like("%hypermarket%"), _LOWER_NAME.like("%hyper market%"),
            _LOWER_NAME.like("%supermart%"), _LOWER_NAME.like("%super mart%"),
            _LOWER_NAME.like("% mart"), _LOWER_NAME.like("% mart %"), _LOWER_NAME.like("mart %"),
        )),
    ), 6),
    (or_(
        B2BLead.searched_category.in_(["retail_kirana", "kirana_store", "grocery", "retail"]),
        B2BLead.segment.in_(["grocery", "kirana_store", "retail"]),
        B2BLead.division.in_(["retail_kirana", "retail"]),
    ), 7),
    else_=9
)

# Opportunity & Intent Triggers:
# Tier 1: High Buying Intent & Vendor Switching (Festive Hamper Curators, active switch candidates with current supplier/brand, Hot/High Intent Score >= 70)
# Tier 2: Category Expansion & Resellers (Marts/Supermarkets adding gourmet coffee, Distributors expanding portfolio, Warm Intent Score >= 40)
# Tier 3: General pool
BUYING_INTENT_CASE = case(
    (or_(
        (B2BLead.current_supplier.isnot(None) & (B2BLead.current_supplier != "")),
        (B2BLead.current_brand.isnot(None) & (B2BLead.current_brand != "")),
        B2BLead.intent_tier.in_(["Hot", "High"]),
        (B2BLead.intent_score >= 70),
        B2BLead.segment.in_(["gifting", "corporate_gifting", "hamper", "festive_gifting"]),
        B2BLead.division.in_(["gifting", "corporate_gifting", "hamper", "festive_gifting"]),
    ), 1),
    (or_(
        B2BLead.intent_tier == "Warm",
        (B2BLead.intent_score >= 40),
        (B2BLead.coffee_buying_score >= 70),
        B2BLead.segment.in_(["distributor", "wholesaler", "stockist", "supermarket", "modern_trade"]),
        B2BLead.division.in_(["distributor", "wholesaler", "stockist", "supermarket", "modern_trade"]),
    ), 2),
    else_=3
)


def armed() -> bool:
    """The scheduler arm. Default OFF — scheduling dials is deliberate."""
    return (os.getenv(AUTO_AI_CALLING_ENABLED_ENV, "0") or "0").strip().lower() in (
        "1", "true", "yes", "on")


# 17 Nov 2026 22:24 IST (Hiten, call audit, via B-B OUTREACH): "Call them as per
# rotation decided bt cro i think" -> the category-a-day rotation approved 17 Nov
# (/workspace/crm/category_rotation.md, starts Wed 18 Nov), in IST:
#   Mon distributors | Tue supermarkets & chains | Wed HoReCa & caterers |
#   Thu offices & corporate gifting | Fri export importers | Sat follow-ups.
# AI-call picker ORDER only: corporate-gifting / office leads go after every
# other eligible lead except on Thursday, when they are today's focus. Every
# gate (cooling, 168 h cooldown, DND, consent, caps, quiet hours, dispatch-time
# may_place_ai_call) is untouched - this only reorders who is tried first.
# Saturday ("follow-ups on warm replies") has no category boost here.
# Rollback: AI_CALL_CATEGORY_ROTATION=0 (old focus order) or the backup's
# rollback.sh (/opt/purity-revenue-os/backups/call-audit-opener-rotation-20261117-2228).
ROTATION_DAY_CATEGORY: dict[int, str] = {
    0: "distributor",        # Mon
    1: "retail_chains",      # Tue supermarkets & (kirana) chains
    2: "horeca",             # Wed HoReCa & caterers
    3: "offices_gifting",    # Thu offices & corporate gifting
    4: "exports",            # Fri export importers
    5: "",                   # Sat follow-ups: no category boost
    6: "",                   # Sun: no calls
}
GIFTING_KEYS = frozenset({"corporate_gifting", "gifting", "hamper", "festive_gifting", "gift"})
OFFICE_KEYS = frozenset({"corporate_office", "corporate", "office_pantry"})


def rotation_enabled() -> bool:
    return (os.getenv("AI_CALL_CATEGORY_ROTATION", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def rotation_day_category(now_utc: datetime | None = None) -> str:
    """Today's rotation category (IST weekday). now_utc is naive UTC."""
    ist = (now_utc or datetime.utcnow()) + timedelta(hours=5, minutes=30)
    return ROTATION_DAY_CATEGORY.get(ist.weekday(), "")


# festive_priority.GIFTING_NAME_RE carries literal backspace bytes and never
# matches (pre-existing, left as is), so the rotation uses its own name check.
_GIFT_NAME_RE = __import__("re").compile(r"\b(gifts?|gifting|hampers?)\b", __import__("re").I)


def is_gifting_or_office(lead) -> bool:
    from app.services.festive_priority import category_key
    key = category_key(lead)
    if key in GIFTING_KEYS or key in OFFICE_KEYS:
        return True
    return key == "" and bool(_GIFT_NAME_RE.search(getattr(lead, "company", None) or ""))


def _rotation_match(lead, cat: str) -> bool:
    from app.services.festive_priority import is_category_match
    if not cat:
        return False
    if cat == "offices_gifting":
        return is_gifting_or_office(lead)
    if cat == "exports":
        return is_category_match(lead, "exports_institutional") and not is_gifting_or_office(lead)
    return is_category_match(lead, cat) and not is_gifting_or_office(lead)



def has_high_coffee_intent(lead) -> bool:
    """24 Nov 2026 (Hiten): High coffee buying intent B2B leads bypass rotation days and are reached ASAP."""
    if getattr(lead, "coffee_buying_score", 0) and (lead.coffee_buying_score or 0) >= 60:
        return True
    if getattr(lead, "intent_score", 0) and (lead.intent_score or 0) >= 40:
        return True
    tier = str(getattr(lead, "intent_tier", "") or "").strip().lower()
    if tier in ("warm", "priority a", "priority b", "hot", "high"):
        return True
    try:
        from app.services.festive_priority import coffee_fit_tier
        if coffee_fit_tier(lead) == "CONFIRMED":
            return True
    except Exception:
        pass
    if getattr(lead, "email_sequence_last_sent", None) is not None:
        return True
    if str(getattr(lead, "outreach_stage", "") or "").lower() in ("email_sent", "email_sent"):
        return True
    if str(getattr(lead, "status", "") or "").upper() == "EMAIL_SENT":
        return True
    return False

def rotation_keys(lead, now_utc: datetime | None = None) -> tuple[int, int]:
    if has_high_coffee_intent(lead):
        return 0, 0
    """(off_day_rank, focus_rank) - lower is dialled first.
    off_day_rank 1 = gifting/office lead on a non-Thursday (after everyone else).
    focus_rank 0 = matches today's rotation category."""
    from app.services.festive_priority import category_focus_rank, active_focus_category
    if not rotation_enabled():
        return 0, category_focus_rank(lead)
    cat = rotation_day_category(now_utc)
    off_day = 1 if (cat != "offices_gifting" and is_gifting_or_office(lead)) else 0
    # An explicit CATEGORY_FOCUS override (not auto) still steers the focus boost.
    cfg = (os.getenv("CATEGORY_FOCUS", "auto") or "auto").strip().lower()
    if cfg != "auto":
        return off_day, (0 if active_focus_category() and category_focus_rank(lead) == 0 else 1)
    return off_day, (0 if _rotation_match(lead, cat) else 1)


SLOT_MIX_ENV = "AI_TIER_C_SLOT_MIX_ENABLED"   # 4 Dec 2026 tweak 3 (default ON)


def tier_c_slot_mix(now_utc: datetime | None = None) -> str | None:
    """'C_FIRST' 13:00-16:00 IST, 'OTHERS_FIRST' 09:30-13:00 and 17:00-18:30 IST, else None (16:00-17:00 and
    outside hours keep the standard order)."""
    if (os.environ.get(SLOT_MIX_ENV, "1") or "1").strip().lower() in ("0", "false", "off", "no"):
        return None
    t = ((now_utc or datetime.utcnow()) + timedelta(hours=5, minutes=30))
    m = t.hour * 60 + t.minute
    if 13 * 60 <= m < 16 * 60:
        return "C_FIRST"
    if 9 * 60 + 30 <= m < 13 * 60 or 17 * 60 <= m < 18 * 60 + 30:
        return "OTHERS_FIRST"
    return None


def _is_first_dial(lead) -> bool:
    return not int(getattr(lead, "ai_call_count", 0) or 0) and getattr(lead, "last_call_date", None) is None


def _dp7p_rank(lead) -> int:
    try:
        from app.services import dial_priority_7day as _d
        return _d.priority_rank(lead)
    except Exception:  # noqa: BLE001
        return 9


def select_call_candidates(db, limit: int | None = None, rotation_now: datetime | None = None) -> list:
    """The dial queue for one cycle, prioritized by urgency, commercial tier and permission:

    Priority order:
      1. Explicit requested callbacks due now (lead requested exact time / 15-min retry) — highest priority;
      2. Retry-eligible AI_NO_ANSWER leads (cooldown passed) — prioritized by commercial tier;
      3. Never-called ELIGIBLE cold leads — prioritized by festive category (distributors/wholesalers -> supermarkets/modern trade -> hotels -> caterers -> corporates -> cafes/restaurants -> kirana; founder change 7 Oct 16:36 IST).

    Explicit requested callbacks always take precedence over general retries and cold leads.
    """
    from app.services import identity

    now = datetime.utcnow()

    from app.services.outbound_cohort import _call_cold_enabled, _cold_outreach_enabled, allow_list_ids, call_refusal
    from app.services.outbound_calling_policy import public_listing_enabled
    allowed_ids = sorted(allow_list_ids()) or [-1]
    base_dialable_filter = (
        *(() if ((_cold_outreach_enabled() and _call_cold_enabled()) or public_listing_enabled()) else (B2BLead.id.in_(allowed_ids),)),
        (B2BLead.do_not_call.is_(False) | B2BLead.do_not_call.is_(None)),
        B2BLead.phone.isnot(None),
        B2BLead.phone != "",
        # SHARED_QUARANTINE (6 Oct, reversible): phone is on record for 5+ other
        # leads; excluded from the AI CALL queue only. Email is unaffected.
        # 3 Nov 2026 (Hiten "pause, fix, resume"): QUARANTINED (shared-directory
        # phone) leads are skipped too; before this only SHARED_QUARANTINE was.
        B2BLead.phone_trust.is_(None) | B2BLead.phone_trust.notin_(["INVALID", "SHARED_QUARANTINE", "QUARANTINED", "SIP_INVALID", "DEAD_SERIES"]),
        # Lifetime ai_call_count is not a terminal filter. The dispatch gate
        # applies a rolling 3-per-30-day cooling window and keeps no-answer leads open.
        # 7 Oct 2026: DISQUALIFIED (not a fit) / CLOSED_LOST / DO_NOT_CONTACT rows and
        # opted-out contacts never enter the dial queue (status alone used to be ignored).
        B2BLead.status.is_(None) | B2BLead.status.notin_(["DISQUALIFIED", "CLOSED_LOST", "DO_NOT_CONTACT"]),
        B2BLead.outreach_stage.is_(None) | B2BLead.outreach_stage.notin_(["CLOSED_NO_FIT"]),
        B2BLead.contact_status.is_(None) | B2BLead.contact_status.notin_(["OPTED_OUT", "DO_NOT_CONTACT"]),
        # 20 Dec 2026 leak guard: hygiene-flagged rows (duplicate/shared/
        # artefact/fixture) never enter the dial queue. WA_UNDELIVERABLE is
        # a WhatsApp-only flag and must not block calls (triple-retry leads).
        B2BLead.hygiene_flag.is_(None) | (B2BLead.hygiene_flag == "WA_UNDELIVERABLE"),
    )

    # 1. Explicit requested callbacks (highest priority)
    explicit_cb_q = (
        db.query(B2BLead)
        .filter(
            *base_dialable_filter,
            or_(
                B2BLead.outreach_stage.in_([AI_NO_ANSWER, "AI_CALLBACK_REQUESTED", "FOUNDER_CALL_REQUESTED", "AI_CALL_ATTEMPTED"]),
                B2BLead.call_outcome_last.in_(["CALLBACK_REQUESTED", "HUMAN_HANDOFF"]),
            ),
            or_(
                B2BLead.founder_callback_window.isnot(None),
                (B2BLead.callback_retry_count.isnot(None) & (B2BLead.callback_retry_count > 0)),
            ),
            or_(
                (B2BLead.ai_retry_after.isnot(None) & (B2BLead.ai_retry_after <= now)),
                B2BLead.ai_retry_after.is_(None),
            ),
        )
        .order_by(B2BLead.ai_retry_after.asc().nullsfirst(), PRIORITY_SEGMENT_CASE.asc())
    )
    raw_explicit = explicit_cb_q.all()
    # 3 Nov 2026 fix 3 (Hiten 11:49 IST): unproven scraped +91 6-series numbers
    # are held out of the queue until a free check proves them.
    from app.services.call_intelligence.six_series_hold import hold_reason as _six_hold

    def _held(l):
        try:
            return bool(_six_hold(db, l))
        except Exception:  # noqa: BLE001
            # A failed safety-hold lookup must never admit a number to the dial queue.
            return True
    # 13 Nov 2026: a callback lead was re-dialled every 2-5 minutes because the
    # explicit-callback branch only required a free slot. Honour the promised
    # follow-up date and keep a minimum spacing between dials to one lead.
    _cb_gap_min = int(os.getenv("AI_CALL_CALLBACK_MIN_GAP_MIN", "45") or 45)
    _cb_cutoff = now - timedelta(minutes=max(1, _cb_gap_min))
    _today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")

    def _cb_spacing_ok(lead):
        nf = str(getattr(lead, "next_followup_date", None) or "")[:10]
        if nf and nf > _today_ist:
            return False
        last = getattr(lead, "last_call_date", None)
        if last is not None and last > _cb_cutoff:
            return False
        return True

    explicit_cb_leads = [l for l in raw_explicit if not identity.is_fabricated_pattern(l.phone)
                     and identity.is_voice_dialable(l.phone) and not _held(l)]  # 27 Oct: mobiles + geographic landlines (voice rule)
    explicit_cb_leads = [l for l in explicit_cb_leads if _cb_spacing_ok(l)]
    # 15 Nov 2026 (Hiten via B-B OUTREACH 13:59 IST): a non-NULL window is not
    # a callback. Granate's 2 Nov window kept it "due" all of 14 Nov (7+ dials).
    # Only a fresh, not-yet-attempted, already-due callback is explicit, and
    # the per-lead daily cap / minimum gap applies here too.
    from app.services import founder_call_pipeline as _fcp

    def _explicit_due(lead):
        if not _fcp.is_explicit_callback(lead, now=now):
            return False
        # 23 Nov 2026 (coldretry): callback_due_at / daily_attempt_refusal are
        # absent from the live founder_call_pipeline since ~13:00 IST today; an
        # AttributeError here would end the whole cycle. Use them when present,
        # else the requested time itself (the 45-min spacing above still applies).
        _due_fn = getattr(_fcp, "callback_due_at", None)
        if _due_fn is not None:
            due = _due_fn(lead, now=now)
        else:
            due = _fcp.parse_callback_datetime(getattr(lead, "founder_callback_window", "") or "", now=now)
            if due is not None and due.tzinfo is not None:
                from datetime import timezone as _tz
                due = due.astimezone(_tz.utc).replace(tzinfo=None)
        # 23 Nov 2026 (CALLBACK_OVERRIDES_CATEGORY_DAY=False): the requested
        # callback waits for the category's next rotation day.
        from app.services import cold_retry_policy as _crp_cb
        if not _crp_cb.callback_overrides_category_day():
            _moved = _crp_cb.callback_due_utc(lead, now=now)
            if _moved is not None and (due is None or _moved > due):
                due = _moved
        if due is not None and due > now:
            return False
        _cap_fn = getattr(_fcp, "daily_attempt_refusal", None)
        return _cap_fn is None or _cap_fn(lead, now=now, db=db) is None
    explicit_cb_leads = [l for l in explicit_cb_leads if _explicit_due(l)]
    explicit_ids = {l.id for l in explicit_cb_leads}

    # 0. 4 Dec 2026 9 PM IST (Hiten 8:57 PM via Vrini): date-scoped WARM-FIRST list
    # (config/warm_first_list.json, valid_date = today IST) goes ahead of every tier. Same
    # base_dialable_filter, voice / fabricated / 6-series checks and per-lead 2/day + gap as the
    # warm tier; a named callback slot is kept (the lead waits for it); founder-owned leads are
    # still removed by WarmIndex below unless the entry explicitly waives it; standing rules,
    # call_refusal and may_place_ai_call re-check at dispatch. Lifts only the 7-day repeat rule.
    # Kill switch: AI_WARM_FIRST_LIST_ENABLED=0.
    wf_leads = []
    try:
        from app.services.call_intelligence import warm_first_list as _wfl
        if _wfl.enabled():
            _wf_pick, _wf_skip = _wfl.select(db, base_dialable_filter, now=now)
            for l in _wf_pick:
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    continue
                if _fcp.daily_attempt_refusal(l, now=now, db=db) is not None:
                    continue
                wf_leads.append(l)
    except Exception:  # noqa: BLE001 - this tier never breaks the rest of the queue
        wf_leads = []
    wf_ids = {l.id for l in wf_leads}

    # 0b. 16 Dec 2026 (Hiten t925u "yes" + t926u "all", 9:17 PM IST): MORNING CALL LIST
    # (config/morning_call_list.json, today's IST date, pushed from the evening learning log's
    # "9:30 AM call order"). Right behind due lead-requested callbacks, ahead of catalogue / warm /
    # new-lead / cold tiers; first dial of the day per lead only. Same base filter, voice / fabricated /
    # 6-series checks and per-lead 2/day + gap as the other tiers; holds, founder-owned, named slots
    # and non-standard scheduled retries are kept (call_intelligence/morning_call_list.py).
    # Kill switch: AI_MORNING_CALL_LIST_ENABLED=0.
    ml_leads = []
    try:
        from app.services.call_intelligence import morning_call_list as _mcl
        if _mcl.enabled():
            _ml_pick, _ml_skip = _mcl.select(db, base_dialable_filter, now=now)
            for l in _ml_pick:
                if l.id in explicit_ids or l.id in wf_ids:
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    _ml_skip.append((l.id, "not voice-dialable / fabricated / 6-series hold"))
                    continue
                _ml_cap = _fcp.daily_attempt_refusal(l, now=now, db=db)
                if _ml_cap is not None:
                    _ml_skip.append((l.id, "daily cap/gap: %s" % _ml_cap))
                    continue
                ml_leads.append(l)
            _mcl.log_once([l.id for l in ml_leads], _ml_skip, now)
    except Exception:  # noqa: BLE001 - this tier never breaks the rest of the queue
        ml_leads = []
    ml_ids = {l.id for l in ml_leads}

    # 1a. 3 Dec 2026 (Hiten t830u via B-B Conversion): catalogue follow-up calls.
    # Leads that already received the catalogue are called 3 days after delivery,
    # Mon-Sat 09:30-19:00 IST, unanswered -> later day + different time slot,
    # 4 unanswered -> park 30 days (call_intelligence/catalogue_followup_call.py).
    # Same base_dialable_filter, voice / 6-series / daily-cap checks as the warm
    # tier; founder-owned leads are removed by WarmIndex below and
    # may_place_ai_call re-checks at dispatch. Kill switch: AI_CATALOGUE_FOLLOWUP_ENABLED=0.
    cat_fu_leads = []
    _cfc = None
    try:
        from app.services.call_intelligence import catalogue_followup_call as _cfc
        if _cfc.enabled():
            for l in _cfc.select_due(db, base_dialable_filter, now=now):
                if l.id in explicit_ids:
                    _cfc._log_decision(l, "SKIP", "PICKER", "explicit callback tier owns it", now)
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    _cfc._log_decision(l, "SKIP", "PICKER", "not voice-dialable / held", now)
                    continue
                _dar = _fcp.daily_attempt_refusal(l, now=now, db=db)
                if _dar is not None:
                    _cfc._log_decision(l, "SKIP", "PICKER", "daily attempt cap/gap: %s" % _dar, now)
                    continue
                cat_fu_leads.append(l)
    except Exception:  # noqa: BLE001 - this tier never breaks the rest of the queue
        cat_fu_leads = []
    cat_fu_ids = {l.id for l in cat_fu_leads}

    # 1b. 2 Dec 2026 (Hiten t372u "fix remaining"): due / overdue WARM follow-ups
    # (INTERESTED, WHATSAPP_OPT_IN, sample/meeting asked) go right after explicit
    # callbacks and ahead of every cold / retry dial, ordered by urgency then
    # Abohar radius ring then distance. Only leads that pass base_dialable_filter
    # (DNC, opt-out, phone trust, status), the voice/fabricated/6-series checks and
    # the per-lead 2/day cap + 180/45-min gap enter; founder-owned leads are still
    # removed by WarmIndex below and may_place_ai_call re-checks at dispatch.
    # Kill switch: AI_CALL_WARM_FOLLOWUP_PRIORITY=0.
    warm_fu_leads = []
    try:
        if _fcp.warm_followup_enabled():
            from app.services.lead_ordering import radius_ring as _ring, distance_val as _dv
            from app.services.warm_call_policy import cold_override as _cold_ov
            _wq = (
                db.query(B2BLead)
                .filter(
                    *base_dialable_filter,
                    B2BLead.next_followup_date.isnot(None),
                    B2BLead.outreach_stage.isnot(None),
                    B2BLead.outreach_stage.notin_(sorted(_fcp.WARM_FOLLOWUP_EXCLUDED_STAGES)),
                    or_(
                        B2BLead.call_outcome_last.in_(sorted(_fcp.WARM_FOLLOWUP_OUTCOMES)),
                        B2BLead.outreach_stage == "AI_INTEREST_DETECTED",
                    ),
                )
            )
            for l in _wq.all():
                if l.id in explicit_ids or l.id in cat_fu_ids or not _fcp.warm_followup_reason(l, now=now):
                    continue
                # 3 Dec 2026: a catalogue-sent lead follows the catalogue cadence instead.
                if _cfc is not None and _cfc.enabled() and _cfc.owns(db, l, now=now):
                    continue
                if _cold_ov(l):
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    continue
                if _fcp.daily_attempt_refusal(l, now=now, db=db) is not None:
                    continue
                warm_fu_leads.append(l)
            warm_fu_leads.sort(key=lambda l: (_fcp.warm_followup_urgency(l, now), _ring(l), _dv(l), l.id))
    except Exception:  # noqa: BLE001 - the warm tier never breaks the cold queue
        warm_fu_leads = []
    warm_fu_ids = {l.id for l in warm_fu_leads}

    # 1c. 4 Dec 2026 (Hiten 1:50 PM IST via B-B Conversion): UNANSWERED-RETRY follow-up for leads with
    # NO catalogue whose earlier AI dials never reached a conversation (busy / no answer / not reachable /
    # SIP pre-ring failure / hang-up with no outcome). After callbacks, catalogue and warm follow-ups,
    # before generic cold. Not subject to the 7-day repeat rule, the category-day gate or the 3-in-30 /
    # 168 h cooldown; no attempt cap, no park; slot rotation + 2/day + working hours + every exclusion.
    # Kill switch: AI_UNANSWERED_RETRY_FOLLOWUP_ENABLED=0.
    unans_leads = []
    unans_over_ids: set = set()   # 4 Dec 2026 tweak 2: tier C leads held back by the daily cap
    _unans = None
    try:
        from app.services.call_intelligence import unanswered_retry_followup as _unans
        if _unans.enabled():
            _unans_all, _unans_room = _unans.select_due(db, base_dialable_filter, now=now, defer_cap=True)
            for l in _unans_all:
                if _unans_room is not None and len(unans_leads) >= _unans_room:
                    unans_over_ids.add(l.id)      # tweak 2: held back by the daily cap (applied after the filters below)
                    continue
                if l.id in explicit_ids or l.id in cat_fu_ids or l.id in warm_fu_ids:
                    continue
                if getattr(l, "ai_retry_after", None) is not None and l.ai_retry_after > now:
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    continue
                if _fcp.daily_attempt_refusal(l, now=now, db=db) is not None:
                    continue
                unans_leads.append(l)
    except Exception:  # noqa: BLE001 - this tier never breaks the rest of the queue
        unans_leads = []
    unans_ids = {l.id for l in unans_leads}

    # 1d. 20 Dec 2026 (Hiten triple-retry): busy/no-answer/hung-up/incomplete
    # leads due in this morning/afternoon/evening slot, ahead of generic cold.
    triple_leads = []
    try:
        from app.services import triple_retry as _tr
        if _tr.enabled():
            # Most-recent first, bounded scan; positive-history leads first.
            # Daily tier cap keeps retries from starving warm/new dials.
            _tq = (db.query(B2BLead).filter(
                *base_dialable_filter,
                B2BLead.call_outcome_last.in_(sorted(_tr.RETRYABLE)),
            ).order_by(B2BLead.last_call_date.desc().nullslast()).limit(300))
            _triple_cap = max(1, int(os.getenv("AI_CALL_TRIPLE_RETRY_DAILY_CAP", "60") or 60))
            for l in _tq.all():
                if len(triple_leads) >= _triple_cap:
                    break
                if l.id in explicit_ids or l.id in cat_fu_ids or l.id in warm_fu_ids:
                    continue
                _owned, _due, _why = _tr.gate(l, now=now, db=db)
                if not (_owned and _due):
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    continue
                if _fcp.daily_attempt_refusal(l, now=now, db=db) is not None:
                    continue
                triple_leads.append(l)
    except Exception:
        triple_leads = []
    triple_ids = {l.id for l in triple_leads}

    remaining_limit = (limit - len(explicit_cb_leads)) if limit is not None else None

    # 2. General retries (Daily rotation, prioritized by Commercial Tier)
    retry_leads = []
    from app.services import cold_retry_policy as _crp
    _crp_on = _crp.enabled()
    if limit is None or limit > 0:
        retry_q = (
            db.query(B2BLead)
            .filter(
                *base_dialable_filter,
                B2BLead.outreach_stage == AI_NO_ANSWER,
                ~B2BLead.id.in_(explicit_ids) if explicit_ids else True,
                # 23 Nov 2026 (Hiten, category-day retries): with the policy on,
                # unreached leads are gated by cold_retry_policy.refusal below
                # (category day, 3 slots, 7 calling days per number), not by the
                # 168 h cooldown / ai_retry_after. AI_CALL_COLD_RETRY_POLICY=0 restores this filter.
                or_(
                    B2BLead.ai_retry_after.is_(None),
                    B2BLead.ai_retry_after <= now,
                ),
                True if _crp_on else or_(
                    (B2BLead.ai_retry_after.isnot(None) & (B2BLead.ai_retry_after <= now)),
                    (B2BLead.ai_retry_after.is_(None) & B2BLead.last_call_date.isnot(None) & (B2BLead.last_call_date <= now - timedelta(hours=AI_CALL_RETRY_COOLDOWN_HOURS))),
                ),
            )
            .order_by(
                B2BLead.ai_retry_after.asc().nullslast(),
                PRIORITY_SEGMENT_CASE.asc(),
                B2BLead.last_call_date.asc().nullslast()
            )
        )
        raw_retries = retry_q.all()
        from app.services.founder_call_pipeline import classify_meaningful_conversation
        retry_leads = [
            l for l in raw_retries
            if not identity.is_fabricated_pattern(l.phone)
            and identity.is_voice_dialable(l.phone)
            and not _held(l)
            and not (l.call_outcome_last and classify_meaningful_conversation(l.call_outcome_last, transcript=l.call_transcript or ""))
        ]
        if _crp_on:
            retry_leads = [l for l in retry_leads if has_high_coffee_intent(l) or _crp.refusal(l, db, now=now) is None]


    # 3. Cold eligible leads (Festive category priority: distributors/wholesalers -> supermarkets/modern trade -> hotels -> caterers -> corporates/pantry -> cafes/restaurants -> kirana)
    cold_leads = []
    if limit is None or limit > 0:
        cold_q = (
            db.query(B2BLead)
            .filter(
                *base_dialable_filter,
                or_(
                    B2BLead.outreach_stage == ELIGIBLE,
                    B2BLead.outreach_stage.is_(None),
                    B2BLead.outreach_stage == "email_sent",
                    B2BLead.outreach_stage == "EMAIL_SENT",
                    B2BLead.status == "EMAIL_SENT",
                    B2BLead.email_sequence_last_sent.isnot(None),
                ),
                or_(B2BLead.outreach_stage.is_(None), B2BLead.outreach_stage != "CLOSED_NO_FIT"),
                or_(B2BLead.ai_retry_after.is_(None), B2BLead.ai_retry_after <= now),
                or_(B2BLead.ai_call_count == 0, B2BLead.ai_call_count.is_(None)),
                B2BLead.last_call_date.is_(None),
            )
            .order_by(
                BUYING_INTENT_CASE.asc(),
                PRIORITY_SEGMENT_CASE.asc(),
                B2BLead.intent_score.desc().nullslast(),
                B2BLead.coffee_buying_score.desc().nullslast(),
                B2BLead.id.desc(),
            )
        )
        raw_cold = cold_q.all()
        cold_leads = [l for l in raw_cold if not identity.is_fabricated_pattern(l.phone)
                     and identity.is_voice_dialable(l.phone) and not _held(l)]  # 27 Oct: mobiles + geographic landlines (voice rule)
        # 23 Nov 2026 (Hiten 5:10 PM "Call on that day only"): never-called cold
        # leads only on their category day too (AI_CALL_DAY_GATE_FIRST_DIALS=0 lifts).
        if _crp.first_dial_gate_enabled():
            cold_leads = [l for l in cold_leads if has_high_coffee_intent(l) or _crp.refusal(l, db, now=now) is None]

    # FESTIVE-FIRST MERGE (founder-approved 6 Oct): festive category rank is the
    # primary key across due retries AND cold leads (distributors/wholesalers ->
    # supermarkets/modern trade -> hotels -> caterers -> corporates/pantry ->
    # cafes/restaurants -> kirana; founder change 7 Oct 16:36 IST). Within a
    # category: due retries first (earliest retry time, existing order), then cold
    # leads (existing intent/segment order). Retry spacing is untouched: only
    # retries already past ai_retry_after / cooldown are in retry_leads.
    # Explicit requested callbacks stay ahead of everything (time commitments).
    # INSTANT-COFFEE FIT (8 Oct): within a festive rank, CONFIRMED before LIKELY
    # (coffee_fit_rank 0 < 1), then due retries before cold, then existing order.
    from app.services.festive_priority import (
        festive_rank as _festive_rank,
        coffee_fit_rank as _coffee_fit_rank,
        category_focus_rank as _cat_focus,
    )
    # 14 Oct: +91 6xxxx numbers were rejected by the carrier 21 of 29 times
    # (1 connect) - dial them after other numbers in the same rank, not never.
    def _risk(l):
        d = "".join(ch for ch in (l.phone or "") if ch.isdigit())
        return 1 if (len(d) == 12 and d[2] == "6") else 0
    # 14 Oct FIT GATE (founder-approved): instant-coffee fit tier is now the
    # PRIMARY key - CONFIRMED/LIKELY first, unassessed next, UNLIKELY last.
    # Rollback: AI_CALL_FIT_GATE=0 (then the old festive-first order applies).
    from app.services.festive_priority import fit_gate_rank as _fit_gate
    # 17 Nov 2026 (Hiten, rotation): off-day gifting/office leads sort after all
    # others; today's rotation category replaces the old day-focus boost.
    # rotation_now (naive UTC) only lets a dry run pick the weekday.
    def _rot(l):
        return rotation_keys(l, rotation_now or now)
    # 24 Nov 2026 (Hiten: If B2B leads have gotten an email, outreach starts itself immediately - prioritized at front of dial pool)
    def _urgency(l):
        # 0 = High Coffee Buying Intent (reaches ASAP, bypasses rotation), 1 = Standard rotation lead
        return 0 if has_high_coffee_intent(l) else 1
    # 27 Nov 2026 (Hiten founder pivot: target small new businesses & institutions first for higher conversion)
    # 27 Nov 2026 (Hiten directive: Radius-wise progressive rings: local-first!)
    def _territory_rank(l):
        d = getattr(l, "distance_from_origin", None)
        if d is not None:
            if d <= 5:
                return 0
            elif d <= 15:
                return 1
            elif d <= 30:
                return 2
            elif d <= 50:
                return 3
            elif d <= 100:
                return 4
            else:
                return 5
        from app.services import territory as _terr
        terr = _terr.territory_of(l)
        ranks = {"R1_0_5": 0, "R2_5_15": 1, "R3_15_30": 2, "R4_30_50": 3, "R5_50_100": 4, "PUNJAB_BELT": 5, "DELHI_NCR": 5}
        return ranks.get(terr, 6)

    def _dist_val(l):
        d = getattr(l, "distance_from_origin", None)
        return float(d) if d is not None else 999.0

    def _intent_tier_rank(l):
        if has_high_coffee_intent(l):
            return 0
        score = getattr(l, "coffee_buying_score", 0) or 0
        if score >= 60:
            return 0
        elif score >= 40:
            return 1
        return 2

    from app.services.lead_ordering import ring_category_small_key as _rcs_base

    # 1 Dec 2026 (Hiten t368u): call channel for the learned tie-break (buyer-type
    # best IST slot). Only reorders inside Hiten's ring > category > new/small key;
    # every dial gate below (call_refusal, 3-in-30, cooldown, warm-only, 2/day) is unchanged.
    def _rcs_key(l, now_utc=None):
        return _rcs_base(l, now_utc=now_utc, channel="call")
    _rot_now = rotation_now or now
    # 2 Dec 2026 (Hiten t378u, TOD retry rotation): inside the same radius ring
    # and today's-category rank, fresh never-dialled leads go before unanswered
    # retries (whose current bucket cold_retry_policy already approved), so the
    # current city is worked through morning/afternoon/evening before the next
    # ring. AI_CALL_TOD_RETRY_ROTATION=0 restores the old key exactly.
    _tod_order = _crp.tod_enabled()

    def _ring_key(l, fresh):
        k = _rcs_key(l, now_utc=_rot_now)
        if not _tod_order:
            return k
        return tuple(k[:2]) + (0 if fresh else 1,) + tuple(k[2:])
    # Ring > category > new/small ordering, then urgency/fit/retry tie-breakers
    pool = [((_ring_key(l, False), _urgency(l), _intent_tier_rank(l), _festive_rank(l), _rot(l)[0], _fit_gate(l), _rot(l)[1], _risk(l), _coffee_fit_rank(l), 0, i), l) for i, l in enumerate(retry_leads)]
    pool += [((_ring_key(l, True), _urgency(l), _intent_tier_rank(l), _festive_rank(l), _rot(l)[0], _fit_gate(l), _rot(l)[1], _risk(l), _coffee_fit_rank(l), 1, i), l) for i, l in enumerate(cold_leads)]
    pool.sort(key=lambda kv: kv[0])
    # 16 Dec 2026 (Hiten 2:22 PM IST): lead-hunt leads labelled intent=high rank ahead of
    # the ring / distance keys inside this pool (stable). Later tier splits keep this
    # relative order. Ordering only; gates unchanged. Kill switch: HUNT_HIGH_INTENT_FIRST=0.
    try:
        from app.services.lead_ordering import hunt_high_intent_rank as _hhi
        pool.sort(key=lambda kv: _hhi(kv[1]))
    except Exception:  # noqa: BLE001 - ordering only
        pass
    # 20 Dec 2026 CONVERSION_REWEIGHT (Hiten: close all leaks): audit showed
    # HoReCa 3.3% / retail 6.7% positive vs corporate+distributor+corporate_office
    # 530 dials for 5 positives. Stable-sort the cold/retry pool only (callbacks,
    # warm, catalogue tiers untouched): HoReCa/retail/kirana/supermarket with
    # coffee score >=40 first; corporate/distributor/corporate_office/institutional
    # without a named decision-maker last. Ordering only; all gates unchanged.
    # Kill switch: AI_CALL_CONVERSION_REWEIGHT=0.
    if os.getenv("AI_CALL_CONVERSION_REWEIGHT", "1") != "0":
        _GOOD = {"cafe", "bakery", "coffee_shop", "restaurant", "bistro", "dhaba",
                 "hotel", "resort", "guest_house", "hotel_canteen", "caterer",
                 "catering", "banquet", "banquet_hall", "supermarket", "supermart",
                 "hypermarket", "modern_trade", "grocery_chain", "retail_chain",
                 "retail_kirana", "kirana_store", "grocery", "retail"}
        _BAD = {"corporate", "corporate_office", "corporate_gifting", "gifting",
                "hamper", "distributor", "wholesaler", "wholesale", "stockist",
                "super_stockist", "institutional_buyer", "education", "college",
                "school", "university", "hospital", "clinic", "office_pantry",
                "pantry", "facility_management", "government"}
        def _seg(l):
            return {str(getattr(l, f, "") or "").lower()
                    for f in ("searched_category", "segment", "division")}
        def _rw_key(l):
            seg = _seg(l)
            named = bool((getattr(l, "contact_name", "") or "").strip()
                         or (getattr(l, "decision_maker", "") or "").strip())
            score = getattr(l, "coffee_buying_score", 0) or 0
            if seg & _BAD and not named:
                return 2
            if seg & _GOOD and score >= 40:
                return 0
            return 1
        pool.sort(key=lambda kv: _rw_key(kv[1]))
    merged = [l for _, l in pool]
    _general = [l for l in merged if l.id not in warm_fu_ids and l.id not in explicit_ids and l.id not in cat_fu_ids
                and l.id not in unans_ids and l.id not in triple_ids
                and l.id not in unans_over_ids]
    # 3 Dec 2026 (Hiten t525u "A to e" via Vrini): dial priority + 7-day repeat exclusion.
    # Order: due callbacks > catalogue follow-ups > due warm follow-ups > INTERESTED >
    # lead_hunt > cold. Leads dialled in the last 7 days are dropped from the general/cold
    # pool (due callbacks, catalogue cadence and warm follow-ups keep their own tiers);
    # may_place_ai_call re-checks. Kill switch: AI_DIAL_PRIORITY_7DAY_ENABLED=0.
    try:
        from app.services import dial_priority_7day as _dp7
        _general = _dp7.order_and_filter(_general, db, now=now)
    except Exception:  # noqa: BLE001 - never breaks the queue; the pre-dial gate still applies
        pass
    # 4 Dec 2026: the unanswered-retry tier sits after due callbacks, catalogue and warm follow-ups and
    # BEFORE generic cold. INTERESTED and lead_hunt leads (3 Dec priority order) keep their place ahead of
    # it, so a fresh lead-hunt lead (e.g. #3110) is never starved behind hundreds of retries.
    _gen_pri, _gen_rest = [], _general
    try:
        from app.services import dial_priority_7day as _dp7p
        if _dp7p.enabled():
            _gen_pri = [l for l in _general if _dp7p.priority_rank(l) <= 1]
            _gen_rest = [l for l in _general if _dp7p.priority_rank(l) > 1]
    except Exception:  # noqa: BLE001
        _gen_pri, _gen_rest = [], _general
    _head = (explicit_cb_leads
             + [l for l in ml_leads if l.id not in explicit_ids]          # 16 Dec 2026: morning call list
             + [l for l in cat_fu_leads if l.id not in ml_ids]
             + [l for l in warm_fu_leads if l.id not in cat_fu_ids and l.id not in ml_ids]
             + [l for l in triple_leads if l.id not in ml_ids])
    if ml_ids:
        _gen_pri = [l for l in _gen_pri if l.id not in ml_ids]
        _gen_rest = [l for l in _gen_rest if l.id not in ml_ids]
        unans_leads = [l for l in unans_leads if l.id not in ml_ids]
    if wf_ids:
        # 4 Dec 2026 9 PM: warm-first list ahead of everything; drop its leads from every later tier.
        _head = wf_leads + [l for l in _head if l.id not in wf_ids]
        _gen_pri = [l for l in _gen_pri if l.id not in wf_ids]
        _gen_rest = [l for l in _gen_rest if l.id not in wf_ids]
        unans_leads = [l for l in unans_leads if l.id not in wf_ids]
    # 7 Dec 2026 (Hiten 2:35 PM + 2:42 PM IST): DAILY NEW-LEAD tier. Up to 30 never-called
    # leads a day (today's cold-email list first, then fresh lead-hunt leads in ring order),
    # right after due callbacks / catalogue / warm follow-ups. Once the day's room is used,
    # other never-called leads are dropped from the general queue (follow-ups are outside
    # the 30). Kill switch: AI_DAILY_NEW_LEADS_ENABLED=0. See call_intelligence/daily_new_leads.py.
    try:
        from app.services.call_intelligence import daily_new_leads as _dnl
        if _dnl.enabled():
            _nl_room = _dnl.room(db, now)
            _head_ids = {l.id for l in _head}
            _nl_leads = []
            for l in _dnl.select(db, base_dialable_filter, now=now):
                if len(_nl_leads) >= _nl_room:
                    break
                if l.id in _head_ids:
                    continue
                if identity.is_fabricated_pattern(l.phone) or not identity.is_voice_dialable(l.phone) or _held(l):
                    continue
                if _fcp.daily_attempt_refusal(l, now=now, db=db) is not None:
                    continue
                _nl_leads.append(l)
            _nl_ids = {l.id for l in _nl_leads}
            _nl_extra = [max(0, _nl_room - len(_nl_leads))]

            def _nl_keep(l):
                if l.id in _nl_ids:
                    return False
                if _dnl.is_new(l):
                    if _nl_extra[0] <= 0:
                        return False
                    _nl_extra[0] -= 1
                return True
            _gen_pri = [l for l in _gen_pri if _nl_keep(l)]
            unans_leads = [l for l in unans_leads if _nl_keep(l)]
            _gen_rest = [l for l in _gen_rest if _nl_keep(l)]
            _head = _head + _nl_leads
    except Exception:  # noqa: BLE001 - this tier never breaks the rest of the queue
        pass
    _mix = tier_c_slot_mix(now)
    if _mix == "C_FIRST":
        # 13:00-16:00 IST: tier C preferred (INTERESTED stays ahead of it).
        _p0 = [l for l in _gen_pri if _dp7p_rank(l) == 0]
        chosen = _head + _p0 + unans_leads + [l for l in _gen_pri if _dp7p_rank(l) != 0] + _gen_rest
    elif _mix == "OTHERS_FIRST":
        # 09:30-13:00 and 17:00-18:30 IST: catalogue/callbacks/warm (above), INTERESTED, lead_hunt, FIRST dials,
        # then tier C only fills idle capacity (never dead air), then the rest.
        _first = [l for l in _gen_rest if _is_first_dial(l)]
        _first_ids = {l.id for l in _first}
        chosen = (_head + _gen_pri + _first + unans_leads
                  + [l for l in _gen_rest if l.id not in _first_ids])
    else:
        chosen = _head + _gen_pri + unans_leads + _gen_rest
    if unans_over_ids:
        chosen = [l for l in chosen if l.id not in unans_over_ids]
    # 3 Dec 2026: standing never-dial numbers (8591977190) + duplicate-phone rows are
    # dropped at pick time too (may_place_ai_call already refuses them at dispatch).
    try:
        from app.services.call_intelligence.standing_rules import call_blocked as _sr_blocked
        chosen = [l for l in chosen if not _sr_blocked(l)]
    except Exception:  # noqa: BLE001
        pass
    dialable = [lead for lead in chosen if call_refusal(lead, db) is None]
    # 17 Nov 2026 picker fix: skip non-explicit leads already refused by the
    # dispatch gate for rolling 3-per-30-day cooling, or still inside the
    # 168h retry cooldown (AI_CALL_RETRY_COOLDOWN_HOURS, same constant and
    # last_call_date comparison may_place_ai_call uses), so they cannot fill
    # the scan LIMIT. Explicit callbacks are left to their own path.
    # Dispatch still re-checks may_place_ai_call; this does not lower that gate.
    def _blocked_by_gate_spacing(lead):
        if is_explicit_callback(lead, now=now):
            return False
        if lead.id in ml_ids:
            # 16 Dec 2026 morning call list: the 168 h cold cooldown is lifted for the first dial of the
            # day; the rolling 3-in-30 cooling still applies unless the config says respect_3in30=false
            # (or the time-of-day retry rotation governs the lead, as for any unanswered lead).
            try:
                from app.services.call_intelligence import morning_call_list as _mcl_g
                if not _mcl_g.respect_3in30():
                    return False
            except Exception:  # noqa: BLE001
                pass
            recent, _latest = recent_ai_attempt_count(lead, now=now, db=db)
            return recent >= MAX_AI_CALL_ATTEMPTS_PER_LEAD and not _crp.tod_governs(lead, db, now)
        if lead.id in wf_ids:
            # 4 Dec 2026 9 PM warm-first list: 3-in-30 cooling still applies; the 168 h cold retry
            # cooldown (= the 7-day repeat rule) is lifted for the listed date only.
            recent, _latest = recent_ai_attempt_count(lead, now=now, db=db)
            return recent >= MAX_AI_CALL_ATTEMPTS_PER_LEAD
        if lead.id in cat_fu_ids:
            # catalogue follow-up: its own cadence governs (4 Dec: no attempt cap / no park).
            return False
        if lead.id in triple_ids:
            return False
        if lead.id in unans_ids:
            # 4 Dec 2026: unanswered-retry follow-up: its own slot / 2-per-day cadence governs; the 3-in-30
            # cooling and the 168 h cooldown do not apply to this class (re-checked at dispatch).
            return False
        if lead.id in warm_fu_ids:
            # warm follow-up: 3-in-30 cooling still applies; the 168 h COLD retry
            # cooldown does not (2/day cap + 180-min gap were checked above and
            # are re-checked by may_place_ai_call at dispatch).
            recent, _latest = recent_ai_attempt_count(lead, now=now, db=db)
            return recent >= MAX_AI_CALL_ATTEMPTS_PER_LEAD
        # 25 Nov 2026: 3 AI attempts in 30 days cooling rule must skip over blocked leads
        # so later eligible leads still get dialled. Checked before CRP so cooling leads
        # are always skipped.
        recent, _latest = recent_ai_attempt_count(lead, now=now, db=db)
        # 2 Dec 2026 (Hiten t378u): TOD-rotation leads are capped by
        # cold_retry_policy (6 unanswered / number, 2/day, bucket rotation) instead.
        if recent >= MAX_AI_CALL_ATTEMPTS_PER_LEAD and not _crp.tod_governs(lead, db, now):
            return True
        # 23 Nov 2026: unreached leads follow cold_retry_policy (checked above),
        # not the 168 h cooldown.
        if _crp.governs(lead, now):
            return False
        last_call = getattr(lead, "last_call_date", None)
        if last_call and now < last_call + timedelta(hours=AI_CALL_RETRY_COOLDOWN_HOURS):
            return True
        return False
    dialable = [lead for lead in dialable if not _blocked_by_gate_spacing(lead)]
    # 18 Nov 2026 TA-12 (Hiten 11:23 PM IST "Do all 5", plan step 5, via CRO):
    # auto-dial WARM leads only (earlier opt-in/consent, a reply on any channel,
    # or a callback the lead asked for); founder-owned leads never. This only
    # removes leads; the order above (callbacks first, category rotation, fit
    # gate) is kept within the warm leads. Kill switch: AI_CALL_WARM_ONLY=0 or
    # warm_call_policy.WARM_ONLY_DEFAULT=False. voice_router.place_call re-checks.
    from app.services.warm_call_policy import WarmIndex
    _wi = WarmIndex(db)
    dialable = [lead for lead in dialable if _wi.refusal(lead, now=now) is None]
    # 18 Dec 2026: drop leads whose ai_retry_after is still in the future (unless
    # actively exempted by morning_call_list, matching voice_router.place_call)
    # and leads whose call brief would immediately skip them (e.g. WRONG_PERSON /
    # NOT_INTERESTED / DO_NOT_CALL / rude_or_complaint) so they don't consume tick
    # slots or spam WARNING refusals every cycle.
    if dialable:
        _stop_ids: set[int] = set()
        _legacy_stop = frozenset({"NOT_INTERESTED", "WRONG_PERSON", "WRONG_NUMBER", "OPT_OUT", "REJECTED"})
        try:
            from sqlalchemy import text as _sa_text
            _cand_ids = [int(l.id) for l in dialable if getattr(l, "id", None) is not None]
            if _cand_ids:
                _in_list = ",".join(str(i) for i in _cand_ids)
                _rows = db.execute(_sa_text(
                    f"SELECT DISTINCT lead_id FROM call_results "
                    f"WHERE status = 'FINAL' AND lead_id IN ({_in_list}) AND ("
                    f"(outcome IN ('NOT_INTERESTED', 'WRONG_PERSON', 'DO_NOT_CALL') "
                    f"AND confidence IN ('OBSERVED', 'HUMAN_CORRECTED', 'INFERRED')) "
                    f"OR rude_or_complaint = 1)"
                )).fetchall()
                _stop_ids = {int(r[0]) for r in _rows if r[0] is not None}
        except Exception:  # noqa: BLE001 - fail-open on query error; dispatch gate still enforces
            _stop_ids = set()

        def _retry_future_blocked(lead) -> bool:
            rta = getattr(lead, "ai_retry_after", None)
            if rta is None:
                return False
            if getattr(rta, "tzinfo", None) is not None:
                from datetime import timezone as _tz
                rta = rta.astimezone(_tz.utc).replace(tzinfo=None)
            if now >= rta:
                return False
            try:
                from app.services.call_intelligence import morning_call_list as _mcl_rf
                if _mcl_rf.is_active(lead, now):
                    return False
            except Exception:  # noqa: BLE001
                pass
            return True

        dialable = [
            lead for lead in dialable
            if not _retry_future_blocked(lead)
            and lead.id not in _stop_ids
            and (getattr(lead, "call_outcome_last", "") or "").strip().upper() not in _legacy_stop
        ]
    return dialable[:limit] if limit is not None else dialable


# 23 Nov 2026 (TA-13, Hiten "PAUSE,FIX,RESUME" 8:39 PM IST): the worker stops
# QUEUING new AI calls after AI_CALL_QUEUE_CUTOFF_IST (default 18:30 IST) so the
# sidecar queue is empty by 19:00 and the evening safe_restart can run (a call
# queued at 18:59 sat in the pacing queue and was held overnight to 09:30).
# A callback the lead asked for is still queued at its time (Hiten 5:31 PM "a
# lead's requested date or time always comes first"); set
# AI_CALL_QUEUE_CUTOFF_CALLBACKS_EXEMPT=0 to hold those too.
# Kill switch: AI_CALL_QUEUE_CUTOFF=0 (no cutoff, old behaviour).
QUEUE_CUTOFF_ENV = "AI_CALL_QUEUE_CUTOFF"
QUEUE_CUTOFF_TIME_ENV = "AI_CALL_QUEUE_CUTOFF_IST"
QUEUE_CUTOFF_CB_EXEMPT_ENV = "AI_CALL_QUEUE_CUTOFF_CALLBACKS_EXEMPT"
QUEUE_CUTOFF_DEFAULT = "18:30"


def _flag(env: str, default: str = "1") -> bool:
    return (os.getenv(env, default) or default).strip().lower() not in ("0", "off", "false", "no")


def queue_cutoff_ist() -> tuple[int, int] | None:
    """(hour, minute) IST after which no new AI call is queued, or None when off."""
    if not _flag(QUEUE_CUTOFF_ENV):
        return None
    raw = (os.getenv(QUEUE_CUTOFF_TIME_ENV) or QUEUE_CUTOFF_DEFAULT).strip()
    try:
        hh, mm = (int(x) for x in raw.split(":", 1))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    except ValueError:
        pass
    hh, mm = (int(x) for x in QUEUE_CUTOFF_DEFAULT.split(":"))
    return hh, mm      # unparseable value: the safe default, never "no cutoff"


def past_queue_cutoff(now_utc: datetime | None = None) -> bool:
    cut = queue_cutoff_ist()
    if cut is None:
        return False
    ist = (now_utc or datetime.utcnow()) + timedelta(hours=5, minutes=30)
    return (ist.hour, ist.minute) >= cut


def queue_cutoff_callbacks_exempt() -> bool:
    return _flag(QUEUE_CUTOFF_CB_EXEMPT_ENV)


# 4 Dec 2026 (Hiten 8:09 AM IST "Do all the fixes", TA-50 audit): the 18:30 queue
# cutoff clipped the catalogue follow-up evening slot (16:00-19:00 IST). A catalogue
# follow-up that is DUE now may still be queued after the cutoff, but never at or
# after 19:00 IST and never on Sunday (the outer calling window is not extended).
# may_place_ai_call re-checks "due" at dispatch.
# Kill switch: AI_CALL_QUEUE_CUTOFF_CATALOGUE_EXEMPT=0 (callbacks only, as before).
QUEUE_CUTOFF_CATALOGUE_EXEMPT_ENV = "AI_CALL_QUEUE_CUTOFF_CATALOGUE_EXEMPT"
CATALOGUE_OUTER_END_IST = (19, 30)  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.


def catalogue_cutoff_exempt(db, lead, now_utc: datetime | None = None) -> bool:
    if not _flag(QUEUE_CUTOFF_CATALOGUE_EXEMPT_ENV):
        return False
    now_utc = now_utc or datetime.utcnow()
    ist = now_utc + timedelta(hours=5, minutes=30)
    if ist.weekday() == 6:
        if not ((11, 0) <= (ist.hour, ist.minute) < (18, 0)):
            return False
    elif (ist.hour, ist.minute) >= CATALOGUE_OUTER_END_IST:
        return False
    try:
        from app.services.call_intelligence import catalogue_followup_call as _cfc
        return _cfc.due_reason(db, lead, now=now_utc) is not None
    except Exception:  # noqa: BLE001 - fail closed: held like any other lead
        return False


def run_cycle(db, limit: int | None = None, dry_run: bool = False) -> dict:
    """Dial every eligible candidate in the queue.

    Every candidate is re-checked at dial time (trigger_vapi_call runs the
    full eligibility stack), so a candidate who became ineligible between
    selection and dispatch is refused, not dialled. There is no fleet-wide
    capacity check to stop on — the cycle ends when the queue has no
    remaining candidates (or the per-lead gates refuse them). dry_run passes
    through to the provider so this can operate as a tripwire (verifying the
    ledger shape, arming, and candidate ordering with zero real calls).
    """
    from app.observability import REFUSED, decision
    from app.services.calling_agent import CallingAgentService

    if not armed():
        decision("ai_call.cycle", REFUSED,
                 "%s is not set to 1 — the scheduler does not dial"
                 % AUTO_AI_CALLING_ENABLED_ENV)
        return {"armed": False, "considered": 0, "dialed": 0, "refused": []}

    # Fleet-wide volume cap (2026-10-03 incident): at most
    # AI_CALL_CYCLE_MAX_DIALS per cycle and AI_CALL_MAX_INFLIGHT outstanding.
    # Only ever reduces volume; a cap that cannot be computed dials nothing.
    try:
        from app.services.call_intelligence.volume import dial_budget
        budget = dial_budget(db, limit=limit)
    except Exception as exc:
        decision("ai_call.cycle", REFUSED,
                 "volume cap unavailable (%s) — not dialling" % exc.__class__.__name__)
        return {"armed": True, "considered": 0, "dialed": 0, "refused": [],
                "budget": 0}
    if budget <= 0:
        decision("ai_call.cycle", REFUSED,
                 "volume cap: no dial budget this cycle (in-flight limit reached or cap 0)")
        return {"armed": True, "considered": 0, "dialed": 0, "refused": [],
                "budget": 0}

    # 13 Oct calling window (founder-approved): connects are best 11:30-17:00 IST
    # (22/87 midday, 22/70 afternoon vs 5/36 morning). Outside the window only
    # a fraction of the budget is used. Business-hours gate is unchanged.
    try:
        _ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
        _m = _ist.hour * 60 + _ist.minute
        _lo, _hi = (int(x) for x in os.getenv("AI_CALL_PEAK_WINDOW_IST_MIN", "690-1020").split("-"))
        if not (_lo <= _m < _hi):
            _frac = float(os.getenv("AI_CALL_OFFPEAK_FRACTION", "0.4"))
            budget = max(1, int(budget * _frac)) if _frac > 0 else 0
            if budget <= 0:
                return {"armed": True, "considered": 0, "dialed": 0, "refused": [], "budget": 0}
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.services.call_intelligence.catalogue_followup import materialize_due_followups
        if materialize_due_followups(db):
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()

    # 23 Nov 2026 (Hiten): after 7 category calling days with no answer a number
    # is marked unreachable -> next stored number -> needs_enrichment. Dry runs
    # report only. A failure here dials nothing extra: refusal() still blocks
    # an exhausted number.
    try:
        from app.services import cold_retry_policy as _crp_m
        _rep = _crp_m.maintain(db, apply=not dry_run)
        if not dry_run and (_rep["switched"] or _rep["needs_enrichment"]):
            db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        decision("ai_call.cold_retry", REFUSED, "number maintenance failed (%s)" % exc.__class__.__name__)
        _rep = {"needs_enrichment": []}
    # 23 Nov 2026 (TA-13): HoReCa needs_enrichment leads -> report file for HoReCa.
    if not dry_run and _rep.get("needs_enrichment"):
        try:
            _crp_m.write_enrichment_reports(db)
        except Exception as exc:  # noqa: BLE001 - a report never blocks the cycle
            decision("ai_call.cold_retry", REFUSED, "enrichment report failed (%s)" % exc.__class__.__name__)

    # 23 Nov 2026 (TA-13): no new AI calls queued after the evening cutoff.
    _cutoff = past_queue_cutoff()
    _cb_only = False
    if _cutoff:
        if not queue_cutoff_callbacks_exempt():
            decision("ai_call.cycle", REFUSED,
                     "after the %02d:%02d IST queue cutoff - no new AI calls queued (%s=0 lifts)"
                     % (queue_cutoff_ist() + (QUEUE_CUTOFF_ENV,)))
            return {"armed": True, "considered": 0, "dialed": 0, "refused": [],
                    "budget": budget, "queue_cutoff": True}
        _cb_only = True

    considered = 0
    dialed = 0
    refused = []
    # 2026-10-06 fix: selecting exactly `budget` candidates let two
    # permanently-refused leads (shared phone on 5+ leads) occupy the whole
    # window every cycle -> 0 dials. Look further down the queue (bounded),
    # skip per-lead refusals, and still never dial more than `budget`.
    # Process-wide gates (business hours / arming / engine off) end the cycle.
    # 17 Nov 2026 audit: default was 50. Off-peak budget 1 scanned only 50
    # candidates, all non-callable (43 corporate_gifting + duplicates; first
    # callable at #54) -> 0 dials 5:11-7 PM IST. Still never dials > budget.
    scan_window = max(budget, budget * int(os.getenv("AI_CALL_SCAN_MULTIPLIER", "200")))
    for lead in select_call_candidates(db, limit=scan_window):
        if dialed >= budget:
            break
        if _cb_only and not is_explicit_callback(lead, now=datetime.utcnow()) \
                and not catalogue_cutoff_exempt(db, lead):
            refused.append({"lead_id": lead.id, "reason": "queue_cutoff: after %02d:%02d IST, callbacks only" % queue_cutoff_ist()})
            continue
        from app.services.supplier_guard import is_supplier as _is_sup
        if _is_sup(lead)[0]:
            refused.append({"lead_id": lead.id, "reason": "supplier/vendor"})
            continue
        from app.services.outbound_cohort import call_refusal
        refused_why = call_refusal(lead, db)
        if refused_why:
            refused.append({"lead_id": lead.id, "reason": refused_why})
            continue
        considered += 1
        ok, reason = CallingAgentService.trigger_vapi_call(
            db, lead, dry_run=dry_run)
        if ok:
            dialed += 1
            decision("ai_call.cycle", "ALLOWED",
                     "dispatched via scheduler", lead=lead)
        else:
            refused.append({"lead_id": lead.id, "reason": reason})
            r = str(reason or "")
            if (r.startswith("AI_CALLING_")
                    or r == "calling_engine_disabled"
                    or r.startswith("voice_not_configured")):
                db.expire_all()
                break
            if r.startswith("business_hours_closed"):
                if not _calling_window_open():
                    db.expire_all()
                    break
                # If global window is open, skip this lead and continue to others
                continue
        db.expire_all()

    decision("ai_call.cycle", "DONE",
             "considered=%d dialed=%d refused=%d" % (considered, dialed, len(refused)))
    return {"armed": True, "considered": considered, "dialed": dialed,
            "refused": refused, "budget": budget}