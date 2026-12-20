"""3 Dec 2026 (Hiten t525u "A to e" via Vrini): AI dial-queue priority + 7-day
repeat-dial exclusion.

* Priority (after due callbacks, catalogue follow-ups and due warm follow-ups, which
  keep their own tiers): INTERESTED outcome/stage -> lead_hunt leads -> everything else.
* A lead already called in the last 7 days (b2b_leads.last_call_date, call_history,
  call_results) is NOT redialled by the general / cold / unanswered-retry paths.
  Exempt (own cadence): an explicit due callback the lead asked for, the catalogue
  follow-up cadence, and a due warm follow-up (next_followup_date).
* Enforced twice: the queue picker (ai_call_cycle) and the pre-dial gate
  (founder_call_pipeline.may_place_ai_call).

Kill switch: AI_DIAL_PRIORITY_7DAY_ENABLED=0 (default on when unset / 1).
Never dials, never writes.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

ENV = "AI_DIAL_PRIORITY_7DAY_ENABLED"
WINDOW_DAYS = 7


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _naive(now):
    if now is None:
        return datetime.utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        return now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def last_call_at(lead, db=None, now=None):
    """Latest real dial to this lead (naive UTC) or None. Reads lead.last_call_date,
    call_history and call_results (DISPATCH_FAILED rows never left the building)."""
    now = _naive(now)
    cands = []
    lc = getattr(lead, "last_call_date", None)
    if lc is not None and lc <= now:
        cands.append(lc)
    session = db
    if session is None:
        try:
            from sqlalchemy.orm import object_session
            session = object_session(lead)
        except Exception:  # noqa: BLE001
            session = None
    lid = getattr(lead, "id", None)
    if session is not None and lid is not None:
        from sqlalchemy import text
        for sql in (
            "select max(call_date) from call_history where lead_id=:i and call_date<=:n",
            "select max(started_at) from call_results where lead_id=:i and started_at<=:n "
            "and upper(coalesce(outcome,'')) != 'DISPATCH_FAILED' and upper(coalesce(status,'')) != 'DISPATCH_FAILED'",
        ):
            try:
                v = session.execute(text(sql), {"i": lid, "n": now}).scalar()
            except Exception:  # noqa: BLE001 - ledger unreadable: fall back to last_call_date
                try:
                    session.rollback()
                except Exception:  # noqa: BLE001
                    pass
                continue
            if isinstance(v, str):
                try:
                    v = datetime.fromisoformat(v)
                except ValueError:
                    v = None
            if v is not None:
                cands.append(v)
    return max(cands) if cands else None


def days_since_last_call(lead, db=None, now=None):
    now = _naive(now)
    last = last_call_at(lead, db=db, now=now)
    return None if last is None else (now - last).total_seconds() / 86400.0


def is_lead_hunt(lead) -> bool:
    for f in ("lead_source", "acquisition_source"):
        if str(getattr(lead, f, "") or "").strip().lower().startswith("lead_hunt"):
            return True
    return False


def is_interested(lead) -> bool:
    o = str(getattr(lead, "call_outcome_last", "") or "").upper()
    s = str(getattr(lead, "outreach_stage", "") or "").upper()
    return o == "INTERESTED" or s == "AI_INTEREST_DETECTED"


def priority_rank(lead) -> int:
    """0 interested, 1 lead_hunt, 2 cold/general (CALLBACK_REQUESTED due leads are
    handled by the explicit-callback tier ahead of this)."""
    if is_interested(lead):
        return 0
    if is_lead_hunt(lead):
        return 1
    return 2


def exempt_reason(lead, now=None):
    """Own-cadence dials not subject to the cold 7-day exclusion, or None."""
    now = _naive(now)
    # 4 Dec 2026 9 PM IST (Hiten 8:57 PM via Vrini): a lead on today's date-scoped warm-first list
    # (config/warm_first_list.json, inside its IST window) skips the 7-day repeat rule only.
    # Kill switch: AI_WARM_FIRST_LIST_ENABLED=0.
    try:
        from app.services.call_intelligence import warm_first_list as _wfl
        if _wfl.is_active(lead, now):
            return "warm_first_list"
    except Exception:  # noqa: BLE001 - no exemption on a module fault
        pass
    # 16 Dec 2026 (Hiten t926u "all"): a lead on today's MORNING CALL LIST (config/morning_call_list.json,
    # from the evening learning log) skips the 7-day repeat rule for its FIRST dial of that IST day only.
    # Kill switch: AI_MORNING_CALL_LIST_ENABLED=0.
    try:
        from app.services.call_intelligence import morning_call_list as _mcl
        if _mcl.is_active(lead, now):
            return "morning_call_list"
    except Exception:  # noqa: BLE001 - no exemption on a module fault
        pass
    from app.services import founder_call_pipeline as fcp
    try:
        if fcp.is_explicit_callback(lead, now=now):
            return "explicit_callback"
    except Exception:  # noqa: BLE001
        pass
    stage = (fcp.stage_of(lead) or "")
    if stage == fcp.AI_NO_ANSWER:
        # 4 Dec 2026 (Hiten 1:50 PM IST): a lead whose earlier AI dials all went unanswered
        # (busy / no answer / not reachable / hang-up with no conversation) and has no catalogue is
        # retried on its own slot cadence - the 7-day rule applies only after a connected
        # conversation or a definite outcome. Kill switch: AI_UNANSWERED_RETRY_FOLLOWUP_ENABLED=0.
        try:
            from app.services.call_intelligence import unanswered_retry_followup as _unans
            owned, due, _why = _unans.gate(lead, now)
            if owned and due:
                return "unanswered_retry"
        except Exception:  # noqa: BLE001
            pass
    if stage not in (fcp.ELIGIBLE, fcp.AI_NO_ANSWER):
        try:
            owned, due, _why = fcp._catalogue_followup_gate(lead, now)
            if owned and due:
                return "catalogue_followup"
        except Exception:  # noqa: BLE001
            pass
        try:
            if fcp.warm_followup_reason(lead, now=now):
                return "warm_followup"
        except Exception:  # noqa: BLE001
            pass
    return None


def repeat_refusal(lead, db=None, now=None, exempt: bool | None = None):
    """Reason string if a general/cold repeat dial inside 7 days must be refused, else None."""
    if not enabled():
        return None
    now = _naive(now)
    last = last_call_at(lead, db=db, now=now)
    if last is None or now - last >= timedelta(days=WINDOW_DAYS):
        return None
    if exempt is None:
        exempt = exempt_reason(lead, now) is not None
    if exempt:
        return None
    return ("repeat_7day: last dialled %s UTC (%.1f days ago); general/cold repeat dials wait %d days "
            "(%s=0 lifts)" % (last.isoformat(sep=" ", timespec="minutes"), (now - last).total_seconds() / 86400.0,
                              WINDOW_DAYS, ENV))


def recent_call_map(db, now=None) -> dict:
    """{lead_id: latest dial time} for every lead dialled inside the last 7 days
    (call_history + call_results + b2b_leads.last_call_date). Three grouped queries."""
    now = _naive(now)
    since = now - timedelta(days=WINDOW_DAYS)
    from sqlalchemy import text
    out: dict = {}
    for sql in (
        "select lead_id, max(call_date) from call_history where call_date>=:s and call_date<=:n group by lead_id",
        "select lead_id, max(started_at) from call_results where started_at>=:s and started_at<=:n "
        "and upper(coalesce(outcome,'')) != 'DISPATCH_FAILED' and upper(coalesce(status,'')) != 'DISPATCH_FAILED' group by lead_id",
        "select id, last_call_date from b2b_leads where last_call_date>=:s and last_call_date<=:n",
    ):
        try:
            rows = db.execute(text(sql), {"s": since, "n": now}).fetchall()
        except Exception:  # noqa: BLE001 - that ledger unreadable: others still apply
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            continue
        for lid, v in rows:
            if isinstance(v, str):
                try:
                    v = datetime.fromisoformat(v)
                except ValueError:
                    continue
            if lid is not None and v is not None and (lid not in out or v > out[lid]):
                out[lid] = v
    return out


def order_and_filter(merged, db, now=None, protected_ids=frozenset()):
    """General/cold pool (already ranked by the existing keys): drop leads dialled in the
    last 7 days (unless in a protected own-cadence tier / exempt), then stable-sort
    interested -> lead_hunt -> rest. No-op when the kill switch is off."""
    if not enabled():
        return list(merged)
    now = _naive(now)
    recent = recent_call_map(db, now)
    kept = []
    for l in merged:
        if l.id in recent and l.id not in protected_ids and exempt_reason(l, now) is None:
            continue
        kept.append(l)
    kept.sort(key=priority_rank)  # stable: existing ring/category order kept within a rank
    return kept
