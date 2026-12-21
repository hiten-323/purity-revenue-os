"""Queued holds block every channel (28 Nov 2026 CRO audit).

The 1 AM holds (hold_needs_named_contact, hold_7day_until_*, pending_hiten_yes,
sent_*_do_not_resend) lived only in the box queue_status_*.csv files, so a fill
queue built from lead lists sent BHIVE, CoWrks, Smartworks and Zoroy anyway.
The box exports every hold to config/outreach_holds.json (crm/holds.py export);
this module reads it so server email, WhatsApp and AI calls refuse a held
address, company domain or business name too. Lead data is never changed.

File format: {"generated_at": "...", "holds": [{"email", "domain", "name_key",
"status", "until" (YYYY-MM-DD or null = until lifted), "scope" ("business",
the default: address, company domain or business name; "email": that address
only), "note"}]}.
No file = no holds. A file that exists but cannot be read holds everything
(fail closed), because a hold we cannot read is still a hold.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta

from app.services.business_key import FREEMAIL, email_name_key, domain_name_key, name_key

HOLDS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "config", "outreach_holds.json")
_cache = {"path": None, "mtime": None, "at": 0.0, "data": None}


def _path() -> str:
    # under pytest only an explicit OUTREACH_HOLDS_FILE is read (tests never see the live holds)
    import sys as _sys
    if os.getenv("OUTREACH_HOLDS_FILE"):
        return os.environ["OUTREACH_HOLDS_FILE"]
    return "" if ("pytest" in _sys.modules or os.getenv("PYTEST_CURRENT_TEST")) else HOLDS_FILE


def _load():
    p = _path()
    if not p or not os.path.exists(p):
        return []
    mt = os.path.getmtime(p)
    if _cache["path"] == p and _cache["mtime"] == mt and time.time() - _cache["at"] < 60:
        return _cache["data"]
    with open(p, encoding="utf-8") as fh:
        data = json.load(fh).get("holds") or []
    _cache.update(path=p, mtime=mt, at=time.time(), data=data)
    return data


def _today_ist(now=None) -> str:
    return ((now or datetime.utcnow()) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")


def held_reason(email: str | None = None, company: str | None = None, website: str | None = None,
                now=None) -> str | None:
    """Reason string if this address / business is on hold, else None."""
    try:
        holds = _load()
    except Exception as exc:
        return f"HOLD: holds file unreadable ({exc.__class__.__name__}); not sent"
    if not holds:
        return None
    e = (email or "").strip().lower()
    dom = e.rsplit("@", 1)[1] if "@" in e else ""
    keys = {k for k in (email_name_key(e), name_key(company), domain_name_key(website)) if k}
    today = _today_ist(now)
    for h in holds:
        until = (h.get("until") or "").strip()
        if until and until < today:
            continue
        he = (h.get("email") or "").strip().lower()
        hd = (h.get("domain") or "").strip().lower()
        hk = (h.get("name_key") or "").strip().lower()
        if (h.get("scope") or "business") == "email":
            # e.g. hold_needs_named_contact: the generic inbox is held, a named
            # contact at the same business is not
            hit = bool(e and he and e == he)
        else:
            hit = (e and he and e == he) or (dom and hd and dom == hd and dom not in FREEMAIL) or (hk and hk in keys)
        if hit:
            st = h.get("status") or "hold"
            return f"HOLD: {st}" + (f" until {until}" if until else "") + " (queued hold, config/outreach_holds.json)"
    return None
