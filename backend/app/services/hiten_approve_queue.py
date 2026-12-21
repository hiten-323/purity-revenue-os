#!/usr/bin/env python3
"""Server-side Hiten approve-first queue. Flag SERVER_APPROVE_QUEUE default OFF.

When the flag is on:
  - auto_send must not mark a cold draft AUTO_APPROVED; submit it here instead.
  - At send time, AUTO_APPROVED is not enough. The exact recipient + body hash
    must have a live, unexpired Hiten approval in the queue file.
  - FOUNDER_APPROVED (Hiten already approved in the CRM) is unchanged.
  - Replies with inbound proof stay outside this cold queue.
  - An unreadable or missing-but-required queue file BLOCKs (fail closed).

Approval is not an override of cap, gap, 7-day, DNC, holds, source, hours, or
wording. Never sends mail. Never reads or writes .env. Never talks to SMTP.

Queue format matches the box approve_queue.jsonl so one file can be synced
and an approval cannot be used twice (box + server).

1 Dec 2026 hardening (Hiten 6:43 PM IST "Fix all else"; flag stays OFF):
  a) founder identity: an approval counts only if approved_by is the founder (Hiten), founder_ref is
     Hiten's own message id, and the event carries a valid HMAC (key data/.approve_queue_hmac.key,
     mode 600). A hand-appended or edited approval fails closed. 1-word yes stays valid any time.
  b) approval_hash = sha256(v2 | draft hash (To+Subject+body) | To | normalised source_url).
  c) single use: consume() takes the approval atomically (flock + fsync) at send time; a used or
     reserved approval never passes again.
  d) expiry matches the box: Mon-Sat before 19:00 IST -> 19:00 IST that day; after 19:00 IST or
     Sunday -> 19:00 IST next sending day (Mon-Sat).
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
FLAG = "SERVER_APPROVE_QUEUE"
DEFAULT_FLAGS_FILE = "config/outreach_flags.env"
DEFAULT_QUEUE = "data/approve_queue.jsonl"


END_HOUR = 19
FOUNDER_IDS = {"hiten", "hitenjain"}
_REF_RE = re.compile(
    r"^(?:p?t\d{1,6}u|\d{10}\.\d{6}|<[^<>\s@]+@[^<>\s@]+>|wamid\.[A-Za-z0-9_=+/-]{8,}"
    r"|(?:slack|wa|whatsapp|email|zoho|card|chat):[A-Za-z0-9._:@/+=<>-]{3,160})$", re.I)
KEY_NAME = ".approve_queue_hmac.key"
SIG_FIELDS = ("id", "to", "approval_hash", "approved_by", "founder_ref", "approved_at_ist",
              "expires_at_ist", "yes_words")


def _now(ts=None) -> datetime:
    if ts is not None:
        if isinstance(ts, datetime):
            return ts if ts.tzinfo else ts.replace(tzinfo=IST)
        return datetime.strptime(str(ts), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    raw = os.environ.get("SERVER_APPROVE_QUEUE_NOW") or os.environ.get("APPROVE_QUEUE_NOW")
    if raw:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    return datetime.now(IST)


def _flags_file() -> Path:
    override = os.environ.get("SERVER_APPROVE_QUEUE_FLAGS") or os.environ.get("OUTREACH_FLAGS_FILE")
    if override:
        return Path(override)
    root = Path(os.environ.get("SERVER_BACKEND_ROOT") or ".")
    return root / DEFAULT_FLAGS_FILE


def enabled(default: bool = False) -> bool:
    """Env overrides the flags file. Missing file or missing key -> off."""
    v = os.environ.get(FLAG)
    if v is not None:
        return v.strip() == "1"
    path = _flags_file()
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            k, val = line.split("=", 1)
            if k.strip() == FLAG:
                return val.strip().strip("'").strip('"') == "1"
    except OSError:
        return default
    return default


def queue_path() -> Path:
    override = os.environ.get("SERVER_APPROVE_QUEUE_PATH") or os.environ.get("APPROVE_QUEUE_PATH")
    if override:
        return Path(override)
    root = Path(os.environ.get("SERVER_BACKEND_ROOT") or ".")
    return root / DEFAULT_QUEUE


def canonical_text(to_email: str, subject: str, body: str) -> str:
    body = body or ""
    if not body.endswith("\n"):
        body += "\n"
    return f"To: {(to_email or '').strip().lower()}\nSubject: {subject or ''}\n\n{body}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def draft_sha256(to_email: str, subject: str, body: str) -> str:
    return sha256_text(canonical_text(to_email, subject, body))


def _read_events(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(json.loads(line))
    return out


def _state(events: list) -> dict:
    by_id = {}
    for ev in events:
        eid = ev.get("id")
        if not eid:
            continue
        rec = dict(by_id.get(eid) or {})
        rec.update(ev)
        by_id[eid] = rec
    awaiting = [r for r in by_id.values() if r.get("status") == "awaiting_hiten"]
    approved = [r for r in by_id.values() if r.get("status") == "approved"]
    return {"by_id": by_id, "awaiting": awaiting, "approved_unsent": approved}


class _Lock:
    def __init__(self, path: Path):
        self.path = Path(str(path) + ".lock")

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _append(path: Path, ev: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _Lock(path):
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


# ------------------------------------------------------------------ founder proof (a) + source_url (b)
def _norm_actor(by: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (by or "").lower())


def verify_actor(by: str, ref: str):
    """None if (by, ref) is an acceptable founder proof, else a BLOCK reason."""
    if not (by or "").strip():
        return "BLOCK approval needs approved_by=Hiten (founder identity); bots may relay but not approve"
    if _norm_actor(by) not in FOUNDER_IDS:
        return f"BLOCK approval by '{by}' refused: only the founder (Hiten) can approve"
    if not (ref or "").strip():
        return "BLOCK approval needs founder_ref (Hiten's message id, e.g. pt360u / Slack ts / Message-ID)"
    if not _REF_RE.match(ref.strip()):
        return f"BLOCK founder message ref '{ref[:40]}' is not a recognised message id"
    return None


def norm_source_url(u: str) -> str:
    u = (u or "").strip()
    if not u:
        return ""
    try:
        p = urlsplit(u)
        port = p.port
    except ValueError:
        return u.lower()
    host = (p.hostname or "").lower()
    netloc = host if (not port or (p.scheme.lower(), port) in (("http", 80), ("https", 443))) else f"{host}:{port}"
    q = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_"))
    return urlunsplit((p.scheme.lower(), netloc, p.path.rstrip("/") or "", urlencode(q), ""))


def approval_hash(draft_sha: str, to_email: str, source_url: str) -> str:
    raw = "v2|" + (draft_sha or "").lower() + "|" + (to_email or "").strip().lower() + "|" + norm_source_url(source_url)
    return sha256_text(raw)


def lead_source_url(lead=None, draft=None) -> str:
    """Where this address was sourced, for the approval hash. Same derivation at submit and at send."""
    for obj, attr in ((draft, "source_url"), (lead, "source_url"), (lead, "website")):
        v = getattr(obj, attr, None) if obj is not None else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def key_path() -> Path:
    env = os.environ.get("SERVER_APPROVE_QUEUE_KEY_FILE")
    return Path(env) if env else queue_path().parent / KEY_NAME


def _load_key(create: bool):
    kp = key_path()
    if kp.exists():
        data = kp.read_text(encoding="utf-8").strip()
        return bytes.fromhex(data) if data else None
    if not create:
        return None
    kp.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(kp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _load_key(False)
    with os.fdopen(fd, "w") as fh:
        fh.write(secrets.token_hex(32))
    return _load_key(False)


def _payload(rec: dict) -> bytes:
    return json.dumps({k: str(rec.get(k) or "") for k in SIG_FIELDS}, sort_keys=True).encode("utf-8")


def _sign(rec: dict) -> str:
    return hmac.new(_load_key(True), _payload(rec), hashlib.sha256).hexdigest()


def verify_sig(rec: dict):
    bad = verify_actor(rec.get("approved_by") or "", rec.get("founder_ref") or "")
    if bad:
        return bad.replace("BLOCK approval", "BLOCK approval record")
    if not rec.get("approval_hash"):
        return "BLOCK approval has no approval_hash (unsigned/legacy) - re-approve"
    key = _load_key(False)
    if not key:
        return "BLOCK approval signing key missing - not sending (fail closed)"
    want = hmac.new(key, _payload(rec), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, str(rec.get("sig") or "")):
        return "BLOCK approval signature invalid (queue edited outside hiten_approve_queue) - not sending"
    return None


# ------------------------------------------------------------------ single use (c)
def consumed_path() -> Path:
    q = queue_path()
    return q.parent / (q.stem + "_consumed.jsonl")


def _consumed_state(eid: str):
    cp = consumed_path()
    last = None
    if cp.exists():
        for line in cp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)          # corrupt -> exception -> caller fails closed
            if r.get("id") == eid:
                last = r
    return last


def is_consumed(eid: str) -> bool:
    st = _consumed_state(eid)
    return bool(st) and st.get("state") in ("reserved", "sent")


def consume(eid: str, approval_hash_: str, *, by: str = "server_send", ts=None):
    """Atomically mark one approval used for one send. None on success, else BLOCK reason.
    Called at send time; a second call for the same approval always fails."""
    cp = consumed_path()
    t = _now(ts)
    with _Lock(cp):
        st = _consumed_state(eid)
        if st and st.get("state") in ("reserved", "sent"):
            return f"BLOCK approval {eid} already used for a send (single-use)"
        with cp.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"id": eid, "approval_hash": approval_hash_, "state": "sent", "by": by,
                                "ts_ist": t.strftime("%Y-%m-%d %H:%M:%S")}) + "\n")
            f.flush()
            os.fsync(f.fileno())
    _append(queue_path(), {"event": "sent", "id": eid, "status": "sent", "ts_ist": t.strftime("%Y-%m-%d %H:%M:%S"),
                           "approval_hash": approval_hash_, "closed_from": "server_send",
                           "reason": "single-use approval consumed at send time"})
    return None


def is_reply_kind(kind: str, follow_up_type: str = "") -> bool:
    k = (kind or "").strip().lower()
    f = (follow_up_type or "").strip().lower()
    return k == "reply" or f in {"warm_reply", "warm_followup"}


def expire_at_ist(ts=None) -> str:
    """Box rule (Asia/Kolkata): Mon-Sat before 19:00 -> 19:00 same day; after 19:00 or Sunday ->
    19:00 on the next sending day (Mon-Sat)."""
    t = _now(ts)
    if t.weekday() != 6 and t < t.replace(hour=END_HOUR, minute=0, second=0, microsecond=0):
        return t.strftime("%Y-%m-%d") + " 19:00:00"
    d = t + timedelta(days=1)
    while d.weekday() == 6:
        d += timedelta(days=1)
    return d.strftime("%Y-%m-%d") + " 19:00:00"


def expired(rec: dict, ts=None) -> bool:
    exp = rec.get("expires_at_ist") or ""
    if not exp:
        return True
    t = _now(ts)
    try:
        end = datetime.strptime(exp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except ValueError:
        return True
    return t >= end


def submit_email_draft(to_email: str, subject: str, body: str, *,
                       bot: str = "SERVER_AUTO_SEND", lead_id=None, draft_id=None,
                       path: str = "", ts=None, source_url: str = "") -> dict:
    """Record a candidate cold draft. Not a send. Not an approval."""
    to_email = (to_email or "").strip().lower()
    digest = draft_sha256(to_email, subject, body)
    t = _now(ts)
    short = digest[:8]
    eid = f"aq-{t.strftime('%Y%m%d')}-{short}"
    ev = {
        "event": "submit",
        "id": eid,
        "status": "queued",
        "ts_ist": t.strftime("%Y-%m-%d %H:%M:%S"),
        "to": to_email,
        "subject": subject or "",
        "sha256": digest,
        "bot": bot,
        "lead_id": lead_id,
        "draft_id": draft_id,
        "path": path or "",
        "source": "server_auto_send",
        "source_url": (source_url or "").strip(),
    }
    _append(queue_path(), ev)
    return ev


def approve(eid: str, yes_words: str, *, approved_by: str = "", founder_ref: str = "",
            relayed_by: str = "", ts=None) -> dict:
    """Record Hiten's approval of one queued draft (signed). Not a send. 1 word is enough, any time."""
    words = (yes_words or "").strip().strip('"').strip()
    if not words:
        return {"id": eid, "status": "refused", "reason": "BLOCK approval requires Hiten's exact words (at least 1 word)"}
    bad = verify_actor(approved_by, founder_ref)
    if bad:
        return {"id": eid, "status": "refused", "reason": bad}
    q = queue_path()
    t = _now(ts)
    with _Lock(q.parent / (q.name + ".approve")):
        st = _state(_read_events(q))
        rec = st["by_id"].get(eid)
        if not rec:
            return {"id": eid, "status": "refused", "reason": "BLOCK unknown id"}
        if rec.get("status") not in ("queued", "awaiting_hiten"):
            return {"id": eid, "status": "refused", "reason": f"BLOCK id is {rec.get('status')}, not queued/awaiting_hiten"}
        ev = {
            "event": "approve", "id": eid, "status": "approved",
            "ts_ist": t.strftime("%Y-%m-%d %H:%M:%S"), "approved_at_ist": t.strftime("%Y-%m-%d %H:%M:%S"),
            "expires_at_ist": expire_at_ist(t), "yes_words": words,
            "to": (rec.get("to") or "").strip().lower(), "sha256": rec.get("sha256") or "",
            "source_url": rec.get("source_url") or "", "approved_by": "Hiten",
            "founder_ref": founder_ref.strip(), "relayed_by": (relayed_by or "").strip(),
        }
        ev["approval_hash"] = approval_hash(ev["sha256"], ev["to"], ev["source_url"])
        ev["sig"] = _sign(ev)
        _append(q, ev)
    return ev


def _last_approve_is_live(events: list, eid: str):
    idx = None
    for i, e in enumerate(events):
        if e.get("id") == eid and e.get("event") == "approve":
            idx = i
    if idx is None:
        return None
    for e in events[idx + 1:]:
        if e.get("id") == eid:
            return None
    return events[idx]


def gate_block(to_email: str, subject: str, body: str, *, kind: str = "",
               follow_up_type: str = "", ts=None, source_url: str = "", consume_on_pass: bool = False):
    """None if the send may proceed past this gate; else a reason string.

    When the flag is off: always None (existing server behaviour).
    When on, for cold email: require a live, unexpired approved record whose
    To and sha256 match. Unreadable queue -> BLOCK.
    """
    if is_reply_kind(kind, follow_up_type):
        return None
    if not enabled():
        return None
    try:
        return _gate_block_inner(to_email, subject, body, ts=ts, source_url=source_url,
                                 consume_on_pass=consume_on_pass)
    except Exception as e:
        return (f"BLOCK approval queue unreadable ({e.__class__.__name__}) "
                f"- not sending while SERVER_APPROVE_QUEUE=1")


def _gate_block_inner(to_email, subject, body, ts=None, source_url="", consume_on_pass=False):
    to_email = (to_email or "").strip().lower()
    digest = draft_sha256(to_email, subject, body)
    qpath = queue_path()
    try:
        events = _read_events(qpath)
    except Exception as e:
        return (f"BLOCK approval queue unreadable ({e.__class__.__name__}) "
                f"- not sending while SERVER_APPROVE_QUEUE=1")
    st = _state(events)
    want = approval_hash(digest, to_email, source_url)
    candidates = []
    for rec in st["by_id"].values():
        if rec.get("status") != "approved":
            continue
        if (rec.get("to") or "").strip().lower() != to_email:
            continue
        if rec.get("sha256") and rec["sha256"] != digest:
            continue
        if expired(rec, ts):
            continue
        candidates.append(rec)
    if not candidates:
        return (f"BLOCK no live approval for {to_email} with this exact draft "
                f"(server approve-first queue)")
    last_reason = "BLOCK no live approval"
    for rec in candidates:
        ev = _last_approve_is_live(events, rec["id"])
        if not ev:
            last_reason = "BLOCK approval is not live (a later queue event follows the founder approval) - re-approve"
            continue
        bad = verify_sig(ev)
        if bad:
            last_reason = bad
            continue
        if expired(ev, ts):
            last_reason = "BLOCK approval expired"
            continue
        if ev.get("approval_hash") != want:
            last_reason = "BLOCK approval hash mismatch (draft, recipient or source_url changed) - re-approve"
            continue
        try:
            used = is_consumed(rec["id"])
        except Exception as e:
            return f"BLOCK approval consumption ledger unreadable ({e.__class__.__name__}) - not sending"
        if used:
            last_reason = f"BLOCK approval {rec['id']} already used for a send (single-use)"
            continue
        if consume_on_pass:
            why = consume(rec["id"], ev["approval_hash"], ts=ts)
            if why:
                last_reason = why
                continue
        return None
    return last_reason


def send_time_block(lead, draft, ts=None):
    """Adapter for auto_send.send_time_check / send_queue.drain. Reason or None."""
    to = ""
    if draft is not None:
        to = (getattr(draft, "recipient", "") or "") or ""
    if not to and lead is not None:
        to = getattr(lead, "email", "") or ""
    subject = getattr(draft, "subject", "") if draft is not None else ""
    body = getattr(draft, "body", "") if draft is not None else ""
    kind = ""
    follow = getattr(draft, "follow_up_type", "") if draft is not None else ""
    # 1 Dec 2026: send time -> the approval is consumed atomically on pass (single use).
    return gate_block(to, subject, body, kind=kind, follow_up_type=follow, ts=ts,
                      source_url=lead_source_url(lead, draft), consume_on_pass=True)
