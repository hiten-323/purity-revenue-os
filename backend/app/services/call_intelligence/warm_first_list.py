"""4 Dec 2026 ~9 PM IST (Hiten 8:57 PM IST via Vrini): date-scoped WARM-FIRST dial list.

On the configured IST date (Sat 5 Dec 2026) the listed warm leads are dialled FIRST,
ahead of due callbacks, catalogue follow-ups, warm follow-ups and every other tier.

What a listed lead gets (on its valid_date only, inside its optional IST window):
  * top position in the AI dial queue (ai_call_cycle.select_call_candidates)
  * an exemption from the 7-day repeat rule ONLY (dial_priority_7day.exempt_reason ->
    picker and pre-dial gate) and from the 168 h cold retry cooldown at pick time,
    which is the same 7-day repeat rule for AI_NO_ANSWER leads
  * an optional call_brief hint (brief.build_call_brief prepends it; agent.js reads
    call_brief - no voice restart needed)
  * an optional founder-owned waiver ONLY when its entry says "waive_founder_owned": true
    (held_four_release then applies its definite-outcome-since-4-Dec refusal to it too)

What it does NOT change: DNC / do_not_call / DO_NOT_CONTACT / opt-out (base filter + gate),
phone trust, 6-series hold, voice-dialable rule, standing rules (never-dial numbers), supplier
guard, 2/day + 180/45-min gap, 3-in-30 cooling, named callback slots (a lead with a named slot
waits for it), call hours 09:30-19:00, the 18:30 queue cutoff, founder-owned (unless waived),
WARM_ONLY / exclusions. It never dials, never sends and never writes to the DB.

Config: backend/config/warm_first_list.json, re-read when its mtime changes (no restart needed).
An entry is active only when "enabled" is not false AND "valid_date" == today's IST date.
Kill switch: AI_WARM_FIRST_LIST_ENABLED=0 (default ON when unset).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

ENV = "AI_WARM_FIRST_LIST_ENABLED"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "config", "warm_first_list.json")
HINT_MAX_CHARS = 320
IST = timedelta(hours=5, minutes=30)

_cache: dict = {"path": None, "mtime": None, "data": None}


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _naive(now) -> datetime:
    now = now or datetime.utcnow()
    if getattr(now, "tzinfo", None) is not None:
        from datetime import timezone
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    return now


def _ist(now) -> datetime:
    return _naive(now) + IST


def config_path() -> str:
    return os.getenv("AI_WARM_FIRST_LIST_FILE") or CONFIG_PATH


def load(path: str | None = None) -> dict:
    """Parsed config ({} when missing / unreadable: the list is then simply empty)."""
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
    except Exception:  # noqa: BLE001 - unreadable config: no warm-first list (never widens anything)
        data = {}
    _cache.update(path=path, mtime=mt, data=data)
    return data


def _hhmm(v):
    try:
        h, m = (int(x) for x in str(v).split(":", 1))
        return h * 60 + m
    except Exception:  # noqa: BLE001
        return None


def entries_for_date(now=None) -> list[dict]:
    """Enabled entries whose valid_date is today's IST date (window not checked), list order."""
    if not enabled():
        return []
    today = _ist(now).strftime("%Y-%m-%d")
    out = []
    for i, e in enumerate(load().get("entries") or []):
        if not isinstance(e, dict) or e.get("enabled") is False:
            continue
        try:
            lid = int(e.get("lead_id"))
        except (TypeError, ValueError):
            continue
        if str(e.get("valid_date") or "") != today:
            continue
        out.append(dict(e, lead_id=lid, _pos=i))
    out.sort(key=lambda e: (e.get("order", 999), e["_pos"]))
    return out


def entry(lead_or_id, now=None) -> dict | None:
    lid = lead_or_id if isinstance(lead_or_id, int) else getattr(lead_or_id, "id", None)
    for e in entries_for_date(now):
        if e["lead_id"] == lid:
            return e
    return None


def window_refusal(e: dict, now=None) -> str | None:
    """Why the entry's IST window is closed now, else None."""
    t = _ist(now)
    m = t.hour * 60 + t.minute
    lo = _hhmm(e.get("not_before_ist")) if e.get("not_before_ist") else None
    hi = _hhmm(e.get("not_after_ist")) if e.get("not_after_ist") else None
    if lo is not None and m < lo:
        return "warm-first window opens %s IST" % e.get("not_before_ist")
    if hi is not None and m >= hi:
        return "warm-first window closed at %s IST" % e.get("not_after_ist")
    return None


def is_active(lead, now=None) -> bool:
    """Listed for today AND inside its IST window: the 7-day exemption applies."""
    e = entry(lead, now)
    return bool(e) and window_refusal(e, now) is None


def founder_waived(lead, now=None) -> bool:
    """Founder-owned waiver - only when the active entry explicitly says so."""
    e = entry(lead, now)
    return bool(e) and e.get("waive_founder_owned") is True and window_refusal(e, now) is None


def call_brief_hint(lead, now=None) -> str:
    e = entry(lead, now)
    if not e:
        return ""
    h = " ".join(str(e.get("call_brief_hint") or "").split())
    return h[:HINT_MAX_CHARS]


def named_slot_wait(lead, now=None) -> str | None:
    """A lead with a named callback slot (e.g. #2627 'evening') keeps its slot: wait until it opens."""
    try:
        from app.services.call_intelligence import named_callback_slot as _ncs
        w = _ncs.waiting_reason(lead, now=_naive(now))
        if w and "not due until" in w:
            return w
    except Exception:  # noqa: BLE001 - slot unreadable: the pre-dial gate still enforces the callback time
        return None
    return None


def select(db, base_filter, now=None) -> tuple[list, list]:
    """(leads to put first, in list order; [(lead_id, label, reason)] skipped). Read-only.
    base_filter = ai_call_cycle's base_dialable_filter (DNC, status, opt-out, phone trust ...)."""
    now = _naive(now)
    picked, skipped = [], []
    ents = entries_for_date(now)
    if not ents:
        return picked, skipped
    from app.models.models import B2BLead
    for e in ents:
        lid, label = e["lead_id"], e.get("label") or ""
        w = window_refusal(e, now)
        if w:
            skipped.append((lid, label, w))
            continue
        lead = db.query(B2BLead).filter(B2BLead.id == lid, *base_filter).first()
        if lead is None:
            skipped.append((lid, label, "refused by base dial filter (DNC / status / opt-out / phone trust / no phone)"))
            continue
        ns = named_slot_wait(lead, now)
        if ns:
            skipped.append((lid, label, ns))
            continue
        picked.append(lead)
    return picked, skipped


def report(db, now=None) -> list[dict]:
    """Dry-run view of today's list (no gates beyond the list's own)."""
    now = _naive(now)
    out = []
    for e in entries_for_date(now):
        out.append({"lead_id": e["lead_id"], "label": e.get("label"), "window": window_refusal(e, now) or "open",
                    "hint": bool(e.get("call_brief_hint")), "waive_founder_owned": e.get("waive_founder_owned") is True})
    return out
