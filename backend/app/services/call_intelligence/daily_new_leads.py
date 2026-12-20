"""7 Dec 2026 (Hiten 2:35 PM + 2:42 PM IST): daily NEW-LEAD tier for the AI caller.

Rule: every working day (Mon-Sat) up to 30 NEW leads are contacted, and each gets
BOTH a cold email and an AI call. Follow-ups (retries, callbacks, catalogue / warm
follow-ups, WhatsApp) sit OUTSIDE the 30 and keep their own tiers and gates.

What this module does (read-only; never dials, never writes):
  * select(): never-called leads for today, in this order:
      1. today's paired list from config/daily_new_leads.json (the leads that got
         / are getting today's cold email), in list order;
      2. fresh lead-hunt leads (lead_source / acquisition_source 'lead_hunt...'),
         ring order: nearest to Abohar first (distance_from_origin), newest first.
    capped at cap() minus the first dials already placed today (IST).
  * room(): how many new-lead first dials are still allowed today.
  * is_new(): never AI-called (ai_call_count 0/NULL and no last_call_date).

ai_call_cycle puts this tier right after due callbacks, catalogue follow-ups and
warm follow-ups, and once room() is 0 drops every other never-called lead from
the general queue, so the day's first dials stay at the cap.

Every other gate still applies: base dial filter (DNC / opt-out / status / phone
trust), voice-dialable, standing never-dial rules (Sethi Regency #2710), supplier
guard, call_refusal, may_place_ai_call at dispatch, call hours, max inflight 1.

Env: AI_DAILY_NEW_LEADS_ENABLED (default 1; 0 = old behaviour),
     AI_DAILY_NEW_LEAD_CAP (default 30), AI_DAILY_NEW_LEADS_FILE (config path).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

ENV = "AI_DAILY_NEW_LEADS_ENABLED"
CAP_ENV = "AI_DAILY_NEW_LEAD_CAP"
DEFAULT_CAP = 30
IST = timedelta(hours=5, minutes=30)
CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "config", "daily_new_leads.json")
_cache: dict = {"path": None, "mtime": None, "data": None}


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def cap(now=None) -> int:
    # 7 Dec 2026 (Hiten 16:41 IST): Sunday is follow-up only — no new-lead first dials.
    try:
        from app.services import business_hours as _bh
        if _bh.is_sunday(now):
            return 0
    except Exception:  # noqa: BLE001 - if hours helper is missing, still apply a Sunday zero cap
        local = _naive(now) + IST
        if local.weekday() == 6:
            return 0
    try:
        return max(0, int((os.getenv(CAP_ENV) or str(DEFAULT_CAP)).strip()))
    except ValueError:
        return DEFAULT_CAP


def _naive(now) -> datetime:
    now = now or datetime.utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def ist_day_start_utc(now=None) -> datetime:
    local = _naive(now) + IST
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - IST


def config_path() -> str:
    return os.getenv("AI_DAILY_NEW_LEADS_FILE") or CONFIG_PATH


def _load() -> dict:
    p = config_path()
    try:
        m = os.path.getmtime(p)
    except OSError:
        return {}
    if _cache["path"] == p and _cache["mtime"] == m:
        return _cache["data"] or {}
    try:
        data = json.load(open(p))
    except Exception:  # noqa: BLE001 - a bad file means no list, never a crash
        data = {}
    _cache.update(path=p, mtime=m, data=data)
    return data


def listed_ids(now=None) -> list[int]:
    day = (_naive(now) + IST).strftime("%Y-%m-%d")
    out = []
    for e in ((_load().get("days") or {}).get(day) or []):
        try:
            lid = int(e["lead_id"] if isinstance(e, dict) else e)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(e, dict) and e.get("enabled") is False:
            continue
        if lid not in out:
            out.append(lid)
    return out


def is_new(lead) -> bool:
    return (not (getattr(lead, "ai_call_count", 0) or 0)) and getattr(lead, "last_call_date", None) is None


def is_lead_hunt(lead) -> bool:
    for f in ("lead_source", "acquisition_source"):
        if str(getattr(lead, f, "") or "").strip().lower().startswith("lead_hunt"):
            return True
    return False


def called_today_ids(db, now=None) -> set:
    from sqlalchemy import text
    start = ist_day_start_utc(now)
    rows = db.execute(text("SELECT DISTINCT lead_id FROM call_results WHERE started_at >= :s "
                           "AND lead_id IS NOT NULL"), {"s": start}).fetchall()
    return {int(r[0]) for r in rows}


def first_dials_today(db, now=None) -> int:
    """New-lead dials used today (IST): leads on today's list dialled today, plus
    leads whose FIRST ever AI dial happened today. Retries/follow-ups do not count."""
    from sqlalchemy import text
    start = ist_day_start_utc(now)
    try:
        rows = db.execute(text(
            "SELECT DISTINCT cr.lead_id FROM call_results cr WHERE cr.started_at >= :s "
            "AND cr.lead_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM call_results c2 "
            "WHERE c2.lead_id = cr.lead_id AND c2.started_at < :s)"), {"s": start}).fetchall()
        used = {int(r[0]) for r in rows}
        used |= (called_today_ids(db, now) & set(listed_ids(now)))
        return len(used)
    except Exception:  # noqa: BLE001 - unknown count: assume the cap is used (fail closed)
        return cap()


OPEN_STAGES = (None, "", "ELIGIBLE", "AI_NO_ANSWER", "email_sent", "EMAIL_SENT", "AI_CALL_ATTEMPTED")


def listed_callable(lead, called_today: set) -> bool:
    """A lead on today's paired list may get its new-lead call if it was never called,
    or it is still unreached (no definite outcome) and not dialled yet today."""
    if is_new(lead):
        return True
    return (getattr(lead, "outreach_stage", None) in OPEN_STAGES) and lead.id not in called_today


def is_listed_today(lead, now=None) -> bool:
    try:
        return enabled() and int(getattr(lead, "id", 0) or 0) in set(listed_ids(now))
    except Exception:  # noqa: BLE001
        return False


def room(db, now=None) -> int:
    return max(0, cap() - first_dials_today(db, now))


def select(db, base_filter, now=None, limit_scan: int = 400) -> list:
    """Never-called leads for today's new-lead tier, capped by room(). Read-only."""
    if not enabled():
        return []
    left = room(db, now)
    if left <= 0:
        return []
    from app.models.models import B2BLead
    picked, seen = [], set()
    try:
        _today = called_today_ids(db, now)
    except Exception:  # noqa: BLE001
        return []
    for lid in listed_ids(now):
        lead = db.query(B2BLead).filter(B2BLead.id == lid, *base_filter).first()
        if lead is not None and listed_callable(lead, _today) and lead.id not in seen:
            picked.append(lead); seen.add(lead.id)
    from sqlalchemy import or_
    now_naive = _naive(now)
    q = (db.query(B2BLead)
         .filter(*base_filter,
                 or_(B2BLead.outreach_stage.is_(None), B2BLead.outreach_stage != "CLOSED_NO_FIT"),
                 or_(B2BLead.ai_retry_after.is_(None), B2BLead.ai_retry_after <= now_naive),
                 or_(B2BLead.ai_call_count == 0, B2BLead.ai_call_count.is_(None)),
                 B2BLead.last_call_date.is_(None),
                 or_(B2BLead.lead_source.ilike("lead_hunt%"), B2BLead.acquisition_source.ilike("lead_hunt%")))
         .order_by(B2BLead.distance_from_origin.asc().nullslast(), B2BLead.id.desc())
         .limit(limit_scan))
    for lead in q.all():
        if lead.id not in seen:
            picked.append(lead); seen.add(lead.id)
    # 16 Dec 2026 (Hiten 2:22 PM IST): fresh lead-hunt leads labelled intent=high go to the
    # front of the daily new-lead tier, whatever their distance. Stable, so today's paired
    # list keeps its internal order and all other leads keep nearest-first order. The tier
    # cap (room) and every gate in the caller are unchanged. Kill switch: HUNT_HIGH_INTENT_FIRST=0.
    try:
        from app.services.lead_ordering import hunt_high_intent_rank as _hhi
        picked.sort(key=_hhi)
    except Exception:  # noqa: BLE001 - ordering only; fall back to the previous order
        pass
    return picked
