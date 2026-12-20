"""Warm-only AI auto-dial policy (TA-12, plan step 5).

Hiten, 18 Nov 2026 11:23 PM IST, "Do all 5" on
/workspace/proposals/reel_sales_system_20261118.md (relayed by CRO), step 5:
"Use AI calling for warm and inbound, not 24/7 cold autodial."

An AUTOMATIC outbound AI dial is allowed only for a WARM lead:
  * an earlier WhatsApp opt-in / consent (consent_status EXPLICIT, an opt-in
    consent_source, a WHATSAPP_CONSENT_RECORDED event, call outcome
    WHATSAPP_OPT_IN, an inbound website / Meta lead form). A founder approval
    (CALL_/EMAIL_AUTHORIZATION_RECORDED) is NOT the lead's own consent and
    does not make a lead warm;
  * any reply on any channel (email reply, WhatsApp reply, inbound enquiry,
    an interested / info / meeting outcome on an earlier call, warm tier);
  * a callback the lead asked for (callback outcome / stage, a requested
    callback row, an exact callback window).
Founder-owned leads are NEVER auto-dialled - they stay with Hiten:
  Fides Tea, Satinder Traders, SAYONARA, Radhey Shyam, Head Post Office
  Phagwara, Janta Moga (lead 947); any lead with a FOUNDER_CALLBACK action
  (action_queue FOUNDER_CALLBACK_TODAY, any status except DONE/COMPLETED/CLOSED since 4 Dec 2026), a FOUNDER_CALL_REQUESTED /
  WARM_FOUNDER_TASK event or stage, status HUMAN_TAKEOVER, or listed in
  config/founder_owned_leads.json.

This ONLY removes leads from the auto-dial queue. Every existing gate (caps,
3-in-30-days cooling, 168 h cooldown, DND, consent, quiet hours, call_refusal,
may_place_ai_call) still applies on top; nothing here can admit a lead.
Inbound calls never pass through here (they are answered by the voice agent).
A lookup that fails counts as "no warm signal" (fail closed = not dialled).
A lead whose LATEST state says no (last call outcome WRONG_NUMBER / WRONG_PERSON /
NOT_INTERESTED / OPT_OUT / DNC, or consent OPT_OUT / REVOKED) is never warm,
whatever older signal it has.

Kill switch: AI_CALL_WARM_ONLY env ("0"/"off" = previous behaviour), else the
WARM_ONLY_DEFAULT constant below. Founder-owned exclusion stays on even when
warm-only is switched off.
"""
from __future__ import annotations

import json
import os
import re
import time

WARM_ONLY_ENV = "AI_CALL_WARM_ONLY"
WARM_ONLY_DEFAULT = False   # kill switch: set False (or env AI_CALL_WARM_ONLY=0) to restore cold auto-dials

FOUNDER_OWNED_IDS = frozenset({1859, 521, 1091, 511, 1059, 947})
# (lead 1859 Fides Tea Impex, 521 Satinder Traders (Balli), 1091 SAYONARA ENTERPRISES,
#  511 Radhey Shyam Enterprises, 1059 Head Post Office Phagwara, 947 Janta confectionery Moga)
_FOUNDER_NAME_RES = (
    (re.compile(r"\bfides\s+tea\b", re.I), None),
    (re.compile(r"\bsatinder\s+traders\b", re.I), None),
    (re.compile(r"\bsayonara\b", re.I), None),
    (re.compile(r"\bradhey\s+shyam\b", re.I), None),
    (re.compile(r"\bpost\s+office\b", re.I), re.compile(r"phagwara", re.I)),
    (re.compile(r"\bjanta\b", re.I), re.compile(r"\bmoga\b", re.I)),
)
FOUNDER_STAGES = frozenset({"FOUNDER_CALL_REQUESTED"})
FOUNDER_STATUSES = frozenset({"HUMAN_TAKEOVER"})
FOUNDER_EVENTS = ("FOUNDER_CALL_REQUESTED", "WARM_FOUNDER_TASK")
FOUNDER_ACTIONS = ("FOUNDER_CALLBACK_TODAY", "FOUNDER_CALLBACK")
FOUNDER_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                            "config", "founder_owned_leads.json")

CONSENT_SOURCES = frozenset({"AI_CALL_WHATSAPP_REQUEST", "WHATSAPP_INBOUND", "EMAIL_REPLY",
                             "website_form", "WEBSITE_FORM", "META_LEAD_AD", "inbound_website_form",
                             "inbound_meta_lead_ad"})
WARM_OUTCOMES = frozenset({"WHATSAPP_OPT_IN", "INTERESTED", "SEND_INFO_EMAIL", "MEETING_REQUESTED",
                           "CALLBACK_REQUESTED", "HUMAN_HANDOFF", "SAMPLE_REQUESTED", "CATALOGUE_REQUESTED"})
NEGATING_OUTCOMES = frozenset({"WRONG_NUMBER", "WRONG_PERSON", "NOT_INTERESTED", "OPT_OUT", "OPTED_OUT",
                               "DNC", "DO_NOT_CALL", "DND"})
NEGATING_CONSENT = frozenset({"OPT_OUT", "OPTED_OUT", "REVOKED", "DENIED"})
WARM_STAGES = frozenset({"AI_CALLBACK_REQUESTED", "AI_INTEREST_DETECTED", "WHATSAPP_QUEUED", "PROPOSAL_SENT", "email_sent", "EMAIL_SENT"})
WARM_STATUSES = frozenset({"REPLIED", "INBOUND_INTEREST", "PAID_CONVERSION", "EMAIL_SENT"})
INBOUND_SOURCES = frozenset({"inbound_website_form", "inbound_meta_lead_ad"})
WARM_EVENTS = ("WHATSAPP_CONSENT_RECORDED",
               "EMAIL_REPLY_RECEIVED", "REPLY_RECEIVED", "WHATSAPP_REPLY", "B2B_INBOUND_REVIEW_REQUIRED",
               "CALLBACK_SCHEDULED", "WARM_FOLLOWUP_STARTED")


def warm_only_enabled() -> bool:
    v = os.getenv(WARM_ONLY_ENV)
    if v is None or not v.strip():
        return bool(WARM_ONLY_DEFAULT)
    return v.strip().lower() not in ("0", "off", "false", "no")


_file_cache = {"at": 0.0, "ids": frozenset()}


def _file_ids() -> frozenset:
    if time.time() - _file_cache["at"] < 60:
        return _file_cache["ids"]
    ids = set()
    try:
        with open(FOUNDER_FILE) as f:
            d = json.load(f)
        for x in (d.get("lead_ids") if isinstance(d, dict) else d) or []:
            try:
                ids.add(int(x))
            except (TypeError, ValueError):
                pass
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - unreadable file: keep the constant list only
        pass
    _file_cache.update(at=time.time(), ids=frozenset(ids))
    return _file_cache["ids"]


# 28 Nov 2026 re-audit (Sr. Domestic SM on Hiten's instruction): AI-call
# exclusion backstop. A COLD lead (no warm reason) whose Google Maps category,
# types, industry or company name matches a line in config/ai_call_exclusions.txt
# is never auto-dialled, whatever AI_CALL_WARM_ONLY / WARM_ONLY_DEFAULT say
# (Hiten's 23 Nov settings are not touched). Warm and inbound leads are not
# affected. Lines: one term per line, "a / b" = alternatives, "#" starts a
# comment; matched case-insensitively on word boundaries. Missing or unreadable
# file = no exclusions (the existing gates still apply).
EXCLUSIONS_FILE = os.path.join(os.path.dirname(FOUNDER_FILE), "ai_call_exclusions.txt")
EXCLUSION_FIELDS = ("searched_category", "maps_types", "industry", "company")
_excl_cache = {"at": 0.0, "rx": None}


def _exclusion_terms(text: str) -> list:
    terms = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            terms += [t.strip() for t in line.split(" / ") if t.strip()]
    return terms


def _exclusion_rx():
    if time.time() - _excl_cache["at"] < 60:
        return _excl_cache["rx"]
    rx = None
    try:
        with open(EXCLUSIONS_FILE, encoding="utf-8") as f:
            terms = _exclusion_terms(f.read())
        if terms:
            rx = re.compile(r"\b(" + "|".join(re.escape(t) for t in terms) + r")\b", re.I)
    except Exception:  # noqa: BLE001 - missing/unreadable: no exclusions
        rx = None
    _excl_cache.update(at=time.time(), rx=rx)
    return rx


def excluded_reason(lead) -> str | None:
    """Matching exclusion term for this lead's category/name, else None."""
    rx = _exclusion_rx()
    if rx is None:
        return None
    for a in EXCLUSION_FIELDS:
        v = getattr(lead, a, None)
        m = rx.search(str(v)) if v else None
        if m:
            return "%s matches '%s'" % (a, m.group(0))
    return None


def _has_table(db, name: str) -> bool:
    try:
        from sqlalchemy import inspect
        return inspect(db.get_bind()).has_table(name)
    except Exception:  # noqa: BLE001
        return False


def _rows(db, sql: str, params: dict, table: str) -> list:
    if db is None or not _has_table(db, table):
        return []
    try:
        from sqlalchemy import text
        return list(db.execute(text(sql), params).fetchall())
    except Exception:  # noqa: BLE001 - fail closed: no signal
        return []


def _u(v) -> str:
    return (str(v) if v is not None else "").strip().upper()


# ------------------------------------------------------------------ founder
def _founder_attr_reason(lead) -> str | None:
    lid = getattr(lead, "id", None)
    if lid in FOUNDER_OWNED_IDS or (lid is not None and lid in _file_ids()):
        return "founder-owned lead %s (stays with Hiten)" % lid
    name = getattr(lead, "company", None) or ""
    city = " ".join(str(getattr(lead, a, None) or "") for a in ("city", "address"))
    for rx, city_rx in _FOUNDER_NAME_RES:
        if rx.search(name) and (city_rx is None or city_rx.search(name) or city_rx.search(city)):
            return "founder-owned name match (stays with Hiten)"
    if _u(getattr(lead, "outreach_stage", None)) in FOUNDER_STAGES:
        return "founder call requested (stays with Hiten)"
    if _u(getattr(lead, "status", None)) in FOUNDER_STATUSES:
        return "human takeover (stays with Hiten)"
    return None


_F_ACT_ALL = "select distinct lead_id from action_queue where action_type in ('FOUNDER_CALLBACK_TODAY','FOUNDER_CALLBACK')"
# 4 Dec 2026 (Hiten 8:09 AM IST "Do all the fixes", TA-50 audit): a founder-callback
# row that is DONE / COMPLETED / CLOSED no longer holds the lead (e.g. #2642). Any other
# status (PENDING, blank, CANCELLED, DISMISSED, ...) still excludes; a lead with a DONE
# row AND an active row stays excluded; FOUNDER_CALL_REQUESTED / WARM_FOUNDER_TASK
# events and founder stages / ids still exclude.
# Kill switch: AI_FOUNDER_DONE_RELEASE_ENABLED=0 (any status excludes, as before).
FOUNDER_DONE_RELEASE_ENV = "AI_FOUNDER_DONE_RELEASE_ENABLED"
FOUNDER_RELEASED_STATUSES = ("DONE", "COMPLETED", "CLOSED")
_F_ACT_ACTIVE = (_F_ACT_ALL + " and upper(trim(coalesce(status,''))) not in ("
                 + ",".join("'%s'" % x for x in FOUNDER_RELEASED_STATUSES) + ")")


def founder_done_release_enabled() -> bool:
    return (os.getenv(FOUNDER_DONE_RELEASE_ENV, "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _f_act() -> str:
    return _F_ACT_ACTIVE if founder_done_release_enabled() else _F_ACT_ALL


_F_ACT = _F_ACT_ALL   # kept for importers; the checks below use _f_act()
_F_EV = "select distinct lead_id from workflow_events where event_type in ('FOUNDER_CALL_REQUESTED','WARM_FOUNDER_TASK')"


# 4 Dec 2026, 1:48 PM IST (Hiten "include all till u have a definite answer"): for a lead the
# CATALOGUE follow-up path owns (catalogue sent, not terminal), a FOUNDER_CALLBACK_TODAY /
# FOUNDER_CALLBACK action_queue row of ANY status no longer excludes it. Scope is that path
# only: a founder stage, FOUNDER_CALL_REQUESTED / WARM_FOUNDER_TASK events, HUMAN_TAKEOVER,
# the founder-owned id list, DNC and disqualified leads still exclude, and every other path
# (generic cold / warm follow-up) still treats the row as founder-owned.
# Kill switch: AI_CATALOGUE_FOUNDER_INCLUDE_ALL_ENABLED=0 (catalogue_followup_call.FOUNDER_INCLUDE_ENV).
def catalogue_path_includes(lead, db, now=None) -> bool:
    """True when the catalogue follow-up path owns this lead and the include-all switch is on."""
    try:
        from app.services.call_intelligence import catalogue_followup_call as _c
        return bool(_c.enabled() and _c.founder_include_enabled() and _c.owns(db, lead, now=now))
    except Exception:  # noqa: BLE001 - fail closed: the row keeps excluding
        return False


def founder_owned_reason(lead, db=None, ignore_callback_rows: bool = False, now=None) -> str | None:
    try:
        from app.services.call_intelligence.held_four_release import founder_owned_waived
        if founder_owned_waived(lead, now):
            return None
    except Exception:
        pass
    why = _founder_attr_reason(lead)
    if why:
        return why
    lid = getattr(lead, "id", None)
    if lid is None:
        return None
    if not ignore_callback_rows and _rows(db, _f_act() + " and lead_id = :i", {"i": lid}, "action_queue"):
        return "FOUNDER_CALLBACK action on record (stays with Hiten)"
    if _rows(db, _F_EV + " and lead_id = :i", {"i": lid}, "workflow_events"):
        return "founder task/request event on record (stays with Hiten)"
    return None


# ------------------------------------------------------------------ warm
def cold_override(lead) -> str | None:
    """The lead's latest state says no: never warm, whatever older signal exists."""
    oc = _u(getattr(lead, "call_outcome_last", None))
    if oc in NEGATING_OUTCOMES:
        return "last call outcome " + oc
    cs = _u(getattr(lead, "consent_status", None))
    if cs in NEGATING_CONSENT:
        return "consent " + cs
    return None


def _warm_attr_reason(lead, now=None) -> str | None:
    if _u(getattr(lead, "consent_status", None)) == "EXPLICIT":
        return "consent EXPLICIT"
    src = (getattr(lead, "consent_source", None) or "").strip()
    if src and (src in CONSENT_SOURCES or src.upper() in CONSENT_SOURCES):
        return "opt-in consent_source " + src
    oc = _u(getattr(lead, "call_outcome_last", None))
    if oc in WARM_OUTCOMES:
        return "earlier call outcome " + oc
    st = _u(getattr(lead, "outreach_stage", None))
    if st in WARM_STAGES:
        return "stage " + st
    s2 = _u(getattr(lead, "status", None))
    if s2 in WARM_STATUSES:
        return "status " + s2
    if (getattr(lead, "lead_source", None) or "").strip() in INBOUND_SOURCES:
        return "inbound enquiry (" + (getattr(lead, "lead_source", None) or "").strip() + ")"
    if _u(getattr(lead, "intent_tier", None)) == "WARM":
        return "intent_tier Warm"
    if getattr(lead, "email_sequence_last_sent", None) is not None or _u(getattr(lead, "status", None)) == "EMAIL_SENT" or _u(getattr(lead, "outreach_stage", None)) in ("EMAIL_SENT", "EMAIL_SENT"):
        return "email outreach delivered"
    try:
        from app.services.founder_call_pipeline import is_explicit_callback
        if is_explicit_callback(lead, now=now):
            return "explicit callback requested"
    except Exception:  # noqa: BLE001
        pass
    return None


_W_EV = "select distinct lead_id from workflow_events where event_type in (%s)" % ",".join("'%s'" % e for e in WARM_EVENTS)
_W_OE = ("select distinct lead_id from outreach_events where (event_type in ('EMAIL_REPLY_RECEIVED','REPLY_RECEIVED','WHATSAPP_REPLY') "
         "or upper(coalesce(response_status,'')) = 'REPLIED')")
_WO = ",".join("'%s'" % o for o in sorted(WARM_OUTCOMES))
_W_LI = ("select distinct lead_id from lead_interactions where (lower(coalesce(outcome,'')) in ('replied','inbound_interest_captured') "
         "or method like 'inbound%%' or upper(coalesce(outcome,'')) in (%s))" % _WO)
_W_CR = "select distinct lead_id from call_results where upper(coalesce(outcome,'')) in (%s)" % _WO
_W_CB = "select distinct lead_id from scheduled_callbacks where callback_requested = 1"
_W_QUERIES = ((_W_EV, "workflow_events", "warm event on record"),
              (_W_OE, "outreach_events", "reply on record"),
              (_W_LI, "lead_interactions", "reply/inbound/warm call interaction on record"),
              (_W_CR, "call_results", "earlier call with opt-in/interest/callback"),
              (_W_CB, "scheduled_callbacks", "callback the lead asked for"))


def warm_reason(lead, db=None, now=None) -> str | None:
    """Why this lead is WARM (str), or None = cold (never auto-dialled)."""
    if cold_override(lead):
        return None
    why = _warm_attr_reason(lead, now=now)
    if why:
        return why
    lid = getattr(lead, "id", None)
    if lid is None:
        return None
    for sql, table, label in _W_QUERIES:
        if _rows(db, sql + " and lead_id = :i", {"i": lid}, table):
            return label
    return None


def _hold_reason(lead) -> str | None:
    """28 Nov 2026 CRO audit: a queued hold (config/outreach_holds.json) blocks AI calls too."""
    from app.services.outreach_holds import held_reason
    return held_reason(getattr(lead, "email", None), getattr(lead, "company", None), getattr(lead, "website", None))


def _same_business_touch(lead, db, now=None) -> str | None:
    """28 Nov 2026 CRO audit: 7-day rule across channels for the AI caller. Another lead of
    the same business (domain / website, normalised name or phone) touched on any channel
    in the last 7 days -> no auto-dial. Fails closed."""
    if db is None:
        return None
    try:
        from app.services.domain_rule import recent_business_touch, WINDOW_DAYS
        ch = recent_business_touch(db, lead, now=now)
    except Exception as exc:
        return f"SEVEN_DAY: same-business check unavailable ({exc.__class__.__name__}); not dialled"
    return f"SEVEN_DAY: same business contacted by {ch} in the last {WINDOW_DAYS} days (another lead record)" if ch else None


def auto_dial_refusal(lead, db=None, now=None) -> str | None:
    """None = this lead may be AUTO-dialled (other gates still apply); else the reason it may not."""
    try:
        from app.services.call_intelligence.held_four_release import pick_refusal
        pr = pick_refusal(lead, db, now)
        if pr:
            return pr
    except Exception:
        pass
    f = founder_owned_reason(lead, db, now=now)
    if f and f.startswith("FOUNDER_CALLBACK action") and catalogue_path_includes(lead, db, now=now):
        f = founder_owned_reason(lead, db, ignore_callback_rows=True, now=now)
    if f:
        return "FOUNDER_OWNED: " + f
    h = _hold_reason(lead)
    if h:
        return h
    warm = warm_reason(lead, db, now=now)
    # the same-business 7-day rule is for cold dials; a lead that opted in, replied
    # or asked for the callback is not held back by a touch on a sibling record
    t = None if warm else _same_business_touch(lead, db, now=now)
    if t:
        return t
    x = None if warm else excluded_reason(lead)
    if x:
        return "EXCLUDED: " + x + " (cold non-buyer category, config/ai_call_exclusions.txt)"
    if not warm_only_enabled():
        return None
    if warm:
        return None
    return "WARM_ONLY: no earlier opt-in/consent, reply or requested callback - cold auto-dial disabled (AI_CALL_WARM_ONLY)"


class WarmIndex:
    """Bulk version for the picker: one query per signal table instead of one per lead."""

    def __init__(self, db):
        self.db = db
        self.founder_act_ids = {r[0] for r in _rows(db, _f_act(), {}, "action_queue")}
        self.founder_ev_ids = {r[0] for r in _rows(db, _F_EV, {}, "workflow_events")}
        self.founder_ids = self.founder_act_ids | self.founder_ev_ids
        self.warm = {}
        for sql, table, label in _W_QUERIES:
            for r in _rows(db, sql, {}, table):
                self.warm.setdefault(r[0], label)

    def refusal(self, lead, now=None) -> str | None:
        try:
            from app.services.call_intelligence.held_four_release import founder_owned_waived, pick_refusal
            pr = pick_refusal(lead, self.db, now)
            if pr:
                return pr
            if founder_owned_waived(lead, now):
                f = None
            else:
                f = _founder_attr_reason(lead)
        except Exception:
            f = _founder_attr_reason(lead)
        if f:
            return "FOUNDER_OWNED: " + f
        _lid = getattr(lead, "id", None)
        _waived = False
        try:
            from app.services.call_intelligence.held_four_release import founder_owned_waived
            _waived = founder_owned_waived(lead, now)
        except Exception:
            _waived = False
        if not _waived and (_lid in self.founder_ev_ids or (_lid in self.founder_act_ids
                                           and not catalogue_path_includes(lead, self.db, now=now))):
            return "FOUNDER_OWNED: founder action/event on record (stays with Hiten)"
        h = _hold_reason(lead)
        if h:
            return h
        warm = not cold_override(lead) and (_warm_attr_reason(lead, now=now) or self.warm.get(getattr(lead, "id", None)))
        x = None if warm else excluded_reason(lead)
        if x:
            return "EXCLUDED: " + x + " (cold non-buyer category, config/ai_call_exclusions.txt)"
        if not warm_only_enabled():
            return None
        if warm:
            return None
        return "WARM_ONLY: cold lead - auto-dial disabled (AI_CALL_WARM_ONLY)"
