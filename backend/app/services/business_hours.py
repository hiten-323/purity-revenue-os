"""Single outbound-email business-hours gate.

All outbound prospect sends use Asia/Kolkata local time. The gate is fail-closed:
outside the configured window, sends are held before SMTP is contacted.
"""
from __future__ import annotations

import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_START = "09:30"
DEFAULT_END = "19:30"  # Mon-Sat window end (Hiten 7 Dec 2026 14:45)
# 7 Dec 2026 (Hiten 16:41 IST): Sunday is follow-up only, 11:00-18:00 IST.
SUNDAY_FU_START = "11:00"
SUNDAY_FU_END = "18:00"




def _parse(value: str, fallback: str) -> time:
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError):
        return time.fromisoformat(fallback)


def window() -> tuple[time, time]:
    return (
        _parse(os.getenv("OUTREACH_BUSINESS_HOURS_START", DEFAULT_START), DEFAULT_START),
        _parse(os.getenv("OUTREACH_BUSINESS_HOURS_END", DEFAULT_END), DEFAULT_END),
    )


def _as_ist(now=None) -> datetime:
    if now is None:
        return datetime.now(IST)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(float(now), IST)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc).astimezone(IST)
        return now.astimezone(IST)
    return datetime.now(IST)


def _sunday_allowed() -> bool:
    return os.getenv("OUTREACH_ALLOW_SUNDAY", "0").strip().lower() in {"1", "true", "yes", "on"}


def sunday_fu_enabled() -> bool:
    """Kill switch: OUTREACH_SUNDAY_FOLLOWUP=0 restores a fully closed Sunday."""
    return os.getenv("OUTREACH_SUNDAY_FOLLOWUP", "1").strip().lower() not in {"0", "false", "no", "off"}


def sunday_fu_window() -> tuple[time, time]:
    return (
        _parse(os.getenv("OUTREACH_SUNDAY_START", SUNDAY_FU_START), SUNDAY_FU_START),
        _parse(os.getenv("OUTREACH_SUNDAY_END", SUNDAY_FU_END), SUNDAY_FU_END),
    )


def is_sunday(now: datetime | None = None) -> bool:
    local = _as_ist(now)
    return local.weekday() == 6


def sunday_followup_open(now: datetime | None = None) -> bool:
    """True when now is Sunday 11:00-18:00 IST (follow-up / retry / consent window)."""
    if not sunday_fu_enabled():
        return False
    local = _as_ist(now)
    if local.weekday() != 6:
        return False
    start, end = sunday_fu_window()
    return start <= local.time() < end


def is_open(now: datetime | None = None) -> bool:
    if os.getenv("OUTREACH_BUSINESS_HOURS", "1").strip().lower() in {"0", "false", "no", "off"}:
        return True
    local = _as_ist(now)
    # Sunday (weekday 6) is strictly closed for outbound commercial communication
    if local.weekday() == 6 and not _sunday_allowed():
        return False
    start, end = window()
    return start <= local.time() <= end


def next_open(now: datetime | None = None) -> datetime:
    local = _as_ist(now)
    start, _ = window()
    if is_open(local):
        return local
    candidate = local.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if local.time() > start or (local.weekday() == 6 and not _sunday_allowed()):
        candidate += timedelta(days=1)
    while candidate.weekday() == 6 and not _sunday_allowed():
        candidate += timedelta(days=1)
    return candidate


def status(now: datetime | None = None) -> dict:
    local = _as_ist(now)
    start, end = window()
    return {
        "timezone": "Asia/Kolkata",
        "local_time": local.isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "day_of_week": local.strftime("%A"),
        "open": is_open(local),
    }
