"""Read side of the Daily Sales Learning Loop (1 Dec 2026, Hiten t368u).

The evening job (scripts/run_daily_learning_loop.py) writes
data/learning/next_day_adaptation.json from real DB / ledger rows. This module is
the ONLY way live code reads it, and it is deliberately narrow:

* Fail-open to NEUTRAL. A missing, corrupt, stale (> MAX_AGE_DAYS) or
  wrong-schema file gives weight 1.0 / rank 0 everywhere, i.e. exactly the
  ordering that ran before the loop existed. Nothing here can raise into a
  caller.
* Ordering hints only. Weights are clamped to [WEIGHT_MIN, WEIGHT_MAX] again on
  read (whatever the file says), and are used only as a tie-breaker AFTER
  Hiten's ring > category-day > new/small priority. They never add or remove a
  lead, never touch DNC, suppression, the 7-day domain rule, the 30/day cap,
  6/hr, 3-12 min gap, 09:30-19:00 IST window, Friday day-split, the 2-dials/
  lead/day cap, SERVER_APPROVE_QUEUE, wording_gate, copy_lint, prices or
  products. Any key in the file that names one of those is ignored (only the
  whitelisted sections below are read).
* No app imports at module import time (safe from lead_ordering / variants).

Kill switch: LEARNING_ADAPTATION=0 (neutral everywhere).
Tests: disabled under pytest / PURITY_TEST_MODE unless NEXT_DAY_ADAPTATION_FILE
is set explicitly.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA = "purity.next_day_adaptation.v1"
WEIGHT_MIN, WEIGHT_MAX = 0.5, 1.5
BOOST_AT, DEMOTE_AT = 1.10, 0.90
MAX_AGE_DAYS = 4          # Sat -> Mon plus one spare day; older = stale = neutral
IST = timezone(timedelta(hours=5, minutes=30))
BACKEND = Path(__file__).resolve().parents[2]
DEFAULT_FILE = BACKEND / "data" / "learning" / "next_day_adaptation.json"

# The only sections live code reads. Everything else in the file is report text.
READ_SECTIONS = ("lead_weights", "call_timing", "call_hooks", "email_advisor")
LEAD_DIMS = ("buyer_type", "lead_source", "city")

# Lead-source normalisation shared by the writer, the Python key and the SQL
# clause. (pattern, key) - first match wins; matched case-insensitively as a
# substring of lead_source / acquisition_source / source_url host.
SOURCE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("indiamart", "indiamart"),
    ("tradeindia", "tradeindia"),
    ("justdial", "justdial"),
    ("exportersindia", "exportersindia"),
    ("b2b board rfq", "b2b_rfq"),
    ("lead_hunt", "lead_hunt"),
    ("high-intent lead hunt", "lead_hunt"),
    ("linkedin", "linkedin"),
    ("instagram", "instagram"),
    ("facebook", "facebook"),
    ("google_maps", "google_maps"),
    ("google maps", "google_maps"),
    ("google_places", "google_maps"),
    ("overture", "overture"),
    ("openstreetmap", "openstreetmap"),
    ("inbound", "inbound"),
    ("web_research", "web_research"),
)

_cache: dict[str, Any] = {"key": None, "data": None}


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _test_mode() -> bool:
    return bool(os.getenv("PYTEST_CURRENT_TEST")) or _truthy(os.getenv("PURITY_TEST_MODE"))


def adaptation_path() -> Path | None:
    env = (os.getenv("NEXT_DAY_ADAPTATION_FILE") or "").strip()
    if env:
        return Path(env)
    if _test_mode():
        return None
    return DEFAULT_FILE


def enabled() -> bool:
    return (os.getenv("LEARNING_ADAPTATION", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}


def clamp(w: Any) -> float:
    try:
        f = float(w)
    except (TypeError, ValueError):
        return 1.0
    if f != f:  # NaN
        return 1.0
    return round(max(WEIGHT_MIN, min(WEIGHT_MAX, f)), 3)


def norm_text(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v or "").strip().lower())


def norm_source(*vals: Any) -> str:
    for v in vals:
        s = norm_text(v)
        if not s:
            continue
        for pat, key in SOURCE_PATTERNS:
            if pat in s:
                return key
    for v in vals:
        s = norm_text(v)
        if s:
            return re.sub(r"[^a-z0-9]+", "_", s)[:40].strip("_") or "unknown"
    return "unknown"


def known_source(v: Any) -> str | None:
    """Pattern-matched source key, or None (no slug fallback)."""
    s = norm_text(v)
    for pat, key in SOURCE_PATTERNS:
        if s and pat in s:
            return key
    return None


def lead_buyer_type(lead) -> str:
    return norm_text(getattr(lead, "searched_category", None) or getattr(lead, "division", None)
                     or getattr(lead, "segment", None) or "") or "unknown"


def lead_city(lead) -> str:
    return norm_text(getattr(lead, "city", None)) or "unknown"


def lead_source_key(lead) -> str:
    return norm_source(getattr(lead, "lead_source", None), getattr(lead, "acquisition_source", None))


def _valid(data: Any, now: datetime | None = None) -> bool:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return False
    try:
        for_day = datetime.strptime(str(data.get("for_date")), "%Y-%m-%d").date()
    except ValueError:
        return False
    today = (now or datetime.now(IST)).astimezone(IST).date()
    age = (today - for_day).days
    return -1 <= age <= MAX_AGE_DAYS


def _sanitise(data: dict) -> dict:
    """Keep only whitelisted, re-clamped sections. Never trusts the file."""
    out: dict[str, Any] = {"for_date": data.get("for_date"), "generated_at_ist": data.get("generated_at_ist")}
    lw = data.get("lead_weights") if isinstance(data.get("lead_weights"), dict) else {}
    out["lead_weights"] = {}
    for dim in LEAD_DIMS:
        sec = lw.get(dim) if isinstance(lw.get(dim), dict) else {}
        out["lead_weights"][dim] = {norm_text(k): clamp((v or {}).get("weight") if isinstance(v, dict) else v)
                                    for k, v in sec.items() if norm_text(k)}
    ct = data.get("call_timing") if isinstance(data.get("call_timing"), dict) else {}
    slots = ct.get("slot_weights") if isinstance(ct.get("slot_weights"), dict) else {}
    out["call_timing"] = {
        "slot_weights": {str(k): clamp((v or {}).get("weight") if isinstance(v, dict) else v) for k, v in slots.items()},
        "best_slot_by_type": {norm_text(k): str(v) for k, v in
                              (ct.get("best_slot_by_type") or {}).items()} if isinstance(ct.get("best_slot_by_type"), dict) else {},
    }
    ch = data.get("call_hooks") if isinstance(data.get("call_hooks"), dict) else {}
    out["call_hooks"] = {"opener_weights": {str(k): clamp((v or {}).get("weight") if isinstance(v, dict) else v)
                                            for k, v in (ch.get("opener_weights") or {}).items()}
                         if isinstance(ch.get("opener_weights"), dict) else {}}
    ea = data.get("email_advisor") if isinstance(data.get("email_advisor"), dict) else {}
    out["email_advisor"] = {
        "prefer_angles": [str(x) for x in (ea.get("prefer_angles") or [])][:10] if isinstance(ea.get("prefer_angles"), list) else [],
        "deprioritize_angles": [str(x) for x in (ea.get("deprioritize_angles") or [])][:10] if isinstance(ea.get("deprioritize_angles"), list) else [],
        "by_buyer_type": {norm_text(k): {"prefer": [str(a) for a in (v or {}).get("prefer", [])][:5]}
                          for k, v in (ea.get("by_buyer_type") or {}).items() if isinstance(v, dict)}
        if isinstance(ea.get("by_buyer_type"), dict) else {},
    }
    return out


def load(now: datetime | None = None, path: Path | None = None) -> dict | None:
    """Sanitised adaptation or None (= neutral). Never raises."""
    try:
        if not enabled():
            return None
        p = path or adaptation_path()
        if p is None or not p.is_file():
            return None
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, (now or datetime.now(IST)).astimezone(IST).date().isoformat())
        if _cache["key"] == key:
            return _cache["data"]
        raw = json.loads(p.read_text(encoding="utf-8"))
        data = _sanitise(raw) if _valid(raw, now) else None
        _cache.update(key=key, data=data)
        return data
    except Exception:  # noqa: BLE001 - fail open to neutral
        return None


def dim_weight(dim: str, value: Any, data: dict | None = None) -> float:
    d = data if data is not None else load()
    if not d:
        return 1.0
    try:
        return clamp(d["lead_weights"].get(dim, {}).get(norm_text(value), 1.0))
    except Exception:  # noqa: BLE001
        return 1.0


def lead_multiplier(lead, data: dict | None = None) -> float:
    """Bounded product of buyer-type x source x city weights, clamped to [0.5, 1.5]."""
    d = data if data is not None else load()
    if not d:
        return 1.0
    try:
        m = (dim_weight("buyer_type", lead_buyer_type(lead), d)
             * dim_weight("lead_source", lead_source_key(lead), d)
             * dim_weight("city", lead_city(lead), d))
        return clamp(m)
    except Exception:  # noqa: BLE001
        return 1.0


def _tier(w: float) -> int:
    return -1 if w >= BOOST_AT else (1 if w <= DEMOTE_AT else 0)


def ist_slot(dt_ist: datetime) -> str | None:
    """Call/send slot inside 09:30-19:00 IST, else None."""
    m = dt_ist.hour * 60 + dt_ist.minute
    for name, a, b in SLOTS:
        if a <= m < b:
            return name
    return None


SLOTS = (("09:30-11:00", 570, 660), ("11:00-13:00", 660, 780), ("13:00-15:00", 780, 900),
         ("15:00-17:00", 900, 1020), ("17:00-19:00", 1020, 1140))


def learned_rank(lead, now_utc: datetime | None = None, channel: str | None = None,
                 data: dict | None = None) -> int:
    """Tie-break rank (lower first). 0 when neutral. Range -4..4 (call channel: -5..5
    with the end-of-day call audit tier, 2 Dec 2026 t382u)."""
    d = data if data is not None else load()
    r = 0
    if d:
        try:
            r = (_tier(dim_weight("buyer_type", lead_buyer_type(lead), d))
                 + _tier(dim_weight("lead_source", lead_source_key(lead), d))
                 + _tier(dim_weight("city", lead_city(lead), d)))
            if channel == "call":
                n = now_utc or datetime.utcnow()
                now_ist = (n if n.tzinfo else n.replace(tzinfo=timezone.utc)).astimezone(IST)
                slot = ist_slot(now_ist)
                best = d["call_timing"]["best_slot_by_type"].get(lead_buyer_type(lead))
                if slot and best and best == slot:
                    r -= 1
        except Exception:  # noqa: BLE001
            r = 0
    if channel == "call":
        r += call_audit_rank(lead, now_utc=now_utc)
    return int(r)


# ----------------------------------------------------------------------------
# 2 Dec 2026 3:38 PM IST (Hiten t382u): End-of-day Call Audit -> next-day cold calls.
# The evening loop writes a `cold_call_adaptation` block (call_audit.py). Live code
# reads it ONLY through the two functions below:
#   * call_audit_rank(lead)          bounded category x IST-bucket tie-break (-1/0/+1),
#                                    used inside learned_rank(channel="call"), i.e. AFTER
#                                    ring > category-day > fresh/retry > new-small; due
#                                    callbacks and warm follow-ups are picked before it.
#   * daily_audit_coaching_block()   advisory coaching text for the cold-call brief.
# Fail-safe: missing / malformed / wrong schema / generated > 48h ago -> None (no-op).
# Kill switch: AI_CALL_DAILY_AUDIT_ADAPT=0 (LEARNING_ADAPTATION=0 also disables it).
# Every hint is re-checked against the copy/wording gate on read; failing hints are dropped.
CALL_AUDIT_SCHEMA = "purity.cold_call_adaptation.v1"
CALL_AUDIT_MAX_AGE_H = 48
CALL_AUDIT_BUCKETS = ("morning", "afternoon", "evening")
COACHING_HEADER = "DAILY CALL AUDIT COACHING (ADVISORY — NEVER OVERRIDE COMPLIANCE OR CONSENT):"
COACHING_MAX_CHARS = 520
_ca_cache: dict[str, Any] = {"key": None, "data": None}


def call_audit_enabled() -> bool:
    return enabled() and (os.getenv("AI_CALL_DAILY_AUDIT_ADAPT", "1") or "1").strip().lower() not in {
        "0", "false", "no", "off"}


def _parse_gen_ist(v: Any) -> datetime | None:
    try:
        s = re.sub(r"\s*IST\s*$", "", str(v or "").strip())
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except (TypeError, ValueError):
        return None


def _sanitise_call_audit(cca: dict) -> dict | None:
    if not isinstance(cca, dict) or cca.get("schema") != CALL_AUDIT_SCHEMA:
        return None
    from app.services.outreach_intelligence.call_audit import hint_gate, MAX_HINTS

    def _w(v):
        return clamp(v.get("weight") if isinstance(v, dict) else v)
    tb = cca.get("time_bucket_weights") if isinstance(cca.get("time_bucket_weights"), dict) else {}
    cw = cca.get("category_connect_weights") if isinstance(cca.get("category_connect_weights"), dict) else {}
    cb = cca.get("category_bucket_weights") if isinstance(cca.get("category_bucket_weights"), dict) else {}
    hints: list[str] = []
    for h in (cca.get("next_day_call_hints") or []) if isinstance(cca.get("next_day_call_hints"), list) else []:
        text = re.sub(r"\s+", " ", str((h or {}).get("hint") if isinstance(h, dict) else h or "")).strip()
        ok, _why = hint_gate(text)
        if ok and text not in hints:
            hints.append(text)
        if len(hints) >= MAX_HINTS:
            break
    return {
        "generated_at_ist": cca.get("generated_at_ist"),
        "learned_from_date": cca.get("learned_from_date"),
        "time_bucket_weights": {str(k): _w(v) for k, v in tb.items() if str(k) in CALL_AUDIT_BUCKETS},
        "category_connect_weights": {norm_text(k): _w(v) for k, v in cw.items() if norm_text(k)},
        "category_bucket_weights": {norm_text(c): {str(k): _w(v) for k, v in sec.items() if str(k) in CALL_AUDIT_BUCKETS}
                                    for c, sec in cb.items() if norm_text(c) and isinstance(sec, dict)},
        "hints": hints,
    }


def call_audit_adaptation(now: datetime | None = None, path: Path | None = None) -> dict | None:
    """Sanitised cold_call_adaptation, or None (= no-op). Never raises."""
    try:
        if not call_audit_enabled():
            return None
        p = path or adaptation_path()
        if p is None or not p.is_file():
            return None
        n = (now or datetime.now(IST))
        n = n if n.tzinfo else n.replace(tzinfo=timezone.utc)
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, n.astimezone(IST).strftime("%Y-%m-%d %H"))
        if _ca_cache["key"] == key:
            return _ca_cache["data"]
        raw = json.loads(p.read_text(encoding="utf-8"))
        data = None
        if isinstance(raw, dict) and raw.get("schema") == SCHEMA and isinstance(raw.get("cold_call_adaptation"), dict):
            gen = _parse_gen_ist(raw["cold_call_adaptation"].get("generated_at_ist"))
            if gen is not None:
                age_h = (n - gen).total_seconds() / 3600.0
                if -1.0 <= age_h <= CALL_AUDIT_MAX_AGE_H:
                    data = _sanitise_call_audit(raw["cold_call_adaptation"])
        _ca_cache.update(key=key, data=data)
        return data
    except Exception:  # noqa: BLE001 - fail safe to no-op
        return None


def _bucket_now(now_utc: datetime | None) -> str | None:
    n = now_utc or datetime.utcnow()
    t = (n if n.tzinfo else n.replace(tzinfo=timezone.utc)).astimezone(IST)
    m = t.hour * 60 + t.minute
    for name, a, b in (("morning", 570, 750), ("afternoon", 750, 960), ("evening", 960, 1140)):
        if a <= m < b:
            return name
    return None


def call_audit_rank(lead, now_utc: datetime | None = None, data: dict | None = None) -> int:
    """-1 (dial earlier) / 0 / +1 from the audited category x current IST bucket. 0 when off."""
    try:
        d = data if data is not None else call_audit_adaptation()
        if not d:
            return 0
        cat = lead_buyer_type(lead)
        w = clamp(d["category_connect_weights"].get(cat, 1.0))
        b = _bucket_now(now_utc)
        if b:
            w = clamp(w * d["category_bucket_weights"].get(cat, {}).get(b, 1.0))
        return _tier(w)
    except Exception:  # noqa: BLE001
        return 0


def daily_audit_coaching_block(now: datetime | None = None, data: dict | None = None,
                               max_chars: int = COACHING_MAX_CHARS) -> str:
    """'' or the bounded advisory coaching section for the cold-call brief."""
    try:
        d = data if data is not None else call_audit_adaptation(now=now)
        if not d or not d.get("hints"):
            return ""
        out = COACHING_HEADER
        added = 0
        for i, h in enumerate(d["hints"], 1):
            piece = f" {i}) {h}"
            if len(out) + len(piece) > max_chars:
                break
            out += piece
            added += 1
        return out if added else ""
    except Exception:  # noqa: BLE001
        return ""


def sql_learned_rank_clause(now_utc: datetime | None = None):
    """SQLAlchemy ORDER BY clause mirroring learned_rank (email channel), or None when neutral."""
    d = load()
    if not d:
        return None
    try:
        from sqlalchemy import case, func, literal, or_
        from app.models.models import B2BLead
        lw = d["lead_weights"]
        terms = []
        cat = func.lower(func.trim(func.coalesce(func.nullif(B2BLead.searched_category, ""),
                                                 func.nullif(B2BLead.division, ""), B2BLead.segment, "")))
        city = func.lower(func.trim(func.coalesce(B2BLead.city, "")))
        src = func.lower(func.coalesce(B2BLead.lead_source, "") + " " + func.coalesce(B2BLead.acquisition_source, ""))

        def _split(sec):
            up = [k for k, w in sec.items() if _tier(w) == -1]
            down = [k for k, w in sec.items() if _tier(w) == 1]
            return up, down

        for col, dim in ((cat, "buyer_type"), (city, "city")):
            up, down = _split(lw.get(dim, {}))
            whens = []
            if up:
                whens.append((col.in_(up), -1))
            if down:
                whens.append((col.in_(down), 1))
            if whens:
                terms.append(case(*whens, else_=0))
        up, down = _split(lw.get("lead_source", {}))
        pats = {k: [p for p, kk in SOURCE_PATTERNS if kk == k] for k in set(up) | set(down)}
        whens = []
        for k in up:
            if pats.get(k):
                whens.append((or_(*[src.like(f"%{p}%") for p in pats[k]]), -1))
        for k in down:
            if pats.get(k):
                whens.append((or_(*[src.like(f"%{p}%") for p in pats[k]]), 1))
        if whens:
            terms.append(case(*whens, else_=0))
        if not terms:
            return None
        expr = terms[0]
        for t in terms[1:]:
            expr = expr + t
        return expr.asc()
    except Exception:  # noqa: BLE001
        return None


def email_angle_advice(buyer_type: str | None = None, data: dict | None = None) -> dict:
    """Advisory angle keys for the copy advisor. Never text; copy still passes wording_gate/copy_lint."""
    d = data if data is not None else load()
    if not d:
        return {"prefer_angles": [], "deprioritize_angles": [], "segment_prefer": [], "source": "neutral"}
    ea = d.get("email_advisor", {})
    seg = ea.get("by_buyer_type", {}).get(norm_text(buyer_type), {}) if buyer_type else {}
    return {"prefer_angles": list(ea.get("prefer_angles", [])),
            "deprioritize_angles": list(ea.get("deprioritize_angles", [])),
            "segment_prefer": list(seg.get("prefer", [])),
            "source": f"next_day_adaptation {d.get('for_date')}"}


def opener_prior(variant: str | None, data: dict | None = None) -> float:
    d = data if data is not None else load()
    if not d or not variant:
        return 1.0
    return clamp(d.get("call_hooks", {}).get("opener_weights", {}).get(str(variant), 1.0))
