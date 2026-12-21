"""Triple-retry policy (Hiten, 20 Dec 2026 17:45 IST).

"If a call is cut / no answer / busy, try 3 times a day - morning,
afternoon, evening - and keep trying until an answer comes."

Governs ONLY leads whose last real AI dial ended BUSY / NO_ANSWER /
CALLEE_HUNGUP / INCOMPLETE (or equivalent unreached outcome). For those
leads this supersedes the rolling 3-in-30 cooling, the 7-day repeat rule,
the 168h cooldown, cold_retry_policy caps and catalogue park-after-4.

Bounds (safety):
  * max 3 attempts/lead/day, one per slot, >=60 min apart;
    Mon-Sat slots IST morning 10:00-12:00, afternoon 13:00-16:00,
    evening 16:00-19:00. Sunday: positive-history leads only,
    11:00-13:00 / 13:00-16:00 / 16:00-18:00; no cold Sunday retries.
  * stop on a real answer: connected conversation, positive outcome,
    NOT_INTERESTED, wrong person/number, DNC/opt-out (last outcome no
    longer retryable -> this module no longer owns the lead).
  * after 7 consecutive retry days with no answer: park 30 days.
  * hard ceiling 21 attempts/lead/rolling 30 days.
  * never: do_not_call, HUMAN_TAKEOVER/founder-handling, LOST/
    NOT_INTERESTED, opt-out consent, hygiene flags (WA_UNDELIVERABLE is
    a WhatsApp-only flag and does NOT block calls).
Kill switch: AI_CALL_TRIPLE_RETRY=0 restores previous rules exactly.
Read-only: never dials, never writes.
"""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta

ENV = "AI_CALL_TRIPLE_RETRY"
IST = timedelta(hours=5, minutes=30)
SLOTS = (("morning", time(10, 0), time(12, 0)),
         ("afternoon", time(13, 0), time(16, 0)),
         ("evening", time(16, 0), time(19, 0)))
SUNDAY_SLOTS = (("morning", time(11, 0), time(13, 0)),
                ("afternoon", time(13, 0), time(16, 0)),
                ("evening", time(16, 0), time(18, 0)))
MAX_PER_DAY = 3
MAX_PER_30D = 21
MAX_RETRY_DAYS = 7
PARK_DAYS = 30
MIN_GAP_MIN = 60

RETRYABLE = frozenset({
    "BUSY", "NO_ANSWER", "AI_NO_ANSWER", "NOT_ANSWERED", "UNANSWERED",
    "CALLEE_HUNGUP", "INCOMPLETE", "VOICEMAIL", "RING_TIMEOUT", "TIMEOUT",
    "NO_RESPONSE", "NOT_REACHABLE", "UNREACHABLE", "SWITCHED_OFF",
    "DISCONNECTED", "HANGUP_NO_OUTCOME", "TEMPORARILY_UNAVAILABLE",
})
POSITIVE = frozenset({
    "INTERESTED", "WHATSAPP_OPT_IN", "CATALOGUE_REQUESTED",
    "SAMPLE_REQUESTED", "MEETING_REQUESTED", "SEND_INFO_EMAIL",
    "CALLBACK_REQUESTED", "HUMAN_HANDOFF",
})
NOT_A_DIAL = frozenset({"DISPATCH_FAILED", "DISPATCH_ERROR", "DUPLICATE_ROW",
                        "STUCK_DISPATCH", "AGENT_NOT_JOINED", "NOT_DIALLED", "NOT_DIALED"})
EXCLUDED_STATUS = frozenset({
    "HUMAN_TAKEOVER", "LOST", "CLOSED_LOST", "DO_NOT_CONTACT", "DISQUALIFIED",
    "WRONG_NUMBER", "CLOSED_UNRECOVERABLE", "QUARANTINED", "NOT_INTERESTED",
})


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _u(v) -> str:
    return (str(v) if v is not None else "").strip().upper()


def _rows(lead, db):
    """Real dial rows (started_at, outcome, user_turns, duration, connected), oldest first."""
    try:
        from sqlalchemy import text
        session = db
        if session is None:
            from sqlalchemy.orm import object_session
            session = object_session(lead)
        if session is None:
            return None
        rows = session.execute(text(
            "SELECT started_at, outcome, user_turn_count, duration_seconds, connected, status "
            "FROM call_results WHERE lead_id=:lid AND started_at IS NOT NULL ORDER BY started_at ASC"
        ), {"lid": getattr(lead, "id", None)}).fetchall()
    except Exception:
        return None
    out = []
    for started, outcome, turns, dur, conn, status in rows:
        if _u(outcome) in NOT_A_DIAL or _u(status) in NOT_A_DIAL:
            continue
        if isinstance(started, str):
            try:
                started = datetime.fromisoformat(started)
            except ValueError:
                continue
        out.append((started, _u(outcome), int(turns or 0), int(dur or 0), int(conn or 0)))
    return out


def _excluded(lead) -> str | None:
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    if _u(getattr(lead, "status", "")) in EXCLUDED_STATUS:
        return "status=%s" % _u(getattr(lead, "status", ""))
    if _u(getattr(lead, "consent_status", "")) in ("OPT_OUT", "OPTED_OUT", "REVOKED", "DO_NOT_CONTACT"):
        return "consent opt-out"
    hf = _u(getattr(lead, "hygiene_flag", ""))
    if hf and hf != "WA_UNDELIVERABLE":
        return "hygiene_flag=%s" % hf
    return None


def _slot_at(local: datetime, sunday: bool):
    for name, start, end in (SUNDAY_SLOTS if sunday else SLOTS):
        if start <= local.time() < end:
            return name
    return None


def gate(lead, now: datetime | None = None, db=None) -> tuple[bool, bool, str]:
    """(owned, due, reason). now is naive UTC."""
    if not enabled() or lead is None:
        return False, False, ""
    if _excluded(lead):
        return False, False, ""
    rows = _rows(lead, db)
    if not rows:
        return False, False, ""
    last_outcome = rows[-1][1] or _u(getattr(lead, "call_outcome_last", ""))
    if last_outcome not in RETRYABLE:
        return False, False, ""
    # Owned from here: last real dial was busy/no-answer/hung-up/incomplete.
    now = now or datetime.utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    local = now + IST
    sunday = local.weekday() == 6
    if sunday and not any(r[1] in POSITIVE for r in rows):
        return True, False, "triple_retry: Sunday is positive follow-up only (no cold retries)"
    slot = _slot_at(local, sunday)
    if slot is None:
        return True, False, "triple_retry: outside retry slots (morning/afternoon/evening IST)"
    retry_after = getattr(lead, "ai_retry_after", None)
    if retry_after is not None:
        if getattr(retry_after, "tzinfo", None) is not None:
            from datetime import timezone
            retry_after = retry_after.astimezone(timezone.utc).replace(tzinfo=None)
        if now < retry_after:
            return True, False, "triple_retry: scheduled for %sZ" % retry_after.isoformat()
    nf = str(getattr(lead, "next_followup_date", "") or "")[:10]
    if nf and nf > local.strftime("%Y-%m-%d"):
        return True, False, "triple_retry: next follow-up %s" % nf
    today = local.date()
    todays = [r for r in rows if (r[0] + IST).date() == today]
    if len(todays) >= MAX_PER_DAY:
        return True, False, "triple_retry: %d attempts today (max %d/day)" % (len(todays), MAX_PER_DAY)
    slots_today = {_slot_at(r[0] + IST, (r[0] + IST).weekday() == 6) for r in todays}
    if slot in slots_today:
        return True, False, "triple_retry: already tried in %s slot today" % slot
    last_at = rows[-1][0]
    if now - last_at < timedelta(minutes=MIN_GAP_MIN):
        return True, False, "triple_retry: last dial %d min ago (min gap %d)" % (
            int((now - last_at).total_seconds() // 60), MIN_GAP_MIN)
    recent = [r for r in rows if r[0] >= now - timedelta(days=30)]
    if len(recent) >= MAX_PER_30D:
        return True, False, "triple_retry: hard ceiling %d attempts/30 days reached" % MAX_PER_30D
    # Consecutive retry days since last real answer (definite/positive or a
    # conversation with user turns ending non-retryable).
    streak_days = set()
    for started, outcome, turns, dur, conn in reversed(rows):
        if outcome in RETRYABLE:
            streak_days.add((started + IST).date())
        else:
            break
    if len(streak_days) >= MAX_RETRY_DAYS and max(streak_days) < today:
        park_until = max(streak_days) + timedelta(days=PARK_DAYS)
        if today < park_until:
            return True, False, ("triple_retry: %d retry days without answer, parked 30 days until %s"
                                 % (len(streak_days), park_until.isoformat()))
    return True, True, "triple_retry due (%s slot, attempt %d today, %d retry day(s) in streak)" % (
        slot, len(todays) + 1, len(streak_days))
