"""4 Dec 2026, 2:23 PM IST (Hiten "whatever lifts conversions").

From Sat 5 Dec 2026 IST, the founder-owned block is lifted for exactly three
leads so the AI caller can follow them up: #2627 Sethi Fruits, #2823 Manga Naan,
#2847 Subhash Fast Food.

3:24 PM IST 4 Dec 2026 (Hiten "Stop or remove sethi regency from call"): #2710
Sethi Regency is removed from this list. The 4 Dec date hold for #2710 stays.
There is no 12:00 IST time rule and no GM call_brief hint.

The 4 Dec-only date hold in standing_rules.HELD_ON_IST_DATE is unchanged.

A definite outcome logged on or after 4 Dec 2026 00:00 IST (Hiten's own calls
today, or any later call) still refuses an AI dial. Checked at pick time from
the lead's stage/outcome fields (when last_call_date / updated_at is on or
after that cutover) and from call_results / workflow_events with timestamps.
Pre-cutover founder stages, events and callback rows are ignored for these
four only.

Kill switch: AI_HELD_FOUR_RELEASE_ENABLED=0 restores the founder-owned block
for these three from 5 Dec (the 4 Dec hold is independent and stays).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

ENV = "AI_HELD_FOUR_RELEASE_ENABLED"

RELEASE_IDS = frozenset({2627, 2823, 2847})
# IST calendar dates (naive IST = UTC + 5:30).
RELEASE_FROM_IST = "2026-12-05"
CUTOVER_IST = "2026-12-04"          # definite outcomes on/after this IST date refuse

# Conservative: only the outcomes Hiten named, plus close synonyms already used
# as terminal in this codebase. INTERESTED is deliberately not in this set
# (#2823 / #2847 are INTERESTED from before 4 Dec and should be followable).
DEFINITE_OUTCOMES = frozenset({
    "NOT_INTERESTED", "OPT_OUT", "DNC", "WRONG_NUMBER", "BUSINESS_CLOSED",
    "INVALID_NUMBER", "DISQUALIFIED", "CLOSED_LOST", "CLOSED_UNRECOVERABLE",
    "DO_NOT_CONTACT", "ORDER_PLACED", "CONVERTED", "PURCHASE_COMPLETED",
    "FOUNDER_CALL_REQUESTED",
})
DEFINITE_STAGES = frozenset({
    "FOUNDER_CALL_REQUESTED", "AI_NOT_INTERESTED", "AI_OPTED_OUT",
    "AI_WRONG_NUMBER", "DISQUALIFIED", "CLOSED_NO_FIT", "CLOSED_LOST",
    "DO_NOT_CONTACT", "FOUNDER_CALL_COMPLETED",
})
DEFINITE_STATUSES = frozenset({
    "DISQUALIFIED", "CLOSED_LOST", "DO_NOT_CONTACT", "WRONG_NUMBER",
    "CLOSED_UNRECOVERABLE", "QUARANTINED",
})
DEFINITE_EVENTS = frozenset({
    "FOUNDER_CALL_REQUESTED", "WARM_FOUNDER_TASK",
})


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _utcnow() -> datetime:
    return datetime.utcnow()


def _naive(now) -> datetime:
    now = now or _utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def ist_date_str(now=None) -> str:
    return (_naive(now) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")


def ist_hour(now=None) -> int:
    t = _naive(now) + timedelta(hours=5, minutes=30)
    return t.hour


def cutover_utc() -> datetime:
    """4 Dec 2026 00:00 IST as naive UTC."""
    return datetime(2026, 12, 3, 18, 30, 0)


def is_release_lead(lead) -> bool:
    return getattr(lead, "id", None) in RELEASE_IDS


def _warm_first_waived(lead, now=None) -> bool:
    """4 Dec 2026 9 PM IST: a warm_first_list entry for today with "waive_founder_owned": true
    (only on Hiten's explicit yes). Fault -> False (founder-owned block stays)."""
    try:
        from app.services.call_intelligence import warm_first_list as _wfl
        return _wfl.founder_waived(lead, _naive(now))
    except Exception:  # noqa: BLE001
        return False


def release_active(lead, now=None) -> bool:
    """True when the founder-owned waiver applies (switch on, lead in the four, IST date >= 5 Dec;
    or a warm_first_list entry for today that explicitly waives it)."""
    if not enabled():
        return False
    if is_release_lead(lead):
        return ist_date_str(now) >= RELEASE_FROM_IST
    return _warm_first_waived(lead, now)


def founder_owned_waived(lead, now=None) -> bool:
    return release_active(lead, now)


def _field_ts(lead):
    """Best timestamp we have for when the lead's stage/outcome was last written."""
    for attr in ("last_call_date", "updated_at", "call_outcome_at"):
        ts = getattr(lead, attr, None)
        if ts is not None:
            return _naive(ts) if not isinstance(ts, str) else None
    return None


def _u(v) -> str:
    return (str(v) if v is not None else "").strip().upper()


def _field_definite(lead) -> str | None:
    oc = _u(getattr(lead, "call_outcome_last", None))
    if oc in DEFINITE_OUTCOMES:
        return "call_outcome_last=%s" % oc
    st = _u(getattr(lead, "outreach_stage", None))
    if st in DEFINITE_STAGES:
        return "outreach_stage=%s" % st
    su = _u(getattr(lead, "status", None))
    if su in DEFINITE_STATUSES:
        return "status=%s" % su
    cs = _u(getattr(lead, "contact_status", None))
    if cs in {"OPTED_OUT", "DO_NOT_CONTACT", "SUPPRESSED"}:
        return "contact_status=%s" % cs
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    return None


def definite_outcome_since_cutover(lead, db=None, now=None) -> str | None:
    """Reason if a definite outcome was logged on or after 4 Dec 2026 IST, else None.

    Pick-time check: never baked in at deploy time. Pre-cutover founder-owned
    stage/events are ignored for the four release leads.
    """
    if not is_release_lead(lead) and not _warm_first_waived(lead, now):
        return None
    if not enabled():
        return None
    # Date hold on 4 Dec is handled separately; this check is for from 5 Dec.
    if ist_date_str(now) < RELEASE_FROM_IST:
        return None
    start = cutover_utc()
    # 9 Dec 2026 2:35 PM IST (Hiten t906u 'Let AI call follow them up'): a warm_first_list entry may carry
    # waive_definite_since_utc ('YYYY-MM-DD HH:MM:SS'); definite outcomes/events BEFORE that moment (Hiten's own
    # calls, founder-call tasks) are ignored for that lead only. Anything definite AFTER it still refuses.
    try:
        from app.services.call_intelligence import warm_first_list as _wfl_w
        _we = _wfl_w.entry(lead, _naive(now))
        _ws = (_we or {}).get('waive_definite_since_utc') if _warm_first_waived(lead, now) else None
        if _ws:
            start = max(start, datetime.strptime(str(_ws)[:19], '%Y-%m-%d %H:%M:%S'))
    except Exception:  # noqa: BLE001 - fault: keep the stricter cutover
        pass
    why = _field_definite(lead)
    if why:
        ts = _field_ts(lead)
        if ts is not None and ts >= start:
            return "definite outcome on or after 2026-12-04 IST (%s)" % why
        # no timestamp: do not refuse on a pre-existing field alone
    lid = getattr(lead, "id", None)
    if lid is None or db is None:
        return None
    try:
        from app.services.call_intelligence.models import CallResult, results_table_ready
        if results_table_ready(db):
            rows = (db.query(CallResult)
                    .filter(CallResult.lead_id == lid)
                    .all())
            for r in rows:
                oc = _u(getattr(r, "outcome", None) or getattr(r, "raw_outcome", None))
                if oc not in DEFINITE_OUTCOMES:
                    continue
                ts = getattr(r, "ended_at", None) or getattr(r, "started_at", None) or getattr(r, "created_at", None)
                if ts is not None and _naive(ts) >= start:
                    return "definite outcome on or after 2026-12-04 IST (call_results %s)" % oc
    except Exception:  # noqa: BLE001 - fail closed only for a query error below
        pass
    try:
        from sqlalchemy import text
        evs = db.execute(text(
            "select event_type, occurred_at from workflow_events "
            "where lead_id = :i and occurred_at >= :t"
        ), {"i": lid, "t": start}).fetchall()
        for ev in evs:
            et = _u(ev[0])
            if et in DEFINITE_EVENTS or et in DEFINITE_OUTCOMES:
                return "definite outcome on or after 2026-12-04 IST (event %s)" % et
    except Exception:  # noqa: BLE001
        pass
    return None


def pick_refusal(lead, db=None, now=None) -> str | None:
    """Combined pick-time refusal for the release leads, or None."""
    return definite_outcome_since_cutover(lead, db, now)
