"""Daily Sales Learning Loop - write side (1 Dec 2026, Hiten t368u).

Every evening (after the 19:00 IST send window and the 19:15 bounce check) this
reads the real day's activity plus a rolling 14-day window from:

  * call_results (calls placed / answered / hung up / outcomes / language /
    opener variant / business type / city / IST hour), scheduled_callbacks
  * workflow_events EMAIL_SENT / EMAIL_BOUNCED (server sends), email_drafts
    (subject angle, HELD_FOR_HITEN), b2b_leads (buyer type, city, lead source,
    status progression, DNC)
  * box activity JSON (box send_ledger.csv cold sends + reply/bounce/opt-out
    outcomes from the box CRM, approve_queue.jsonl founder approvals/holds,
    portal leads) exported by /workspace/crm/learning_loop_box_export.py

and writes next_day_adaptation.json (+ dated snapshot, previous_adaptation.json
for rollback, and a markdown summary). Nothing is invented: every number is a
count over those rows, segments with fewer than MIN_SAMPLE events stay at a
neutral 1.0, and all weights are clamped to [0.5, 1.5].

Adaptation is ordering/advice only (see app/services/learning_adaptation.py).
It never sends, dials, approves, or changes any gate, cap, window, price or
product. The pure functions here take a sqlite3 connection so they can be
tested against a fixture DB.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from app.services import learning_adaptation as LA
from app.services.outreach_intelligence import call_audit as CA

IST = LA.IST
MIN_SAMPLE = 5
MIN_DISTINCT = 3        # ...and from >= 3 different leads/addresses (12 redials of 2 leads is not a segment)
PRIOR_K = 10.0          # Bayesian shrink toward the baseline: n events count against 10 baseline events
DEADBAND = 0.05
WINDOW_DAYS = 14

POSITIVE_CALL = frozenset({
    "INTERESTED", "CATALOGUE_REQUESTED", "CALLBACK_REQUESTED", "SAMPLE_REQUESTED",
    "WHATSAPP_OPT_IN", "SEND_INFO_EMAIL", "HUMAN_HANDOFF", "MEETING_REQUESTED",
    "SEND_DETAILS", "SEND_PRICING", "CALLBACK",
})
NEGATIVE_CALL = frozenset({"NOT_INTERESTED", "DO_NOT_CALL", "DO_NOT_CONTACT", "WRONG_PERSON", "RUDE"})
NOT_PLACED_CALL = frozenset({"DISPATCH_FAILED"})
PROGRESSED_STATUS = frozenset({"REPLIED", "INBOUND_INTEREST", "QUALIFIED", "HUMAN_TAKEOVER",
                               "PAID_CONVERSION", "WARM", "HOT"})
NEGATIVE_STATUS = frozenset({"DISQUALIFIED", "DO_NOT_CONTACT", "CLOSED_LOST", "WRONG_NUMBER",
                             "BAD_NUMBER", "CLOSED_UNRECOVERABLE"})

# Sources the 9 AM / 2 PM / 6 PM hunt can act on (B2B portals + web/social lead hunt).
# 2 Dec 2026 (Hiten t373u 11:55 AM + t374u 11:57 AM IST): standing high-intent
# targeting for the portal lead hunt. Hints only; every gate is unchanged.
PORTAL_HIGH_INTENT_TARGETS = {
    "new_or_upcoming_businesses": [
        "newly opening / pre-opening hotels, guest houses and resorts",
        "new instant-coffee cafes (cold coffee, shakes, quick-service, dessert/ice-cream cafes)",
        "new canteens (office, factory, hospital, college, institutional)",
        "new cloud kitchens and QSR outlets",
        "new caterers, banquet halls and event caterers",
        "new distributors / wholesalers / stockists opening in Punjab-Haryana-Rajasthan",
    ],
    "actively_sourcing_vendors": [
        "businesses posting buy requirements / RFQs for instant coffee, coffee premix or vending coffee (IndiaMART, TradeIndia, ExportersIndia, go4WB, Tradewheel buy leads)",
        "posts/ads 'looking for supplier / vendor / distributor' for coffee, tea-coffee, beverages or HoReCa supplies (Google, Facebook groups, Instagram, LinkedIn, Justdial requirements)",
        "tenders and GeM / canteen-contract notices that include coffee or tea-coffee supply",
        "new outlets asking for vendor contacts while setting up (\"vendors contact us\", \"suppliers DM\")",
    ],
    "horeca_focus": ["hotels", "caterers", "banquets", "institutional canteens / office pantries",
                     "bulk tea/coffee vendors", "instant-coffee cafes (cold coffee / shakes / quick-service)"],
    "exclude": ["bean/espresso-only specialty coffee roasters, espresso/brew bars and bean chains (not instant-coffee buyers)"],
    "category_mapping": "use canonical keys from config/category_call_days.json (hotel, cafe, caterer, restaurant, banquet, distributor, ...); ingest with scripts/ingest_portal_leads.py",
}

PORTAL_KEYS = ("indiamart", "tradeindia", "justdial", "exportersindia", "b2b_rfq", "lead_hunt",
               "linkedin", "instagram", "facebook")

# Subject angle taxonomy (first match wins). Keys only - the advisor never writes copy.
ANGLE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("new_opening", ("opening", "newly opened", "grand open")),
    ("retail_shelf", ("shelves", "shelf")),
    ("export_distribution", ("export", "importer", "glass jars, distribution", "gcc", "uae")),
    ("gifting_festive", ("gift", "diwali", "festive", "hamper")),
    ("office_pantry", ("pantry", "office")),
    ("trade_cash_discount", ("25% trade", "cash discount")),
    ("direct_trade_terms", ("direct trade", "trade terms")),
    ("factory_rates", ("factory rates", "factory rate")),
    ("starter_pack", ("starter pack",)),
    ("catalogue", ("catalogue", "catalog")),
    ("distributor_partnership", ("distributor", "distribution", "brand enquiry")),
    ("margin", ("margin",)),
)

# Top-level keys the writer may emit. Anything else (e.g. a gate name) is refused.
ALLOWED_TOP = frozenset({
    "schema", "for_date", "learned_from_date", "window_days", "generated_at_ist", "min_sample",
    "weight_bounds", "lead_weights", "call_timing", "call_hooks", "language_mix",
    "email_advisor", "portal_hunt_brief", "founder_approvals", "day_summary", "window_summary",
    "data_sources", "data_gaps", "hard_gates", "notes",
    # 2 Dec 2026 (Hiten t382u): end-of-day call audit + next-day cold-call adaptation
    "call_audit", "cold_call_adaptation",
})
HARD_GATES_UNCHANGED = {
    "statement": ("Adaptation is ordering/advice only. It never changes or relaxes: "
                  "SERVER_APPROVE_QUEUE=1, wording_gate, copy_lint, send_gate, DNC, suppression, "
                  "7-day domain rule, 30/day combined cap, 6/hr, 3-12 min gap, Mon-Sat 09:30-19:00 IST, "
                  "Mon-Thu+Sat Domestic / Fri Export day-split, 2 dials/lead/day, Vrini opener pin, "
                  "LANG_MIRROR, live prices or products."),
    "reader_whitelist": list(LA.READ_SECTIONS),
}


# ----------------------------------------------------------------- helpers
def ist_day_bounds_utc(day: date) -> tuple[str, str]:
    start = datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)
    end = start + timedelta(days=1)
    return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(v: Any) -> datetime | None:
    if not v:
        return None
    s = str(v).strip().replace("T", " ")
    s = re.sub(r"([+-]\d{2}:\d{2}|Z)$", "", s)
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def utc_to_ist(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc).astimezone(IST).replace(tzinfo=None) if dt else None


def _cols(conn, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def subject_angle(subject: str | None) -> str:
    s = (subject or "").strip().lower()
    if not s:
        return "unknown"
    if s.startswith("re:") or s.startswith("[reply") or s.startswith("fwd:"):
        return "reply"
    for key, pats in ANGLE_RULES:
        if any(p in s for p in pats):
            return key
    return "other"


def subject_length_bucket(subject: str | None) -> str:
    n = len((subject or "").strip())
    return "short_le50" if n <= 50 else ("long_gt80" if n > 80 else "medium_51_80")


MIN_EXPECTED = 3.0      # rare outcomes: the prior must carry >= 3 expected events, so 0 wins in a
                        # handful of tries (expected 0.3) is NOT read as evidence against a segment


def prior_strength(base: float) -> float:
    return max(PRIOR_K, MIN_EXPECTED / base) if base > 0 else PRIOR_K


def smoothed(x: int, n: int, base: float) -> float:
    k = prior_strength(base)
    return (x + k * base) / (n + k)


def segment_weight(n: int, pos: int, eng: int, neg: int,
                   base_pos: float, base_eng: float, base_neg: float) -> tuple[float, str]:
    """Bounded, min-sample guarded weight. 1.0 = neutral."""
    if n < MIN_SAMPLE:
        return 1.0, f"neutral: {n} < {MIN_SAMPLE} events"
    lift_pos = smoothed(pos, n, base_pos) / base_pos if base_pos > 0 else 1.0
    lift_eng = smoothed(eng, n, base_eng) / base_eng if base_eng > 0 else 1.0
    neg_delta = smoothed(neg, n, base_neg) - base_neg
    raw = 1.0 + 0.6 * (lift_pos - 1.0) + 0.4 * (lift_eng - 1.0) - 2.0 * neg_delta
    w = LA.clamp(raw)
    if abs(w - 1.0) < DEADBAND:
        return 1.0, "neutral: within deadband"
    return w, "learned"


def _rate(x: int, n: int) -> float | None:
    return round(x / n, 4) if n else None


def grouped_weights(events: list[dict], dim: str) -> dict[str, dict]:
    n_all = len(events)
    if not n_all:
        return {}
    bp = sum(e["pos"] for e in events) / n_all
    be = sum(e["eng"] for e in events) / n_all
    bn = sum(e["neg"] for e in events) / n_all
    g: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        g[str(e.get(dim) or "unknown")].append(e)
    out = {}
    for k, rows in g.items():
        n = len(rows)
        pos = sum(r["pos"] for r in rows); eng = sum(r["eng"] for r in rows); neg = sum(r["neg"] for r in rows)
        distinct = len({r.get("uid") if r.get("uid") is not None else id(r) for r in rows})
        w, why = segment_weight(n, pos, eng, neg, bp, be, bn)
        if distinct < MIN_DISTINCT and w != 1.0:
            w, why = 1.0, f"neutral: only {distinct} distinct leads"
        out[k] = {"weight": w, "n": n, "distinct_leads": distinct, "engaged": eng, "positive": pos, "negative": neg,
                  "engaged_rate": _rate(eng, n), "positive_rate": _rate(pos, n),
                  "negative_rate": _rate(neg, n), "basis": why}
    return out


def combine_channels(per_channel: dict[str, dict[str, dict]]) -> dict[str, dict]:
    """Sample-weighted geometric mean of per-channel weights (only channels with n >= MIN_SAMPLE)."""
    keys = set()
    for sec in per_channel.values():
        keys |= set(sec)
    out = {}
    for k in sorted(keys):
        num = 0.0; den = 0; parts = {}
        for ch, sec in per_channel.items():
            r = sec.get(k)
            if not r:
                continue
            parts[ch] = {"weight": r["weight"], "n": r["n"], "engaged": r["engaged"],
                         "positive": r["positive"], "negative": r["negative"]}
            if r["n"] >= MIN_SAMPLE:
                num += r["n"] * math.log(max(r["weight"], 1e-6)); den += r["n"]
        w = LA.clamp(math.exp(num / den)) if den else 1.0
        if abs(w - 1.0) < DEADBAND:
            w = 1.0
        out[k] = {"weight": w, "n": sum(p["n"] for p in parts.values()), "by_channel": parts,
                  "basis": "learned" if w != 1.0 else ("neutral" if den else f"neutral: < {MIN_SAMPLE} events per channel")}
    return out


# ----------------------------------------------------------------- collectors
def load_leads(conn) -> dict[int, dict]:
    cols = _cols(conn, "b2b_leads")
    want = [c for c in ("id", "email", "city", "division", "searched_category", "segment", "lead_source",
                        "acquisition_source", "status", "do_not_call", "call_outcome_last", "call_attempts",
                        "ai_call_count", "email_sequence_stage", "outreach_stage") if c in cols]
    if "id" not in want:
        return {}
    out = {}
    for row in conn.execute(f"SELECT {', '.join(want)} FROM b2b_leads"):
        d = dict(zip(want, row))
        d["buyer_type"] = LA.norm_text(d.get("searched_category") or d.get("division") or d.get("segment")) or "unknown"
        d["city_key"] = LA.norm_text(d.get("city")) or "unknown"
        d["source_key"] = LA.norm_source(d.get("lead_source"), d.get("acquisition_source"))
        out[int(d["id"])] = d
    return out


def collect_calls(conn, leads: dict[int, dict], since_utc: str, until_utc: str) -> list[dict]:
    cols = _cols(conn, "call_results")
    if not cols:
        return []
    want = [c for c in ("id", "lead_id", "status", "outcome", "connected", "language", "opener_variant",
                        "script_variant", "business_type", "city", "started_at", "created_at",
                        "rude_or_complaint", "duration_seconds") if c in cols]
    ts = "started_at" if "started_at" in cols else "created_at"
    rows = conn.execute(f"SELECT {', '.join(want)} FROM call_results WHERE COALESCE({ts}, created_at) >= ? "
                        f"AND COALESCE({ts}, created_at) < ?", (since_utc, until_utc)).fetchall()
    out = []
    for row in rows:
        d = dict(zip(want, row))
        status = (d.get("status") or "").upper()
        outcome = (d.get("outcome") or "").upper()
        if status == "CANCELLED" or outcome in NOT_PLACED_CALL:
            continue
        lead = leads.get(int(d["lead_id"])) if d.get("lead_id") else None
        t_ist = utc_to_ist(parse_dt(d.get("started_at") or d.get("created_at")))
        out.append({
            "channel": "call", "id": d.get("id"), "lead_id": d.get("lead_id"), "uid": f"L{d.get('lead_id')}", "outcome": outcome or "UNKNOWN",
            "eng": 1 if d.get("connected") else 0,
            "pos": 1 if outcome in POSITIVE_CALL else 0,
            "neg": 1 if (outcome in NEGATIVE_CALL or d.get("rude_or_complaint")) else 0,
            "hung_up": 1 if outcome == "CALLEE_HUNGUP" else 0,
            "callback": 1 if outcome == "CALLBACK_REQUESTED" else 0,
            "buyer_type": (lead or {}).get("buyer_type") or LA.norm_text(d.get("business_type")) or "unknown",
            "city": LA.norm_text(d.get("city")) or (lead or {}).get("city_key") or "unknown",
            "lead_source": (lead or {}).get("source_key") or "unknown",
            "language": d.get("language") or "unrecorded",
            "opener_variant": d.get("opener_variant") or "unrecorded",
            "slot": LA.ist_slot(t_ist) if t_ist else None,
            "hour_ist": t_ist.hour if t_ist else None,
            "day_ist": t_ist.date().isoformat() if t_ist else None,
        })
    return out


def _drafts_by_lead(conn) -> dict[int, list[tuple[datetime | None, str]]]:
    cols = _cols(conn, "email_drafts")
    if not {"lead_id", "subject"} <= cols:
        return {}
    ts = "sent_at" if "sent_at" in cols else "created_at"
    out: dict[int, list] = defaultdict(list)
    for lid, subj, t, c in conn.execute(f"SELECT lead_id, subject, {ts}, created_at FROM email_drafts WHERE lead_id IS NOT NULL"):
        out[int(lid)].append((parse_dt(t) or parse_dt(c), subj or ""))
    return out


def collect_server_emails(conn, leads: dict[int, dict], since_utc: str, until_utc: str) -> list[dict]:
    if "event_type" not in _cols(conn, "workflow_events"):
        return []
    sent = conn.execute("SELECT id, lead_id, occurred_at, payload FROM workflow_events WHERE event_type='EMAIL_SENT' "
                        "AND occurred_at >= ? AND occurred_at < ?", (since_utc, until_utc)).fetchall()
    bounces: dict[int, list[datetime]] = defaultdict(list)
    for lid, t in conn.execute("SELECT lead_id, occurred_at FROM workflow_events WHERE event_type='EMAIL_BOUNCED' AND lead_id IS NOT NULL"):
        bounces[int(lid)].append(parse_dt(t))
    replies: dict[int, list[datetime]] = defaultdict(list)
    for lid, t in conn.execute("SELECT lead_id, occurred_at FROM workflow_events WHERE lead_id IS NOT NULL AND "
                               "(event_type LIKE '%REPLY_RECEIVED%' OR event_type IN ('EMAIL_REPLIED','INBOUND_REPLY'))"):
        replies[int(lid)].append(parse_dt(t))
    drafts = _drafts_by_lead(conn)
    out = []
    for ev_id, lid, t, payload in sent:
        t_utc = parse_dt(t)
        lead = leads.get(int(lid)) if lid else None
        subj = ""
        if lid and drafts.get(int(lid)):
            cands = [d for d in drafts[int(lid)] if d[0] and t_utc and d[0] <= t_utc + timedelta(minutes=5)]
            if cands:
                subj = max(cands, key=lambda d: d[0])[1]
        status = ((lead or {}).get("status") or "").upper()
        replied = any(r and t_utc and r >= t_utc for r in replies.get(int(lid), [])) if lid else False
        replied = replied or status == "REPLIED"
        bounced = any(b and t_utc and b >= t_utc for b in bounces.get(int(lid), [])) if lid else False
        opt_out = bool((lead or {}).get("do_not_call")) or status == "DO_NOT_CONTACT"
        t_ist = utc_to_ist(t_utc)
        out.append(_email_event("server", subj, t_ist, lead, replied=replied,
                                positive=status in {"QUALIFIED", "HUMAN_TAKEOVER", "PAID_CONVERSION", "INBOUND_INTEREST"} and replied,
                                bounced=bounced, opt_out=opt_out, bot="Server", uid=f"L{lid}" if lid else f"ev{ev_id}"))
    return out


def _email_event(origin, subject, t_ist, lead, *, replied, positive, bounced, opt_out, bot, source_hint=None, uid=None):
    return {
        "channel": "email", "origin": origin, "bot": bot,
        "uid": f"L{lead['id']}" if lead and lead.get("id") is not None else uid,
        "eng": 1 if replied else 0, "pos": 1 if positive else 0,
        "neg": 1 if (bounced or opt_out) else 0, "bounced": 1 if bounced else 0, "opt_out": 1 if opt_out else 0,
        "angle": subject_angle(subject), "subject_len": subject_length_bucket(subject),
        "buyer_type": (lead or {}).get("buyer_type") or "unmatched",
        "city": (lead or {}).get("city_key") or "unmatched",
        "lead_source": (lead or {}).get("source_key") if lead and (lead or {}).get("source_key") != "unknown"
        else ((LA.known_source(source_hint) or "company_website") if source_hint else "unknown"),
        "slot": LA.ist_slot(t_ist) if t_ist else None,
        "hour_ist": t_ist.hour if t_ist else None,
        "day_ist": t_ist.date().isoformat() if t_ist else None,
        "matched_lead": bool(lead),
    }


def collect_box_emails(box: dict | None, leads: dict[int, dict], since_ist: datetime, until_ist: datetime) -> list[dict]:
    if not box:
        return []
    by_email = {}
    for l in leads.values():
        e = (l.get("email") or "").strip().lower()
        if e:
            by_email.setdefault(e, l)
    out = []
    for r in box.get("email_sends") or []:
        t = parse_dt(r.get("ts_ist"))
        if not t or not (since_ist <= t < until_ist):
            continue
        lead = by_email.get((r.get("to") or "").strip().lower())
        o = r.get("outcome") or {}
        ev = _email_event("box", r.get("subject"), t, lead, replied=bool(o.get("replied")),
                          positive=bool(o.get("positive")), bounced=bool(o.get("bounced")),
                          opt_out=bool(o.get("opt_out")), bot=r.get("bot") or "box",
                          source_hint=r.get("source_host"), uid=(r.get("to") or "").strip().lower() or None)
        if (r.get("kind") or "cold") != "cold":
            ev["angle"] = "reply"       # our reply to a prospect: counted, never a cold-send stat
        out.append(ev)
    return out


def collect_callbacks(conn, since_utc: str, until_utc: str) -> int:
    if "created_at" not in _cols(conn, "scheduled_callbacks"):
        return 0
    return conn.execute("SELECT COUNT(*) FROM scheduled_callbacks WHERE created_at >= ? AND created_at < ?",
                        (since_utc, until_utc)).fetchone()[0]


_DATE_IN_SOURCE = re.compile(r"(20\d{2})(\d{2})(\d{2})|(\d{1,2}) (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (20\d{2})", re.I)
_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def source_date(*vals) -> date | None:
    for v in vals:
        m = _DATE_IN_SOURCE.search(str(v or ""))
        if not m:
            continue
        try:
            if m.group(1):
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return date(int(m.group(6)), _MON[m.group(5).lower()[:3]], int(m.group(4)))
        except ValueError:
            continue
    return None


def portal_progression(leads: dict[int, dict], day: date, window_start: date, box: dict | None) -> dict:
    by_src: dict[str, Counter] = defaultdict(Counter)
    for l in leads.values():
        src = l["source_key"]
        c = by_src[src]
        c["total"] += 1
        st = (l.get("status") or "").upper()
        if st in PROGRESSED_STATUS or (l.get("call_outcome_last") or "").lower() in ("interested", "need_sample", "need_proposal"):
            c["progressed"] += 1
        if st in NEGATIVE_STATUS or l.get("do_not_call"):
            c["negative"] += 1
        if (l.get("call_attempts") or 0) or (l.get("ai_call_count") or 0) or (l.get("email_sequence_stage") or 0) \
                or st in ("EMAIL_SENT", "IN_CADENCE", "WHATSAPP_SENT", "REPLIED"):
            c["contacted"] += 1
        d = source_date(l.get("lead_source"), l.get("acquisition_source"))
        if d and window_start <= d <= day:
            c["ingested_window"] += 1
            if d == day:
                c["ingested_today"] += 1
    portal = {k: dict(v) for k, v in by_src.items()}
    box_rows = (box or {}).get("portal_leads") or []
    box_today = sum(1 for r in box_rows if str(r.get("date", ""))[:10] == day.isoformat())
    return {"by_source": portal, "box_portal_csv_rows_window": len(box_rows), "box_portal_csv_rows_today": box_today}


def founder_approvals(box: dict | None, conn, day: date, window_start: date) -> dict:
    rows = (box or {}).get("approvals") or []
    today = Counter(); window = Counter(); by_bot = defaultdict(Counter)
    for r in rows:
        d = str(r.get("ts_ist", ""))[:10]
        key = f"{r.get('event')}:{r.get('status')}"
        if window_start.isoformat() <= d <= day.isoformat():
            window[key] += 1
            if r.get("event") == "submit":
                by_bot[r.get("bot") or "unknown"]["submitted"] += 1
        if d == day.isoformat():
            today[key] += 1
    held = 0
    if "status" in _cols(conn, "email_drafts"):
        held = conn.execute("SELECT COUNT(*) FROM email_drafts WHERE status='HELD_FOR_HITEN'").fetchone()[0]
    sub_w = sum(v for k, v in window.items() if k.startswith("submit:queued"))
    appr_w = sum(v for k, v in window.items() if k.startswith("approve:"))
    return {"today": dict(today), "window": dict(window), "submitted_by_bot_window": {k: dict(v) for k, v in by_bot.items()},
            "approval_rate_window": _rate(appr_w, sub_w), "server_drafts_held_for_hiten_now": held}


# ----------------------------------------------------------------- builder
def _summ(events: list[dict]) -> dict:
    n = len(events)
    return {"n": n, "engaged": sum(e["eng"] for e in events), "positive": sum(e["pos"] for e in events),
            "negative": sum(e["neg"] for e in events),
            "engaged_rate": _rate(sum(e["eng"] for e in events), n),
            "positive_rate": _rate(sum(e["pos"] for e in events), n)}


def _top(sec: dict[str, dict], up: bool, limit: int = 5, skip=("unknown", "unmatched", "unrecorded")) -> list[dict]:
    items = [(k, v) for k, v in sec.items() if k not in skip and
             ((v["weight"] >= LA.BOOST_AT) if up else (v["weight"] <= LA.DEMOTE_AT))]
    items.sort(key=lambda kv: (-kv[1]["weight"], -kv[1]["n"]) if up else (kv[1]["weight"], -kv[1]["n"]))
    return [{"key": k, "weight": v["weight"], "n": v["n"]} for k, v in items[:limit]]


def build_adaptation(conn, day: date, box: dict | None = None, window_days: int = WINDOW_DAYS,
                     now_ist: datetime | None = None) -> dict:
    window_start = day - timedelta(days=window_days - 1)
    w_since, _ = ist_day_bounds_utc(window_start)
    d_since, d_until = ist_day_bounds_utc(day)
    since_ist = datetime(window_start.year, window_start.month, window_start.day)
    until_ist = datetime(day.year, day.month, day.day) + timedelta(days=1)
    leads = load_leads(conn)
    calls = collect_calls(conn, leads, w_since, d_until)
    emails = collect_server_emails(conn, leads, w_since, d_until) + collect_box_emails(box, leads, since_ist, until_ist)
    cold_emails = [e for e in emails if e["angle"] != "reply"]
    dstr = day.isoformat()
    calls_today = [c for c in calls if c["day_ist"] == dstr]
    emails_today = [e for e in cold_emails if e["day_ist"] == dstr]

    # Lead weights (email + call combined per dimension)
    lead_weights = {}
    for dim in LA.LEAD_DIMS:
        lead_weights[dim] = combine_channels({
            "email": grouped_weights([e for e in cold_emails if e["matched_lead"] or dim == "lead_source"], dim),
            "call": grouped_weights(calls, dim),
        })

    # Call timing
    in_window = [c for c in calls if c["slot"]]
    slot_w = grouped_weights(in_window, "slot")
    best_by_type = {}
    by_type: dict[str, list] = defaultdict(list)
    for c in in_window:
        by_type[c["buyer_type"]].append(c)
    type_slot_detail = {}
    for t, rows in by_type.items():
        sec = grouped_weights(rows, "slot")
        type_slot_detail[t] = sec
        cands = [(k, v) for k, v in sec.items() if v["n"] >= MIN_SAMPLE and v["weight"] >= LA.BOOST_AT]
        if cands and t not in ("unknown",):
            best_by_type[t] = max(cands, key=lambda kv: (kv[1]["weight"], kv[1]["n"]))[0]

    opener = grouped_weights(calls, "opener_variant")
    lang = {"window": dict(Counter(c["language"] for c in calls)), "today": dict(Counter(c["language"] for c in calls_today)),
            "rates_window": {k: {kk: v[kk] for kk in ("n", "engaged_rate", "positive_rate", "weight", "basis")}
                             for k, v in grouped_weights(calls, "language").items()}}

    angle_w = grouped_weights(cold_emails, "angle")
    hi_bounce = []
    base_b = (sum(e["bounced"] for e in cold_emails) / len(cold_emails)) if cold_emails else 0.0
    for k, v in angle_w.items():
        b = sum(e["bounced"] + e["opt_out"] for e in cold_emails if e["angle"] == k)
        if v["n"] >= MIN_SAMPLE and base_b > 0 and (b / v["n"]) >= 2 * base_b:
            hi_bounce.append(k)
    by_type_angle = {}
    for t in {e["buyer_type"] for e in cold_emails if e["matched_lead"]}:
        sec = grouped_weights([e for e in cold_emails if e["buyer_type"] == t], "angle")
        pref = [k for k, v in sorted(sec.items(), key=lambda kv: -kv[1]["weight"]) if v["weight"] >= LA.BOOST_AT and k not in ("other", "unknown")]
        if pref:
            by_type_angle[t] = {"prefer": pref[:5]}
    prefer = [x["key"] for x in _top(angle_w, True, skip=("other", "unknown"))]
    deprio = sorted(set([x["key"] for x in _top(angle_w, False, skip=("other", "unknown"))] + hi_bounce))

    portal = portal_progression(leads, day, window_start, box)
    src_w = lead_weights["lead_source"]
    portal_rank = []
    for k, v in portal["by_source"].items():
        if k in PORTAL_KEYS:
            portal_rank.append({"source": k, "weight": src_w.get(k, {}).get("weight", 1.0), "total": v.get("total", 0),
                                "contacted": v.get("contacted", 0), "progressed": v.get("progressed", 0),
                                "negative": v.get("negative", 0), "progressed_rate": _rate(v.get("progressed", 0), v.get("contacted", 0))})
    portal_rank.sort(key=lambda r: (-r["weight"], -(r["progressed_rate"] or 0), -r["total"]))

    for_date = next_sending_day(day)
    brief = {
        "for_date": for_date.isoformat(),
        "lane": "EXPORT (Friday)" if for_date.weekday() == 4 else "DOMESTIC",
        "runs_ist": ["09:00", "14:00", "18:00"],
        "prioritize_buyer_types": _top(lead_weights["buyer_type"], True),
        "prioritize_cities": _top(lead_weights["city"], True),
        "prioritize_portals": [r for r in portal_rank if r["weight"] >= 1.0][:6],
        "portals_with_no_outcomes_yet": [k for k in ("indiamart", "tradeindia", "justdial", "exportersindia")
                                         if not portal["by_source"].get(k, {}).get("contacted")],
        "avoid_segments": {"buyer_types": _top(lead_weights["buyer_type"], False),
                           "cities": _top(lead_weights["city"], False),
                           "sources": _top(lead_weights["lead_source"], False)},
        "prefer_email_angles": prefer, "deprioritize_email_angles": deprio,
        # 2 Dec 2026 11:55/11:57 AM IST (Hiten t373u/t374u): standing targeting
        # for every 9 AM / 2 PM / 6 PM hunt (text hints, not weights).
        "high_intent_targets": dict(PORTAL_HIGH_INTENT_TARGETS),
        "rule": ("Hints only - every lead still needs a real source_url, verified contact, CRM/DNC/suppression/"
                 "7-day dedupe, wording_gate + copy_lint, and Hiten's approval before any send."),
    }
    if not (brief["prioritize_buyer_types"] or brief["prioritize_cities"]):
        brief["note"] = "No segment has enough evidence yet to shift priorities - keep the routine's default mix."

    callbacks_today = collect_callbacks(conn, d_since, d_until) + sum(c["callback"] for c in calls_today)
    day_summary = {
        "date": dstr,
        "calls": {**_summ(calls_today), "hung_up": sum(c["hung_up"] for c in calls_today),
                  "callbacks_requested": callbacks_today,
                  "outcomes": dict(Counter(c["outcome"] for c in calls_today))},
        "emails_cold": {**_summ(emails_today), "bounced": sum(e["bounced"] for e in emails_today),
                        "opt_out": sum(e["opt_out"] for e in emails_today),
                        "by_origin": dict(Counter(e["origin"] for e in emails_today)),
                        "by_angle": dict(Counter(e["angle"] for e in emails_today))},
        "email_replies_sent_by_us": sum(1 for e in emails if e["angle"] == "reply" and e["day_ist"] == dstr),
        "portal_leads_ingested_today": {k: v.get("ingested_today", 0) for k, v in portal["by_source"].items() if v.get("ingested_today")},
    }
    window_summary = {
        "from": window_start.isoformat(), "to": dstr,
        "calls": {**_summ(calls), "outcomes": dict(Counter(c["outcome"] for c in calls))},
        "emails_cold": {**_summ(cold_emails), "bounced": sum(e["bounced"] for e in cold_emails),
                        "opt_out": sum(e["opt_out"] for e in cold_emails),
                        "matched_to_crm_lead": sum(1 for e in cold_emails if e["matched_lead"])},
        "email_send_slots": {k: {kk: v[kk] for kk in ("n", "engaged_rate", "weight")} for k, v in grouped_weights(cold_emails, "slot").items()},
        "email_subject_length": {k: {kk: v[kk] for kk in ("n", "engaged_rate", "weight")} for k, v in grouped_weights(cold_emails, "subject_len").items()},
    }
    gaps = []
    if not box:
        gaps.append("box activity file not supplied - box email sends/replies/approvals not counted")
    if not any(e["eng"] for e in cold_emails):
        gaps.append("no email replies recorded in the window - email weights stay neutral on engagement")
    if sum(1 for c in calls if c["language"] == "unrecorded") > len(calls) / 2:
        gaps.append("most call rows have no language recorded - language mix is partial")
    if cold_emails:
        m = sum(1 for e in cold_emails if e["matched_lead"])
        if m < len(cold_emails):
            gaps.append(f"{m} of {len(cold_emails)} cold emails matched a server CRM lead; unmatched box sends only inform lead_source, angle and send-slot stats")
    gaps.append("server records no inbound reply events (0 REPLY_RECEIVED rows); reply signal comes from box ledger Re:/REPLY rows and CRM status")

    # 2 Dec 2026 3:38 PM IST (Hiten t382u): complete end-of-day audit of every call
    # placed today (+7-day baseline) -> bounded cold-call adaptation for the next day.
    call_audit = cold_adapt = None
    try:
        call_audit, cold_adapt = CA.build_call_audit(conn, day, now_ist=now_ist)
    except Exception as e:  # noqa: BLE001 - the rest of the loop still writes; brief stays unchanged
        gaps.append(f"end-of-day call audit failed ({e.__class__.__name__}) - no cold-call adaptation tomorrow")

    ad = {
        "schema": LA.SCHEMA, "for_date": for_date.isoformat(), "learned_from_date": dstr,
        "window_days": window_days,
        "generated_at_ist": (now_ist or datetime.now(IST)).astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "min_sample": MIN_SAMPLE, "weight_bounds": [LA.WEIGHT_MIN, LA.WEIGHT_MAX],
        "lead_weights": lead_weights,
        "call_timing": {"window_ist": "09:30-19:00 (unchanged)", "slot_weights": slot_w,
                        "best_slot_by_type": best_by_type,
                        "type_slot_detail": {t: {k: {kk: v[kk] for kk in ("n", "engaged", "positive", "weight")} for k, v in sec.items()}
                                             for t, sec in type_slot_detail.items()}},
        "call_hooks": {"opener_weights": opener,
                       "note": "Opener is pinned to e4_micro (Vrini) on every call since 17 Nov; these priors are advisory and do not change the opener."},
        "language_mix": lang,
        "email_advisor": {"angle_weights": angle_w, "prefer_angles": prefer, "deprioritize_angles": deprio,
                          "high_bounce_or_optout_angles": sorted(hi_bounce), "by_buyer_type": by_type_angle,
                          "note": "Angle keys only. All copy still passes wording_gate + copy_lint; no new wording is generated."},
        "portal_hunt_brief": brief,
        "founder_approvals": founder_approvals(box, conn, day, window_start),
        "day_summary": day_summary, "window_summary": window_summary,
        "data_sources": {"db_tables": ["call_results", "scheduled_callbacks", "workflow_events", "email_drafts", "b2b_leads"],
                         "box_activity": bool(box), "box_generated_at_ist": (box or {}).get("generated_at_ist"),
                         "counts": {"calls_window": len(calls), "emails_cold_window": len(cold_emails), "leads": len(leads)}},
        "data_gaps": gaps,
        "hard_gates": dict(HARD_GATES_UNCHANGED),
    }
    if call_audit is not None and cold_adapt is not None:
        ad["call_audit"] = call_audit
        ad["cold_call_adaptation"] = cold_adapt
    validate(ad)
    return ad


def next_sending_day(day: date) -> date:
    n = day + timedelta(days=1)
    while n.weekday() == 6:   # Sunday: no sending
        n += timedelta(days=1)
    return n


def neutral_adaptation(day: date, reason: str) -> dict:
    return {"schema": LA.SCHEMA, "for_date": next_sending_day(day).isoformat(), "learned_from_date": day.isoformat(),
            "generated_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "lead_weights": {d: {} for d in LA.LEAD_DIMS}, "call_timing": {"slot_weights": {}, "best_slot_by_type": {}},
            "call_hooks": {"opener_weights": {}}, "email_advisor": {"prefer_angles": [], "deprioritize_angles": [], "by_buyer_type": {}},
            "notes": f"NEUTRAL defaults ({reason})", "hard_gates": dict(HARD_GATES_UNCHANGED)}


# ----------------------------------------------------------------- guards
class AdaptationRejected(ValueError):
    pass


def _iter_weights(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "weight" and not isinstance(v, (dict, list)):
                yield path, v
            else:
                yield from _iter_weights(v, f"{path}.{k}")


def validate(ad: dict) -> None:
    bad = set(ad) - ALLOWED_TOP
    if bad:
        raise AdaptationRejected(f"unexpected top-level keys {sorted(bad)}")
    if ad.get("schema") != LA.SCHEMA:
        raise AdaptationRejected("wrong schema")
    for sec in LA.READ_SECTIONS:
        for p, w in _iter_weights(ad.get(sec, {}), sec):
            if not isinstance(w, (int, float)) or not (LA.WEIGHT_MIN <= float(w) <= LA.WEIGHT_MAX):
                raise AdaptationRejected(f"weight out of bounds at {p}: {w}")
    if ad.get("hard_gates", {}).get("statement") != HARD_GATES_UNCHANGED["statement"]:
        raise AdaptationRejected("hard-gate statement altered")
    cca = ad.get("cold_call_adaptation")
    if cca is not None:
        if not isinstance(cca, dict) or cca.get("schema") != CA.SCHEMA:
            raise AdaptationRejected("cold_call_adaptation has the wrong schema")
        for p, w in CA.iter_weights(cca, "cold_call_adaptation"):
            if not isinstance(w, (int, float)) or not (CA.WEIGHT_MIN <= float(w) <= CA.WEIGHT_MAX):
                raise AdaptationRejected(f"weight out of bounds at {p}: {w}")
        hints = cca.get("next_day_call_hints") or []
        if not isinstance(hints, list) or len(hints) > CA.MAX_HINTS:
            raise AdaptationRejected("too many / malformed next_day_call_hints")
        for h in hints:
            ok, why = CA.hint_gate((h or {}).get("hint") if isinstance(h, dict) else None)
            if not ok:
                raise AdaptationRejected(f"next_day_call_hints failed the copy gate: {why}")


# ----------------------------------------------------------------- writer
def render_markdown(ad: dict) -> str:
    ds, ws, br = ad.get("day_summary", {}), ad.get("window_summary", {}), ad.get("portal_hunt_brief", {})
    def fmt(items):
        return ", ".join(f"{i['key']} {i['weight']}x (n={i['n']})" for i in items) or "none yet"
    L = [f"# Daily Sales Learning Loop - learned {ad.get('learned_from_date')} -> applies {ad.get('for_date')}",
         f"Generated {ad.get('generated_at_ist')}. Window {ws.get('from')}..{ws.get('to')}. Min sample {ad.get('min_sample')}, weights {ad.get('weight_bounds')}.",
         "", "## Today"]
    c, e = ds.get("calls", {}), ds.get("emails_cold", {})
    L.append(f"- Calls placed {c.get('n', 0)}, answered {c.get('engaged', 0)}, hung up {c.get('hung_up', 0)}, positive {c.get('positive', 0)}, callbacks {c.get('callbacks_requested', 0)}. Outcomes: {c.get('outcomes', {})}")
    L.append(f"- Cold emails {e.get('n', 0)} ({e.get('by_origin', {})}), replies {e.get('engaged', 0)}, bounced {e.get('bounced', 0)}, opt-out {e.get('opt_out', 0)}. Angles: {e.get('by_angle', {})}")
    L.append(f"- Our replies to prospects today: {ds.get('email_replies_sent_by_us', 0)}. Portal leads ingested today: {ds.get('portal_leads_ingested_today', {}) or 'none'}")
    fa = ad.get("founder_approvals", {})
    L.append(f"- Founder queue today: {fa.get('today', {}) or 'no events'}; 14-day approval rate {fa.get('approval_rate_window')}; server drafts HELD_FOR_HITEN now {fa.get('server_drafts_held_for_hiten_now')}")
    wc, we = ws.get("calls", {}), ws.get("emails_cold", {})
    L += ["", "## 14-day window",
          f"- Calls {wc.get('n', 0)}: answer rate {wc.get('engaged_rate')}, positive rate {wc.get('positive_rate')}",
          f"- Cold emails {we.get('n', 0)}: reply rate {we.get('engaged_rate')}, bounced {we.get('bounced', 0)}, matched to CRM lead {we.get('matched_to_crm_lead', 0)}",
          "", "## Next-day adaptation"]
    lw = ad.get("lead_weights", {})
    for dim in LA.LEAD_DIMS:
        sec = lw.get(dim, {})
        if isinstance(sec, dict) and sec and isinstance(next(iter(sec.values())), dict):
            L.append(f"- {dim}: boost {fmt(_top(sec, True))}; deprioritise {fmt(_top(sec, False))}")
    ct = ad.get("call_timing", {})
    sw = ct.get("slot_weights", {})
    if sw and isinstance(next(iter(sw.values())), dict):
        L.append("- Call slots (IST): " + "; ".join(f"{k} {v['weight']}x (n={v['n']}, answer {v['engaged_rate']})" for k, v in sorted(sw.items())))
    L.append(f"- Best call slot by buyer type: {ct.get('best_slot_by_type') or 'none with enough evidence'}")
    ow = ad.get("call_hooks", {}).get("opener_weights", {})
    if ow and isinstance(next(iter(ow.values())), dict):
        L.append("- Opener priors (advisory, opener stays e4_micro): " + "; ".join(f"{k} {v['weight']}x (n={v['n']})" for k, v in ow.items()))
    lm = ad.get("language_mix", {})
    L.append(f"- Language mix today {lm.get('today', {})}; 14 days {lm.get('window', {})}")
    ea = ad.get("email_advisor", {})
    L.append(f"- Email angles: prefer {ea.get('prefer_angles') or 'none yet'}; deprioritise {ea.get('deprioritize_angles') or 'none'}")
    L += ["", "## Portal lead-hunt brief (9 AM / 2 PM / 6 PM IST)",
          f"- Lane {br.get('lane')} on {br.get('for_date')}",
          f"- Buyer types: {fmt(br.get('prioritize_buyer_types', []))}",
          f"- Cities: {fmt(br.get('prioritize_cities', []))}",
          "- Portals: " + (", ".join(f"{p['source']} {p['weight']}x (total {p['total']}, progressed {p['progressed']})" for p in br.get("prioritize_portals", [])) or "none yet"),
          f"- Portals with no contacted leads/outcomes yet (hunt them, nothing learned yet): {br.get('portals_with_no_outcomes_yet') or 'none'}",
          f"- Avoid: buyer types {fmt(br.get('avoid_segments', {}).get('buyer_types', []))}; cities {fmt(br.get('avoid_segments', {}).get('cities', []))}; sources {fmt(br.get('avoid_segments', {}).get('sources', []))}"]
    hit = br.get("high_intent_targets") or {}
    if hit:
        L.append("- High-intent targets: new/upcoming - " + "; ".join(hit.get("new_or_upcoming_businesses", [])))
        L.append("- High-intent targets: actively sourcing vendors - " + "; ".join(hit.get("actively_sourcing_vendors", [])))
        L.append("- Exclude: " + "; ".join(hit.get("exclude", [])))
    if br.get("note"):
        L.append(f"- {br['note']}")
    if "cold_call_adaptation" in ad or "call_audit" in ad:
        L += CA.render_markdown(ad.get("call_audit"), ad.get("cold_call_adaptation"))
    L += ["", "## Data gaps"] + [f"- {g}" for g in ad.get("data_gaps", [])]
    L += ["", "## Hard gates", f"- {ad.get('hard_gates', {}).get('statement')}"]
    return "\n".join(L) + "\n"


def _atomic_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def write_outputs(ad: dict, out_dir: Path) -> dict:
    validate(ad)
    out_dir = Path(out_dir)
    cur = out_dir / "next_day_adaptation.json"
    prev = out_dir / "previous_adaptation.json"
    if cur.is_file():
        try:
            json.loads(cur.read_text(encoding="utf-8"))
            shutil.copy2(cur, prev)
        except Exception:  # noqa: BLE001 - corrupt current file is not kept as "previous"
            pass
    body = json.dumps(ad, indent=2, sort_keys=False, default=str)
    _atomic_write(cur, body)
    snap = out_dir / "snapshots" / f"adaptation_{ad['learned_from_date'].replace('-', '')}.json"
    _atomic_write(snap, body)
    md = render_markdown(ad)
    _atomic_write(out_dir / "next_day_adaptation.md", md)
    _atomic_write(out_dir / "snapshots" / f"adaptation_{ad['learned_from_date'].replace('-', '')}.md", md)
    return {"current": str(cur), "previous": str(prev) if prev.exists() else None, "snapshot": str(snap),
            "markdown": str(out_dir / "next_day_adaptation.md")}


def rollback(out_dir: Path) -> str:
    out_dir = Path(out_dir)
    cur, prev = out_dir / "next_day_adaptation.json", out_dir / "previous_adaptation.json"
    if not prev.is_file():
        return reset(out_dir, "no previous adaptation to roll back to")
    stamp = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
    if cur.is_file():
        shutil.copy2(cur, out_dir / f"rolled_back_{stamp}.json")
    shutil.copy2(prev, cur)
    return f"restored previous_adaptation.json -> next_day_adaptation.json (replaced copy kept as rolled_back_{stamp}.json)"


def reset(out_dir: Path, why: str = "manual reset") -> str:
    out_dir = Path(out_dir)
    cur = out_dir / "next_day_adaptation.json"
    stamp = datetime.now(IST).strftime("%Y%m%d_%H%M%S")
    if cur.is_file():
        shutil.move(str(cur), str(out_dir / f"disabled_{stamp}.json"))
    return f"next_day_adaptation.json removed ({why}); live ordering is neutral (pre-loop behaviour)"
