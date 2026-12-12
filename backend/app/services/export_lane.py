"""Export lane for scripts/export_send.py (16 Nov 2026, Hiten 9:14 PM IST via CRO: "update to twenty domestic
and ten exports"; one 30/day total). Before this, export_send.py went through email_sender.send_email, which
reserved a DOMESTIC slot and bumped the server (domestic) counter, so export mail ate the domestic 20.

send_export() reserves ONE slot in the EXPORT lane of the shared ledger (human_pace.reserve_slot, under the
ledger's exclusive lock: checks today's EXPORT lane cap and the total 30, counting sent + live reservations), then sends
through the normal email_sender.send_email with every other gate unchanged. For that one call the server's
DOMESTIC reservation is replaced by the EXPORT slot already held, and the "sent" count goes to the ledger as an
EXPORT send (commit_box_send, bot "Export", which both the server and the box send gate map to EXPORT) instead
of the server's domestic counter. A send that does not go out releases its slot.

Only scripts/export_send.py imports this module (a fresh process per run); the running API/worker never load it,
and their own sends keep reserving DOMESTIC exactly as before."""
from __future__ import annotations

import hashlib
import threading
import uuid
from datetime import datetime

from app.services import human_pace as hp

BOT = "Export"          # BOT_LANES["export"] == "EXPORT" (server human_pace and box send_gate.py)
LANE = "EXPORT"
RID_PREFIX = "xsend-"   # ledger ids of export_send.py sends
_swap = threading.Lock()


def effective_cap(script_cap: int, now=None) -> int:
    """export_send.py's own DAILY_CAP can never take it past today's EXPORT lane cap (IST): the lower one wins.
    From 29 Nov 2026: Friday 30, every other day 0. Through 28 Nov: EXPORT_LANE_MAX (10)."""
    try:
        c = int(script_cap)
    except Exception:
        c = 0
    return max(0, min(c, hp.export_cap(now)))


def _sha1(addr: str) -> str:
    return hashlib.sha1(str(addr or "").strip().lower().encode()).hexdigest()


def send_export(email, send_fn=None, now=None):
    """Reserve an EXPORT slot, send, commit it as an EXPORT send, or release it if nothing went out.
    Returns the email object; when the lane/total is full it is NOT sent and status='held', error='HELD: ...'."""
    if send_fn is None:
        from app.services import email_sender as _es
        send_fn = _es.send_email
    rid = RID_PREFIX + uuid.uuid4().hex[:16]
    ok, why, _info = hp.reserve_slot(rid, BOT, LANE, ttl=hp.SERVER_RESERVE_TTL_S, now=now)
    if not ok:
        email.status = "held"
        email.error = why if str(why).startswith("HELD") else f"HELD: {why}"
        return email
    state = {"committed": False}
    send_now = now
    orig_reserve, orig_record = hp.reserve_server_slot, hp.record_daily_sent

    def _reserve_server_slot(now=None):
        return True, f"ok (EXPORT lane slot {rid} already reserved)"

    def _record_daily_sent(now=None):
        tstamp = send_now if now is None else now
        if tstamp is None:
            ts = datetime.now(hp.IST).strftime("%Y-%m-%d %H:%M:%S")
        else:
            ts = datetime.fromtimestamp(float(tstamp), hp.IST).strftime("%Y-%m-%d %H:%M:%S")
        hp.commit_box_send(rid, ts, BOT, _sha1(email.to_email))
        state["committed"] = True

    res = None
    with _swap:
        hp.reserve_server_slot, hp.record_daily_sent = _reserve_server_slot, _record_daily_sent
        hp.CURRENT_SEND_BOT = BOT      # 28 Nov 2026: server send log names the lane
        try:
            res = send_fn(email)
        finally:
            hp.reserve_server_slot, hp.record_daily_sent = orig_reserve, orig_record
            hp.CURRENT_SEND_BOT = "Server"
            sent = getattr(res if res is not None else email, "status", "") == "sent"
            if sent and not state["committed"]:
                # SMTP accepted it but the ledger write failed: never leave a sent mail uncounted.
                try:
                    _record_daily_sent()
                except Exception:
                    try:
                        orig_record()   # over-counting (domestic) is the safe side
                    except Exception:
                        pass
            if not sent:
                try:
                    hp.release_slot(rid)
                except Exception:
                    pass        # an unreleased reservation expires after SERVER_RESERVE_TTL_S
    return res
