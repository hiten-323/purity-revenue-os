"""16 Dec 2026 (Hiten t925u "yes" + t926u "all", 9:17 PM IST, via B-B Conversion):
CATALOGUE-NOT-DELIVERED ALERT.

When an AI call ends with a WhatsApp catalogue yes (call_results outcome / raw_outcome
CATALOGUE_REQUESTED or WHATSAPP_OPT_IN) and Klaviyo has recorded no "Received WhatsApp" event
for that lead within 30 minutes, Hiten gets ONE email (his own inbox, the same Zoho founder-only
path as the daily brief / system alerts: founder_brief.send_founder_system_email) naming the lead
and the LAST 4 digits of the phone, plus what the server saw (no WhatsApp queued / relayed only /
Klaviyo "Failed to Deliver WhatsApp" + vendor code). Example that slipped: MeeMoo, Mansa (#3299),
16 Dec 5:31 PM IST.

Never messages a lead, never sends WhatsApp, never touches consent, send gates or calling.

Delivery evidence: a Klaviyo "Received WhatsApp" event (metric RurnbR) at/after the call end
(-5 min) whose profile external_id is lead-<id> or whose To Number matches the lead's phone /
consent_phone / whatsapp_number (last 10 digits); or an outbound_whatsapp row DELIVERED.

No retroactive spam: the first run stamps activated_at and only opt-ins that ended after it are
considered (MeeMoo is already known to Hiten). One alert per opt-in call (state file
logs/catalogue_delivery_alerts.json); misses found in the same pass share one email. If Klaviyo
cannot be read the pass is skipped and retried; if the email is refused (shared Zoho pacing) the
miss stays pending and is retried next worker cycle.
Kill switch: CATALOGUE_DELIVERY_ALERT_ENABLED=0. Wait: CATALOGUE_DELIVERY_ALERT_WAIT_MIN (30).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

ENV = "CATALOGUE_DELIVERY_ALERT_ENABLED"
WAIT_ENV = "CATALOGUE_DELIVERY_ALERT_WAIT_MIN"
OPTIN_OUTCOMES = ("CATALOGUE_REQUESTED", "WHATSAPP_OPT_IN")
RECEIVED_METRIC = "RurnbR"   # Klaviyo "Received WhatsApp"
LOOKBACK = timedelta(hours=24)
IST = timedelta(hours=5, minutes=30)
_LOCK = threading.Lock()


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def wait() -> timedelta:
    try:
        return timedelta(minutes=max(5, int(os.getenv(WAIT_ENV, "30"))))
    except ValueError:
        return timedelta(minutes=30)


def state_path() -> Path:
    p = os.getenv("CATALOGUE_DELIVERY_ALERT_STATE_FILE")
    if p:
        return Path(p)
    return Path(__file__).resolve().parents[3] / "logs" / "catalogue_delivery_alerts.json"


def _load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        log.error("catalogue alert state not saved: %s", exc)


def _naive(v):
    if v is None:
        return None
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if v.tzinfo is not None:
        v = v.astimezone(timezone.utc).replace(tzinfo=None)
    return v


def last10(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    return d[-10:] if len(d) >= 10 else ""


def mask(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    return ("ending " + d[-4:]) if len(d) >= 4 else "no number"


def ist(v) -> str:
    v = _naive(v)
    return (v + IST).strftime("%-I:%M %p IST, %d %b") if v else "?"


def due_optins(db, now, since) -> list[dict]:
    """Latest opt-in call per lead that ended in [since, now - wait]."""
    from sqlalchemy import text
    lo = max(now - LOOKBACK, since)
    hi = now - wait()
    if hi <= lo:
        return []
    rows = db.execute(text(
        "select id, lead_id, coalesce(ended_at, started_at) as t from call_results "
        "where (upper(coalesce(outcome,'')) in ('CATALOGUE_REQUESTED','WHATSAPP_OPT_IN') "
        "    or upper(coalesce(raw_outcome,'')) in ('CATALOGUE_REQUESTED','WHATSAPP_OPT_IN')) "
        "and lead_id is not null and coalesce(ended_at, started_at) >= :lo and coalesce(ended_at, started_at) <= :hi "
        "order by coalesce(ended_at, started_at)"), {"lo": lo, "hi": hi}).fetchall()
    by_lead: dict = {}
    for rid, lid, t in rows:
        t = _naive(t)
        if t is None:
            continue
        by_lead[int(lid)] = {"call_result_id": int(rid), "lead_id": int(lid), "t": t}
    return sorted(by_lead.values(), key=lambda c: c["t"])


def fetch_received(since: datetime) -> list[dict]:
    """Klaviyo "Received WhatsApp" events since 'since' (UTC): [{at, ext, to10, flow}]."""
    from urllib.parse import urlencode
    from app.services.klaviyo_sync import _request
    s = since.replace(microsecond=0).isoformat() + "+00:00"
    filt = 'and(equals(metric_id,"%s"),greater-than(datetime,%s))' % (RECEIVED_METRIC, s)
    path = "/events?" + urlencode({"filter": filt, "include": "profile", "page[size]": "200", "sort": "-datetime"})
    payload = _request("GET", path).json()
    profiles = {x.get("id"): x.get("attributes") or {} for x in payload.get("included", []) if x.get("type") == "profile"}
    out = []
    for e in payload.get("data", []) or []:
        a = e.get("attributes") or {}
        p = a.get("event_properties") or {}
        pid = (((e.get("relationships") or {}).get("profile") or {}).get("data") or {}).get("id")
        pa = profiles.get(pid, {})
        out.append({"at": _naive(a.get("datetime")), "ext": str(pa.get("external_id") or ""),
                    "to10": last10(p.get("To Number")) or last10(pa.get("phone_number")), "flow": p.get("$flow")})
    return out


def _lead_numbers(lead) -> set:
    return {n for n in (last10(getattr(lead, k, None)) for k in ("consent_phone", "whatsapp_number", "phone")) if n}


def delivered(lead, t, events, db) -> bool:
    nums = _lead_numbers(lead)
    floor = t - timedelta(minutes=5)
    for ev in events:
        if ev["at"] is None or ev["at"] < floor:
            continue
        if ev["ext"] == "lead-%s" % lead.id or (ev["to10"] and ev["to10"] in nums):
            return True
    try:
        from sqlalchemy import text
        r = db.execute(text("select 1 from outbound_whatsapp where lead_id=:l and created_at>=:f and "
                            "(upper(coalesce(status,''))='DELIVERED' or delivered_at is not null) limit 1"),
                       {"l": lead.id, "f": floor}).fetchone()
        return bool(r)
    except Exception:  # noqa: BLE001
        return False


def server_view(db, lead_id, t) -> str:
    from sqlalchemy import text
    try:
        r = db.execute(text("select status, created_at, failed_at, whatsapp_response from outbound_whatsapp "
                            "where lead_id=:l and created_at>=:f order by id desc limit 1"),
                       {"l": lead_id, "f": t - timedelta(minutes=10)}).fetchone()
    except Exception:  # noqa: BLE001
        return "server WhatsApp ledger unreadable"
    if not r:
        return "no catalogue WhatsApp was queued on the server after the call"
    status, created, failed, resp = r
    try:
        j = json.loads(resp or "{}")
    except ValueError:
        j = {}
    st = str(status or "").upper()
    if st == "FAILED":
        code = j.get("vendor_error_code")
        return "Klaviyo reported 'Failed to Deliver WhatsApp'%s at %s" % (
            (" (vendor error %s)" % code) if code else "", ist(failed or created))
    if st == "SENT":
        return "Klaviyo relayed it at %s, but no 'Received WhatsApp' yet" % ist(created)
    return "server status %s since %s" % (st or "unknown", ist(created))


def build_email(items: list[dict]) -> tuple[str, str]:
    first = items[0]
    subj = "[Purity ALERT] Catalogue not delivered: %s (%s)" % (first["name"], first["masked"])
    if len(items) > 1:
        subj += " + %d more" % (len(items) - 1)
    lines = ["A lead said yes to the WhatsApp catalogue on an AI call, but Klaviyo has recorded no "
             "'Received WhatsApp' for them within %d minutes." % int(wait().total_seconds() // 60), ""]
    for it in items:
        lines.append("- %s (lead %s), phone %s. Said yes at %s. %s." % (
            it["name"], it["lead_id"], it["masked"], it["at_ist"], it["server"]))
    lines += ["", "Please send the catalogue from your WhatsApp, or check the number.",
              "This alert was sent only to you; nothing was sent to the lead.",
              "-- Purity Revenue OS (automated catalogue delivery check)"]
    return subj[:200], "\n".join(lines)


def _default_sender(subject: str, body: str) -> dict:
    from app.services.founder_brief import send_founder_system_email
    return send_founder_system_email(subject, body)


def run(db, now: datetime | None = None, *, sender=None, fetch=None, dry_run: bool = False) -> dict:
    """One pass. Returns a small report; never raises."""
    if not enabled():
        return {"enabled": False}
    now = _naive(now) or datetime.utcnow()
    path = state_path()
    with _LOCK:
        state = _load(path)
        if not state.get("activated_at"):
            state = {"activated_at": now.isoformat(), "done": {}}
            if not dry_run:
                _save(path, state)
            return {"activated": state["activated_at"], "checked": 0}
        since = _naive(state["activated_at"])
        done = state.setdefault("done", {})
        try:
            cands = [c for c in due_optins(db, now, since) if str(c["call_result_id"]) not in done]
        except Exception as exc:  # noqa: BLE001
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            return {"error": "opt-in query failed: %s" % exc.__class__.__name__}
        if not cands:
            return {"checked": 0}
        try:
            events = (fetch or fetch_received)(min(c["t"] for c in cands) - timedelta(minutes=10))
        except Exception as exc:  # noqa: BLE001 - cannot verify -> no alert this pass (retried next cycle)
            log.warning("[catalogue-alert] Klaviyo read failed (%s); retry next cycle", exc.__class__.__name__)
            return {"error": "klaviyo read failed", "pending": len(cands)}
        from app.models.models import B2BLead
        misses, ok = [], 0
        for c in cands:
            lead = db.get(B2BLead, c["lead_id"])
            if lead is None:
                done[str(c["call_result_id"])] = "lead missing"
                continue
            if delivered(lead, c["t"], events, db):
                done[str(c["call_result_id"])] = "delivered"
                ok += 1
                continue
            name = (getattr(lead, "company", "") or "lead %s" % lead.id).strip()
            city = (getattr(lead, "city", "") or "").strip()
            if city and city.lower() not in name.lower():
                name = "%s, %s" % (name, city)
            misses.append({"call_result_id": c["call_result_id"], "lead_id": lead.id, "name": name[:80],
                           "masked": mask(getattr(lead, "consent_phone", None) or getattr(lead, "phone", None)),
                           "at_ist": ist(c["t"]), "server": server_view(db, lead.id, c["t"])})
        rep = {"checked": len(cands), "delivered": ok, "missed": len(misses)}
        if misses:
            for m in misses:
                log.warning("[catalogue-alert] MISS lead=%s %s opted in %s; %s", m["lead_id"], m["masked"], m["at_ist"], m["server"])
            subj, body = build_email(misses)
            rep["subject"] = subj
            if dry_run:
                rep["body"] = body
                return rep
            try:
                res = (sender or _default_sender)(subj, body)
            except Exception as exc:  # noqa: BLE001
                res = {"sent": False, "reason": "error: %s" % exc}
            rep["sent"] = bool(res.get("sent"))
            if res.get("sent"):
                for m in misses:
                    done[str(m["call_result_id"])] = "alerted %s" % now.isoformat(timespec="seconds")
            else:
                rep["reason"] = str(res.get("reason") or "")[:200]
                log.warning("[catalogue-alert] email to Hiten not sent (%s); retry next cycle", rep["reason"])
        if not dry_run:
            if len(done) > 500:
                for k in sorted(done, key=lambda x: int(x))[:-300]:
                    done.pop(k, None)
            _save(path, state)
        return rep
