"""4 Dec 2026, 2:25 PM IST (Hiten): keep-retrying (catalogue loop and tier C)
applies only when the call was disconnected, unanswered or busy AND no specific
callback day/time was given.

If the lead names a callback day/time ("call Monday", "after 5 PM", "evening"):
  - create or reuse a scheduled_callbacks row (existing model + parser)
  - do not retry in either keep-trying loop before that slot
  - treat it as a due callback (top tier) at the slot
  - if that call goes unanswered, retry the same time window on the next
    working day (Mon-Sat), not a random slot

A vague "call back later" with no day/time (e.g. New Leaf #3108) is not a
slot. This module never writes a scheduled row for it and never changes
FOUNDER_CALL_REQUESTED behaviour.

Kill switch: AI_NAMED_CALLBACK_SLOT_ENABLED=0 restores the previous behaviour
(exact parseable clock times only; no scheduled_callbacks row from this path;
no same-window roll after a miss).
"""
from __future__ import annotations

import os
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any

ENV = "AI_NAMED_CALLBACK_SLOT_ENABLED"

# IST business hours (TRAI): 09:30-19:00 Mon-Sat.
_OPEN = time(9, 30)
_CLOSE = time(19, 30)  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.
_IST_OFFSET = timedelta(hours=5, minutes=30)

# Vague phrases that must NOT become a slot (New Leaf "later").
_VAGUE = (
    r"\blater\b", r"\bsometime\b", r"\bsome time\b", r"\bbaad\s+me(?:in)?\b",
    r"call\s+(?:me\s+)?(?:back\s+)?later\b", r"\bwhen\s+i\s+return\b",
)

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4,
    "saturday": 5, "sunday": 6,
    "somwar": 0, "mangalwar": 1, "budhwar": 2, "guruwar": 3, "veervar": 3,
    "shukrawar": 4, "shaniwar": 5, "ravivar": 6,
}

# Named windows as (start_hour, start_min, end_hour, end_min) IST.
_WINDOWS = {
    "morning": (10, 0, 12, 0),
    "subah": (10, 0, 12, 0),
    "afternoon": (14, 0, 17, 0),
    "dophar": (14, 0, 17, 0),
    "evening": (17, 0, 19, 0),
    "shaam": (17, 0, 19, 0),
}


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _utcnow() -> datetime:
    return datetime.utcnow()


def _naive(now) -> datetime:
    now = now or _utcnow()
    if getattr(now, "tzinfo", None) is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def _as_ist(now) -> datetime:
    return _naive(now) + _IST_OFFSET


def _ist_to_utc(dt_ist: datetime) -> datetime:
    return dt_ist - _IST_OFFSET


def _is_working_day(d) -> bool:
    return d.weekday() != 6


def _next_working_date(d):
    d = d + timedelta(days=1)
    while d.weekday() == 6:
        d = d + timedelta(days=1)
    return d


def is_vague(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return False
    # a vague word plus no concrete day / clock / named window is vague
    if not any(re.search(p, low) for p in _VAGUE):
        return False
    return not _has_concrete(low)


def _has_concrete(low: str) -> bool:
    if any(w in low for w in _WINDOWS):
        return True
    if any(re.search(r"\b%s\b" % w, low) for w in _WEEKDAYS):
        return True
    if re.search(r"\b(tomorrow|kal|parso|today|aaj)\b", low):
        return True
    if re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|baje|o'?clock)\b", low):
        return True
    if re.search(r"\bafter\s+\d{1,2}", low):
        return True
    return False


def is_named_slot(text: str) -> bool:
    """True when the statement names a day, clock time, or time-of-day window (not 'later')."""
    low = (text or "").strip().lower()
    if not low or is_vague(low):
        return False
    return _has_concrete(low)


def parse_slot(text: str, now=None) -> dict[str, Any] | None:
    """Return {start_utc, end_utc, date, start_ist, end_ist, statement} for the
    next occurrence of this slot at or after `now`, or None if not a named slot.

    Does not invent a slot for vague phrases. A day with no clock uses 10:00 IST
    (same default as callback_scheduler). 'evening' is 17:00-19:00 IST, etc.
    Sunday is skipped (next Monday).
    """
    if not enabled():
        return None
    low = (text or "").strip().lower()
    if not is_named_slot(low):
        return None

    now = _naive(now)
    now_ist = _as_ist(now)
    today = now_ist.date()

    target_date = None
    if re.search(r"\b(tomorrow|kal)\b", low):
        target_date = today + timedelta(days=1)
    elif re.search(r"\b(day after tomorrow|parso)\b", low):
        target_date = today + timedelta(days=2)
    elif re.search(r"\b(today|aaj)\b", low):
        target_date = today
    else:
        for name, idx in _WEEKDAYS.items():
            if re.search(r"\b%s\b" % name, low):
                ahead = (idx - today.weekday()) % 7
                if ahead == 0 and "next" in low:
                    ahead = 7
                elif ahead == 0 and now_ist.time() >= _CLOSE:
                    ahead = 7
                target_date = today + timedelta(days=ahead if ahead > 0 else 0)
                # if it's that weekday but the window has already closed, roll a week
                break

    start_t = None
    end_t = None
    m_clock = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje|o'?clock)?\b", low)
    after = bool(re.search(r"\bafter\b", low))
    if m_clock and (
        m_clock.group(3) or m_clock.group(2) is not None
        or re.search(r"\b(?:at|around|by|after)\s+\d{1,2}\b", low)
    ):
        hr = int(m_clock.group(1))
        mn = int(m_clock.group(2) or 0)
        suf = (m_clock.group(3) or "").lower()
        if suf == "pm" and hr < 12:
            hr += 12
        elif suf == "am" and hr == 12:
            hr = 0
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            start_t = time(hr, mn)
            end_t = _CLOSE if after or start_t < _CLOSE else time(min(hr + 1, 19), mn)

    if start_t is None:
        for name, (sh, sm, eh, em) in _WINDOWS.items():
            if re.search(r"\b%s\b" % name, low):
                start_t, end_t = time(sh, sm), time(eh, em)
                break

    if start_t is None and target_date is not None:
        start_t, end_t = time(10, 0), _CLOSE

    if start_t is None:
        return None
    if end_t is None:
        end_t = _CLOSE

    if target_date is None:
        target_date = today

    def _combine(d, t):
        return datetime(d.year, d.month, d.day, t.hour, t.minute)

    # 7 Dec 2026: a callback the lead asked for on Sunday is kept if the time
    # is inside the legal 09:00-21:00 IST window (requested time is above all).
    start_ist = _combine(target_date, start_t)
    end_ist = _combine(target_date, end_t)
    sunday_ok = (target_date.weekday() == 6 and time(9, 0) <= start_t and (end_t or start_t) <= time(21, 0)
                 and now_ist < end_ist)
    if not sunday_ok and (now_ist >= end_ist or target_date.weekday() == 6):
        target_date = _next_working_date(target_date)
        # if the statement named a weekday that we already used today and closed,
        # following working days at the same window (Hiten 2:25 PM).
        start_ist = _combine(target_date, start_t)
        end_ist = _combine(target_date, end_t)
        if target_date.weekday() == 6:
            target_date = _next_working_date(target_date)
            start_ist = _combine(target_date, start_t)
            end_ist = _combine(target_date, end_t)

    return {
        "statement": (text or "").strip()[:120],
        "date": target_date.isoformat(),
        "start_ist": start_ist,
        "end_ist": end_ist,
        "start_utc": _ist_to_utc(start_ist),
        "end_utc": _ist_to_utc(end_ist),
    }


def due_at(text: str, now=None) -> datetime | None:
    slot = parse_slot(text, now=now)
    return slot["start_utc"] if slot else None


def lead_slot_text(lead) -> str:
    return (getattr(lead, "founder_callback_window", "") or "").strip()


def lead_has_named_slot(lead) -> bool:
    if not enabled():
        return False
    return is_named_slot(lead_slot_text(lead))


def lead_due_at(lead, now=None) -> datetime | None:
    """Next slot start (UTC naive) for this lead, or None."""
    if not enabled():
        return None
    # Prefer a still-open scheduled_callbacks row when present.
    return due_at(lead_slot_text(lead), now=now)


def window_open(lead, now=None) -> bool:
    """True when now is at or after the slot start and before the slot end."""
    slot = parse_slot(lead_slot_text(lead), now=now)
    if not slot:
        return False
    now = _naive(now)
    return slot["start_utc"] <= now < slot["end_utc"]


def waiting_reason(lead, now=None) -> str | None:
    """Why the lead must not be retried in catalogue / tier C right now, or None if no slot."""
    if not lead_has_named_slot(lead):
        return None
    slot = parse_slot(lead_slot_text(lead), now=now)
    if not slot:
        return None
    now = _naive(now)
    if now < slot["start_utc"]:
        return "named callback slot not due until %s IST" % slot["start_ist"].strftime("%Y-%m-%d %H:%M")
    return "named callback slot (callback path owns it)"


def ensure_scheduled_callback(db, lead, statement: str | None = None, now=None,
                              source: str = "VOICE_CALL"):
    """Create or refresh a scheduled_callbacks row for a named slot.

    Never writes a row for a vague 'later'. Never changes outreach_stage
    (FOUNDER_CALL_REQUESTED stays as it is). Sets ai_retry_after to the slot start.
    """
    if not enabled() or db is None or lead is None:
        return None
    text = (statement or lead_slot_text(lead) or "").strip()
    slot = parse_slot(text, now=now)
    if not slot:
        return None
    from app.models.models import ScheduledCallback
    active = (db.query(ScheduledCallback)
              .filter(ScheduledCallback.lead_id == lead.id,
                      ScheduledCallback.callback_status.in_(
                          ["CALLBACK_REQUESTED", "CALLBACK_SCHEDULED", "CALLBACK_DUE"]))
              .all())
    reuse = None
    for cb in active:
        # refresh the open row that already matches this window, else mark rescheduled
        if (cb.callback_window_start == slot["start_utc"]
                and (cb.original_customer_statement or "").strip()[:120] == slot["statement"]):
            reuse = cb
        else:
            cb.callback_status = "CALLBACK_RESCHEDULED"
            cb.updated_at = datetime.utcnow()
    if reuse is None:
        reuse = ScheduledCallback(
            lead_id=lead.id,
            callback_requested=True,
            callback_date=slot["date"],
            callback_time=slot["start_ist"].strftime("%H:%M"),
            callback_timezone="Asia/Kolkata",
            callback_window_start=slot["start_utc"],
            callback_window_end=slot["end_utc"],
            callback_source=source,
            original_customer_statement=slot["statement"][:500],
            callback_confirmed=True,
            callback_status="CALLBACK_SCHEDULED",
            assigned_channel="CALL",
            assigned_owner="AI_AGENT",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(reuse)
    if text:
        lead.founder_callback_window = text[:120]
    lead.ai_retry_after = slot["start_utc"]
    db.commit()
    return reuse


def roll_after_unanswered(db, lead, now=None, force_next=False):
    """After an unanswered attempt on a named slot, schedule the same window
    on the next working day. Returns the new slot or None.

    If `now` is still inside the current window and force_next is False, the
    current slot is kept (a same-day retry around the slot). If `now` is at or
    past the window end, parse_slot already returns the next working-day
    occurrence — we use that directly and do not roll a second time.
    """
    if not enabled() or not lead_has_named_slot(lead):
        return None
    now = _naive(now)
    slot = parse_slot(lead_slot_text(lead), now=now)
    if not slot:
        return None
    if not force_next and slot["start_utc"] <= now < slot["end_utc"]:
        return slot
    if force_next and slot["start_utc"] <= now < slot["end_utc"]:
        slot = parse_slot(lead_slot_text(lead), now=slot["end_utc"])
        if not slot:
            return None
    # slot is already the next occurrence (now < start), or was forced.
    if db is not None:
        ensure_scheduled_callback(db, lead, lead_slot_text(lead), now=slot["start_utc"])
    else:
        lead.ai_retry_after = slot["start_utc"]
    return slot
