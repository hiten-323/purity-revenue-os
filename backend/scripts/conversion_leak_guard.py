#!/usr/bin/env python3
"""Daily conversion-leak guard (2026-12-20, Hiten: close all leaks).

Idempotent, aggregate logging only, never sends messages:
1. Positive-lead SLA: positive call outcome in last 30d, not DNC/opt-out/test,
   with no pending follow-up action and (no WA/email touch after the call OR
   next_followup_date missing/past) -> action_queue POSITIVE_FOLLOWUP_SLA due
   next business day + next_followup_date set if missing/past.
2. HELD_FOR_HITEN drafts older than 7 days -> SUPERSEDED.
3. Open draft dedupe: keep newest DRAFT/HELD per (lead, follow_up_type),
   supersede older. FOUNDER_APPROVED untouched.
4. Lead hygiene flags (hygiene_flag column, flag don't delete): duplicate
   phone/email non-primary rows, shared numbers (>=5 leads), INBOUND_INTEREST
   do_not_call artefacts, test fixtures, WhatsApp FAILED leads.
5. Stale QUEUED_TO_KLAVIYO rows >7 days -> BLOCKED_NO_PROVIDER_EVENT
   (existing no-retry status), so they stop counting as pending.
6. Priced starter proposal for positive leads without one: 12 jars Purista
   50g (in stock) at MRP 329, 20+5=25% on MRP, net 246.75/jar, total 2961,
   freight actuals, 3-day validity -> proposal_* fields + approval_requests
   wholesale_quote PENDING_FOUNDER. Never sent directly.
"""
import sqlite3
from datetime import date, timedelta
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "purity_beans.db"
POSITIVE = ("CATALOGUE_REQUESTED", "INTERESTED", "CALLBACK_REQUESTED",
            "SAMPLE_REQUESTED", "MEETING_REQUESTED", "WHATSAPP_OPT_IN",
            "SEND_INFO_EMAIL", "HUMAN_HANDOFF")


def next_business_day(d):
    d = d + timedelta(days=1)
    while d.weekday() == 6:  # Sunday follow-up-only; SLA lands Mon-Sat
        d += timedelta(days=1)
    return d


def main():
    c = sqlite3.connect(DB, timeout=60)
    c.execute("PRAGMA busy_timeout=60000")
    today = date.today()
    due = next_business_day(today).isoformat()
    counts = {}

    cols = [r[1] for r in c.execute("PRAGMA table_info(b2b_leads)")]
    for col in ("hygiene_flag", "hygiene_reason"):
        if col not in cols:
            c.execute(f"ALTER TABLE b2b_leads ADD COLUMN {col} TEXT")

    # 4. hygiene flags
    def flag(sql, name, reason):
        cur = c.execute(
            f"UPDATE b2b_leads SET hygiene_flag=?, hygiene_reason=? "
            f"WHERE hygiene_flag IS NULL AND ({sql})", (name, reason))
        counts[name] = cur.rowcount

    flag("status='INBOUND_INTEREST' AND do_not_call=1", "ARTEFACT_DNC",
         "INBOUND_INTEREST do_not_call artefact; never dial/email")
    flag("status='CANCELLED_TEST_FIXTURE' OR outreach_stage='CANCELLED_TEST_FIXTURE'",
         "TEST_FIXTURE", "synthetic test fixture")
    flag("""phone IS NOT NULL AND phone<>'' AND id NOT IN
            (SELECT min(id) FROM b2b_leads WHERE phone IS NOT NULL AND phone<>''
             GROUP BY phone)
            AND phone IN (SELECT phone FROM b2b_leads
                          WHERE phone IS NOT NULL AND phone<>''
                          GROUP BY phone HAVING count(*)>1)""",
         "DUPLICATE_PHONE", "non-primary row for a duplicated phone")
    flag("""email IS NOT NULL AND email<>'' AND id NOT IN
            (SELECT min(id) FROM b2b_leads WHERE email IS NOT NULL AND email<>''
             GROUP BY lower(email))
            AND lower(email) IN (SELECT lower(email) FROM b2b_leads
                                 WHERE email IS NOT NULL AND email<>''
                                 GROUP BY lower(email) HAVING count(*)>1)""",
         "DUPLICATE_EMAIL", "non-primary row for a duplicated email")
    flag("""phone IN (SELECT phone FROM b2b_leads
                      WHERE phone IS NOT NULL AND phone<>''
                      GROUP BY phone HAVING count(*)>=5)""",
         "SHARED_NUMBER", "phone shared by 5+ leads (directory number)")
    flag("id IN (SELECT DISTINCT lead_id FROM outbound_whatsapp WHERE status='FAILED')",
         "WA_UNDELIVERABLE", "WhatsApp FAILED row exists; no-retry gate applies")

    # 2. held expiry
    counts["held_expired"] = c.execute(
        "UPDATE email_drafts SET status='SUPERSEDED' WHERE status='HELD_FOR_HITEN' "
        "AND created_at < datetime('now','-7 days')").rowcount

    # 3. draft dedupe (keep newest open draft per lead+type)
    counts["drafts_deduped"] = c.execute(
        """UPDATE email_drafts SET status='SUPERSEDED'
           WHERE status IN ('DRAFT','HELD_FOR_HITEN') AND id NOT IN (
             SELECT max(id) FROM email_drafts
             WHERE status IN ('DRAFT','HELD_FOR_HITEN')
             GROUP BY lead_id, follow_up_type)""").rowcount

    # 5. stale queued WhatsApp
    counts["wa_stale_blocked"] = c.execute(
        "UPDATE outbound_whatsapp SET status='BLOCKED_NO_PROVIDER_EVENT' "
        "WHERE status='QUEUED_TO_KLAVIYO' AND created_at < datetime('now','-7 days')"
    ).rowcount

    # 1 + 6. positive SLA + priced proposal
    ph = ",".join("?" * len(POSITIVE))
    rows = c.execute(
        f"""SELECT lead_id, max(started_at) FROM call_results
            WHERE outcome IN ({ph}) AND started_at >= datetime('now','-30 days')
            GROUP BY lead_id""", POSITIVE).fetchall()
    sla = proposals = 0
    for lead_id, last_call in rows:
        lead = c.execute(
            "SELECT do_not_call, status, contact_status, consent_status, "
            "next_followup_date, proposal_text, hygiene_flag "
            "FROM b2b_leads WHERE id=?", (lead_id,)).fetchone()
        if not lead:
            continue
        dnc, status, contact_status, consent, next_fu, proposal_text, hyg = lead
        if dnc or status in ("DO_NOT_CONTACT", "DISQUALIFIED", "CLOSED_LOST",
                             "CANCELLED_TEST_FIXTURE"):
            continue
        if contact_status in ("OPTED_OUT", "DO_NOT_CONTACT") or consent in ("OPT_OUT", "REVOKED"):
            continue
        if hyg in ("ARTEFACT_DNC", "TEST_FIXTURE"):
            continue
        pending = c.execute(
            "SELECT count(*) FROM action_queue WHERE lead_id=? AND status='PENDING'",
            (lead_id,)).fetchone()[0]
        wa = c.execute(
            "SELECT count(*) FROM outbound_whatsapp WHERE lead_id=? AND created_at>?",
            (lead_id, last_call)).fetchone()[0]
        em = c.execute(
            "SELECT count(*) FROM email_drafts WHERE lead_id=? AND status='SENT' "
            "AND sent_at>?", (lead_id, last_call)).fetchone()[0]
        fu_stale = (not next_fu) or str(next_fu)[:10] < today.isoformat()
        if pending == 0 and (wa + em == 0 or fu_stale):
            c.execute(
                "INSERT INTO action_queue (lead_id, action_type, priority_score, "
                "due_date, status, created_at) VALUES (?,?,?,?,?,datetime('now'))",
                (lead_id, "POSITIVE_FOLLOWUP_SLA", 90, due, "PENDING"))
            sla += 1
        if fu_stale:
            c.execute("UPDATE b2b_leads SET next_followup_date=? WHERE id=?",
                      (due, lead_id))
        if not proposal_text:
            text = (
                "Starter proposal (for founder approval, not sent): "
                "Purista freeze-dried gourmet Robusta 50g x 12 jars. "
                "MRP Rs 329/jar; 20% trade discount + 5% cash discount on MRP "
                "= 25% total (cash discount if payment within agreed period); "
                "net Rs 246.75/jar; invoice total Rs 2,961 for 12 jars. "
                "MOQ 12 jars. Freight at actuals, borne by buyer. "
                "Quote validity 3 days. Bulk pricing separate on request.")
            c.execute(
                "UPDATE b2b_leads SET proposal_text=?, proposal_suggested_price=?, "
                "proposal_discount_percent=?, proposal_recommended_margin=? WHERE id=?",
                (text, 246.75, 25, 25, lead_id))
            exists = c.execute(
                "SELECT count(*) FROM approval_requests WHERE lead_id=? "
                "AND type='wholesale_quote' AND status='PENDING_FOUNDER'",
                (lead_id,)).fetchone()[0]
            if not exists:
                c.execute(
                    "INSERT INTO approval_requests (lead_id, type, status, "
                    "expected_revenue, expected_margin, draft_message, "
                    "draft_subject, evidence, expires_at, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,datetime('now','+3 days'),datetime('now'))",
                    (lead_id, "wholesale_quote", "PENDING_FOUNDER", 2961, 987,
                     text, "Starter proposal: Purista 50g x12",
                     '["positive call outcome; conversion_leak_guard"]'))
            proposals += 1
    counts["sla_actions_created"] = sla
    counts["proposals_created"] = proposals
    c.commit()
    print("CONVERSION_LEAK_GUARD", counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
