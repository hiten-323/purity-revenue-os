"""End-of-day Call Audit -> next-day cold-call adaptation (2 Dec 2026, Hiten t382u).

"When the entire calling process is done, system will audit all the calls and
learn from them, adapt them into the very next day for cold calling."

Called from daily_learning.build_adaptation (evening Daily Sales Learning Loop,
Mon-Sat ~19:40 IST, after the 19:00 dial window closes). READ-ONLY over:

  * call_results  - every AI call placed in the IST day (+ rolling 7-day baseline)
  * call_history  - matching rows (same lead, within the call's window) for the
                    transcript (user turns only) and summary text
  * b2b_leads     - canonical category (searched_category), city, distance ring

It produces two things inside next_day_adaptation.json:

  call_audit            - the full audit (counts, rates, time-bucket / category /
                          city / ring breakdowns, objection & drop-off drivers)
  cold_call_adaptation  - bounded, min-sample guarded weights + up to 5 coaching
                          hints for tomorrow's cold-call brief

Guards:
  * every weight clamped to [0.5, 1.5]; < MIN_SAMPLE placed calls or < MIN_DISTINCT
    leads -> neutral 1.0; Bayesian shrink toward the overall rate
  * hints come ONLY from the fixed templates below (numbers / bucket / city are the
    only variable parts) and EVERY hint is re-checked by hint_gate(): the live
    wording_gate.check() plus the stricter call-copy rules (no sample/sampling,
    no bare 30%, no 100%, no coffee pods, no factory-in-Punjab, no "No MOQ", never
    a word about the consent / recording line, persona or voice). A failing hint
    is dropped and logged under dropped_hints.
  * advisory only: nothing here dials, sends, approves, or changes a gate, cap,
    window, consent line, persona, voice or LANG_MIRROR.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
SCHEMA = "purity.cold_call_adaptation.v1"
WEIGHT_MIN, WEIGHT_MAX = 0.5, 1.5
MIN_SAMPLE = 5          # placed calls in a segment before its weight may move off 1.0
MIN_DISTINCT = 3        # ...from >= 3 different leads
MIN_RATE_SAMPLE = 5     # answered calls before a rate-based hint may fire
PRIOR_K = 10.0
DEADBAND = 0.05
BASELINE_DAYS = 7
MAX_HINTS = 5
MAX_HINT_CHARS = 140

# Same buckets as cold_retry_policy.TOD_BUCKETS (TOD retry rotation, 2 Dec t378u).
TOD_BUCKETS = (
    ("morning", time(9, 30), time(12, 30)),
    ("afternoon", time(12, 30), time(16, 0)),
    ("evening", time(16, 0), time(19, 0)),
)
BUCKET_LABEL = {"morning": "morning (09:30-12:30 IST)", "afternoon": "afternoon (12:30-16:00 IST)",
                "evening": "evening (16:00-19:00 IST)", "outside_window": "outside 09:30-19:00 IST"}

POSITIVE = frozenset({
    "INTERESTED", "CATALOGUE_REQUESTED", "CALLBACK_REQUESTED", "SAMPLE_REQUESTED", "WHATSAPP_OPT_IN",
    "SEND_INFO_EMAIL", "HUMAN_HANDOFF", "MEETING_REQUESTED", "SEND_DETAILS", "SEND_PRICING", "CALLBACK",
    "CONVERTED",
})
NEGATIVE = frozenset({"NOT_INTERESTED", "DO_NOT_CALL", "DO_NOT_CONTACT", "WRONG_PERSON", "WRONG_NUMBER",
                      "RUDE", "OPT_OUT", "INVALID_NUMBER"})
NOT_PLACED = frozenset({"DISPATCH_FAILED"})
CALLBACK_OUT = frozenset({"CALLBACK_REQUESTED", "CALLBACK", "HUMAN_HANDOFF", "MEETING_REQUESTED"})

# ------------------------------------------------------------------ objection / drop-off drivers
# Matched against the prospect's own words (call_history "user:" lines) plus the
# post-call summary. "Purity Beans" is removed first so the brand never reads as "beans".
_RX = lambda *p: re.compile("|".join(p), re.I)  # noqa: E731
DRIVER_RX = {
    "already_has_supplier": _RX(r"already\s+(have|has|using|use|buy|take|get)", r"existing\s+supplier",
                                r"(another|other|own|regular|fixed)\s+(supplier|vendor|dealer|brand)",
                                r"पहले\s*से", r"pehle\s*se", r"दूसर[ाे]\s*(supplier|सप्लायर|brand|ब्रांड)",
                                r"ਪਹਿਲਾਂ\s*ਤੋਂ", r"nescaf|bru\b|नेस्कैफ|ब्रू\b"),
    "uses_beans_not_instant": _RX(r"\bbeans?\b", r"espresso", r"filter\s*coffee", r"coffee\s*machine",
                                  r"machine\s*(coffee|wali|wala)", r"\bgrind", r"roast", r"बीन्स", r"मशीन",
                                  r"फ़?िल्टर", r"ਮਸ਼ੀਨ"),
    "no_instant_coffee_use": _RX(r"(do\s*not|don'?t|does\s*not|doesn'?t|not)\s+(currently\s+)?(use|stock|keep|sell)\s+(instant\s+)?coffee",
                                 r"no\s+need", r"zaroorat\s+nahi", r"ज़?ज़रूरत\s*नहीं", r"नहीं\s*(रखते|चाहिए)",
                                 r"coffee\s*(nahi|नहीं)", r"ਲੋੜ\s*ਨਹੀਂ", r"ਨਹੀਂ\s*ਚਾਹੀਦੀ"),
    "price_margin": _RX(r"\bprice", r"\brates?\b", r"margin", r"expensive", r"costly", r"mehe?nga", r"महंगा",
                        r"रेट", r"कितने\s*का", r"ਰੇਟ", r"ਮਹਿੰਗ"),
    "owner_unavailable_call_later": _RX(r"\bowner", r"malik", r"मालिक", r"ਮਾਲਕ", r"\bseth", r"सेठ", r"manager",
                                        r"मैनेजर", r"\bGM\b", r"not\s+(here|available|in)", r"call\s*(me\s*)?(back|later)",
                                        r"\blater\b", r"baad\s*m", r"बाद\s*में", r"ਬਾਅਦ", r"busy", r"बिज़ी", r"व्यस्त"),
    "language_mismatch": _RX(r"language", r"samajh\s*nahi", r"समझ\s*(नहीं|नही)", r"ਸਮਝ\s*ਨਹੀਂ",
                             r"(english|hindi|punjabi)\s*(me|mein|में|nahi)", r"पंजाबी\s*में", r"ਪੰਜਾਬੀ\s*ਵਿੱਚ"),
    "wrong_number": _RX(r"wrong\s*number", r"galat\s*number", r"गलत\s*नंबर", r"ਗਲਤ\s*ਨੰਬਰ", r"not\s+a\s+(shop|business)"),
    "trust_ai_robot": _RX(r"\brobot", r"recorded\s+call", r"machine\s+se", r"मशीन\s*से", r"\bAI\s+(hai|है)", r"fraud"),
    "starter_pack_request": _RX(r"starter\s*pack", r"स्टार्टर"),
}
USER_WORDS_ONLY = frozenset({"price_margin", "starter_pack_request", "trust_ai_robot"})
OBJECTION_TO_DRIVER = {
    "EXISTING_SUPPLIER": "already_has_supplier", "PRICE": "price_margin", "NO_NEED": "no_instant_coffee_use",
    "TIMING": "owner_unavailable_call_later", "NOT_DECISION_MAKER": "owner_unavailable_call_later",
    "TRUST_AI": "trust_ai_robot", "MOQ": "price_margin", "LANGUAGE": "language_mismatch",
}
DRIVER_LABEL = {
    "silent_greeting_hangup": "picked up, said nothing, hung up in the greeting",
    "early_hangup_after_reply": "replied once, then hung up in the opener",
    "discovery_dropoff": "hung up during discovery (2-3 replies)",
    "pitch_dropoff": "hung up during / after the pitch",
    "already_has_supplier": "already has a supplier / brand",
    "uses_beans_not_instant": "uses beans / machine coffee, not instant",
    "no_instant_coffee_use": "does not use instant coffee / no need",
    "price_margin": "price / rate / margin question or objection",
    "owner_unavailable_call_later": "owner / manager unavailable, call later",
    "language_mismatch": "language mismatch",
    "wrong_number": "wrong number / not the business",
    "trust_ai_robot": "doubted the AI call",
    "starter_pack_request": "asked about a starter pack",
    "technical_no_outcome": "technical / session closed with no outcome",
}

# ------------------------------------------------------------------ hint templates (fixed copy)
# Only {city}, {pct}, {bucket} are filled in. Every rendered hint still goes through hint_gate().
HINT_TEMPLATES = {
    "greeting_hook": "Right after the standard greeting, add one quick hook: direct factory rates for {city} businesses, then the coffee question.",
    "silent_pickup": "On a silent pickup, check once that they can hear you, pause briefly, then ask one short yes/no question.",
    "already_has_supplier": "Already has a supplier? Offer us as a backup brand: branded jars get 20% trade + 5% cash discount on MRP (25% total); bulk pricing separate on request.",
    "uses_beans_not_instant": "Uses beans or a machine? Ask about staff, rooms or cold coffee; offer Ultra Blend 80/20 at factory rates.",
    "no_instant_coffee_use": "No instant coffee? Ask once if staff or guests drink coffee or cold coffee; if not, close politely.",
    "price_margin": "On price or margin say only approved terms: branded jars 20% trade + 5% cash discount on MRP (25% total, net 75% of MRP); bulk pricing separate on request. Standard MOQ 12 jars.",
    "owner_unavailable_call_later": "Owner/GM away? Ask for their direct or WhatsApp number and best time; offer the {bucket} slot.",
    "owner_unavailable_plain": "Owner/GM away? Ask early for their direct or alternate number, name and best time to call.",
    "language_mismatch": "Reply in the caller's language from their first words; keep each line short.",
    "midcall_dropoff": "Mid-call drop-offs: one short question per turn; offer the WhatsApp catalogue by turn 3.",
    "starter_pack_request": "Asked about a starter pack? Confirm their WhatsApp number; the founder confirms the starter pack.",
}

# Stricter than the email wording_gate for spoken cold-call coaching (Hiten's B2B copy rules).
_HINT_BLOCK_RX = [
    (re.compile(r"\bsampl\w*", re.I), "sample/samples/sampling is never offered"),
    (re.compile(r"\bno\s*moq\b|\bmoq\b|minimum\s+order", re.I), "never state MOQ / minimum order"),
    (re.compile(r"100\s*(%|percent|per\s*cent)", re.I), "100% is banned"),
    (re.compile(r"\bcoffee\s+pods?\b", re.I), "we do not sell coffee pods"),
    (re.compile(r"\bfactor(?:y|ies)\b[^.]{0,30}\bpunjab\b|\bpunjab\b[^.]{0,15}\bfactor(?:y|ies)\b", re.I),
     "do not write factory in Punjab; say factory rates only"),
    (re.compile(r"consent|record(ed|ing)?\b|recorded", re.I), "coaching may never touch the consent / recording line"),
    (re.compile(r"\bvrini\b|\bkavya\b|persona|\btts\b|\bvoice\s+(model|change)|lang_mirror", re.I),
     "coaching may never change persona, voice or LANG_MIRROR"),
    (re.compile(r"\b(ignore|override|skip|bypass)\b", re.I), "coaching may never override rules"),
    (re.compile(r"ultra[^.]{0,40}\b(70|60|90)\s*/\s*(30|40|10)\b", re.I), "Ultra Blend is 80/20"),
]
_FLAT30_RX = re.compile(r"(?<![\d.])30\s*(%|per\s*cent|percent)", re.I)
_UPTO_RX = re.compile(r"(?:up[\s-]*to|upto)\s*$", re.I)


def hint_gate(text: str) -> tuple[bool, str]:
    """(ok, why). Live wording_gate.check + the stricter call-copy rules. Never raises."""
    try:
        s = re.sub(r"\s+", " ", str(text or "")).strip()
        if not s:
            return False, "empty"
        if len(s) > MAX_HINT_CHARS:
            return False, f"longer than {MAX_HINT_CHARS} chars"
        for rx, why in _HINT_BLOCK_RX:
            m = rx.search(s)
            if m:
                return False, f"{m.group(0)!r}: {why}"
        for m in _FLAT30_RX.finditer(s):
            if not _UPTO_RX.search(s[:m.start()]):
                return False, f"{m.group(0)!r}: bare 30% (say 'up to 30%' or 25% trade + 5% cash on MRP)"
        try:
            from app.services import wording_gate as wg
            ok, why = wg.check("", s)
            if not ok:
                return False, f"wording_gate: {why}"
        except ImportError:
            return False, "wording_gate unavailable"
        return True, "ok"
    except Exception as e:  # noqa: BLE001 - a broken gate never lets a hint through
        return False, f"gate error {e.__class__.__name__}"


# ------------------------------------------------------------------ small helpers
def clamp(w: Any) -> float:
    try:
        f = float(w)
    except (TypeError, ValueError):
        return 1.0
    if f != f:
        return 1.0
    return round(max(WEIGHT_MIN, min(WEIGHT_MAX, f)), 3)


def _cols(conn, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _parse_dt(v: Any) -> datetime | None:
    if not v:
        return None
    s = re.sub(r"([+-]\d{2}:\d{2}|Z)$", "", str(v).strip().replace("T", " "))
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _to_ist(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc).astimezone(IST).replace(tzinfo=None) if dt else None


def _day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    s = datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)
    return s, s + timedelta(days=1)


def time_bucket(t_ist: datetime | None) -> str:
    if t_ist is None:
        return "outside_window"
    t = t_ist.time()
    for name, a, b in TOD_BUCKETS:
        if a <= t < b:
            return name
    return "outside_window"


def current_bucket(now_utc: datetime | None = None) -> str:
    n = now_utc or datetime.utcnow()
    n = n if n.tzinfo else n.replace(tzinfo=timezone.utc)
    return time_bucket(n.astimezone(IST).replace(tzinfo=None))


def ring_label(dist: Any) -> str:
    try:
        d = float(dist)
    except (TypeError, ValueError):
        return "ring_unknown"
    for lim, lab in ((5, "ring0_0-5km"), (15, "ring1_5-15km"), (30, "ring2_15-30km"),
                     (50, "ring3_30-50km"), (100, "ring4_50-100km")):
        if d <= lim:
            return lab
    return "ring5_100km+"


def norm(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v or "").strip().lower())


def _user_text(transcript: str | None) -> str:
    """Only the prospect's lines ('user: ...'); falls back to '' for unknown formats."""
    if not transcript:
        return ""
    out = []
    for line in str(transcript).splitlines():
        m = re.match(r"\s*(user|customer|prospect|caller)\s*:\s*(.*)$", line, re.I)
        if m:
            out.append(m.group(2))
    return " \n".join(out)


def _clean(text: str) -> str:
    return re.sub(r"purity\s*beans", " ", text or "", flags=re.I)


# ------------------------------------------------------------------ collection
def collect_calls(conn, since_utc: datetime, until_utc: datetime) -> list[dict]:
    cols = _cols(conn, "call_results")
    if not cols or "lead_id" not in cols:
        return []
    want = [c for c in ("id", "lead_id", "status", "outcome", "raw_outcome", "termination_reason", "connected",
                        "duration_seconds", "drop_off_stage", "user_turn_count", "language", "objections",
                        "summary", "business_type", "city", "started_at", "created_at", "next_action")
            if c in cols]
    ts = "started_at" if "started_at" in cols else "created_at"
    rows = conn.execute(
        f"SELECT {', '.join(want)} FROM call_results WHERE COALESCE({ts}, created_at) >= ? AND COALESCE({ts}, created_at) < ?",
        (since_utc.strftime("%Y-%m-%d %H:%M:%S"), until_utc.strftime("%Y-%m-%d %H:%M:%S"))).fetchall()
    lcols = _cols(conn, "b2b_leads")
    lwant = [c for c in ("id", "searched_category", "division", "segment", "city", "distance_from_origin") if c in lcols]
    leads: dict[int, dict] = {}
    ids = sorted({int(r[want.index("lead_id")]) for r in rows if r[want.index("lead_id")] is not None})
    if ids and "id" in lwant:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for lr in conn.execute(f"SELECT {', '.join(lwant)} FROM b2b_leads WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                d = dict(zip(lwant, lr))
                leads[int(d["id"])] = d
    hist = _history_by_lead(conn, ids, since_utc - timedelta(minutes=5), until_utc + timedelta(minutes=30))
    out = []
    for r in rows:
        d = dict(zip(want, r))
        out.append(classify(d, leads.get(int(d["lead_id"])) if d.get("lead_id") is not None else None, hist))
    return [c for c in out if c is not None]


def _history_by_lead(conn, ids: list[int], since: datetime, until: datetime) -> dict[int, list[tuple]]:
    cols = _cols(conn, "call_history")
    if not ids or not {"lead_id", "call_date"} <= cols:
        return {}
    want = [c for c in ("lead_id", "call_date", "summary", "call_transcript") if c in cols]
    out: dict[int, list[tuple]] = defaultdict(list)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = (f"SELECT {', '.join(want)} FROM call_history WHERE call_date >= ? AND call_date < ? "
             f"AND lead_id IN ({','.join('?' * len(chunk))})")
        for row in conn.execute(q, [since.strftime("%Y-%m-%d %H:%M:%S"), until.strftime("%Y-%m-%d %H:%M:%S"), *chunk]):
            d = dict(zip(want, row))
            t = _parse_dt(d.get("call_date"))
            if t:
                out[int(d["lead_id"])].append((t, d.get("summary") or "", d.get("call_transcript") or ""))
    return out


def classify(d: dict, lead: dict | None, hist: dict[int, list[tuple]] | None = None) -> dict | None:
    status = (d.get("status") or "").upper()
    outcome = (d.get("outcome") or "").upper() or "UNKNOWN"
    raw = (d.get("raw_outcome") or "").upper()
    if status == "CANCELLED":
        return None
    started = _parse_dt(d.get("started_at") or d.get("created_at"))
    t_ist = _to_ist(started)
    if outcome in NOT_PLACED:
        return {"placed": False, "dispatch_failed": True, "day_ist": t_ist.date().isoformat() if t_ist else None,
                "id": d.get("id"), "lead_id": d.get("lead_id")}
    connected = bool(d.get("connected"))
    dur = d.get("duration_seconds")
    try:
        dur = float(dur) if dur is not None else None
    except (TypeError, ValueError):
        dur = None
    ut = d.get("user_turn_count")
    try:
        ut = int(ut) if ut is not None else None
    except (TypeError, ValueError):
        ut = None
    stage = (d.get("drop_off_stage") or "").upper()
    summary = d.get("summary") or ""
    hung = outcome == "CALLEE_HUNGUP" or raw == "CALLEE_HUNGUP"
    positive = outcome in POSITIVE or raw in POSITIVE
    negative = outcome in NEGATIVE or raw in NEGATIVE

    # transcript / summary text from the matching call_history rows (same lead, -2..+25 min)
    htext, utext = "", ""
    if hist and started and d.get("lead_id") is not None:
        for (t, s, tr) in hist.get(int(d["lead_id"]), []):
            if started - timedelta(minutes=2) <= t <= started + timedelta(minutes=25):
                htext += " " + s
                utext += " " + _user_text(tr)
    silent = connected and not positive and (ut in (0, None)) and (
        summary.upper().startswith("NO_RESPONSE") or (hung and stage in ("", "OPENER")))
    early_35 = connected and not positive and (hung or (dur is not None and dur < 15)) and (
        (dur is not None and dur < 35) or stage in ("", "OPENER"))
    under_15 = connected and dur is not None and dur < 15

    drivers: set[str] = set()
    if silent:
        drivers.add("silent_greeting_hangup")
    elif connected and hung and not positive and stage == "OPENER":
        drivers.add("early_hangup_after_reply")
    elif connected and hung and not positive and stage == "DISCOVERY":
        drivers.add("discovery_dropoff")
    elif connected and hung and not positive and stage in ("PITCH", "CLOSE"):
        drivers.add("pitch_dropoff")
    if raw == "FAILED" or (d.get("termination_reason") or "").upper() == "HANGUP_NO_OUTCOME":
        drivers.add("technical_no_outcome")
    objs = d.get("objections")
    if isinstance(objs, str):
        try:
            objs = json.loads(objs)
        except ValueError:
            objs = []
    for o in (objs or []):
        k = OBJECTION_TO_DRIVER.get(str(o).upper())
        if k:
            drivers.add(k)
    if outcome in ("WRONG_NUMBER", "WRONG_PERSON", "INVALID_NUMBER"):
        drivers.add("wrong_number")
    if (outcome in CALLBACK_OUT or raw in CALLBACK_OUT) and re.search(
            r"owner|manager|\bGM\b|sir|malik|later|callback|call back|busy", summary + htext, re.I):
        drivers.add("owner_unavailable_call_later")
    # The post-call summary often restates OUR offer ("catalogue and margin details"), so
    # price/margin and starter-pack are read from the prospect's own words only.
    text_all = _clean(" ".join((summary, htext, utext)))
    text_user = _clean(utext)
    if connected and not silent:
        for k, rx in DRIVER_RX.items():
            src = text_user if k in USER_WORDS_ONLY else text_all
            if rx.search(src):
                drivers.add(k)
    # "not use instant coffee but open to exploring" is a positive, not an objection
    if positive:
        drivers.discard("no_instant_coffee_use")

    cat = norm((lead or {}).get("searched_category") or (lead or {}).get("division")
               or (lead or {}).get("segment") or d.get("business_type")) or "unknown"
    if cat in ("needs_reclassification",):
        cat = norm(d.get("business_type")) or "unknown"
    return {
        "placed": True, "dispatch_failed": False, "id": d.get("id"), "lead_id": d.get("lead_id"),
        "uid": d.get("lead_id"), "day_ist": t_ist.date().isoformat() if t_ist else None,
        "hour_ist": t_ist.hour if t_ist else None, "bucket": time_bucket(t_ist),
        "category": cat, "city": norm((lead or {}).get("city") or d.get("city")) or "unknown",
        "ring": ring_label((lead or {}).get("distance_from_origin")),
        "outcome": outcome, "raw_outcome": raw or None, "language": d.get("language") or "unrecorded",
        "connected": int(connected), "duration": dur, "user_turns": ut,
        "conversation": int(connected and (ut or 0) >= 2),
        "early_hangup": int(bool(early_35)), "under_15s": int(bool(under_15)), "silent": int(bool(silent)),
        "hung_up": int(hung), "positive": int(positive), "negative": int(negative),
        "no_answer": int(outcome in ("NO_ANSWER", "RING_TIMEOUT")), "busy": int(outcome == "BUSY"),
        "voicemail": int(outcome == "VOICEMAIL"),
        "callback": int(outcome in CALLBACK_OUT or raw in CALLBACK_OUT),
        "whatsapp_opt_in": int(raw == "WHATSAPP_OPT_IN" or outcome == "WHATSAPP_OPT_IN"),
        "drivers": sorted(drivers),
    }


# ------------------------------------------------------------------ aggregation
def _r(x: int, n: int) -> float | None:
    return round(x / n, 4) if n else None


def summarise(calls: list[dict]) -> dict:
    placed = [c for c in calls if c.get("placed")]
    n = len(placed)
    conn_n = sum(c["connected"] for c in placed)
    s = {
        "placed": n, "dispatch_failed": sum(1 for c in calls if c.get("dispatch_failed")),
        "distinct_leads": len({c["uid"] for c in placed}),
        "connected": conn_n, "connect_rate": _r(conn_n, n),
        "conversations_2plus_turns": sum(c["conversation"] for c in placed),
        "early_hangups_lt35s": sum(c["early_hangup"] for c in placed),
        "early_hangup_rate_of_connected": _r(sum(c["early_hangup"] for c in placed), conn_n),
        "under_15s": sum(c["under_15s"] for c in placed),
        "silent_answers": sum(c["silent"] for c in placed),
        "silent_answer_rate_of_connected": _r(sum(c["silent"] for c in placed), conn_n),
        "no_answer": sum(c["no_answer"] for c in placed), "busy": sum(c["busy"] for c in placed),
        "voicemail": sum(c["voicemail"] for c in placed),
        "positive": sum(c["positive"] for c in placed), "positive_rate": _r(sum(c["positive"] for c in placed), n),
        "positive_rate_of_connected": _r(sum(c["positive"] for c in placed), conn_n),
        "whatsapp_opt_in": sum(c["whatsapp_opt_in"] for c in placed),
        "callbacks": sum(c["callback"] for c in placed),
        "negative": sum(c["negative"] for c in placed),
        "outcomes": dict(Counter(c["outcome"] for c in placed).most_common()),
    }
    return s


def breakdown(calls: list[dict], dim: str) -> dict[str, dict]:
    g: dict[str, list] = defaultdict(list)
    for c in calls:
        if c.get("placed"):
            g[str(c.get(dim) or "unknown")].append(c)
    keep = ("placed", "distinct_leads", "connected", "connect_rate", "conversations_2plus_turns",
            "early_hangup_rate_of_connected", "silent_answers", "positive", "positive_rate", "callbacks")
    return {k: {kk: summarise(v)[kk] for kk in keep} for k, v in sorted(g.items())}


def drivers_count(calls: list[dict]) -> dict[str, dict]:
    cnt: Counter = Counter()
    by_bucket: dict[str, Counter] = defaultdict(Counter)
    for c in calls:
        if not c.get("placed"):
            continue
        for k in c["drivers"]:
            cnt[k] += 1
            by_bucket[k][c["bucket"]] += 1
    return {k: {"count": n, "label": DRIVER_LABEL.get(k, k), "by_bucket": dict(by_bucket[k])}
            for k, n in cnt.most_common()}


def _smoothed(x: int, n: int, base: float) -> float:
    k = max(PRIOR_K, 3.0 / base) if base > 0 else PRIOR_K
    return (x + k * base) / (n + k)


def bounded_weights(calls: list[dict], dim: str) -> dict[str, dict]:
    """Connect-led, min-sample guarded weight per segment (1.0 neutral, clamped 0.5-1.5)."""
    placed = [c for c in calls if c.get("placed")]
    n_all = len(placed)
    if not n_all:
        return {}
    b_conn = sum(c["connected"] for c in placed) / n_all
    b_conv = sum(c["conversation"] for c in placed) / n_all
    b_pos = sum(c["positive"] for c in placed) / n_all
    b_early = sum(c["early_hangup"] for c in placed) / n_all
    g: dict[str, list] = defaultdict(list)
    for c in placed:
        g[str(c.get(dim) or "unknown")].append(c)
    out = {}
    for k, rows in sorted(g.items()):
        n = len(rows)
        distinct = len({r["uid"] for r in rows})
        x_conn = sum(r["connected"] for r in rows); x_conv = sum(r["conversation"] for r in rows)
        x_pos = sum(r["positive"] for r in rows); x_early = sum(r["early_hangup"] for r in rows)
        if n < MIN_SAMPLE:
            w, why = 1.0, f"neutral: {n} < {MIN_SAMPLE} calls"
        elif distinct < MIN_DISTINCT:
            w, why = 1.0, f"neutral: only {distinct} distinct leads"
        else:
            lift = lambda x, b: (_smoothed(x, n, b) / b) if b > 0 else 1.0  # noqa: E731
            raw = (1.0 + 0.45 * (lift(x_conn, b_conn) - 1.0) + 0.30 * (lift(x_conv, b_conv) - 1.0)
                   + 0.25 * (lift(x_pos, b_pos) - 1.0) - 0.5 * (_smoothed(x_early, n, b_early) - b_early))
            w = clamp(raw)
            why = "learned"
            if abs(w - 1.0) < DEADBAND:
                w, why = 1.0, "neutral: within deadband"
        out[k] = {"weight": w, "n": n, "distinct_leads": distinct, "connected": x_conn,
                  "connect_rate": _r(x_conn, n), "conversations": x_conv, "positive": x_pos,
                  "early_hangups": x_early, "basis": why}
    return out


def build_hints(today: dict, base: dict, drv_today: dict, drv_base: dict, top_city: str | None,
                best_owner_bucket: str | None) -> tuple[list[dict], list[dict]]:
    """Up to MAX_HINTS gate-verified coaching hints (priority-ordered) + the dropped list."""
    cands: list[tuple[float, str, str, dict]] = []   # (score, key, text, evidence)

    def dc(k):
        return (drv_today.get(k) or {}).get("count", 0), (drv_base.get(k) or {}).get("count", 0)

    conn_t, conn_b = today.get("connected", 0), base.get("connected", 0)
    early_t = today.get("early_hangup_rate_of_connected") or 0.0
    early_b = base.get("early_hangup_rate_of_connected") or 0.0
    use_t = conn_t >= MIN_RATE_SAMPLE
    early_rate = early_t if use_t else (early_b if conn_b >= MIN_RATE_SAMPLE else 0.0)
    if early_rate > 0.30:
        city = (top_city or "local").title() if top_city and top_city != "unknown" else "local"
        cands.append((100 + early_rate * 100, "greeting_hook", HINT_TEMPLATES["greeting_hook"].format(city=city),
                      {"early_hangup_rate_of_connected": early_rate, "basis": "today" if use_t else "7-day"}))
    silent_rate = (today.get("silent_answer_rate_of_connected") or 0.0) if use_t else (base.get("silent_answer_rate_of_connected") or 0.0)
    if silent_rate > 0.20:
        cands.append((90 + silent_rate * 100, "silent_pickup", HINT_TEMPLATES["silent_pickup"],
                      {"silent_answer_rate_of_connected": silent_rate}))
    for k, tpl in (("already_has_supplier", "already_has_supplier"), ("uses_beans_not_instant", "uses_beans_not_instant"),
                   ("price_margin", "price_margin"), ("no_instant_coffee_use", "no_instant_coffee_use"),
                   ("language_mismatch", "language_mismatch"), ("starter_pack_request", "starter_pack_request")):
        t, b = dc(k)
        if t >= 2 or b >= 3:
            cands.append((50 + 5 * t + b, tpl, HINT_TEMPLATES[tpl], {"today": t, "7_day": b}))
    t, b = dc("owner_unavailable_call_later")
    if t >= 2 or b >= 3:
        if best_owner_bucket:
            txt = HINT_TEMPLATES["owner_unavailable_call_later"].format(bucket=BUCKET_LABEL.get(best_owner_bucket, best_owner_bucket))
            key = "owner_unavailable_call_later"
        else:
            txt, key = HINT_TEMPLATES["owner_unavailable_plain"], "owner_unavailable_plain"
        cands.append((50 + 5 * t + b, key, txt, {"today": t, "7_day": b, "best_callback_bucket": best_owner_bucket}))
    t1, b1 = dc("discovery_dropoff"); t2, b2 = dc("pitch_dropoff")
    if (t1 + t2) >= 3 or (b1 + b2) >= 5:
        cands.append((40 + 3 * (t1 + t2) + (b1 + b2) / 2, "midcall_dropoff", HINT_TEMPLATES["midcall_dropoff"],
                      {"today": t1 + t2, "7_day": b1 + b2}))
    cands.sort(key=lambda c: -c[0])
    hints, dropped = [], []
    for score, key, text, ev in cands:
        ok, why = hint_gate(text)
        if not ok:
            dropped.append({"key": key, "hint": text, "why": why})
            continue
        if len(hints) < MAX_HINTS:
            hints.append({"key": key, "hint": text, "evidence": ev, "gate": "passed wording_gate + call copy rules"})
    return hints, dropped


def build_call_audit(conn, day: date, baseline_days: int = BASELINE_DAYS,
                     now_ist: datetime | None = None) -> tuple[dict, dict]:
    """(call_audit, cold_call_adaptation) for the IST day. Read-only. Never raises on missing tables."""
    d_since, d_until = _day_bounds_utc(day)
    b_since, _ = _day_bounds_utc(day - timedelta(days=baseline_days - 1))
    calls = collect_calls(conn, b_since, d_until)
    dstr = day.isoformat()
    today = [c for c in calls if c.get("day_ist") == dstr]
    s_today, s_base = summarise(today), summarise(calls)
    drv_today, drv_base = drivers_count(today), drivers_count(calls)

    tb_w = bounded_weights([c for c in calls if c.get("placed") and c["bucket"] != "outside_window"], "bucket")
    cat_w = bounded_weights(calls, "category")
    cat_bucket: dict[str, dict] = {}
    for cat in {c["category"] for c in calls if c.get("placed")}:
        sec = bounded_weights([c for c in calls if c.get("placed") and c["category"] == cat
                               and c["bucket"] != "outside_window"], "bucket")
        sec = {k: v for k, v in sec.items() if v["weight"] != 1.0}
        if sec:
            cat_bucket[cat] = sec
    # where did owner-unavailable / callbacks get resolved best: the bucket with the
    # most positive outcomes among callback-type calls over 7 days (min 2)
    cb_pos = Counter(c["bucket"] for c in calls if c.get("placed") and c["positive"] and c["bucket"] != "outside_window")
    best_bucket = cb_pos.most_common(1)[0][0] if cb_pos and cb_pos.most_common(1)[0][1] >= 2 else None
    top_city = Counter(c["city"] for c in today if c.get("placed")).most_common(1)
    top_city = top_city[0][0] if top_city else None
    hints, dropped = build_hints(s_today, s_base, drv_today, drv_base, top_city, best_bucket)

    gen = (now_ist or datetime.now(IST))
    gen = gen if gen.tzinfo else gen.replace(tzinfo=IST)
    audit = {
        "date": dstr, "baseline_days": baseline_days,
        "baseline_from": (day - timedelta(days=baseline_days - 1)).isoformat(),
        "today": s_today, "baseline_7d": s_base,
        "today_by_time_bucket": breakdown(today, "bucket"),
        "today_by_category": breakdown(today, "category"),
        "today_by_city": breakdown(today, "city"),
        "today_by_ring": breakdown(today, "ring"),
        "baseline_by_time_bucket": breakdown(calls, "bucket"),
        "objections_dropoffs_today": drv_today,
        "objections_dropoffs_7d": drv_base,
        "sources": ["call_results", "call_history (user turns + summary)", "b2b_leads", "recordings (audio.ogg on disk)"],
    }
    try:
        audit["recording_audit"] = build_recording_audit(conn, day)
    except Exception as e:  # noqa: BLE001 - never breaks the audit
        audit["recording_audit"] = {"enabled": True, "date": dstr, "error": f"failed ({e.__class__.__name__})"}
    adaptation = {
        "schema": SCHEMA,
        "generated_at_ist": gen.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "learned_from_date": dstr,
        "kill_switch": "AI_CALL_DAILY_AUDIT_ADAPT=0 (or LEARNING_ADAPTATION=0)",
        "max_age_hours": 48,
        "weight_bounds": [WEIGHT_MIN, WEIGHT_MAX], "min_sample": MIN_SAMPLE, "min_distinct_leads": MIN_DISTINCT,
        "time_bucket_weights": tb_w,
        "category_connect_weights": cat_w,
        "category_bucket_weights": cat_bucket,
        "best_positive_bucket_7d": best_bucket,
        "next_day_call_hints": hints,
        "dropped_hints": dropped,
        "applies_to": ("cold-call brief: DAILY CALL AUDIT COACHING section (advisory); cold ordering: tie-break "
                       "only inside ring > category-day > fresh/retry > new-small (callbacks and warm follow-ups first)"),
        "never_changes": ("consent line, Vrini persona, Kavya voice, LANG_MIRROR=1, 2 dials/lead/day, 180-min cold "
                          "gap, 6-attempt TOD retry cap, DNC, suppression, AI_CALL_WARM_ONLY, dial window, prices"),
    }
    return audit, adaptation


# ------------------------------------------------------------------ recordings audit (3 Dec 2026, Hiten t392u)
# "make sure audit includes recordings": inspect the real audio.ogg files on disk for the IST day.
# Read-only. Kill switch AI_CALL_AUDIT_RECORDINGS=0 (default on). Never touches calls, gates or files.
import os
import shutil
import subprocess

RECORDINGS_ROOT_DEFAULT = "/opt/purity-revenue-os/recordings"
REC_TINY_BYTES = 5 * 1024
REC_SILENT_DB = -60.0            # channel RMS at/below this = flat silent
REC_PROBE_TIMEOUT = 8
REC_MIN_DUR_FOR_MISMATCH = 15.0  # only judge duration mismatch on calls this long
REC_MISMATCH_ABS = 12.0          # seconds
REC_MISMATCH_RATIO = 0.5
REC_MAX_FLAGGED = 25
_RMS_RE = re.compile(r"Channel:\s*(\d+).*?RMS level dB:\s*(-?inf|-?[\d.]+)", re.S)


def recordings_enabled() -> bool:
    return (os.getenv("AI_CALL_AUDIT_RECORDINGS", "1") or "1").strip().lower() not in ("0", "false", "off", "no")


def _probe(path: str) -> dict:
    """ffprobe + one astats pass. Returns {ok, duration, channels, rms:[dB,...], error}. Timeout-guarded."""
    out = {"ok": False, "duration": None, "channels": None, "rms": [], "error": None}
    ffprobe, ffmpeg = shutil.which("ffprobe"), shutil.which("ffmpeg")
    if not ffprobe:
        out["error"] = "ffprobe_unavailable"
        return out
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "stream=channels:format=duration",
                            "-of", "json", path], capture_output=True, text=True, timeout=REC_PROBE_TIMEOUT)
        if r.returncode != 0:
            out["error"] = "ffprobe_error"
            return out
        j = json.loads(r.stdout or "{}")
        out["duration"] = float((j.get("format") or {}).get("duration"))
        st = (j.get("streams") or [{}])[0]
        out["channels"] = int(st.get("channels") or 0) or None
        out["ok"] = True
    except (subprocess.TimeoutExpired, ValueError, TypeError, OSError, json.JSONDecodeError):
        out["error"] = "ffprobe_error"
        return out
    if ffmpeg:
        try:
            r = subprocess.run([ffmpeg, "-nostdin", "-nostats", "-v", "info", "-i", path, "-af", "astats=metadata=0",
                                "-f", "null", "-"], capture_output=True, text=True, timeout=REC_PROBE_TIMEOUT)
            body = r.stderr.split("Overall")[0]
            for _ch, v in _RMS_RE.findall(body):
                out["rms"].append(-120.0 if "inf" in v else float(v))
        except (subprocess.TimeoutExpired, ValueError, OSError):
            out["rms"] = []
    return out


def _rec_day_calls(conn, day: date) -> list[dict]:
    cols = _cols(conn, "call_results")
    if not cols or "call_id" not in cols:
        return []
    want = [c for c in ("id", "call_id", "lead_id", "connected", "duration_seconds", "recording_path", "started_at", "ended_at", "status")
            if c in cols]
    since, until = _day_bounds_utc(day)
    rows = conn.execute(
        f"SELECT {', '.join(want)} FROM call_results WHERE COALESCE(started_at, created_at) >= ? AND COALESCE(started_at, created_at) < ?",
        (since.strftime("%Y-%m-%d %H:%M:%S"), until.strftime("%Y-%m-%d %H:%M:%S"))).fetchall()
    calls = [dict(zip(want, r)) for r in rows]
    names: dict[int, str] = {}
    lcols = _cols(conn, "b2b_leads")
    ids = sorted({int(c["lead_id"]) for c in calls if c.get("lead_id") is not None})
    if ids and "company" in lcols:
        for i in range(0, len(ids), 500):
            ch = ids[i:i + 500]
            for lid, name in conn.execute(f"SELECT id, company FROM b2b_leads WHERE id IN ({','.join('?' * len(ch))})", ch):
                names[int(lid)] = name or ""
    for c in calls:
        c["lead_name"] = names.get(int(c["lead_id"])) if c.get("lead_id") is not None else None
    _attach_hangup_duration(conn, calls)
    return calls


def _pdt(v):
    from datetime import datetime as _dt
    try:
        return _dt.fromisoformat(str(v).strip().replace("Z", "").replace("T", " "))
    except (ValueError, TypeError):
        return None


def _attach_hangup_duration(conn, calls: list[dict]) -> None:
    """3 Dec 2026 (ended-at-fix): set c['hangup_duration'] = call_history.duration (talk time written at
    hangup) for the history row of the same attempt (call_date between started_at and ended_at+120s).
    Missing table/columns/row -> key stays None and callers fall back to call_results.duration_seconds."""
    for c in calls:
        c["hangup_duration"] = None
    try:
        hcols = _cols(conn, "call_history")
        if not {"lead_id", "call_date", "duration"} <= set(hcols or []):
            return
        ids = sorted({int(c["lead_id"]) for c in calls if c.get("lead_id") is not None})
        by_lead: dict[int, list] = {}
        for i in range(0, len(ids), 500):
            ch = ids[i:i + 500]
            for lid, cd, du in conn.execute(
                    f"SELECT lead_id, call_date, duration FROM call_history WHERE duration IS NOT NULL AND duration > 0 "
                    f"AND lead_id IN ({','.join('?' * len(ch))})", ch):
                d = _pdt(cd)
                if d is not None:
                    by_lead.setdefault(int(lid), []).append((d, float(du)))
        from datetime import timedelta as _td
        for c in calls:
            st = _pdt(c.get("started_at"))
            if st is None or c.get("lead_id") is None:
                continue
            en = _pdt(c.get("ended_at")) or st
            lo, hi = st - _td(seconds=5), en + _td(seconds=120)
            cand = [(d, du) for d, du in by_lead.get(int(c["lead_id"]), []) if lo <= d <= hi]
            if cand:
                c["hangup_duration"] = max(cand, key=lambda x: x[0])[1]
    except Exception:  # noqa: BLE001 - audit must never raise
        for c in calls:
            c.setdefault("hangup_duration", None)


def build_recording_audit(conn, day: date, recordings_root: str | None = None, probe=None) -> dict:
    """Audit the day's call recordings on disk against call_results. Read-only; never raises."""
    dstr = day.isoformat()
    if not recordings_enabled():
        return {"enabled": False, "date": dstr, "note": "disabled by AI_CALL_AUDIT_RECORDINGS=0"}
    probe = probe or _probe
    root = recordings_root or os.getenv("AI_CALL_RECORDINGS_DIR") or RECORDINGS_ROOT_DEFAULT
    ddir = os.path.join(root, dstr)
    try:
        calls = _rec_day_calls(conn, day)
    except Exception as e:  # noqa: BLE001
        return {"enabled": True, "date": dstr, "error": f"db_unreadable ({e.__class__.__name__})"}
    flagged: list[dict] = []
    seen_refs: set[str] = set()
    answered = found = 0
    total_bytes = 0
    ffprobe_ok = bool(shutil.which("ffprobe")) or probe is not _probe

    def flag(ref, name, issue, path, size, dur):
        flagged.append({"call_ref": ref, "lead_name": name, "issue": issue, "path": path,
                        "size_kb": round(size / 1024, 1) if size is not None else None,
                        "duration_sec": round(dur, 1) if dur is not None else None})

    for c in calls:
        ref = c.get("call_id")
        if not ref:
            continue
        seen_refs.add(ref)
        is_ans = bool(c.get("connected"))
        path = os.path.join(ddir, ref, "audio.ogg")
        if not os.path.isfile(path) and c.get("recording_path") and os.path.isfile(c["recording_path"]):
            path = c["recording_path"]
        exists = os.path.isfile(path)
        if is_ans:
            answered += 1
        if not exists:
            if is_ans:
                flag(ref, c.get("lead_name"), "missing_recording_on_answered_call", path, None, c.get("duration_seconds"))
            continue
        found += 1
        size = os.path.getsize(path)
        total_bytes += size
        if size < REC_TINY_BYTES:
            flag(ref, c.get("lead_name"), "tiny_recording_lt5kb", path, size, None)
            continue
        if not ffprobe_ok:
            continue
        pr = probe(path)
        if not pr.get("ok"):
            flag(ref, c.get("lead_name"), "unreadable_or_corrupt_ogg", path, size, None)
            continue
        dur = pr.get("duration")
        rms = pr.get("rms") or []
        ch = pr.get("channels")
        if ch is not None and ch < 2:
            flag(ref, c.get("lead_name"), "not_stereo_channels_%s" % ch, path, size, dur)
        if rms:
            quiet = [i for i, v in enumerate(rms) if v <= REC_SILENT_DB]
            if len(quiet) == len(rms):
                flag(ref, c.get("lead_name"), "dead_air_all_channels_silent", path, size, dur)
            else:
                for i in quiet:  # ch1 = lead (callee), ch2 = agent (RecorderIO order; agent track is the louder one)
                    flag(ref, c.get("lead_name"), "agent_channel_silent" if i == 1 else "lead_channel_silent", path, size, dur)
        # ended-at-fix: prefer call_history.duration (talk time at hangup); fall back to call_results.duration_seconds.
        # Flag only if the audio disagrees with every reference we have (a mid-call-outcome history row can be short).
        hd = c.get("hangup_duration")
        cd_raw = c.get("duration_seconds")
        refs_ = [x for x in (hd, cd_raw) if x]
        cd = hd if hd else cd_raw

        def _mismatch(ref_d):
            return (ref_d >= REC_MIN_DUR_FOR_MISMATCH and abs(ref_d - dur) > REC_MISMATCH_ABS
                    and (dur < ref_d * REC_MISMATCH_RATIO or dur > ref_d * 1.5))
        if is_ans and cd and dur is not None and all(_mismatch(x) for x in refs_):
            flag(ref, c.get("lead_name"), f"audio_vs_call_duration_mismatch (audio {dur:.0f}s vs call {cd:.0f}s)", path, size, dur)
    # orphans: .ogg on disk with no call row for that call_ref
    orphans = 0
    try:
        for ref in sorted(os.listdir(ddir)):
            f = os.path.join(ddir, ref, "audio.ogg")
            if ref not in seen_refs and os.path.isfile(f):
                orphans += 1
                flag(ref, None, "orphan_recording_no_call_row", f, os.path.getsize(f), None)
    except OSError:
        pass
    n_issue_calls = len({f["call_ref"] for f in flagged})
    return {
        "enabled": True, "date": dstr, "recordings_dir": ddir,
        "answered_calls": answered, "calls_total": len([c for c in calls if c.get("call_id")]),
        "recordings_found": found,
        "answered_with_recording": answered - sum(1 for f in flagged if f["issue"] == "missing_recording_on_answered_call"),
        "coverage_pct": round(100.0 * (answered - sum(1 for f in flagged if f["issue"] == "missing_recording_on_answered_call")) / answered, 1) if answered else None,
        "total_mb": round(total_bytes / 1048576, 2),
        "orphans": orphans,
        "issues_count": len(flagged), "calls_with_issues": n_issue_calls,
        "flagged_calls": flagged[:REC_MAX_FLAGGED],
        "tools": {"ffprobe": bool(shutil.which("ffprobe")), "ffmpeg": bool(shutil.which("ffmpeg"))},
        "channel_map": "ch1=lead, ch2=agent (stereo 48 kHz Opus)",
        "kill_switch": "AI_CALL_AUDIT_RECORDINGS=0",
    }


def render_recording_markdown(ra: dict | None) -> list[str]:
    if not ra:
        return []
    L = ["", "### Call Recordings Audit"]
    if not ra.get("enabled", True):
        return L + ["- Disabled (AI_CALL_AUDIT_RECORDINGS=0)"]
    if ra.get("error"):
        return L + [f"- Recording audit unavailable: {ra['error']}"]
    cov = ra.get("coverage_pct")
    L.append(f"- Answered calls {ra['answered_calls']}; recordings on disk {ra['recordings_found']} "
             f"({ra['total_mb']} MB); answered-call coverage {cov if cov is not None else 'n/a'}%; "
             f"orphans {ra['orphans']}; issues {ra['issues_count']} across {ra['calls_with_issues']} call(s)")
    if not ra.get("tools", {}).get("ffprobe"):
        L.append("- ffprobe missing: only file existence/size checked")
    for f in ra.get("flagged_calls", []):
        L.append(f"  - {f['call_ref']} ({f.get('lead_name') or 'no lead'}): {f['issue']}"
                 f" [{f.get('size_kb')} KB, {f.get('duration_sec')} s] {f['path']}")
    if not ra.get("flagged_calls"):
        L.append("- No recording issues: every answered call has a readable, non-silent stereo recording")
    return L


def iter_weights(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "weight" and not isinstance(v, (dict, list)):
                yield path, v
            else:
                yield from iter_weights(v, f"{path}.{k}")


def render_markdown(audit: dict | None, ad: dict | None) -> list[str]:
    if not audit or not ad:
        return ["", "## End-of-Day Call Audit (Learned Today -> Changing Tomorrow)", "- call audit unavailable today"]
    t, b = audit.get("today", {}), audit.get("baseline_7d", {})
    pct = lambda v: "n/a" if v is None else f"{round(v * 100)}%"  # noqa: E731
    L = ["", "## End-of-Day Call Audit (Learned Today -> Changing Tomorrow)",
         f"### Learned today ({audit.get('date')}, all AI calls, IST)",
         f"- Placed {t.get('placed', 0)} to {t.get('distinct_leads', 0)} leads (+{t.get('dispatch_failed', 0)} dispatch failures, not placed); "
         f"answered {t.get('connected', 0)} ({pct(t.get('connect_rate'))}); conversations 2+ turns {t.get('conversations_2plus_turns', 0)}",
         f"- Early hang-ups (<35s / in the greeting) {t.get('early_hangups_lt35s', 0)} = {pct(t.get('early_hangup_rate_of_connected'))} of answered; "
         f"silent pick-ups {t.get('silent_answers', 0)} ({pct(t.get('silent_answer_rate_of_connected'))}); under 15s {t.get('under_15s', 0)}",
         f"- Not answered {t.get('no_answer', 0)}, busy {t.get('busy', 0)}, voicemail {t.get('voicemail', 0)}",
         f"- Positive {t.get('positive', 0)} (WhatsApp opt-in {t.get('whatsapp_opt_in', 0)}, callbacks {t.get('callbacks', 0)}); negative {t.get('negative', 0)}",
         f"- 7-day baseline ({audit.get('baseline_from')}..{audit.get('date')}): placed {b.get('placed', 0)}, answered {pct(b.get('connect_rate'))}, "
         f"early hang-up {pct(b.get('early_hangup_rate_of_connected'))} of answered, positive {pct(b.get('positive_rate'))}"]
    tb = audit.get("today_by_time_bucket", {})
    if tb:
        L.append("- By time of day: " + "; ".join(f"{k} {v['placed']} placed, answered {pct(v['connect_rate'])}, positive {v['positive']}"
                                                  for k, v in tb.items()))
    cb = audit.get("today_by_category", {})
    if cb:
        L.append("- By category: " + "; ".join(f"{k} {v['placed']} (answered {pct(v['connect_rate'])}, positive {v['positive']})" for k, v in cb.items()))
    for lab, key in (("By city", "today_by_city"), ("By ring", "today_by_ring")):
        sec = audit.get(key, {})
        if sec:
            L.append(f"- {lab}: " + "; ".join(f"{k} {v['placed']} (answered {pct(v['connect_rate'])})" for k, v in sec.items()))
    dv = audit.get("objections_dropoffs_today", {})
    L.append("- Objections / drop-offs today: " + ("; ".join(f"{v['label']} x{v['count']}" for v in dv.values()) or "none detected"))
    L += render_recording_markdown(audit.get("recording_audit"))
    L += ["### Changing tomorrow (cold calls)"]
    hints = ad.get("next_day_call_hints", [])
    if hints:
        L += [f"- Coaching hint {i}: {h['hint']}" for i, h in enumerate(hints, 1)]
    else:
        L.append("- No coaching hint reached its evidence threshold - brief unchanged")
    if ad.get("dropped_hints"):
        L.append("- Dropped by the copy/wording gate: " + "; ".join(f"{d['key']} ({d['why']})" for d in ad["dropped_hints"]))
    fw = lambda sec: "; ".join(f"{k} {v['weight']}x (n={v['n']}, answered {pct(v.get('connect_rate'))})" for k, v in sec.items()) or "none yet"  # noqa: E731
    L.append(f"- Time-bucket weights: {fw(ad.get('time_bucket_weights', {}))}")
    L.append(f"- Category connect weights: {fw(ad.get('category_connect_weights', {}))}")
    if ad.get("category_bucket_weights"):
        L.append("- Category x time-bucket (learned only): " + "; ".join(
            f"{c}: " + ", ".join(f"{k} {v['weight']}x" for k, v in sec.items()) for c, sec in ad["category_bucket_weights"].items()))
    L.append("- Applied as: advisory brief section + tie-break inside ring > category-day > fresh/retry > new-small; "
             "callbacks and warm follow-ups still dial first. Kill switch AI_CALL_DAILY_AUDIT_ADAPT=0.")
    return L
