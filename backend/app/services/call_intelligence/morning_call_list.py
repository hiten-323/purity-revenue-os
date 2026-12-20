"""16 Dec 2026 (Hiten t925u "yes" + t926u "all", 9:17 PM IST, via B-B Conversion): MORNING CALL LIST.

The evening learning notes (box: /workspace/crm/learning_log.md, "Changing tomorrow" ->
"9:30 AM IST call order: ...") name the leads to dial first the next morning. For 4 days the
caller ignored that list (7-day repeat rule, 168 h cooldown, the 3-day ai_retry_after and the
"meaningful conversation -> no retry" rule all dropped those leads from the queue).

The box exports each day's list to backend/config/morning_call_list.json
(/workspace/crm/morning_call_list_push.py). This module turns the list for TODAY's IST date into a
dial tier that sits:
    warm_first_list (Hiten's explicit date-scoped list)  >  explicit lead-requested callbacks
    >  MORNING CALL LIST (this)  >  catalogue follow-ups > warm follow-ups > daily new leads > cold.

What a listed lead gets on its date, ONCE (only until its first dial of that IST day):
  * a place in the queue right behind due lead-requested callbacks
  * an exemption from the 7-day repeat rule, the 168 h cold cooldown, the same-calendar-day
    retry rule, the category-day rotation gate and a STANDARD (+72 h) ai_retry_after.
After the lead's first dial of the day it is a normal lead again (all usual rules apply).

What it never changes: DNC / do_not_call / opt-out / consent / contact status (base filter +
may_place_ai_call), phone trust, voice-dialable rule, 6-series hold, standing never-dial rules
(8591977190), supplier guard, outreach holds (config/outreach_holds.json, e.g. #3228 until
28 Dec), founder-owned leads (config/founder_owned_leads.json), a lead-requested callback time or
named slot (the lead waits for it), a non-standard scheduled ai_retry_after (e.g. a slot set to
a later day), the per-lead 2/day cap + minimum gap, the rolling 3-in-30 cooling (unless
"respect_3in30": false in the config), calling hours, the queue cutoff, cross-channel suppression,
call_refusal / WarmIndex. It never dials, never sends and never writes to the DB.

Config: backend/config/morning_call_list.json (re-read when its mtime changes, no restart):
  {"lists": [{"date": "YYYY-MM-DD", "lead_ids": [..ordered..], "source": "...", "labels": {...}}],
   "not_before_ist": "09:30", "respect_3in30": true}
Kill switch: AI_MORNING_CALL_LIST_ENABLED=0. Override path: AI_MORNING_CALL_LIST_FILE.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

ENV = "AI_MORNING_CALL_LIST_ENABLED"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "config", "morning_call_list.json")
IST = timedelta(hours=5, minutes=30)
STANDARD_RETRY_HOURS = 72
STANDARD_RETRY_SLACK = timedelta(hours=2)
MAX_IDS = 40

_cache: dict = {"path": None, "mtime": None, "data": None}


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _naive(now) -> datetime:
    now = now or datetime.utcnow()
    if getattr(now, "tzinfo", None) is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def _ist(now) -> datetime:
    return _naive(now) + IST


def config_path() -> str:
    return os.getenv("AI_MORNING_CALL_LIST_FILE") or CONFIG_PATH


def load(path: str | None = None) -> dict:
    path = path or config_path()
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return {}
    if _cache["path"] == path and _cache["mtime"] == mt and _cache["data"] is not None:
        return _cache["data"]
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except Exception:  # noqa: BLE001 - unreadable config: empty list (never widens anything)
        data = {}
    _cache.update(path=path, mtime=mt, data=data)
    return data


def _hhmm(v, default):
    try:
        h, m = (int(x) for x in str(v).split(":", 1))
        return h * 60 + m
    except Exception:  # noqa: BLE001
        return default


def ids_for_date(now=None) -> list[int]:
    """Ordered, de-duplicated lead ids listed for today's IST date ([] when none / disabled)."""
    if not enabled():
        return []
    today = _ist(now).strftime("%Y-%m-%d")
    out: list[int] = []
    for lst in load().get("lists") or []:
        if not isinstance(lst, dict) or lst.get("enabled") is False:
            continue
        if str(lst.get("date") or "") != today:
            continue
        for v in lst.get("lead_ids") or []:
            try:
                lid = int(v)
            except (TypeError, ValueError):
                continue
            if lid > 0 and lid not in out:
                out.append(lid)
    return out[:MAX_IDS]


def respect_3in30() -> bool:
    return load().get("respect_3in30", True) is not False


def window_open(now=None) -> bool:
    t = _ist(now)
    return t.hour * 60 + t.minute >= _hhmm(load().get("not_before_ist"), 9 * 60 + 30)


def _to_naive(v):
    if v is None:
        return None
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return None
    return _naive(v)


def dialled_today(lead, now=None) -> bool:
    last = _to_naive(getattr(lead, "last_call_date", None))
    return bool(last) and (last + IST).date() == _ist(now).date()


def retry_after_refusal(lead, now=None) -> str | None:
    """A non-standard scheduled ai_retry_after still in the future is kept (e.g. a later-day slot).
    The standard +72 h retry stamp written after an unanswered / hung-up dial is lifted."""
    now = _naive(now)
    rta = _to_naive(getattr(lead, "ai_retry_after", None))
    if rta is None or rta <= now:
        return None
    last = _to_naive(getattr(lead, "last_call_date", None))
    if last is not None and abs((rta - last) - timedelta(hours=STANDARD_RETRY_HOURS)) <= STANDARD_RETRY_SLACK:
        return None
    return "scheduled retry kept: ai_retry_after %s IST" % (rta + IST).strftime("%Y-%m-%d %H:%M")


def callback_pending(lead, now=None) -> str | None:
    """A callback the lead asked for (exact time, 5-min retry or named slot) owns the lead."""
    now = _naive(now)
    try:
        from app.services import founder_call_pipeline as _fcp
        if _fcp.is_explicit_callback(lead, now=now):
            return "lead-requested callback owns it"
    except Exception:  # noqa: BLE001 - unknown -> leave it to the callback path
        return "callback state unreadable"
    if (getattr(lead, "founder_callback_window", "") or "").strip():
        return "lead has a callback window on record (callback path owns it)"
    try:
        from app.services.call_intelligence import named_callback_slot as _ncs
        w = _ncs.waiting_reason(lead, now=now)
        if w and "not due until" in w:
            return w
    except Exception:  # noqa: BLE001
        pass
    return None


def founder_owned(lead) -> bool:
    """Leads Hiten handles personally: founder_owned_leads.json or a founder-call stage/status.
    (WarmIndex re-checks the full founder-owned rule at pick time.)"""
    try:
        from app.services import warm_call_policy as _wcp
        if (getattr(lead, "outreach_stage", "") or "") in _wcp.FOUNDER_STAGES:
            return True
        if (getattr(lead, "status", "") or "").upper() in _wcp.FOUNDER_STATUSES:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        p = os.path.join(os.path.dirname(config_path()), "founder_owned_leads.json")
        with open(p, encoding="utf-8") as fh:
            return int(getattr(lead, "id", 0) or 0) in {int(x) for x in (json.load(fh).get("lead_ids") or [])}
    except Exception:  # noqa: BLE001 - unreadable: WarmIndex still removes founder-owned leads
        return False


def held(lead, now=None) -> str | None:
    try:
        from app.services.warm_call_policy import _hold_reason
        return _hold_reason(lead)
    except Exception:  # noqa: BLE001 - WarmIndex re-checks holds
        return None


def refusal(lead, now=None) -> str | None:
    """Why a listed lead does NOT get the morning-list treatment now (None = it does)."""
    now = _naive(now)
    lid = getattr(lead, "id", None)
    if lid not in ids_for_date(now):
        return "not on today's morning call list"
    if not window_open(now):
        return "morning list opens %s IST" % (load().get("not_before_ist") or "09:30")
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    if dialled_today(lead, now):
        return "already dialled today (normal rules from here)"
    for fn in (callback_pending, retry_after_refusal, held):
        why = fn(lead, now)
        if why:
            return why
    if founder_owned(lead):
        return "founder-owned (Hiten handles personally)"
    return None


def is_active(lead, now=None) -> bool:
    try:
        return refusal(lead, now) is None
    except Exception:  # noqa: BLE001 - no exemption on a module fault
        return False


def select(db, base_filter, now=None) -> tuple[list, list]:
    """(leads to dial in list order, [(lead_id, reason)] skipped). Read-only.
    base_filter = ai_call_cycle's base_dialable_filter (DNC, status, opt-out, phone trust ...)."""
    now = _naive(now)
    picked, skipped = [], []
    ids = ids_for_date(now)
    if not ids:
        return picked, skipped
    from app.models.models import B2BLead
    for lid in ids:
        lead = db.query(B2BLead).filter(B2BLead.id == lid, *base_filter).first()
        if lead is None:
            skipped.append((lid, "refused by base dial filter (DNC / status / opt-out / phone trust / no phone)"))
            continue
        why = refusal(lead, now)
        if why:
            skipped.append((lid, why))
            continue
        picked.append(lead)
    return picked, skipped


_last_log: dict = {"sig": None}


def log_once(picked_ids, skipped, now=None) -> None:
    """One worker-log line per change of today's morning-list picture (no spam)."""
    import logging
    sig = (_ist(now).strftime("%Y-%m-%d"), tuple(picked_ids), tuple((int(a), str(b)[:60]) for a, b in skipped))
    if sig == _last_log["sig"]:
        return
    _last_log["sig"] = sig
    if not picked_ids and not skipped:
        return
    logging.getLogger("morning_call_list").info(
        "[morning-call-list] %s picked=%s skipped=%s", sig[0], list(picked_ids),
        ["%s: %s" % (a, str(b)[:90]) for a, b in skipped])
