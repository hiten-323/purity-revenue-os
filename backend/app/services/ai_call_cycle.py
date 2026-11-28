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
        B2BLead.contact_status.is_(None) | B2BLead.contact_status.notin_(["OPTED_OUT", "DO_NOT_CONTACT"]),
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

    from app.services.lead_ordering import ring_category_small_key as _rcs_key
    _rot_now = rotation_now or now
    # Ring > category > new/small ordering, then urgency/fit/retry tie-breakers
    pool = [((_rcs_key(l, now_utc=_rot_now), _urgency(l), _intent_tier_rank(l), _festive_rank(l), _rot(l)[0], _fit_gate(l), _rot(l)[1], _risk(l), _coffee_fit_rank(l), 0, i), l) for i, l in enumerate(retry_leads)]
    pool += [((_rcs_key(l, now_utc=_rot_now), _urgency(l), _intent_tier_rank(l), _festive_rank(l), _rot(l)[0], _fit_gate(l), _rot(l)[1], _risk(l), _coffee_fit_rank(l), 1, i), l) for i, l in enumerate(cold_leads)]
    pool.sort(key=lambda kv: kv[0])
    merged = [l for _, l in pool]
    chosen = explicit_cb_leads + merged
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
        # 25 Nov 2026: 3 AI attempts in 30 days cooling rule must skip over blocked leads
        # so later eligible leads still get dialled. Checked before CRP so cooling leads
        # are always skipped.
        recent, _latest = recent_ai_attempt_count(lead, now=now, db=db)
        if recent >= MAX_AI_CALL_ATTEMPTS_PER_LEAD:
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
        if _cb_only and not is_explicit_callback(lead, now=datetime.utcnow()):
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