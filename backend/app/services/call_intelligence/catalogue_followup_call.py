"""Automated AI follow-up CALL for B2B leads that already received the catalogue.

3 Dec 2026 (Hiten t830u via B-B Conversion, 6:18 PM IST: "add an automated AI
follow-up call for leads who already received the catalogue -> ok").

Who (eligibility, all from the record):
  * catalogue delivery is on record: an outbound_whatsapp row SENT/DELIVERED/
    READ, a catalogue email_drafts row SENT, or the lead's own stage
    WHATSAPP_SENT / CATALOGUE_SENT_EMAIL (outreach_stage_at = when). The latest
    delivery wins (a re-send restarts the clock);
  * stage WHATSAPP_SENT, CATALOGUE_SENT_EMAIL, WHATSAPP_QUEUED or
    AI_INTEREST_DETECTED, or status WHATSAPP_SENT.
Never (exclusions): FOUNDER_CALL_REQUESTED / founder-owned / HUMAN_TAKEOVER
  (Hiten's 9:15 AM list), DNC / opt-out / suppressed / revoked consent, a
  "no" (NOT_INTERESTED, OPT_OUT, WRONG_NUMBER, WRONG_PERSON, REJECTED), closed
  or won leads, explicit callbacks (their own path), blocked phone trust, and
  the number 8591977190 (any format), ever.
When (cadence):
  * first call 3 days after delivery, never before next_followup_date /
    ai_retry_after; Mon-Sat 09:30-19:00 IST only;
  * an unanswered call is retried on a LATER IST day in a DIFFERENT time-of-day
    slot (morning 09:30-12:30, afternoon 12:30-16:00, evening 16:00-19:00);
  * a clear no / opt-out stops at once; a clear yes (order, price/negotiation,
    founder ask) moves the lead to FOUNDER_CALL_REQUESTED (Hiten's 9:15 AM list);
  * 4 unanswered tries -> parked 30 days (next_followup_date = park end), then
    a fresh round.
State lives only in workflow_events (CATALOGUE_FOLLOWUP_CALL_DISPATCHED /
CATALOGUE_FOLLOWUP_CALL_OUTCOME): no schema change. Every existing dial gate
(DNC, suppression, phone trust, daily cap / gap, business hours, warm-only,
founder-owned, voice chokepoint) still applies; this only selects, adds the
follow-up script, and books the outcome.
Kill switch: AI_CATALOGUE_FOLLOWUP_ENABLED=0 (default on).

4 Dec 2026 (Hiten 8:09 AM IST "Do all the fixes", TA-50 audit; the 21-day
max-age cap was declined, so no age cutoff here):
  * an unclear ANSWERED call (no clear yes / no: cut off, voicemail-like, "send
    info") no longer ends the programme. Up to MAX_UNCLEAR_RETRIES more tries,
    each >= UNCLEAR_RETRY_DAYS (7) after the unclear call, in a different slot;
    the 3rd unclear answer closes it. A clear no / opt-out / DNC (outcome or a
    refusal in the call summary) still stops at once.
    Kill switch: AI_CATALOGUE_UNCLEAR_RETRY_ENABLED=0 (old close-on-answer).
  * one structured log line per pick / skip ("CATALOGUE_FOLLOWUP {json}"),
    repeats of the same skip reason suppressed for LOG_REPEAT_MIN minutes.

4 Dec 2026, 1:48-1:52 PM IST (Hiten via B-B Conversion / parent): "include all till
u have a definite answer" ("... or a founder call or something else"; "do NOT park
or pause leads after 4 unanswered tries").
  * FOUNDER_INCLUDE_ENV (AI_CATALOGUE_FOUNDER_INCLUDE_ALL_ENABLED, default on): a
    FOUNDER_CALLBACK_TODAY / FOUNDER_CALLBACK action_queue row of ANY status (PENDING,
    DONE, CANCELLED, DISMISSED, blank) no longer excludes a catalogue-sent lead from
    THIS follow-up path (scope: warm_call_policy.founder_owned_reason(ignore_callback_rows)
    and the catalogue path only). A status WHATSAPP_SENT lead with no send row counts as
    catalogue-sent from its outreach_stage_at. Founder stage / FOUNDER_CALL_REQUESTED /
    WARM_FOUNDER_TASK events / HUMAN_TAKEOVER / DNC / disqualified still exclude.
  * KEEP_TRYING_ENV (AI_CATALOGUE_KEEP_TRYING_ENABLED, default on):
      TERMINAL (loop ends for good): clear yes / no / NOT_INTERESTED; a founder-call
      request or handed-off order / INTERESTED (-> stage FOUNDER_CALL_REQUESTED on
      Hiten's list); opt-out / DNC; wrong number, business closed, invalid number,
      firm supplier, disqualified / no fit (outcome code or a firm statement in the
      call summary).
      NON-TERMINAL (stay in the loop, NO attempt cap, NO 30-day park): no answer, busy,
      voicemail, hang-up with no outcome, unclear answers (an unclear ANSWERED call is
      retried >= 7 days later, a different slot, with no cap).
    Every cap still applies: Mon-Sat 09:30-19:00 IST, one follow-up dial per IST day,
    slot rotation, next_followup_date, ai_retry_after, the daily cap / min gap in the
    pre-dial gate. AI_CATALOGUE_KEEP_TRYING_ENABLED=0 restores the 8:19 AM behaviour
    (4 unanswered -> park 30 days; 3rd unclear answer closes the programme).
  * attempt counts are in the CATALOGUE_FOLLOWUP log line ("attempts") so a lead that
    has been retried many times can be spotted.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

ENV = "AI_CATALOGUE_FOLLOWUP_ENABLED"
UNCLEAR_ENV = "AI_CATALOGUE_UNCLEAR_RETRY_ENABLED"
FOUNDER_INCLUDE_ENV = "AI_CATALOGUE_FOUNDER_INCLUDE_ALL_ENABLED"
KEEP_TRYING_ENV = "AI_CATALOGUE_KEEP_TRYING_ENABLED"
MAX_UNCLEAR_RETRIES = 2
UNCLEAR_RETRY_DAYS = 7
LOG_REPEAT_MIN = 60
log = logging.getLogger("catalogue_followup_call")
_LOG_SEEN: dict = {}
TRIGGER_DAYS = 3
MAX_UNANSWERED = 4
PARK_DAYS = 30
IN_FLIGHT_HOURS = 2
NEVER_DIAL = frozenset({"8591977190"})  # 15 Dec 2026 (Hiten 10:53 PM IST): 7011988348 unblocked everywhere; only 8591977190 stays hard-blocked
IST = timedelta(hours=5, minutes=30)
WINDOW_START_MIN = 9 * 60 + 30
WINDOW_END_MIN = 19 * 60 + 30  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.
SLOTS = (("morning", 9 * 60 + 30, 12 * 60 + 30),
         ("afternoon", 12 * 60 + 30, 16 * 60),
         ("evening", 16 * 60, 19 * 60 + 30))
EV_DISPATCHED = "CATALOGUE_FOLLOWUP_CALL_DISPATCHED"
EV_OUTCOME = "CATALOGUE_FOLLOWUP_CALL_OUTCOME"

CATALOGUE_STAGES = frozenset({"WHATSAPP_SENT", "CATALOGUE_SENT_EMAIL"})
ELIGIBLE_STAGES = CATALOGUE_STAGES | {"WHATSAPP_QUEUED", "AI_INTEREST_DETECTED"}
EXCLUDED_STAGES = frozenset({
    "FOUNDER_CALL_REQUESTED", "FOUNDER_CALL_COMPLETED", "AI_NOT_INTERESTED", "AI_OPTED_OUT",
    "AI_WRONG_NUMBER", "COMMERCIAL_OPPORTUNITY", "CLOSED_NO_FIT", "CLOSED_UNRECOVERABLE",
    "DISQUALIFIED", "HUMAN_TAKEOVER", "AI_CALLBACK_REQUESTED", "SAMPLE_DISPATCH_CONFIRMED",
    "PROPOSAL_SENT"})
EXCLUDED_STATUSES = frozenset({
    "DISQUALIFIED", "CLOSED_LOST", "DO_NOT_CONTACT", "WRONG_NUMBER", "CLOSED_UNRECOVERABLE",
    "NOT_A_FIT", "BAD_NUMBER", "QUARANTINED", "HUMAN_TAKEOVER", "PAID_CONVERSION", "CLOSED_WON",
    "WON", "CUSTOMER"})
NO_OUTCOMES = frozenset({"NOT_INTERESTED", "OPT_OUT", "OPTED_OUT", "WRONG_NUMBER", "WRONG_PERSON",
                         "REJECTED", "DNC", "DO_NOT_CALL"})
# 4 Dec 2026 (keep-trying): further DEFINITE outcomes that end the loop (only used when
# KEEP_TRYING_ENV is on). Orders / converted go to the founder (POSITIVE), the rest stop.
DEFINITE_STOP_OUTCOMES = frozenset({
    "BUSINESS_CLOSED", "PERMANENTLY_CLOSED", "CLOSED", "INVALID", "INVALID_NUMBER", "NUMBER_INVALID",
    "NOT_A_FIT", "NO_FIT", "DISQUALIFIED", "ALREADY_HAS_SUPPLIER", "HAS_SUPPLIER", "FIRM_SUPPLIER",
    "SUPPLIER_LOCKED", "DND"})
DEFINITE_ORDER_OUTCOMES = frozenset({"ORDER_PLACED", "CONVERTED"})
OPT_OUT_CONSENT = frozenset({"OPT_OUT", "OPTED_OUT", "REVOKED", "DENIED"})
OPT_OUT_CONTACT = frozenset({"OPTED_OUT", "DO_NOT_CONTACT", "SUPPRESSED"})
BLOCKED_TRUST = frozenset({"INVALID", "SHARED_QUARANTINE", "QUARANTINED", "SIP_INVALID", "DEAD_SERIES"})
UNANSWERED_OUTCOMES = frozenset({"NO_ANSWER", "VOICEMAIL", "FAILED", "BUSY", "WAITING", "HOLD",
                                 "TEMPORARILY_UNAVAILABLE", "CALLEE_HUNGUP"})
# A clear yes on this call -> Hiten's 9:15 AM founder call list.
FOUNDER_OUTCOMES = frozenset({"INTERESTED", "HUMAN_HANDOFF", "MEETING_REQUESTED", "CALLBACK_REQUESTED",
                              "SAMPLE_REQUESTED"})
WA_SENT_STATUSES = ("SENT", "DELIVERED", "READ")


PROOF_ENV = "AI_CATALOGUE_DELIVERY_PROOF_ENABLED"


def proof_required() -> bool:
    """4 Dec 2026 6:28 PM IST (Hiten "All", tweak 4): a catalogue follow-up CALL needs a real send/delivery row
    (outbound_whatsapp SENT/DELIVERED/READ or a SENT catalogue email draft). A stage / status that says
    "sent" without a row is NOT proof; such a lead gets a re-send DRAFT (approval queue, never auto-sent)
    and its call waits. Kill switch AI_CATALOGUE_DELIVERY_PROOF_ENABLED=0 (default on)."""
    return (os.getenv(PROOF_ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def enabled() -> bool:
    return (os.getenv(ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def keep_trying_enabled() -> bool:
    return (os.getenv(KEEP_TRYING_ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def founder_include_enabled() -> bool:
    return (os.getenv(FOUNDER_INCLUDE_ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _no_outcomes() -> frozenset:
    return (NO_OUTCOMES | DEFINITE_STOP_OUTCOMES) if keep_trying_enabled() else NO_OUTCOMES


def unclear_retry_enabled() -> bool:
    return (os.getenv(UNCLEAR_ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


# A refusal stated in the call summary is a clear no even when the outcome key is vague.
_REFUSAL_RE = re.compile(
    r"not\s+interested|no\s+interest|do\s*n[o']?t\s+call|not\s+to\s+call|stop\s+calling|"
    r"never\s+call|remove\s+(?:my|our|the)?\s*number|nahi\s+chahiye|nahin\s+chahiye|mat\s+karo", re.I)


# 4 Dec 2026: only FIRM statements count as a definite "closed / wrong / locked-in supplier"
# (keep-trying mode). "we buy from X but open to others" is NOT here: it stays unclear.
_DEFINITE_RE = re.compile(
    r"wrong\s+number|no\s+longer\s+(?:in\s+)?business|(?:business|shop|hotel|restaurant|store|unit)"
    r"\s+(?:is\s+|has\s+)?(?:been\s+)?(?:permanently\s+)?(?:closed|shut\s*down)|permanently\s+closed|"
    r"(?:already\s+(?:has|have)|has|have)\s+a\s+(?:firm|fixed|dedicated|long[- ]term|locked[- ]in)\s+supplier|"
    r"firm\s+supplier|(?:number|phone)\s+(?:does\s+not|doesn'?t|is\s+not)\s+(?:exist|belong|working)", re.I)


def _log_decision(lead, decision: str, state: str, reason: str, now: datetime, attempts=None) -> None:
    """One structured line per pick / skip; an identical skip is re-logged at most
    every LOG_REPEAT_MIN minutes. No phone numbers, ever. Never raises."""
    try:
        lid = getattr(lead, "id", None)
        key = (decision, state, re.sub(r"\d{1,2}:\d{2}", "", reason or ""))
        prev = _LOG_SEEN.get(lid)
        if decision == "SKIP" and prev and prev[0] == key and now - prev[1] < timedelta(minutes=LOG_REPEAT_MIN):
            return
        _LOG_SEEN[lid] = (key, now)
        log.info("CATALOGUE_FOLLOWUP %s", json.dumps({
            "decision": decision, "lead_id": lid, "state": state,
            "reason": re.sub(r"\d{7,}", "<masked>", reason or ""),
            "attempts": attempts,
            "at_ist": _ist(now).strftime("%Y-%m-%d %H:%M")}, sort_keys=True))
    except Exception:  # noqa: BLE001 - logging never breaks the picker
        pass


# ------------------------------------------------------------------ time ----
def _naive_utc(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        s = dt.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                try:
                    dt = datetime.strptime(s[:10], "%Y-%m-%d")
                except ValueError:
                    return None
    if getattr(dt, "tzinfo", None) is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _ist(dt_utc: datetime) -> datetime:
    return dt_utc + IST


def _ist_day_start_utc(d) -> datetime:
    """09:30 IST on IST date d, as naive UTC."""
    return datetime(d.year, d.month, d.day, 9, 30) - IST


def slot_of(dt_utc: datetime) -> str | None:
    m = _ist(dt_utc).hour * 60 + _ist(dt_utc).minute
    for name, lo, hi in SLOTS:
        if lo <= m < hi:
            return name
    return None


def in_window(now: datetime) -> tuple[bool, str]:
    ist = _ist(now)
    m = ist.hour * 60 + ist.minute
    if ist.weekday() == 6:
        # 7 Dec 2026: catalogue follow-up calls may run Sunday 11:00-18:00 IST.
        if 11 * 60 <= m < 18 * 60:
            return True, "inside Sunday follow-up window 11:00-18:00 IST"
        return False, "outside Sunday follow-up window 11:00-18:00 IST"
    if not (WINDOW_START_MIN <= m < WINDOW_END_MIN):
        return False, "outside 09:30-19:30 IST"
    return True, "inside Mon-Sat 09:30-19:30 IST"


def _next_window_start(t: datetime, allowed: tuple[str, ...]) -> datetime:
    """First instant >= t inside Mon-Sat 09:30-19:00 IST and in an allowed slot."""
    t = t.replace(second=0, microsecond=0)
    for _ in range(14 * 4):
        ist = _ist(t)
        if ist.weekday() == 6:
            sunday_slots = (("late_morning", 11 * 60, 13 * 60),
                            ("afternoon", 13 * 60, 15 * 60 + 30),
                            ("evening", 15 * 60 + 30, 18 * 60))
            m = ist.hour * 60 + ist.minute
            for name, lo, hi in sunday_slots:
                if name not in allowed and allowed != ("late_morning", "afternoon", "evening"):
                    # if allowed is weekday names only, map late_morning ~ morning
                    alias = "morning" if name == "late_morning" else name
                    if alias not in allowed and name not in allowed:
                        continue
                if m < hi:
                    start = max(m, lo)
                    return datetime(ist.year, ist.month, ist.day) + timedelta(minutes=start) - IST
        else:
            m = ist.hour * 60 + ist.minute
            for name, lo, hi in SLOTS:
                if name not in allowed:
                    continue
                if m < hi:
                    start = max(m, lo)
                    return datetime(ist.year, ist.month, ist.day) + timedelta(minutes=start) - IST
        nxt = (ist + timedelta(days=1)).date()
        t = datetime(nxt.year, nxt.month, nxt.day) - IST  # IST midnight
    return t


# ------------------------------------------------------------------ phone ---
def _digits10(phone) -> str:
    d = re.sub(r"\D", "", str(phone or ""))
    return d[-10:] if len(d) >= 10 else d


def never_dial(phone) -> bool:
    return _digits10(phone) in NEVER_DIAL


# ------------------------------------------------------------ evidence -----
def _rows(db, sql: str, params: dict) -> list:
    from sqlalchemy import text
    try:
        return list(db.execute(text(sql), params).fetchall())
    except Exception:  # noqa: BLE001 - missing table / column: no evidence
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return []


def delivery(db, lead) -> tuple[datetime | None, str, str]:
    """(latest catalogue delivery time UTC, channel, source) or (None, '', why)."""
    lid = getattr(lead, "id", None)
    found: list[tuple[datetime, str, str]] = []
    if db is not None and lid is not None:
        for r in _rows(db, "select coalesce(delivered_at, sent_at, read_at) from outbound_whatsapp "
                           "where lead_id = :i and upper(coalesce(status,'')) in ('SENT','DELIVERED','READ')",
                       {"i": lid}):
            t = _naive_utc(r[0])
            if t:
                found.append((t, "whatsapp", "outbound_whatsapp"))
        for r in _rows(db, "select sent_at from email_drafts where lead_id = :i and follow_up_type = 'catalogue' "
                           "and upper(coalesce(status,'')) = 'SENT'", {"i": lid}):
            t = _naive_utc(r[0])
            if t:
                found.append((t, "email", "email_drafts"))
    stage = (getattr(lead, "outreach_stage", "") or "").strip().upper()
    if proof_required():
        if not found:
            return None, "", "no catalogue delivery on record (stage/status alone is not proof - re-send draft pending)"
        found.sort(key=lambda x: x[0])
        return found[-1]
    if stage in CATALOGUE_STAGES:
        t = _naive_utc(getattr(lead, "outreach_stage_at", None))
        if t:
            found.append((t, "email" if stage == "CATALOGUE_SENT_EMAIL" else "whatsapp", "stage " + stage))
    if (not found and founder_include_enabled()
            and (getattr(lead, "status", "") or "").strip().upper() == "WHATSAPP_SENT"):
        # 4 Dec 2026: the lead's own status says the WhatsApp catalogue went out but no send
        # row exists (e.g. Taste Buds #2715). Clock = when the stage was last set.
        t = _naive_utc(getattr(lead, "outreach_stage_at", None)) or _naive_utc(getattr(lead, "last_call_date", None))
        if t:
            found.append((t, "whatsapp", "status WHATSAPP_SENT (no send row)"))
    if not found:
        return None, "", "no catalogue delivery on record"
    found.sort(key=lambda x: x[0])
    return found[-1]


def unproven_catalogue_claim(db, lead) -> bool:
    """True when the lead's stage/status says a catalogue went out but there is no send/delivery row."""
    stage = (getattr(lead, "outreach_stage", "") or "").strip().upper()
    status = (getattr(lead, "status", "") or "").strip().upper()
    if stage not in CATALOGUE_STAGES and status != "WHATSAPP_SENT":
        return False
    lid = getattr(lead, "id", None)
    if db is None or lid is None:
        return False
    if _rows(db, "select 1 from outbound_whatsapp where lead_id = :i and upper(coalesce(status,'')) in "
                 "('SENT','DELIVERED','READ') limit 1", {"i": lid}):
        return False
    if _rows(db, "select 1 from email_drafts where lead_id = :i and follow_up_type = 'catalogue' "
                 "and upper(coalesce(status,'')) = 'SENT' limit 1", {"i": lid}):
        return False
    return True


def _events(db, lead) -> list[tuple[datetime, str, dict]]:
    import json
    lid = getattr(lead, "id", None)
    if db is None or lid is None:
        return []
    out = []
    for r in _rows(db, "select occurred_at, event_type, payload from workflow_events where lead_id = :i "
                       "and event_type in (:a, :b) order by occurred_at, id",
                   {"i": lid, "a": EV_DISPATCHED, "b": EV_OUTCOME}):
        p = r[2]
        if isinstance(p, str):
            try:
                p = json.loads(p)
            except ValueError:
                p = {}
        out.append((_naive_utc(r[0]), r[1], p if isinstance(p, dict) else {}))
    return [e for e in out if e[0] is not None]


def attempts(db, lead, since: datetime, now: datetime) -> list[dict]:
    """Follow-up dials since `since`, each with its booked class:
    UNANSWERED / POSITIVE / NEGATIVE / ANSWERED / IN_FLIGHT."""
    res: list[dict] = []
    for at, typ, p in _events(db, lead):
        if at < since:
            continue
        if typ == EV_DISPATCHED:
            res.append({"at": at, "slot": slot_of(at), "cls": None, "outcome": None})
        elif typ == EV_OUTCOME and res and res[-1]["cls"] is None:
            res[-1]["cls"] = (p.get("class") or "UNANSWERED").upper()
            res[-1]["outcome"] = p.get("outcome")
    for a in res:
        if a["cls"] is None:
            # No booked outcome: in flight for a while, then counted as unanswered
            # (errs towards FEWER calls, never more).
            a["cls"] = "IN_FLIGHT" if now - a["at"] < timedelta(hours=IN_FLIGHT_HOURS) else "UNANSWERED"
    return res


# ------------------------------------------------------------ decision -----
@dataclass
class Decision:
    lead_id: int | None
    in_program: bool = False
    due: bool = False
    reason: str = ""
    delivered_at: datetime | None = None
    channel: str = ""
    source: str = ""
    next_due_at: datetime | None = None
    unanswered_in_round: int = 0
    parked_until: datetime | None = None
    used_slots: list = field(default_factory=list)
    state: str = ""
    attempts_total: int = 0


def exclusion(lead, db=None, now=None) -> str | None:
    """Why this lead may never get the catalogue follow-up call (None = may)."""
    for _p in (getattr(lead, "phone", None), getattr(lead, "whatsapp_number", None)):
        if never_dial(_p):
            return "never-dial number %s" % _digits10(_p)
    try:
        from app.services.call_intelligence.standing_rules import call_blocked
        sb = call_blocked(lead, now) if now is not None else call_blocked(lead)
    except Exception:  # noqa: BLE001 - fail closed
        sb = "standing rules unavailable"
    if sb:
        return sb
    if getattr(lead, "do_not_call", False):
        return "do_not_call"
    u = lambda a: (str(getattr(lead, a, "") or "")).strip().upper()  # noqa: E731
    if u("contact_status") in OPT_OUT_CONTACT:
        return "contact_status " + u("contact_status")
    if u("consent_status") in OPT_OUT_CONSENT:
        return "consent " + u("consent_status")
    if u("call_outcome_last") in _no_outcomes():
        return "last answer was no (" + u("call_outcome_last") + ")"
    if u("outreach_stage") == "FOUNDER_CALL_REQUESTED":
        return "FOUNDER_CALL_REQUESTED (stays on Hiten's 9:15 AM call list)"
    if u("outreach_stage") in EXCLUDED_STAGES:
        return "stage " + u("outreach_stage")
    if u("status") in EXCLUDED_STATUSES:
        return "status " + u("status")
    if u("phone_trust") in BLOCKED_TRUST:
        return "phone_trust " + u("phone_trust")
    if not (getattr(lead, "phone", "") or "").strip():
        return "no phone"
    if (getattr(lead, "founder_callback_window", "") or "").strip() or (getattr(lead, "callback_retry_count", 0) or 0) > 0:
        return "explicit callback on record (callback path owns it)"
    if not (u("outreach_stage") in ELIGIBLE_STAGES or u("status") == "WHATSAPP_SENT"):
        return "stage %s is not a catalogue-sent stage" % (u("outreach_stage") or "NONE")
    try:
        from app.services.warm_call_policy import founder_owned_reason
        f = founder_owned_reason(lead, db, ignore_callback_rows=founder_include_enabled())
    except TypeError:  # older warm_call_policy without the argument
        f = founder_owned_reason(lead, db)
    except Exception:  # noqa: BLE001 - fail closed
        f = "founder-owned check unavailable"
    if f:
        return "founder-owned: " + f
    return None


def evaluate(db, lead, now: datetime | None = None) -> Decision:
    now = _naive_utc(now) or datetime.utcnow()
    d = Decision(lead_id=getattr(lead, "id", None))
    if not enabled():
        d.reason, d.state = "kill switch %s=0" % ENV, "DISABLED"
        return d
    ex = exclusion(lead, db, now)
    if ex:
        d.reason, d.state = ex, "EXCLUDED"
        return d
    delivered, channel, source = delivery(db, lead)
    if delivered is None:
        d.reason, d.state = source, "EXCLUDED"
        return d
    d.delivered_at, d.channel, d.source = delivered, channel, source
    d.in_program = True
    hist = attempts(db, lead, delivered, now)
    d.attempts_total = len(hist)
    n, used, last, park_until = 0, [], None, None
    unclear, unclear_last = 0, None
    for a in hist:
        if a["cls"] == "ANSWERED" and unclear_retry_enabled():
            # 4 Dec 2026: unclear answer -> bounded retry (>= 7 days later, new slot)
            unclear += 1
            if unclear > MAX_UNCLEAR_RETRIES and not keep_trying_enabled():
                d.in_program = False
                d.reason = ("answered unclearly on %d follow-up calls (last %s) - cadence closed"
                            % (unclear, a["outcome"] or a["cls"]))
                d.state = "CLOSED_ANSWERED"
                return d
            used.append(a["slot"])
            last = unclear_last = a["at"]
            continue
        if a["cls"] in ("POSITIVE", "NEGATIVE", "ANSWERED"):
            d.in_program = False
            d.reason = "answered on follow-up call (%s) - cadence closed" % (a["outcome"] or a["cls"])
            d.state = "CLOSED_" + a["cls"]
            return d
        if a["cls"] == "IN_FLIGHT":
            d.reason, d.state = "follow-up call in flight", "IN_FLIGHT"
            last = a["at"]
            d.next_due_at = None
            return d
        if park_until is not None and a["at"] >= park_until:
            n, used, park_until = 0, [], None
        n += 1
        used.append(a["slot"])
        last = a["at"]
        if keep_trying_enabled():
            # 4 Dec 2026: no attempt cap, no park. Rotate slots in cycles of three.
            if {s[0] for s in SLOTS} <= set(used):
                used = [a["slot"]]
        elif n >= MAX_UNANSWERED:
            park_until = a["at"] + timedelta(days=PARK_DAYS)
    base = delivered + timedelta(days=TRIGGER_DAYS)
    nf = str(getattr(lead, "next_followup_date", "") or "").strip()[:10]
    if len(nf) == 10:
        try:
            base = max(base, _ist_day_start_utc(datetime.strptime(nf, "%Y-%m-%d").date()))
        except ValueError:
            pass
    retry_at = _naive_utc(getattr(lead, "ai_retry_after", None))
    if retry_at is not None:
        base = max(base, retry_at)
    if park_until is not None:
        d.parked_until = park_until
        if now < park_until:
            d.state = "PARKED"
        base = max(base, park_until)
        n, used = 0, []
    if last is not None:
        base = max(base, _ist_day_start_utc((_ist(last) + timedelta(days=1)).date()))
    if unclear_last is not None:
        # 7-day no-repeat after a call that was answered
        base = max(base, _ist_day_start_utc((_ist(unclear_last) + timedelta(days=UNCLEAR_RETRY_DAYS)).date()))
    lcd = _naive_utc(getattr(lead, "last_call_date", None))
    if lcd is not None and lcd <= now:
        base = max(base, _ist_day_start_utc((_ist(lcd) + timedelta(days=1)).date()))
    d.unanswered_in_round, d.used_slots = n, [s for s in used if s]
    all_slots = tuple(s[0] for s in SLOTS)
    allowed = tuple(s for s in all_slots if s not in d.used_slots)
    if not allowed:
        last_slot = d.used_slots[-1] if d.used_slots else None
        allowed = tuple(s for s in all_slots if s != last_slot)
    d.next_due_at = _next_window_start(max(base, now), allowed)
    if d.state == "PARKED":
        d.reason = "parked %d days after %d unanswered tries, until %s IST" % (
            PARK_DAYS, MAX_UNANSWERED, _ist(park_until).strftime("%Y-%m-%d %H:%M"))
        return d
    if now < base:
        d.state = "WAITING"
        d.reason = "not due until %s IST" % _ist(d.next_due_at).strftime("%a %Y-%m-%d %H:%M")
        return d
    ok, why = in_window(now)
    if not ok:
        d.state, d.reason = "WAITING", why
        return d
    if slot_of(now) not in allowed:
        d.state = "WAITING"
        d.reason = "retry slot rotation: %s slot already tried; next %s" % (slot_of(now), "/".join(allowed))
        return d
    d.due, d.state = True, "DUE"
    d.reason = "catalogue follow-up due (%s catalogue %s IST, try %d, %s slot%s)" % (
        channel, _ist(delivered).strftime("%Y-%m-%d"), (len(hist) + 1) if keep_trying_enabled() else n + 1, slot_of(now),
        ((", unclear-answer retry %d" % unclear) if keep_trying_enabled()
         else (", unclear-answer retry %d/%d" % (unclear, MAX_UNCLEAR_RETRIES))) if unclear else "")
    return d


def due_reason(db, lead, now: datetime | None = None) -> str | None:
    try:
        from sqlalchemy.orm import object_session
        db = db or object_session(lead)
        d = evaluate(db, lead, now=now)
    except Exception:  # noqa: BLE001 - fail closed: not due
        return None
    return d.reason if d.due else None


def _session(db, lead):
    if db is not None:
        return db
    try:
        from sqlalchemy.orm import object_session
        return object_session(lead)
    except Exception:  # noqa: BLE001
        return None


def gate(lead, now: datetime | None = None, db=None) -> tuple[bool, bool, str]:
    """(owned, due, reason) for the dispatch gate. Fails closed (owned, not due)
    when the lead looks catalogue-sent but the evaluation cannot run."""
    try:
        d = evaluate(_session(db, lead), lead, now=now)
    except Exception as exc:  # noqa: BLE001
        stage = (getattr(lead, "outreach_stage", "") or "").upper()
        if enabled() and stage in CATALOGUE_STAGES:
            return True, False, "catalogue follow-up check failed (%s) - not dialled" % exc.__class__.__name__
        return False, False, ""
    return bool(d.in_program), bool(d.due), d.reason


def owns(db, lead, now: datetime | None = None) -> bool:
    """True when this programme governs the lead's follow-up calls (warm tier skips it)."""
    try:
        d = evaluate(db, lead, now=now)
    except Exception:  # noqa: BLE001
        return False
    return bool(d.in_program)


# --------------------------------------------------------------- script ----
OPENING_BY_CHANNEL = {
    "whatsapp": "नमस्ते जी, अबोहर की coffee company Purity Beans से Vrini बोल रही हूँ, एक AI assistant। हमने आपको WhatsApp पर catalogue भेजा था, क्या वो मिल गया?",
    "email": "नमस्ते जी, अबोहर की coffee company Purity Beans से Vrini बोल रही हूँ, एक AI assistant। हमने आपको email पर catalogue भेजा था, क्या वो मिल गया?",
}


def opening(lead, channel: str) -> str:
    base = OPENING_BY_CHANNEL.get(channel or "whatsapp", OPENING_BY_CHANNEL["whatsapp"])
    try:
        from app.services.founder_call_pipeline import _first_name
        name = _first_name(lead)
    except Exception:  # noqa: BLE001
        name = ""
    return base.replace("नमस्ते जी,", "नमस्ते %s जी," % name, 1) if name else base


def prompt_block(lead, channel: str, delivered_at: datetime | None) -> str:
    when = _ist(delivered_at).strftime("%d %b") if delivered_at else "recently"
    via = "WhatsApp" if channel != "email" else "email"
    return "\n".join([
        "CATALOGUE FOLLOW-UP CALL (3 Dec 2026, Hiten). These rules apply to THIS call and win over the cold-call flow above wherever they differ:",
        f"- Why you are calling: this business already received the Purity Beans catalogue on {via} ({when}). This is a warm, short check-in, not a cold pitch. Be warm and respectful; Hindi by default, mirror English or Punjabi if they use it.",
        "- Your opening already asked if they received the catalogue. If they did not get it or have not seen it, offer once to send it again on WhatsApp on this number (the WhatsApp clear-yes rule and the Punjabi/Hindi consent phrases such as 'bheij deo' / 'bhej do' / 'ਭੇਜ ਦਿਓ' apply unchanged).",
        "- Then ask ONE question: which pack suits their business, or would they like to start with the Variety Box starter pack at Rs 877. Hindi: \"आपके business के लिए कौनसा pack ठीक रहेगा? या शुरुआत Variety Box starter pack से करें, वो ₹877 का है।\"",
        "- Packs to offer on this call: only the Variety Box starter pack (Rs 877) and the Purica 50g jar (available to order). Do not offer any other pack or jar size on this call; for anything else say our founder will confirm availability.",
        "- Terms, only when they ask about margin or rates: branded jars get 20% trade discount on MRP + 5% cash discount on MRP only if payment is received within the agreed payment period, equal to 25% total. Bulk pricing is separate and quoted on request. Standard wholesale MOQ is 12 jars (smaller orders require founder approval). Quote validity 3 days. Freight at actuals, borne by the buyer.",
        "- Founder handoff (clear yes): if they want to place an order, ask about price, rates or negotiation, or ask to speak to the founder / owner, say once: \"बहुत बढ़िया जी, हमारे founder Hiten जी आपको call करके order और rates confirm करेंगे।\" Then call record_call_outcome with HUMAN_HANDOFF and a summary starting \"FOUNDER_CALL: \" plus what they want. This puts them on the founder's call list.",
        "- Clear no (not interested, already have a supplier and do not want more, stop calling): one short polite thank-you line, then record NOT_INTERESTED, or OPT_OUT if they ask not to be called again. Never pitch again after a no.",
        "- Gatekeeper rule unchanged: if the person refers you to the owner / GM / purchase head, ask for that person's direct or alternate / WhatsApp number.",
        "- One ask per turn, max 15 words per reply, never re-introduce yourself, and the AI and call-recording disclosures stay exactly as already spoken.",
    ])


FORBIDDEN_PATTERNS = (
    (re.compile(r"\bsampl(e|es|ing)\b", re.I), "sample/samples/sampling"),
    (re.compile(r"\bno\s+moq\b", re.I), "No MOQ"),
    (re.compile(r"\bmoq\b", re.I), "MOQ"),
    (re.compile(r"100\s*%"), "100%"),
    (re.compile(r"(?<!up to )\b30\s*%", re.I), "bare 30%"),
    (re.compile(r"coffee\s+pods?", re.I), "coffee pods"),
    (re.compile(r"factory\s+in\s+punjab", re.I), "factory in Punjab"),
    (re.compile(r"our\s+own\s+factory", re.I), "our own factory"),
    (re.compile(r"purica\s*100\s*g", re.I), "Purica 100g (OOS)"),
    (re.compile(r"ultra\s*blend\s*100\s*g", re.I), "Ultra Blend 100g (OOS)"),
    (re.compile(r"\bprima\b", re.I), "Prima (OOS)"),
    (re.compile(r"\bin\s+stock\b", re.I), "in stock claim"),
)


def copy_violations(text: str) -> list[str]:
    bad = [label for rx, label in FORBIDDEN_PATTERNS if rx.search(text or "")]
    for sentence in re.split(r"[.!?\n।]", text or ""):
        if re.search(r"ultra\s*blend", sentence, re.I) and re.search(r"\bpure\b", sentence, re.I):
            bad.append("'pure' with Ultra Blend")
    return bad


def dispatch_context(db, lead, now: datetime | None = None) -> dict:
    """Extra dial context for a DUE follow-up (opening + script), else {}.
    Fails closed to {} (the normal call context is then used unchanged)."""
    try:
        d = evaluate(_session(db, lead), lead, now=now)
        if not d.due:
            return {}
        op = opening(lead, d.channel)
        block = prompt_block(lead, d.channel, d.delivered_at)
        if copy_violations(op) or copy_violations(block):
            return {}
        from app.services.founder_call_pipeline import script_discloses
        if not script_discloses(op)[0]:
            return {}
        return {"opening": op, "call_mode": "catalogue_followup", "followup_block": block}
    except Exception:  # noqa: BLE001
        return {}


# ----------------------------------------------------------- bookkeeping ---
def on_dispatched(db, lead, now: datetime | None = None) -> None:
    from app.models.models import WorkflowEvent
    now = now or datetime.utcnow()
    db.add(WorkflowEvent(lead_id=lead.id, event_type=EV_DISPATCHED, actor="AI", channel="call",
                         payload={"slot": slot_of(now), "source": "catalogue_followup_call"},
                         occurred_at=now))


def _pending_dispatch(db, lead) -> bool:
    ev = _events(db, lead)
    for at, typ, _p in reversed(ev):
        if typ == EV_OUTCOME:
            return False
        if typ == EV_DISPATCHED:
            return True
    return False


def classify(key: str, *, summary: str = "", transcript: str = "") -> str:
    key = (key or "").strip().upper()
    if key in _no_outcomes():
        return "NEGATIVE"
    if keep_trying_enabled() and key in DEFINITE_ORDER_OUTCOMES:
        return "POSITIVE"   # an order / conversion is handed to the founder
    if key not in FOUNDER_OUTCOMES and _REFUSAL_RE.search(summary or ""):
        return "NEGATIVE"   # 4 Dec 2026: a stated refusal is a clear no, never "unclear"
    if key not in FOUNDER_OUTCOMES and keep_trying_enabled() and _DEFINITE_RE.search(summary or ""):
        return "NEGATIVE"   # firm "closed / wrong number / locked-in supplier" statement
    if key in FOUNDER_OUTCOMES or (summary or "").upper().startswith("FOUNDER_CALL"):
        return "POSITIVE"
    if key == "CALLEE_HUNGUP":
        return "UNANSWERED"  # picked up and dropped at once: not a yes/no
    if key in UNANSWERED_OUTCOMES:
        try:
            from app.services.founder_call_pipeline import classify_meaningful_conversation
            if classify_meaningful_conversation(key, transcript=transcript or ""):
                return "ANSWERED"
        except Exception:  # noqa: BLE001
            pass
        return "UNANSWERED"
    return "ANSWERED"


def on_outcome(db, lead, key: str, *, summary: str = "", transcript: str = "",
               now: datetime | None = None) -> dict | None:
    """Book a follow-up call's outcome. Only acts when the last follow-up dial
    has no outcome yet. Never raises into the outcome path (caller wraps)."""
    if not enabled() or db is None or not _pending_dispatch(db, lead):
        return None
    from app.models.models import WorkflowEvent
    from app.services import founder_call_pipeline as fcp
    now = now or datetime.utcnow()
    cls = classify(key, summary=summary, transcript=transcript)
    payload = {"outcome": (key or "").upper(), "class": cls}
    if cls == "POSITIVE":
        if fcp.stage_of(lead) not in (fcp.AI_INTEREST_DETECTED, fcp.FOUNDER_CALL_REQUESTED):
            fcp._force_stage(lead, db, fcp.AI_INTEREST_DETECTED,
                             note="catalogue follow-up call: clear yes (%s)" % key)
        fcp.request_founder_call(
            lead, db, requested_by="AI",
            reason="catalogue follow-up call: wants to order / pricing / founder (%s)" % key,
            note=(summary or "")[:400])
        lead.ai_retry_after = None
        payload["to"] = fcp.FOUNDER_CALL_REQUESTED
    elif cls == "UNANSWERED":
        delivered = delivery(db, lead)[0] or now
        hist = [a for a in attempts(db, lead, delivered, now + timedelta(hours=IN_FLIGHT_HOURS + 1))]
        n = 0
        park_until = None
        for a in hist:
            if park_until is not None and a["at"] >= park_until:
                n, park_until = 0, None
            n += 1
            if n >= MAX_UNANSWERED and not keep_trying_enabled():
                park_until = a["at"] + timedelta(days=PARK_DAYS)
        payload["unanswered_in_round"] = n
        payload["attempts_total"] = len(hist)
        if park_until is not None and n >= MAX_UNANSWERED:
            lead.next_followup_date = _ist(park_until).date().isoformat()
            lead.ai_retry_after = park_until
            payload["parked_until"] = park_until.isoformat()
        else:
            # next try: a later IST day, the next untried slot (evaluate decides at dial time)
            nxt = _ist_day_start_utc((_ist(now) + timedelta(days=1)).date())
            lead.ai_retry_after = nxt
            payload["earliest_next"] = nxt.isoformat()
    elif cls == "ANSWERED" and unclear_retry_enabled():
        # 4 Dec 2026: unclear answer -> up to MAX_UNCLEAR_RETRIES more tries, >= 7 days out.
        delivered = delivery(db, lead)[0] or now
        prior = [a for a in attempts(db, lead, delivered, now + timedelta(hours=IN_FLIGHT_HOURS + 1))
                 if a["cls"] == "ANSWERED"]
        k = len(prior) + 1
        payload["unclear_try"] = k
        _more = keep_trying_enabled() or k <= MAX_UNCLEAR_RETRIES
        payload["unclear_retry"] = _more
        if _more:
            nxt = _ist_day_start_utc((_ist(now) + timedelta(days=UNCLEAR_RETRY_DAYS)).date())
            lead.ai_retry_after = nxt
            payload["earliest_next"] = nxt.isoformat()
        else:
            lead.ai_retry_after = None
    else:
        lead.ai_retry_after = None
    db.add(WorkflowEvent(lead_id=lead.id, event_type=EV_OUTCOME, actor="AI", channel="call",
                         payload=payload, occurred_at=now))
    return payload


# ---------------------------------------------------------------- picker ---
def select_due(db, base_filters, now: datetime | None = None) -> list:
    """Due follow-up leads (passing the caller's base dialable filters)."""
    if not enabled():
        return []
    from sqlalchemy import or_
    from app.models.models import B2BLead
    now = now or datetime.utcnow()
    q = db.query(B2BLead).filter(*base_filters, or_(
        B2BLead.outreach_stage.in_(sorted(ELIGIBLE_STAGES)), B2BLead.status == "WHATSAPP_SENT"))
    out = []
    for l in q.all():
        d = evaluate(db, l, now=now)
        _log_decision(l, "PICK" if d.due else "SKIP", d.state, d.reason, now, attempts=d.attempts_total)
        if d.due:
            out.append(l)
    out.sort(key=lambda l: (_naive_utc(delivery(db, l)[0]) or now, l.id))
    return out


def dry_run_report(db, now: datetime | None = None) -> list[dict]:
    """Read-only: every catalogue-sent lead with its decision (phones masked)."""
    from sqlalchemy import or_
    from app.models.models import B2BLead
    now = now or datetime.utcnow()
    ids = {r[0] for r in _rows(db, "select distinct lead_id from outbound_whatsapp where upper(coalesce(status,'')) "
                                   "in ('SENT','DELIVERED','READ') and lead_id is not null", {})}
    ids |= {r[0] for r in _rows(db, "select distinct lead_id from email_drafts where follow_up_type='catalogue' "
                                    "and upper(coalesce(status,''))='SENT' and lead_id is not null", {})}
    q = db.query(B2BLead).filter(or_(B2BLead.id.in_(sorted(ids) or [-1]),
                                     B2BLead.outreach_stage.in_(sorted(ELIGIBLE_STAGES)),
                                     B2BLead.status == "WHATSAPP_SENT"))
    rows = []
    for l in q.order_by(B2BLead.id).all():
        d = evaluate(db, l, now=now)
        delivered, channel, src = delivery(db, l)
        rows.append({
            "lead_id": l.id, "company": (l.company or "")[:60],
            "phone": ("…" + _digits10(l.phone)[-4:]) if l.phone else "",
            "stage": l.outreach_stage, "status": l.status, "last_outcome": l.call_outcome_last,
            "catalogue": ("%s %s IST (%s)" % (channel, _ist(delivered).strftime("%Y-%m-%d %H:%M"), src)) if delivered else "-",
            "state": d.state, "due_now": d.due,
            "next_due_ist": _ist(d.next_due_at).strftime("%a %Y-%m-%d %H:%M") if d.next_due_at and d.in_program else "-",
            "reason": d.reason,
        })
    return rows
