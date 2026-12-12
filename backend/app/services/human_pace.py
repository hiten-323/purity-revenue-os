"""Human-like pacing for automatic outreach (Hiten's no-spam rule, 25 Oct 2026).

Env-gated, conservative defaults. Non-blocking: callers ask may_send_email()
/ may_dial(); if False they skip (lead stays queued for a later cycle).
Business-hours gating stays where it already is (email_sender / calling gates).

  HUMAN_PACE_ENABLED          1   master switch (0 = old behaviour)
  EMAIL_GAP_MIN_SECONDS     180   random gap between automatic emails
  EMAIL_GAP_MAX_SECONDS     720
  EMAIL_HOURLY_CAP_MIN        4   per-clock-hour cap, randomised in [min,max]
  EMAIL_HOURLY_CAP_MAX        6
  AI_CALL_GAP_MIN_SECONDS   180   random gap between AI dial attempts
  AI_CALL_GAP_MAX_SECONDS   480
"""
from __future__ import annotations

import os
import random
import threading
import time
from datetime import datetime, timedelta, timezone, date

IST = timezone(timedelta(hours=5, minutes=30))
_lock = threading.Lock()
_state = {
    "email_last": None, "email_gap": 0.0,
    "email_hour": None, "email_hour_count": 0, "email_hour_cap": None,
    "call_next_at": 0.0,
}


def _on(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)) or default)
    except ValueError:
        return float(default)


def enabled() -> bool:
    return _on("HUMAN_PACE_ENABLED", "1")


def _rand(lo_name, lo, hi_name, hi) -> float:
    a, b = _num(lo_name, lo), _num(hi_name, hi)
    if b < a:
        a, b = b, a
    return random.uniform(a, b)


def may_send_email(now: float | None = None) -> tuple[bool, str]:
    if not enabled():
        return True, "human_pace off"
    now = time.time() if now is None else now
    hour = datetime.fromtimestamp(now, IST).strftime("%Y%m%d%H")
    with _lock:
        if _state["email_hour"] != hour:
            lo = int(_num("EMAIL_HOURLY_CAP_MIN", 4)); hi = int(_num("EMAIL_HOURLY_CAP_MAX", 6))
            _state.update(email_hour=hour, email_hour_count=0,
                          email_hour_cap=random.randint(min(lo, hi), max(lo, hi)))
        if _state["email_hour_count"] >= _state["email_hour_cap"]:
            return False, f"HELD: human_pace hourly cap {_state['email_hour_cap']} reached"
        last, gap = _state["email_last"], _state["email_gap"]
        # 14 Nov 2026: the gap survives restarts. The last send time and its drawn
        # gap are persisted (and today's last SENT row in the DB is a floor), so a
        # pm2 restart can no longer reset the 3-12 min gap (11:52 -> 11:53 IST, 76 s).
        p_last, p_gap = _persisted_last()
        if p_last is not None and (last is None or p_last > last):
            last, gap = p_last, p_gap
        if last is not None and now - last < gap:
            return False, f"HELD: human_pace gap {int(gap - (now - last))}s left"
    return True, "ok"


def record_email_sent(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        _state["email_last"] = now
        _state["email_hour_count"] += 1
        _state["email_gap"] = _rand("EMAIL_GAP_MIN_SECONDS", 180, "EMAIL_GAP_MAX_SECONDS", 720)
        _save_pace_state(now, _state["email_gap"])


# ── Persisted gap state (14 Nov 2026) ──
#   EMAIL_PACE_STATE_FILE  /opt/purity-revenue-os/email_pace_state.json
LIVE_PACE_FILE = "/opt/purity-revenue-os/email_pace_state.json"


def _pace_file() -> str:
    """Live file in production; under pytest only when a test sets EMAIL_PACE_STATE_FILE
    (so tests never share or touch the live gap state)."""
    path = os.getenv("EMAIL_PACE_STATE_FILE") or ("" if _test_mode() else LIVE_PACE_FILE)
    if path and _test_mode() and os.path.realpath(path) == os.path.realpath(LIVE_PACE_FILE):
        return ""
    return path


def _save_pace_state(last: float, gap: float) -> None:
    if not _pace_file():
        return
    try:
        import json as _j
        tmp = _pace_file() + ".tmp"
        with open(tmp, "w") as fh:
            _j.dump({"last": last, "gap": gap}, fh)
        os.replace(tmp, _pace_file())
    except Exception:
        pass


def db_last_sent_ts() -> float | None:
    """Epoch seconds of the newest SENT email_drafts row (sent_at stored UTC), or None."""
    path = os.getenv("EMAIL_DAILY_DB_FILE") or ("" if _under_pytest() else LIVE_DB_FILE)
    if not path or not os.path.exists(path):
        return None
    try:
        import sqlite3 as _sq
        con = _sq.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("SELECT MAX(sent_at) FROM email_drafts WHERE status='SENT' "
                              "AND sent_at IS NOT NULL").fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            return None
        s = str(row[0]).replace("T", " ")[:19]
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        return None


def _persisted_last() -> tuple[float | None, float]:
    """(last send epoch, gap seconds) from the state file and the DB, whichever is newer.
    A DB-only last send (no state file entry) gets a fresh random gap, drawn once and saved."""
    f_last, f_gap = None, 0.0
    if not _pace_file() and not os.getenv("EMAIL_DAILY_DB_FILE") and _under_pytest():
        return None, 0.0
    try:
        import json as _j
        d = _j.load(open(_pace_file()))
        f_last, f_gap = float(d["last"]), float(d["gap"])
    except Exception:
        pass
    d_last = db_last_sent_ts()
    if d_last is not None and (f_last is None or d_last > f_last + 5):
        g = _rand("EMAIL_GAP_MIN_SECONDS", 180, "EMAIL_GAP_MAX_SECONDS", 720)
        _save_pace_state(d_last, g)
        return d_last, g
    return f_last, f_gap


def may_dial(now: float | None = None) -> bool:
    if not enabled():
        return True
    now = time.monotonic() if now is None else now
    with _lock:
        return now >= _state["call_next_at"]


def record_dial_attempt(dialed: bool, now: float | None = None) -> None:
    """After a cycle that dialed, wait a fresh random gap before the next one."""
    if not dialed:
        return
    now = time.monotonic() if now is None else now
    with _lock:
        _state["call_next_at"] = now + _rand("AI_CALL_GAP_MIN_SECONDS", 180, "AI_CALL_GAP_MAX_SECONDS", 480)


def call_tick_seconds(default_tick: int) -> float:
    """Random wake-up interval for the AI call tick loop (replaces fixed 120s)."""
    if not enabled():
        return float(default_tick)
    return _rand("AI_CALL_GAP_MIN_SECONDS", 180, "AI_CALL_GAP_MAX_SECONDS", 480)


# ── Daily cap (Hiten 26 Oct 2026: server gets 15/day of the shared 40 connect@ budget) ──
#   EMAIL_DAILY_CAP            15   prospect emails per IST day (hard max 15; 0/blank/>15 -> 15, 4 Nov)
#                                   (connect@ sends 40/day in total; box bots 25, this server 15)
#   EMAIL_DAILY_STATE_FILE     /opt/purity-revenue-os/email_daily_count.json (survives restarts)
import json as _json

LIVE_DAILY_FILE = "/opt/purity-revenue-os/email_daily_count.json"


def _under_pytest() -> bool:
    import sys as _sys
    return "pytest" in _sys.modules or bool(os.getenv("PYTEST_CURRENT_TEST"))


def _test_mode() -> bool:
    """30 Nov 2026 (Hiten "pause, fix, resume"): a test OR verification script must never write the
    live counter / pace / guard / sends files. 28 Nov 18:13-18:18 IST a non-pytest harness
    (/tmp/srv_t_sender.py, DATABASE_URL=/tmp/test_copy_ungated.db, SMTP faked) bumped
    email_daily_count.json to 3. Test mode = pytest, PURITY_TEST_MODE=1, or DATABASE_URL pointing
    at a sqlite file that is not the live DB. Production (DATABASE_URL unset or = live DB) is unchanged."""
    if _under_pytest() or (os.getenv("PURITY_TEST_MODE", "") or "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    url = (os.getenv("DATABASE_URL") or "").strip()
    if url.startswith("sqlite:///"):
        p = url[10:]
        if ":memory:" in p or not p:
            return True
        try:
            return os.path.realpath(p) != os.path.realpath(LIVE_DB_FILE)
        except Exception:
            return True
    return False


def _daily_file() -> str:
    path = os.getenv("EMAIL_DAILY_STATE_FILE", LIVE_DAILY_FILE)
    # 3 Nov 2026: test runs were bumping the LIVE counter (26 real sends read
    # as 30). Under pytest the live file is never used, even if a test forgot
    # to point EMAIL_DAILY_STATE_FILE at a temp path.
    if _test_mode() and os.path.realpath(path) == os.path.realpath(LIVE_DAILY_FILE):
        import tempfile as _tf
        path = os.path.join(_tf.gettempdir(), f"pytest_email_daily_count_{os.getpid()}.json")
    return path


# ── Email-only on/off switch (3 Nov 2026, Hiten "you judge" via B-B OUTREACH) ──
#   EMAIL_SENDING_ENABLED      1   0/off/false/no (or any unrecognised value) holds
#                                  every prospect email; calls and WhatsApp unaffected.
_EMAIL_ON = {"1", "true", "yes", "on"}


def email_sending_enabled() -> tuple[bool, str]:
    # Fail closed: a missing or blank flag is NOT permission to send.
    raw = os.getenv("EMAIL_SENDING_ENABLED", "0")
    if raw is not None and raw.strip().lower() in _EMAIL_ON:
        return True, "ok"
    shown = (raw or "").strip()[:12] or "unset"
    return False, f"email sending switched off (EMAIL_SENDING_ENABLED={shown})"

def _today(now=None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, IST).strftime("%Y-%m-%d")

# 4 Nov 2026 (Hiten "stop,fix all,resume"; audit found 26 sent on 24 Oct and
# 24 on 3 Nov against a cap of 15): the cap is HARD. It can never be switched off
# or raised above 15 by env, and the count is the larger of the JSON counter and
# today's (IST) SENT rows in email_drafts, so a lost/reset counter cannot let
# extra mail out.
# 14 Nov 2026 12:57 IST Hiten (via Vrini): "Yes, I raised it, set the cap to 30". ONE combined
# 30/day across the server and the box send gate (send_gate.py MAX_DAY=30); env can lower it, never raise it.
EMAIL_DAILY_HARD_MAX = 30
LIVE_DB_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "purity_beans.db")


def effective_daily_cap() -> int:
    try:
        cap = int(_num("EMAIL_DAILY_CAP", EMAIL_DAILY_HARD_MAX))
    except Exception:
        cap = EMAIL_DAILY_HARD_MAX
    if cap <= 0 or cap > EMAIL_DAILY_HARD_MAX:
        return EMAIL_DAILY_HARD_MAX
    return cap


def db_sent_today(now=None) -> int:
    """SENT email_drafts whose sent_at (stored UTC) falls on today's IST date."""
    path = os.getenv("EMAIL_DAILY_DB_FILE") or ("" if _under_pytest() else LIVE_DB_FILE)
    if not path or not os.path.exists(path):
        return 0
    try:
        import sqlite3 as _sq
        con = _sq.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT COUNT(*) FROM email_drafts WHERE status='SENT' AND sent_at IS NOT NULL "
                "AND substr(datetime(sent_at, '+330 minutes'), 1, 10) = ?", (_today(now),)).fetchone()
        finally:
            con.close()
        return int(row[0] or 0)
    except Exception:
        return 0


# 7 Dec 2026 (Hiten 2:35/2:53 PM IST): the daily 30 counts only NEW cold leads. Follow-ups (a lead that
# already had a SENT email before today), replies and internal/founder alerts do not use the cap.
# Kill switch: EMAIL_NEW_LEAD_CAP=0 restores the all-sends count.
def new_lead_cap_on() -> bool:
    return os.getenv("EMAIL_NEW_LEAD_CAP", "1").strip() != "0"


def sunday_new_lead_blocked(now=None) -> bool:
    """Sunday new-lead cap is 0 (follow-ups only)."""
    try:
        from app.services.business_hours import is_sunday, sunday_fu_enabled
        return is_sunday(now) and sunday_fu_enabled()
    except Exception:  # noqa: BLE001
        d = _ist_date(now)
        return d.weekday() == 6


def is_server_followup_email(email) -> bool:
    """True if this prospect email is a follow-up (already emailed, or Re:/Fw: subject)."""
    import re as _re
    if getattr(email, "follow_up_type", None) or getattr(email, "is_followup", None):
        return True
    if _re.match(r"(?i)(?:re|fw|fwd)\s*:", (getattr(email, "subject", "") or "").strip()):
        return True
    lead_id = getattr(email, "lead_id", None)
    if not lead_id:
        return False
    path = os.getenv("EMAIL_DAILY_DB_FILE") or ("" if _under_pytest() else LIVE_DB_FILE)
    if not path or not os.path.exists(path):
        return False
    try:
        import sqlite3 as _sq
        con = _sq.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT 1 FROM email_drafts WHERE lead_id = ? AND status='SENT' AND sent_at IS NOT NULL "
                "AND substr(datetime(sent_at, '+330 minutes'), 1, 10) < ? LIMIT 1",
                (int(lead_id), _today())).fetchone()
        finally:
            con.close()
        return bool(row)
    except Exception:
        return False


def db_new_leads_sent_today(now=None) -> int:
    """Distinct leads whose FIRST-ever SENT email_draft went out today (IST). Alerts are not drafts."""
    path = os.getenv("EMAIL_DAILY_DB_FILE") or ("" if _under_pytest() else LIVE_DB_FILE)
    if not path or not os.path.exists(path):
        return 0
    try:
        import sqlite3 as _sq
        con = _sq.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT COUNT(DISTINCT d.lead_id) FROM email_drafts d WHERE d.status='SENT' AND d.sent_at IS NOT NULL "
                "AND substr(datetime(d.sent_at, '+330 minutes'), 1, 10) = ? "
                "AND NOT EXISTS (SELECT 1 FROM email_drafts e WHERE e.lead_id = d.lead_id AND e.status='SENT' "
                "AND e.sent_at IS NOT NULL AND substr(datetime(e.sent_at, '+330 minutes'), 1, 10) < ?)",
                (_today(now), _today(now))).fetchone()
        finally:
            con.close()
        return int(row[0] or 0)
    except Exception:
        return 0


def _file_count(now=None) -> int:
    try:
        d = _json.load(open(_daily_file()))
        return int(d.get("count", 0)) if d.get("day") == _today(now) else 0
    except Exception:
        return 0


# 4 Nov 2026 (Hiten 15:23 IST, follow-up 2): ONE 15/day cap shared by the
# server and the box send gate (/workspace/crm/send_gate.py). The box appends
# each of its sends to BOX_LEDGER (scripts/email_cap_record_box.py over ssh) and
# reads server_daily_count() (scripts/email_cap_status.py) before every send.
LIVE_BOX_LEDGER = os.path.join(os.path.dirname(LIVE_DB_FILE), "data", "box_email_sends.jsonl")


def _box_ledger() -> str:
    p = os.getenv("EMAIL_BOX_LEDGER_FILE") or ("" if _test_mode() else LIVE_BOX_LEDGER)
    if p and _test_mode() and os.path.realpath(p) == os.path.realpath(LIVE_BOX_LEDGER):
        return ""
    return p


# ── 16 Nov 2026 9:13/9:14 PM IST, Hiten (via CRO): "Raise the cap to 30" and
# "update to twenty domestic and ten exports". ONE 30/day total across this server
# and the box send gate, split into two lanes inside the 30.
# 28 Nov 2026 2:02 PM IST (Hiten via Vrini; supersedes a 25/5 idea): from Sun 29 Nov 2026 IST,
# "export gets 30 on its day whereas domestic can have all 30 for itself." Export's day is Friday.
# Through Sat 28 Nov the old Domestic 20 / Export 10 still applies.
#   Friday:       Export 30, Domestic 0
#   Mon-Thu, Sat: Domestic 30, Export 0
# 28 Nov 2026 2:11 PM IST (Hiten via Vrini): a genuine reply is exempt from the lane-day pause
# and may go out on any sending day, but still counts toward the combined 30.
#   DOMESTIC = this server's auto-send + box bots HoReCa, B-B OUTREACH / B-B Conversion, Distributor Hunter
#              (+ Tech & Automation replies)
#   EXPORT   = box bots Export and Vrini (Hiten's Zoho, export)
# Check and count are atomic: every send first RESERVES a slot in the shared box
# ledger under an exclusive file lock (reserve_slot), the reservation counts until it
# is committed (sent) or released (send failed) or expires. Two callers can never
# both take the last slot. Box ledger line kinds (one JSON object per line):
#   {"id","day","ts","bot","rcpt_sha1"[,"lane"]}           committed box send (legacy format)
#   {"id","day","ts","bot","lane","reserved":1,"exp":<epoch>}  reservation
#   {"id","day","released":1}                                release of a reservation
# Pre-effective (through 28 Nov 2026) constants; after SPLIT_EFFECTIVE use lane_caps(now).
DOMESTIC_LANE_MAX = 20
EXPORT_LANE_MAX = 10
EXPORT_DAY = 4  # Friday (datetime.weekday()); category_rotation.md Fri = Export importers
SPLIT_EFFECTIVE = date(2026, 11, 29)  # IST calendar date
LANE_CAP_BEFORE = {"DOMESTIC": 20, "EXPORT": 10}
LANE_CAP_EXPORT_DAY = {"DOMESTIC": 0, "EXPORT": 30}
LANE_CAP_DOMESTIC_DAY = {"DOMESTIC": 30, "EXPORT": 0}
LANES = ("DOMESTIC", "EXPORT")
# normalised bot name (lowercase, letters/digits only) -> lane; same table as send_gate.py
BOT_LANES = {"server": "DOMESTIC", "horeca": "DOMESTIC", "bboutreach": "DOMESTIC",
             "distributorhunter": "DOMESTIC", "techautomation": "DOMESTIC", "retailchains": "DOMESTIC",
             "export": "EXPORT", "vrini": "EXPORT"}
BOX_RESERVE_TTL_S = 17 * 60        # box check is valid 15 min; +2 min slack
SERVER_RESERVE_TTL_S = 10 * 60     # one SMTP send never takes this long


def _nb(b) -> str:
    import re as _re
    return _re.sub(r"[^a-z0-9]", "", str(b or "").lower())


def bot_lane(bot) -> str | None:
    return BOT_LANES.get(_nb(bot))


def _ist_date(now=None):
    """IST calendar date of now (unix timestamp, datetime, or date; default now)."""
    if now is None:
        return datetime.now(IST).date()
    if isinstance(now, datetime):
        return (now if now.tzinfo else now.replace(tzinfo=IST)).astimezone(IST).date()
    if isinstance(now, date):
        return now
    return datetime.fromtimestamp(float(now), IST).date()


def lane_caps(now=None) -> dict:
    """Lane caps in force on the IST date of now. 20/10 through 28 Nov 2026;
    from 29 Nov, Friday Export 30 / Domestic 0, every other day Domestic 30 / Export 0."""
    d = _ist_date(now)
    if d < SPLIT_EFFECTIVE:
        return dict(LANE_CAP_BEFORE)
    if d.weekday() == EXPORT_DAY:
        return dict(LANE_CAP_EXPORT_DAY)
    return dict(LANE_CAP_DOMESTIC_DAY)


def lane_cap(lane: str, now=None) -> int:
    caps = lane_caps(now)
    if lane == "EXPORT":
        return caps["EXPORT"]
    return min(effective_daily_cap(), caps["DOMESTIC"]) if caps["DOMESTIC"] else 0


def domestic_cap(now=None) -> int:
    """Domestic lane cap for now. Through 28 Nov: never above 20, lowered by EMAIL_DAILY_CAP.
    From 29 Nov: 0 on Friday; on other days never above 30, lowered by EMAIL_DAILY_CAP."""
    cap = lane_caps(now)["DOMESTIC"]
    if cap == 0:
        return 0
    return min(effective_daily_cap(), cap)


def export_cap(now=None) -> int:
    return lane_caps(now)["EXPORT"]


def _ledger_state(path: str, now=None) -> dict:
    """Today's (IST) box-ledger state: committed box sends per lane and live reservations."""
    out = {"committed": {}, "reserved": {}}
    if not path or not os.path.exists(path):
        return out
    day = _today(now)
    t = time.time() if now is None else now
    rows = []
    try:
        for line in open(path, encoding="utf-8"):
            try:
                rows.append(_json.loads(line))
            except Exception:
                continue
    except Exception:
        return out
    released = {r.get("id") for r in rows if r.get("released")}
    fu_ids = {r.get("id") for r in rows if r.get("followup")} if new_lead_cap_on() else set()
    out["followup"] = set()
    for r in rows:
        if r.get("day") != day or r.get("released"):
            continue
        rid = r.get("id") or _json.dumps(r, sort_keys=True)
        # unknown / missing bot counts as DOMESTIC: it still counts against both the lane and the total
        lane = r.get("lane") if r.get("lane") in LANES else (bot_lane(r.get("bot")) or "DOMESTIC")
        if r.get("reserved"):
            if rid in released or rid in out["committed"]:
                continue
            try:
                exp = float(r.get("exp") or 0)
            except Exception:
                exp = 0.0
            if exp > t:
                out["reserved"][rid] = {"lane": lane, "bot": r.get("bot") or "", "exp": exp,
                                        "followup": rid in fu_ids}
        else:
            if rid in fu_ids:   # 7 Dec 2026: follow-up send - paced, but outside the new-lead cap
                out["followup"].add(rid)
            else:
                out["committed"][rid] = lane
            out["reserved"].pop(rid, None)
    return out


def box_sent_today(now=None) -> int:
    """Emails the box send gate logged (committed) today (IST); reservations not included."""
    return len(_ledger_state(_box_ledger(), now)["committed"])


def box_lane_counts(now=None) -> dict:
    st = _ledger_state(_box_ledger(), now)["committed"]
    return {ln: sum(1 for v in st.values() if v == ln) for ln in LANES}


def reserved_counts(now=None, exclude: str = "") -> dict:
    """Live (unexpired, uncommitted, unreleased) reservations per lane, plus how many are the server's."""
    res = _ledger_state(_box_ledger(), now)["reserved"]
    out = {ln: 0 for ln in LANES}
    out["server"] = 0
    for rid, v in res.items():
        if rid == exclude or v.get("followup"):
            continue
        out[v["lane"]] += 1
        if _nb(v["bot"]) == "server":
            out["server"] += 1
    return out


def server_daily_count(now=None) -> int:
    """This server's own sends today (what the box adds to its ledger count).
    From 7 Dec 2026 (new-lead cap on): only first-ever emails to a lead; the SMTP file count is not used
    because it includes founder/internal alerts and follow-ups."""
    if new_lead_cap_on():
        return db_new_leads_sent_today(now)
    return max(_file_count(now), db_sent_today(now))


def daily_count(now=None) -> int:
    """Total emails SENT today (server + box, both lanes); reservations not included."""
    return server_daily_count(now) + box_sent_today(now)


def domestic_count(now=None) -> int:
    """Domestic lane SENT today: this server + box domestic bots."""
    return server_daily_count(now) + box_lane_counts(now)["DOMESTIC"]


def _verdict(lane: str, now=None, exclude: str = "", is_reply: bool = False) -> tuple[bool, str, dict]:
    """Would one more send in `lane` fit? Counts sent + live reservations (except `exclude`).
    From 29 Nov a genuine reply skips the lane-day pause but still counts in the combined 30."""
    srv = server_daily_count(now)
    lanes = box_lane_counts(now)
    res = reserved_counts(now, exclude=exclude)
    total = srv + lanes["DOMESTIC"] + lanes["EXPORT"] + res["DOMESTIC"] + res["EXPORT"]
    dom = srv + lanes["DOMESTIC"] + res["DOMESTIC"]
    exp = lanes["EXPORT"] + res["EXPORT"]
    caps = lane_caps(now)
    info = {"day": _today(now), "server": srv, "box_domestic": lanes["DOMESTIC"],
            "box_export": lanes["EXPORT"], "reserved_domestic": res["DOMESTIC"],
            "reserved_export": res["EXPORT"], "total": total, "domestic": dom, "export": exp,
            "cap": EMAIL_DAILY_HARD_MAX, "domestic_cap": domestic_cap(now), "export_cap": export_cap(now)}
    if total >= EMAIL_DAILY_HARD_MAX:
        return False, (f"HELD: daily email cap {EMAIL_DAILY_HARD_MAX} reached ({total} today IST incl. "
                       f"{res['DOMESTIC'] + res['EXPORT']} reserved)"), info
    # Genuine replies are exempt from the lane-day pause (Hiten 28 Nov 2:11 PM IST) but not from the combined 30.
    if is_reply and _ist_date(now) >= SPLIT_EFFECTIVE:
        return True, "ok", info
    if lane == "EXPORT":
        cap = caps["EXPORT"]
        if cap == 0 and _ist_date(now) >= SPLIT_EFFECTIVE:
            return False, "HELD: export sends only on Friday (domestic day)", info
        if exp >= cap:
            return False, f"HELD: export lane cap {cap} reached ({exp} today IST)", info
    else:
        cap = domestic_cap(now)
        if cap == 0 and _ist_date(now) >= SPLIT_EFFECTIVE:
            return False, "HELD: domestic paused on Friday (export day)", info
        if dom >= cap:
            return False, f"HELD: domestic lane cap {cap} reached ({dom} today IST, total {total}/{EMAIL_DAILY_HARD_MAX})", info
    return True, "ok", info


def daily_cap_ok(now=None) -> tuple[bool, str]:
    """Read-only check for one more SERVER (domestic) send. Senders use reserve_server_slot()."""
    ok, why, _ = _verdict("DOMESTIC", now)
    return ok, why


def _locked_ledger():
    import fcntl as _fcntl
    p = _box_ledger()
    if not p:
        raise RuntimeError("no box ledger path")
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    fh = open(p, "a+", encoding="utf-8")
    _fcntl.flock(fh, _fcntl.LOCK_EX)
    return fh


def reserve_slot(rid: str, bot: str, lane: str | None = None, ttl: float = BOX_RESERVE_TTL_S,
                 ts: str = "", now=None, kind: str = "") -> tuple[bool, str, dict]:
    """Atomically check the caps and, if one more send fits, append a reservation.
    Unknown bot -> refused (never defaulted into a lane). Re-reserving a live id refreshes it.
    kind='reply' (from 29 Nov): skip the lane-day pause, still count in the combined 30."""
    want = bot_lane(bot)
    if want is None:
        return False, f"BLOCK unknown sender {bot!r}: not mapped to a lane (DOMESTIC/EXPORT)", {}
    if lane and lane != want:
        return False, f"BLOCK sender {bot!r} belongs to lane {want}, not {lane}", {}
    t = time.time() if now is None else now
    is_reply = (kind or "").strip().lower() == "reply"
    is_fu = new_lead_cap_on() and (kind or "").strip().lower() == "followup"
    fh = _locked_ledger()
    try:
        st = _ledger_state(fh.name, now)
        if rid in st["committed"]:
            return False, "BLOCK reservation id already committed", {}
        live = rid in st["reserved"]
        ok, why, info = _verdict(want, now, exclude=rid, is_reply=is_reply)
        if is_fu and not ok and ("daily email cap" in why or "lane cap" in why):
            ok, why = True, "ok"   # 7 Dec 2026: follow-ups are outside the new-lead 30 (lane-day pause still applies)
        if not ok and not live:
            return False, why, info
        if not live:
            gap_why = _shared_gap_refusal(fh.name, rid, t, st, now)
            if gap_why:
                return False, gap_why, info
        fh.seek(0, 2)
        fh.write(_json.dumps({"id": rid, "day": _today(now), "ts": ts or datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d %H:%M:%S"),
                              "bot": bot, "lane": want, "reserved": 1, "exp": round(t + float(ttl), 1),
                              **({"followup": 1} if is_fu else {})}) + "\n")
        fh.flush(); os.fsync(fh.fileno())
        info["lane"] = want
        return True, "RESERVED" if not live else "REFRESHED", info
    finally:
        fh.close()


# ── 28 Nov 2026 (CRO audit: 31/30 and two sends 71 s / 110 s apart) ──
# Every send - box bots (send_gate check -> email_cap_reserve_box.py) and this server
# (reserve_server_slot) - reserves through reserve_slot under the ledger lock, so the
# shared pacing lives here too:
#   * one send in flight at a time: a new reservation is refused while another live
#     (unexpired, uncommitted, unreleased) reservation exists. Two bots each passed
#     their own check at 14:11:20 and 14:11:37 and both sent.
#   * a shared minimum gap (EMAIL_SHARED_GAP_MIN_SECONDS, default 180) since the last
#     send by anyone: the last committed box send or the last server reservation
#     (a server reservation is taken right before SMTP).
# The callers' own random 3-12 min gaps still apply on top of this floor.
SHARED_GAP_MIN_S = 180.0


def _row_epoch(r) -> float | None:
    try:
        return datetime.strptime(str(r.get("ts"))[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST).timestamp()
    except Exception:
        return None


def _shared_gap_refusal(path: str, rid: str, t: float, st: dict, now=None) -> str | None:
    if _under_pytest() and os.getenv("EMAIL_SHARED_PACING") == "0":
        return None   # cap-arithmetic tests only; production cannot switch this off
    others = {k: v for k, v in st["reserved"].items() if k != rid}
    if others:
        bot = next(iter(others.values())).get("bot") or "?"
        return f"HELD: shared gap: another send is in flight ({bot}); one send at a time across server and box"
    gap = _num("EMAIL_SHARED_GAP_MIN_SECONDS", SHARED_GAP_MIN_S)
    day = _today(now)
    last = None
    try:
        for line in open(path, encoding="utf-8"):
            try:
                r = _json.loads(line)
            except Exception:
                continue
            if r.get("day") != day or r.get("released") or r.get("id") == rid:
                continue
            if r.get("reserved") and _nb(r.get("bot")) != "server":
                continue          # an unused box reservation is not a send
            e = _row_epoch(r)
            if e is not None and e <= t + 5 and (last is None or e > last):
                last = e
    except Exception:
        return "HELD: shared gap: ledger unreadable; not sending blind"
    if last is not None and t - last < gap:
        return f"HELD: shared gap {int(gap - (t - last)) + 1}s left (3 min minimum between any two sends, server and box)"
    return None


def release_slot(rid: str, now=None) -> str:
    """Release a reservation that was not used (send failed / skipped). Committed sends stay counted."""
    fh = _locked_ledger()
    try:
        st = _ledger_state(fh.name, now)
        if rid in st["committed"]:
            return "COMMITTED"
        if rid not in st["reserved"]:
            return "NONE"
        fh.seek(0, 2)
        fh.write(_json.dumps({"id": rid, "day": _today(now), "released": 1}) + "\n")
        fh.flush(); os.fsync(fh.fileno())
        return "RELEASED"
    finally:
        fh.close()


def commit_box_send(rid: str, ts: str, bot: str, rcpt_sha1: str) -> str:
    """Record one box send (turns its reservation, if any, into a counted send). Idempotent per id."""
    fh = _locked_ledger()
    try:
        fh.seek(0)
        for line in fh:
            try:
                r = _json.loads(line)
            except Exception:
                continue
            if r.get("id") == rid and not r.get("reserved") and not r.get("released"):
                return "DUP"
        fh.seek(0, 2)
        rec = {"id": rid, "day": ts[:10], "ts": ts, "bot": bot, "rcpt_sha1": rcpt_sha1}
        if bot_lane(bot):
            rec["lane"] = bot_lane(bot)
        fh.write(_json.dumps(rec) + "\n")
        fh.flush(); os.fsync(fh.fileno())
        return "OK"
    finally:
        fh.close()


_slot = threading.local()


def reserve_server_slot(now=None, kind: str = "") -> tuple[bool, str]:
    """Server send path: reserve one DOMESTIC slot before SMTP (replaces the bare daily_cap_ok()).
    Without a box ledger (tests) it falls back to the read-only daily_cap_ok().
    kind='followup' is outside the new-lead cap and is the only prospect kind allowed on Sunday."""
    if sunday_new_lead_blocked(now) and (kind or "").strip().lower() != "followup":
        return False, "HELD: Sunday is follow-up only - no new/cold emails (new-lead cap 0)"
    if not _box_ledger():
        if (kind or "").strip().lower() == "followup" and new_lead_cap_on():
            return True, "ok"
        return daily_cap_ok(now)
    import uuid as _uuid
    rid = "srv-" + _uuid.uuid4().hex[:16]
    ok, why, _ = reserve_slot(rid, "Server", "DOMESTIC", ttl=SERVER_RESERVE_TTL_S, now=now, kind=kind)
    if ok:
        _slot.rid = rid
        return True, "ok"
    return False, why if why.startswith("HELD") else f"HELD: {why}"


def reserve_server_slot_any_lane(now=None) -> tuple[bool, str]:
    """Reserve one shared Zoho-account slot for an internal founder email.

    Internal notifications count against the same 30/day account cap. On the
    Friday export-only lane they reserve EXPORT; otherwise DOMESTIC.
    """
    caps = lane_caps(now)
    lane = "EXPORT" if caps.get("EXPORT", 0) > 0 and caps.get("DOMESTIC", 0) == 0 else "DOMESTIC"
    if not _box_ledger():
        ok, why, _ = _verdict(lane, now)
        return ok, why
    import uuid as _uuid
    rid = "srv-int-" + _uuid.uuid4().hex[:16]
    ok, why, _ = reserve_slot(rid, "Server", lane, ttl=SERVER_RESERVE_TTL_S, now=now)
    if ok:
        _slot.rid = rid
        return True, "ok"
    return False, why if why.startswith("HELD") else f"HELD: {why}"


def release_server_slot(now=None) -> None:
    """Called after every send attempt. A successful send was already counted by
    record_daily_sent() (and the SENT row), so the reservation is released either way."""
    rid = getattr(_slot, "rid", None)
    _slot.rid = None
    if rid:
        try:
            release_slot(rid, now)
        except Exception:
            pass  # an unreleased reservation simply expires after SERVER_RESERVE_TTL_S


# ── 28 Nov 2026 (CRO audit: 3 server emails had no box-ledger recipients) ──
# The server counter (email_daily_count.json) is a bare number, so the box could
# count a server send but never mirror it: sync_server_sends.py only sees SENT
# email_drafts rows, and a send with no draft row (export lane, scripts, a test
# harness run outside pytest) left nothing to mirror. Every SMTP-accepted server
# send now also appends one line here (recipient, subject, lead, caller); the box
# sync mirrors these rows into send_ledger.csv.
LIVE_SERVER_SENDS = os.path.join(os.path.dirname(LIVE_DB_FILE), "data", "server_email_sends.jsonl")
CURRENT_SEND_BOT = "Server"     # export_lane sets "Export" around its one send


def _server_sends_file() -> str:
    p = os.getenv("EMAIL_SERVER_SENDS_FILE") or ("" if _test_mode() else LIVE_SERVER_SENDS)
    if p and _test_mode() and os.path.realpath(p) == os.path.realpath(LIVE_SERVER_SENDS):
        return ""
    return p


def log_server_send(to_email: str, subject: str = "", lead_id=None, msg_id: str = "", now=None) -> None:
    p = _server_sends_file()
    if not p:
        return
    import sys as _sys
    t = time.time() if now is None else now
    rec = {"ts": datetime.fromtimestamp(t, IST).strftime("%Y-%m-%d %H:%M:%S"), "day": _today(now),
           "bot": CURRENT_SEND_BOT, "to": (to_email or "").strip().lower(), "subject": (subject or "")[:200],
           "lead_id": lead_id, "msg_id": msg_id or "", "caller": " ".join(_sys.argv[:2])[:160], "pid": os.getpid()}
    with _lock:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(_json.dumps(rec) + "\n")


def record_daily_sent(now=None) -> None:
    with _lock:
        n = _file_count(now) + 1
        tmp = _daily_file() + ".tmp"
        with open(tmp, "w") as fh:
            _json.dump({"day": _today(now), "count": n}, fh)
        os.replace(tmp, _daily_file())
