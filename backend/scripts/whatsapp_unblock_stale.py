"""Release only transient WhatsApp failures after their correct cooldown.

131026 stays blocked until same-number founder re-verification.
131049 stays blocked for 16 days. Generic failures use 72 hours.
This script never sends messages.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

DB = "/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db"
HOURS = max(0, int(os.getenv("WA_BLOCK_COOLDOWN_HOURS", "72") or 72))
THROTTLE_DAYS = max(1, int(os.getenv("WA_131049_COOLDOWN_DAYS", "16") or 16))
FAILED_STATES = ("BLOCKED_NO_PROVIDER_EVENT", "FAILED", "BLOCKED_DNC",
                 "BLOCKED_PROVIDER_CONSENT")


def _digits(value):
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _dt(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is not None:
            result = result.astimezone(timezone.utc).replace(tzinfo=None)
        return result
    except Exception:
        return None


def _payload(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _same_number_reverified(conn, lead_id, suffix, failed_at):
    events = conn.execute(
        "SELECT payload, occurred_at FROM workflow_events "
        "WHERE lead_id=? AND event_type='WHATSAPP_NUMBER_REVERIFIED'",
        (lead_id,),
    ).fetchall()
    for raw_payload, occurred_at in events:
        event_at = _dt(occurred_at)
        if not event_at or (failed_at and event_at <= failed_at):
            continue
        payload = _payload(raw_payload)
        phone = _digits(payload.get("consent_phone") or payload.get("phone"))
        digest = str(payload.get("evidence_sha256") or "")
        if (
            len(phone) >= 10 and phone[-10:] == suffix
            and payload.get("whatsapp_active") is True
            and str(payload.get("verified_by") or "").strip()
            and len(digest) == 64
            and all(ch in "0123456789abcdefABCDEF" for ch in digest)
        ):
            return True
    return False


def unblock_stale(db_path=DB, now=None):
    now = now or datetime.utcnow()
    generic_cutoff = now - timedelta(hours=HOURS)
    throttle_cutoff = now - timedelta(days=THROTTLE_DAYS)
    conn = sqlite3.connect(db_path)
    try:
        leads = conn.execute(
            "SELECT id, phone, whatsapp_number, consent_phone FROM b2b_leads "
            "WHERE status='WHATSAPP_FAILED' "
            "AND ifnull(contact_status,'') NOT IN ('DO_NOT_CONTACT','OPTED_OUT','SUPPRESSED','QUARANTINED') "
            "AND ifnull(do_not_call,0)=0"
        ).fetchall()
        failures = conn.execute(
            "SELECT lead_id, recipient, status, whatsapp_response, created_at, failed_at "
            "FROM outbound_whatsapp WHERE status IN (?, ?, ?, ?)",
            FAILED_STATES,
        ).fetchall()
        moved = 0
        held = 0
        for lead_id, phone, wa_phone, consent_phone in leads:
            current = _digits(consent_phone or wa_phone or phone)
            if len(current) < 10:
                held += 1
                continue
            suffix = current[-10:]
            relevant = []
            for row in failures:
                row_lead, recipient, status, response_raw, created_at, failed_at_raw = row
                recipient_digits = _digits(recipient)
                same_lead = row_lead == lead_id
                same_number = len(recipient_digits) >= 10 and recipient_digits[-10:] == suffix
                if same_lead or same_number:
                    relevant.append(row)
            if not relevant:
                held += 1
                continue

            blocked = False
            for row_lead, recipient, status, response_raw, created_at, failed_at_raw in relevant:
                response = _payload(response_raw)
                code = str(response.get("vendor_error_code") or response.get("error_code") or "").strip()
                failed_at = _dt(failed_at_raw) or _dt(created_at)

                if status == "BLOCKED_DNC":
                    blocked = True
                    break
                if status == "BLOCKED_PROVIDER_CONSENT" and row_lead == lead_id:
                    blocked = True
                    break
                if code == "131026":
                    if not _same_number_reverified(conn, row_lead, suffix, failed_at):
                        blocked = True
                        break
                    continue
                if code == "131049":
                    if failed_at and failed_at >= throttle_cutoff:
                        blocked = True
                        break
                    continue
                if status in ("FAILED", "BLOCKED_NO_PROVIDER_EVENT"):
                    if HOURS > 0 and failed_at and failed_at >= generic_cutoff:
                        blocked = True
                        break

            if blocked:
                held += 1
                continue
            conn.execute("UPDATE b2b_leads SET status='WHATSAPP_OPTED_IN' WHERE id=?", (lead_id,))
            moved += 1
            print(f"unblocked lead_id={lead_id}; all destination failure cooldowns elapsed")

        conn.commit()
        summary = {"eligible": len(leads), "unblocked": moved, "held": held}
        print("WhatsApp stale-failure release:", summary)
        return summary
    finally:
        conn.close()


if __name__ == "__main__":
    unblock_stale()
