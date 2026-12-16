"""Verify lead mailboxes before we spend a send on them.

Replaces the 14 Nov serial probe: bounded concurrency, per-domain breaker,
negative caching, and a verdict that never confuses "the server would not talk
to us" with "the mailbox is dead".

Writes to b2b_leads (audit columns) and to email_probe_cache/email_probe_domains
(the evidence). Nothing is deleted, nothing is sent.

  PYTHONPATH=. .venv/bin/python scripts/verify_contacts.py --scope sendable
  PYTHONPATH=. .venv/bin/python scripts/verify_contacts.py --scope both --limit 800
  PYTHONPATH=. .venv/bin/python scripts/verify_contacts.py --scope drafts --dry-run
"""
import argparse
import os
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from dotenv import dotenv_values
    for _k, _v in dotenv_values(".env").items():
        if _v is not None and _k not in os.environ:
            os.environ[_k] = _v
except Exception:
    pass

from sqlalchemy import or_, text  # noqa: E402

from app.database.database import SessionLocal  # noqa: E402
from app.models.models import B2BLead, EmailDraft  # noqa: E402
from app.services import mailbox_probe as mp  # noqa: E402


def _ids_for(db, scope: str) -> set:
    draft_ids = {r[0] for r in db.query(EmailDraft.lead_id)
                 .filter(EmailDraft.status.in_(("DRAFT", "PENDING"))).distinct()}
    released = {r[0] for r in db.query(B2BLead.id)
                .filter(B2BLead.dnc_override_by == "vrini")}
    if scope == "drafts":
        return draft_ids
    if scope == "released":
        return released
    if scope == "sendable":
        return draft_ids
    return draft_ids | released


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", default="drafts",
                    choices=("drafts", "released", "both", "sendable"))
    ap.add_argument("--limit", type=int, default=800)
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args()

    mp.ensure_schema()
    db = SessionLocal()
    ids = _ids_for(db, args.scope)
    if not ids:
        print("no leads in scope")
        return 0

    rows = (db.query(B2BLead.id, B2BLead.email, B2BLead.email_trust)
            .filter(B2BLead.id.in_(ids))
            .filter(or_(B2BLead.email_trust.is_(None),
                        ~B2BLead.email_trust.in_(("BOUNCED", "INVALID", "PURGED"))))
            .filter(B2BLead.email.isnot(None))
            .limit(args.limit).all())

    emails = sorted({(e or "").strip().lower() for _, e, _ in rows
                     if e and "@" in e})
    if not emails:
        print("no addresses to probe")
        return 0

    print(f"scope={args.scope} leads={len(rows)} addresses={len(emails)} "
          f"workers={args.workers or mp.DEFAULT_WORKERS}", flush=True)

    start = datetime.now(timezone.utc)
    last = [0.0]

    def progress(done, total, domain, out):
        import time as _t
        if _t.time() - last[0] < 15:
            return
        last[0] = _t.time()
        print(f"  {done}/{total} domains  {mp.summarize(out)}", flush=True)

    results = mp.probe_many(emails, workers=args.workers, timeout=args.timeout,
                            use_cache=not args.no_cache, progress=progress)
    tally = mp.summarize(results)
    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    print(f"done in {elapsed:.0f}s  {dict(sorted(tally.items(), key=lambda kv: -kv[1]))}",
          flush=True)

    dead = [e for e, r in results.items() if r.get("status") in mp.DEAD]
    alive = [e for e, r in results.items() if r.get("status") in mp.ALIVE]
    dataset_domains = Counter(r.get("mx") or "" for r in results.values())

    if args.dry_run:
        print(f"dry-run: would mark {len(dead)} invalid, {len(alive)} valid")
        db.close()
        return 0

    stamp = mp.utc_stamp()
    for email_addr in dead:
        r = results[email_addr]
        reason = f"{r.get('status')} {r.get('code')}: {(r.get('reason') or '')[:120]} [{stamp}]"
        db.execute(text(
            "update b2b_leads set email_trust='INVALID', "
            "email_verification_status='INVALID', email_verified=0, "
            "email_verify_reason=:r, email_verified_at=:t "
            "where lower(trim(email))=:e"),
            {"r": reason, "t": datetime.now(timezone.utc), "e": email_addr})

    for email_addr in alive:
        r = results[email_addr]
        status = "VALID" if r.get("status") == "ACCEPTED" else "CATCH_ALL"
        reason = f"smtp {r.get('status')} {r.get('code')} [{stamp}]"
        db.execute(text(
            "update b2b_leads set email_verification_status=:st, "
            "email_verified=1, email_mx_valid=1, email_verified_at=:t, "
            "email_verify_reason=:r, "
            "email_trust=case when coalesce(email_trust,'') in ('','UNKNOWN','DISCOVERED') "
            "then 'VALIDATED' else email_trust end "
            "where lower(trim(email))=:e"),
            {"st": status, "t": datetime.now(timezone.utc), "r": reason,
             "e": email_addr})
    db.commit()

    print(f"marked INVALID={len(dead)} VALID/CATCH_ALL={len(alive)}", flush=True)
    if dead:
        print("  examples:", dead[:5])
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
