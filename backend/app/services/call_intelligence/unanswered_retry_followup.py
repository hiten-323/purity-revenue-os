"""Unanswered-retry follow-up CALLS for leads with NO catalogue sent.

4 Dec 2026, 1:50-1:52 PM IST (Hiten via B-B Conversion / parent): "follow up on leads who don't
have catalog, like in previous calls they're either busy or not reachable or disconnected";
standing rule of 2 Dec: keep reaching a business at different times of day and across days
until a definite answer, within the 2-dials-per-lead-per-day cap. Correction 1:51 PM: do NOT
park / pause after 4 unanswered tries.

Who (class "unanswered"):
  * stage AI_NO_ANSWER, at least one REAL earlier AI dial, and EVERY real dial ended without a
    conversation: busy / 486, no answer, not reachable / voicemail, SIP pre-ring failure
    (400/403/404/480/503 ...), or a disconnect with no real conversation (hang-up under 10 s, or
    HANGUP_NO_OUTCOME / CALLEE_HUNGUP / UNKNOWN with no caller turn).
    Dispatch faults that never left the building (DISPATCH_FAILED / DISPATCH_ERROR / DUPLICATE_ROW ...)
    are not dials and do not make a lead "unanswered";
  * no catalogue sent (catalogue_followup_call.delivery is empty - a catalogue lead is governed by
    the catalogue path instead).
TERMINAL (ends the loop): a connected conversation (7-day rule applies to the lead from then on),
  a definite outcome (clear yes / no, NOT_INTERESTED, founder call request, order / INTERESTED
  hand-off, opt-out / DNC, wrong number, closed, invalid, firm supplier, disqualified), a WhatsApp
  opt-in / catalogue request / SEND_INFO (the catalogue path takes over), a founder row / stage,
  an explicit callback (its own path).
Cadence: Mon-Sat 09:30-19:00 IST; at most MAX_PER_DAY (2, the existing per-lead daily cap) per
  IST day; a retry never repeats the previous dial's slot (morning 09:30-12:30 / afternoon
  12:30-16:00 / evening 16:00-19:00) and goes to the least-tried slot; the pre-dial gate adds the
  180-minute minimum gap. next_followup_date is respected. NO attempt cap and NO park.
  ai_retry_after is NOT read (the old category-day / cooldown logic that set it is what this
  class replaces); the lead's own last dial time and the slot rules decide.
NOT blocked here (by design): the 7-day repeat-dial rule (dial_priority_7day), the category-day
  gate (cold_retry_policy), the 3-in-30-days / 168 h cooldown, cold_retry_policy's 6-unanswered
  cap. STILL blocked: do_not_call / DNC / opt-out / disqualified / closed / won, quarantined or
  invalid numbers (phone_trust), founder-owned leads, outreach holds, standing rules (never
  8591977190; the 4 Dec same-day holds for #2710 #2627 #2823 #2847), the same-business 7-day
  check in warm_call_policy.auto_dial_refusal, the daily cap, call_refusal, voice chokepoint.
Order in the dial queue: after due callbacks, catalogue follow-ups and warm follow-ups, before
  generic cold dials.
Kill switch: AI_UNANSWERED_RETRY_FOLLOWUP_ENABLED=0 (default on) - back to the old cold-retry
  paths exactly.
The park-after-4 rule that B-B Conversion relayed is NOT implemented: Hiten's 1:51 PM correction
  overrides it.
Read-only: never dials, never writes.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

ENV = "AI_UNANSWERED_RETRY_FOLLOWUP_ENABLED"
MAX_PER_DAY_ENV = "AI_UNANSWERED_RETRY_MAX_PER_DAY"
MAX_PER_DAY_DEFAULT = 3  # 7 Dec 2026 (Hiten 2:52 PM IST): 3/day, morning/afternoon/evening, until a definite outcome
# 4 Dec 2026 6:28 PM IST (Hiten "All"): tier C ordering + daily cap. Each has its own kill switch (default ON).
RING_ORDER_ENV = "AI_UNANSWERED_RETRY_RING_ORDER_ENABLED"      # tweak 1: ring, then learned weights; 3+ unanswered to the back
CAP_ENABLED_ENV = "AI_UNANSWERED_RETRY_DAILY_CAP_ENABLED"      # tweak 2: switch for the cap
CAP_ENV = "AI_UNANSWERED_RETRY_DAILY_CAP"                      # tweak 2: the cap itself
CAP_DEFAULT = 20  # 19 Dec 2026 (Hiten daily-conversion audit): lowered from 50 -> 20 so fresh Circle 2/3 & warm closes get majority of dial budget
MAX_ATTEMPTS_ENV = "AI_UNANSWERED_RETRY_MAX_ATTEMPTS"          # 19 Dec 2026: cap unanswered tries per lead (0 = unlimited)
MAX_ATTEMPTS_DEFAULT = 3
BACK_AFTER_UNANSWERED = 3
SHORT_CALL_SECONDS = 10
LOG_REPEAT_MIN = 60
log = logging.getLogger("unanswered_retry_followup")
_LOG_SEEN: dict = {}

NOT_A_DIAL = frozenset({"DISPATCH_FAILED", "DISPATCH_ERROR", "DUPLICATE_ROW", "STUCK_DISPATCH", "AGENT_NOT_JOINED",
                        "NOT_DIALLED", "NOT_DIALED"})
UNREACHED_OUTCOMES = frozenset({
    "NO_ANSWER", "AI_NO_ANSWER", "NOT_ANSWERED", "UNANSWERED", "MISSED", "BUSY", "VOICEMAIL", "RING_TIMEOUT",
    "TIMEOUT", "NO_RESPONSE", "TEMPORARILY_UNAVAILABLE", "FAILED", "NOT_REACHABLE", "UNREACHABLE", "SWITCHED_OFF",
    "DISCONNECTED", "CALL_REJECTED", "REJECTED_BY_CARRIER"})
UNREACHED_TERMINATIONS = frozenset({"PRE_RING_FAILURE", "HANGUP_NO_OUTCOME", "NOT_ANSWERED", "BUSY", "NO_ANSWER",
                                    "SIP_486_BUSY", "UNKNOWN_NO_RESULT", "RING_TIMEOUT", "TIMEOUT"})
UNREACHED_SIP = frozenset({400, 403, 404, 408, 410, 480, 484, 486, 503, 600})
VAGUE_OUTCOMES = frozenset({"CALLEE_HUNGUP", "UNKNOWN", "INCOMPLETE", "HANGUP_NO_OUTCOME", ""})
# a WhatsApp opt-in / catalogue request ends THIS loop (the catalogue path takes the lead)
CATALOGUE_PATH_OUTCOMES = frozenset({"WHATSAPP_OPT_IN", "CATALOGUE_REQUESTED", "SEND_INFO_EMAIL"})


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def max_per_day() -> int:
    try:
        v = int(os.getenv(MAX_PER_DAY_ENV, str(MAX_PER_DAY_DEFAULT)))
    except ValueError:
        v = MAX_PER_DAY_DEFAULT
    return max(1, min(v, MAX_PER_DAY_DEFAULT))   # never above the existing per-lead daily cap


def max_attempts() -> int:
    raw = (os.getenv(MAX_ATTEMPTS_ENV, str(MAX_ATTEMPTS_DEFAULT)) or str(MAX_ATTEMPTS_DEFAULT)).strip().lower()
    if raw in ("0", "off", "false", "no", "none", "unlimited"):
        return 0
    try:
        return max(1, int(raw))
    except ValueError:
        return MAX_ATTEMPTS_DEFAULT


def _cfc():
    from app.services.call_intelligence import catalogue_followup_call as c
    return c


def _definite_outcomes() -> frozenset:
    c = _cfc()
    try:
        from app.services.cold_retry_policy import DEFINITIVE_OUTCOMES
    except Exception:  # noqa: BLE001
        DEFINITIVE_OUTCOMES = frozenset()
    return (frozenset(DEFINITIVE_OUTCOMES) | c.NO_OUTCOMES | c.DEFINITE_STOP_OUTCOMES | c.DEFINITE_ORDER_OUTCOMES
            | c.FOUNDER_OUTCOMES)


@dataclass
class Decision:
    lead_id: int | None
    in_class: bool = False
    due: bool = False
    state: str = ""
    reason: str = ""
    attempts_total: int = 0


def _u(v) -> str:
    return (str(v) if v is not None else "").strip().upper()


# ------------------------------------------------------------ evidence -----
_SQL = ("select lead_id, started_at, duration_seconds, connected, outcome, termination_reason, sip_status_code, "
        "user_turn_count, summary, status from call_results where upper(coalesce(status,'')) != 'CANCELLED'")


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def label_row(row) -> str:
    """NOT_A_DIAL | UNREACHED | CONNECTED | DEFINITE for one call_results row."""
    c = _cfc()
    outcome, term, sip = _u(row["outcome"]), _u(row["termination_reason"]), _num(row["sip_status_code"])
    dur, conn, turns = _num(row["duration_seconds"]), _num(row["connected"]), _num(row["user_turn_count"])
    summary = row["summary"] or ""
    if outcome in NOT_A_DIAL or term in NOT_A_DIAL or _u(row["status"]) in NOT_A_DIAL:
        return "NOT_A_DIAL"
    if outcome in _definite_outcomes():
        return "DEFINITE"
    if c.keep_trying_enabled() and (c._REFUSAL_RE.search(summary) or c._DEFINITE_RE.search(summary)):
        return "DEFINITE"
    if summary.upper().startswith("FOUNDER_CALL"):
        return "DEFINITE"
    if outcome in UNREACHED_OUTCOMES or term in UNREACHED_TERMINATIONS or (sip in UNREACHED_SIP and not conn):
        return "UNREACHED"
    if outcome in VAGUE_OUTCOMES:
        if (dur is not None and dur < SHORT_CALL_SECONDS) or not turns or conn == 0:
            return "UNREACHED"
        return "CONNECTED"
    return "CONNECTED"          # any other outcome: a real exchange (conservative: leaves the class)


def _parse_ts(v):
    return _cfc()._naive_utc(v)


def _lead_rows(db, lead) -> list[dict]:
    from sqlalchemy import text
    lid = getattr(lead, "id", None)
    out = []
    try:
        rows = db.execute(text(_SQL + " and lead_id = :i"), {"i": lid}).mappings().all()
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        rows = []
    for r in rows:
        out.append({"r": r, "label": label_row(r), "at": _parse_ts(r["started_at"])})
    return out


def _fallback_attempt(lead) -> list[dict]:
    """No call_results rows: use the lead's own last outcome (one unanswered attempt)."""
    oc = _u(getattr(lead, "call_outcome_last", None))
    lc = _parse_ts(getattr(lead, "last_call_date", None))
    if lc is not None and (int(getattr(lead, "ai_call_count", 0) or 0) > 0) and oc in UNREACHED_OUTCOMES:
        return [{"r": None, "label": "UNREACHED", "at": lc}]
    return []


# ------------------------------------------------------------ decision -----
def exclusion(lead, now=None) -> str | None:
    """Attribute-level reasons this lead is never in the class (None = may be)."""
    c = _cfc()
    for _p in (getattr(lead, "phone", None), getattr(lead, "whatsapp_number", None)):
        if c.never_dial(_p):
            return "never-dial number %s" % c._digits10(_p)
    try:
        from app.services.call_intelligence.standing_rules import call_blocked
        sb = call_blocked(lead, now) if now is not None else call_blocked(lead)
    except Exception:  # noqa: BLE001
        sb = "standing rules unavailable"
    if sb:
        return sb
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    if _u(getattr(lead, "outreach_stage", None)) != "AI_NO_ANSWER":
        return "stage %s is not AI_NO_ANSWER" % (_u(getattr(lead, "outreach_stage", None)) or "NONE")
    if _u(getattr(lead, "contact_status", None)) in c.OPT_OUT_CONTACT:
        return "contact_status " + _u(getattr(lead, "contact_status", None))
    if _u(getattr(lead, "consent_status", None)) in c.OPT_OUT_CONSENT:
        return "consent " + _u(getattr(lead, "consent_status", None))
    if _u(getattr(lead, "consent_status", None)) == "EXPLICIT":
        return "WhatsApp opt-in on record (catalogue path)"
    try:
        from app.services.warm_call_policy import CONSENT_SOURCES
        _cs = (getattr(lead, "consent_source", None) or "").strip()
        if _cs and (_cs in CONSENT_SOURCES or _cs.upper() in CONSENT_SOURCES):
            return "opt-in consent_source %s (catalogue path)" % _cs
    except Exception:  # noqa: BLE001
        pass
    if _u(getattr(lead, "status", None)) in c.EXCLUDED_STATUSES:
        return "status " + _u(getattr(lead, "status", None))
    if _u(getattr(lead, "phone_trust", None)) in c.BLOCKED_TRUST:
        return "phone_trust " + _u(getattr(lead, "phone_trust", None))
    if not (getattr(lead, "phone", "") or "").strip():
        return "no phone"
    oc = _u(getattr(lead, "call_outcome_last", None))
    if oc in _definite_outcomes():
        return "definite outcome on record (%s)" % oc
    if oc in CATALOGUE_PATH_OUTCOMES:
        return "opt-in / catalogue request (%s): catalogue path" % oc
    if (getattr(lead, "founder_callback_window", "") or "").strip() or (getattr(lead, "callback_retry_count", 0) or 0) > 0:
        return "explicit callback on record (callback path owns it)"
    return None


def _founder_reason(db, lead, now=None) -> str | None:
    """ANY founder row (every status) / event / stage keeps a lead out of this class."""
    try:
        from app.services.call_intelligence.held_four_release import founder_owned_waived
        if founder_owned_waived(lead, now):
            return None
    except Exception:
        pass
    try:
        from app.services import warm_call_policy as W
        why = W._founder_attr_reason(lead)
        if why:
            return why
        lid = getattr(lead, "id", None)
        if W._rows(db, W._F_ACT_ALL + " and lead_id = :i", {"i": lid}, "action_queue"):
            return "FOUNDER_CALLBACK action on record"
        if W._rows(db, W._F_EV + " and lead_id = :i", {"i": lid}, "workflow_events"):
            return "founder task/request event on record"
        h = W._hold_reason(lead)
        if h:
            return h
    except Exception:  # noqa: BLE001 - fail closed
        return "founder-owned check unavailable"
    return None


def evaluate(db, lead, now: datetime | None = None, _rows=None) -> Decision:
    c = _cfc()
    now = c._naive_utc(now) or datetime.utcnow()
    d = Decision(lead_id=getattr(lead, "id", None))
    if not enabled():
        d.state, d.reason = "DISABLED", "kill switch %s=0" % ENV
        return d
    ex = exclusion(lead, now)
    if ex:
        d.state, d.reason = "EXCLUDED", ex
        return d
    f = _founder_reason(db, lead, now)
    if f:
        d.state, d.reason = "EXCLUDED", "founder-owned: " + f
        return d
    try:
        if c.delivery(db, lead)[0] is not None:
            d.state, d.reason = "EXCLUDED", "catalogue sent (catalogue follow-up path owns it)"
            return d
    except Exception:  # noqa: BLE001 - fail closed
        d.state, d.reason = "EXCLUDED", "catalogue check unavailable"
        return d
    rows = _rows if _rows is not None else _lead_rows(db, lead)
    real = [x for x in rows if x["label"] != "NOT_A_DIAL"]
    if not real and not rows:
        real = _fallback_attempt(lead)
    if not real:
        d.state, d.reason = "NOT_CLASS", "no real earlier AI dial"
        return d
    d.attempts_total = len(real)
    if any(x["label"] in ("CONNECTED", "DEFINITE") for x in real):
        d.state = "NOT_CLASS"
        d.reason = "an earlier dial reached a conversation / definite outcome (existing rules incl. 7-day apply)"
        return d
    cap_tries = max_attempts()
    if cap_tries > 0 and len(real) >= cap_tries:
        d.state = "CAPPED"
        d.reason = "max unanswered attempts (%d) reached; freeing dial budget for fresh & warm leads" % cap_tries
        return d
    d.in_class = True
    ist = c._ist(now)
    ok, why = c.in_window(now)
    if not ok:
        d.state, d.reason = "WAITING", why
        return d
    nf = str(getattr(lead, "next_followup_date", "") or "").strip()[:10]
    if len(nf) == 10:
        try:
            if now < c._ist_day_start_utc(datetime.strptime(nf, "%Y-%m-%d").date()):
                d.state, d.reason = "WAITING", "next_followup_date %s not reached" % nf
                return d
        except ValueError:
            pass
    times = sorted(x["at"] for x in real if x["at"] is not None and x["at"] <= now)
    today = [t for t in times if c._ist(t).date() == ist.date()]
    if len(today) >= max_per_day():
        d.state, d.reason = "WAITING", "%d unanswered dials already today (max %d per IST day)" % (len(today), max_per_day())
        return d
    cur = c.slot_of(now)
    if times:
        last_slot = c.slot_of(times[-1])
        if last_slot == cur and last_slot is not None:
            d.state, d.reason = "WAITING", "previous dial was in the %s slot - retry in a different time of day" % cur
            return d
    counts = {s[0]: 0 for s in c.SLOTS}
    for t in times:
        sl = c.slot_of(t)
        if sl in counts:
            counts[sl] += 1
    if cur in counts and counts[cur] > min(counts.values()):
        want = [k for k, v in counts.items() if v == min(counts.values())]
        d.state = "WAITING"
        d.reason = "%s slot tried %d time(s); waiting for a less-tried slot (%s)" % (cur, counts[cur], "/".join(want))
        return d
    d.due, d.state = True, "DUE"
    d.reason = "unanswered-retry due (try %d, %s slot, no cap / no park)" % (len(real) + 1, cur)
    return d


def gate(lead, now: datetime | None = None, db=None) -> tuple[bool, bool, str]:
    """(owned, due, reason) for the dispatch gate; fails closed (not owned) on error so the
    old paths keep deciding."""
    try:
        if db is None:
            from sqlalchemy.orm import object_session
            db = object_session(lead)
        d = evaluate(db, lead, now=now)
    except Exception:  # noqa: BLE001
        return False, False, ""
    return bool(d.in_class), bool(d.due), d.reason


def _log_decision(lead, d: Decision, now: datetime) -> None:
    try:
        c = _cfc()
        lid = getattr(lead, "id", None)
        key = (("PICK" if d.due else "SKIP"), d.state, re.sub(r"\d{1,2}:\d{2}", "", d.reason or ""))
        prev = _LOG_SEEN.get(lid)
        if not d.due and prev and prev[0] == key and now - prev[1] < timedelta(minutes=LOG_REPEAT_MIN):
            return
        _LOG_SEEN[lid] = (key, now)
        log.info("UNANSWERED_RETRY %s", json.dumps({
            "decision": key[0], "lead_id": lid, "state": d.state, "attempts": d.attempts_total,
            "reason": re.sub(r"\d{7,}", "<masked>", d.reason or ""),
            "at_ist": c._ist(now).strftime("%Y-%m-%d %H:%M")}, sort_keys=True))
    except Exception:  # noqa: BLE001
        pass


def _flag(name: str) -> bool:
    return (os.environ.get(name, "1") or "1").strip().lower() not in ("0", "false", "off", "no")


def ring_order_enabled() -> bool:
    return enabled() and _flag(RING_ORDER_ENV)


def cap_enabled() -> bool:
    return enabled() and _flag(CAP_ENABLED_ENV)


def daily_cap() -> int:
    try:
        return max(0, int(os.environ.get(CAP_ENV, str(CAP_DEFAULT)) or CAP_DEFAULT))
    except ValueError:
        return CAP_DEFAULT


def dials_today(by_lead: dict, now: datetime) -> int:
    """Tier C dials already made today (IST): real dials of a lead whose EARLIER real dials were all
    UNREACHED (so the lead was in this class when it was dialled). Derived from call_results - no state."""
    c = _cfc()
    today = c._ist(now).date()
    n = 0
    for rows in by_lead.values():
        real = sorted((x for x in rows if x["label"] != "NOT_A_DIAL" and x["at"] is not None and x["at"] <= now),
                      key=lambda x: x["at"])
        seen = False
        for x in real:
            if seen and c._ist(x["at"]).date() == today:
                n += 1
            if x["label"] != "UNREACHED":
                break
            seen = True
    return n


def _order_key(l, now, attempts, dp7):
    """Tweak 1: priority rank, then 3+ unanswered to the back (still retried), then ring (Abohar first),
    then learned category/slot weights (lead_ordering.ring_category_small_key, graceful when no
    next_day_adaptation file), then oldest last call."""
    back = 1 if attempts.get(l.id, 0) >= BACK_AFTER_UNANSWERED else 0
    try:
        from app.services import lead_ordering as _lo
        rk = tuple(_lo.ring_category_small_key(l, now_utc=now, channel="call"))
    except Exception:  # noqa: BLE001
        rk = (6,)
    # 16 Dec 2026 (Hiten): lead-hunt intent=high retries go before the ring / distance keys.
    try:
        from app.services.lead_ordering import hunt_high_intent_rank as _hhi
        hi = _hhi(l)
    except Exception:  # noqa: BLE001
        hi = 1
    return (dp7.priority_rank(l), hi, back) + rk + (_parse_ts(getattr(l, "last_call_date", None)) or now, l.id)


def select_due(db, base_filters, now: datetime | None = None, return_capped: bool = False, defer_cap: bool = False):
    """Due unanswered-retry leads (passing the caller's base dialable filters). One bulk
    query for the dial history instead of one per lead.
    return_capped=True -> (kept, over_cap): over_cap = due leads held back by the daily cap
    (AI_UNANSWERED_RETRY_DAILY_CAP, default 50 tier C dials per IST day).
    defer_cap=True -> (ordered_all, room): the full ordered list and the cap room left today (None = no cap), so
    the caller applies the cap AFTER its own filters and held-back leads do not use up cap slots."""
    _r = (lambda k, o=(): (k, list(o))) if (return_capped or defer_cap) else (lambda k, o=(): k)
    if defer_cap:
        _r = lambda k, o=(): (k, None)  # noqa: E731
    if not enabled():
        return _r([])
    from sqlalchemy import text
    from app.models.models import B2BLead
    c = _cfc()
    now = c._naive_utc(now) or datetime.utcnow()
    q = db.query(B2BLead).filter(*base_filters, B2BLead.outreach_stage == "AI_NO_ANSWER")
    leads = [l for l in q.all() if exclusion(l, now) is None]
    if not leads:
        return _r([])
    by_lead: dict = {}
    try:
        for r in db.execute(text(_SQL)).mappings().all():
            by_lead.setdefault(r["lead_id"], []).append({"r": r, "label": label_row(r), "at": _parse_ts(r["started_at"])})
    except Exception:  # noqa: BLE001
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        by_lead = {}
    out = []
    for l in leads:
        d = evaluate(db, l, now=now, _rows=by_lead.get(l.id, []))
        _log_decision(l, d, now)
        if d.due:
            out.append(l)
    attempts = {l.id: sum(1 for x in by_lead.get(l.id, []) if x["label"] != "NOT_A_DIAL") for l in out}
    try:
        from app.services import dial_priority_7day as _dp7
        if ring_order_enabled():
            try:
                out.sort(key=lambda l: _order_key(l, now, attempts, _dp7))
            except Exception:  # noqa: BLE001 - never lose the class over an ordering error
                out.sort(key=lambda l: (_dp7.priority_rank(l), _parse_ts(getattr(l, "last_call_date", None)) or now, l.id))
        else:
            out.sort(key=lambda l: (_dp7.priority_rank(l), _parse_ts(getattr(l, "last_call_date", None)) or now, l.id))
    except Exception:  # noqa: BLE001
        out.sort(key=lambda l: l.id)
    over: list = []
    if defer_cap:
        return out, (max(0, daily_cap() - dials_today(by_lead, now)) if cap_enabled() else None)
    if cap_enabled():
        room = max(0, daily_cap() - dials_today(by_lead, now))
        if len(out) > room:
            out, over = out[:room], out[room:]
            log.info("UNANSWERED_RETRY cap %d: %d due lead(s) held to a later tick/day", daily_cap(), len(over))
    return _r(out, over)


def dry_run_report(db, now: datetime | None = None) -> list[dict]:
    """Read-only list of every AI_NO_ANSWER lead with its decision (phones masked)."""
    from app.models.models import B2BLead
    c = _cfc()
    now = c._naive_utc(now) or datetime.utcnow()
    rows = []
    for l in db.query(B2BLead).filter(B2BLead.outreach_stage == "AI_NO_ANSWER").order_by(B2BLead.id).all():
        d = evaluate(db, l, now=now)
        ph = "".join(ch for ch in str(l.phone or "") if ch.isdigit())
        rows.append({"lead_id": l.id, "company": (l.company or "")[:40], "phone": ("…" + ph[-4:]) if ph else "",
                     "in_class": d.in_class, "due": d.due, "state": d.state, "attempts": d.attempts_total,
                     "reason": d.reason, "source": l.lead_source})
    return rows
