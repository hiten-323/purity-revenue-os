"""Post-deploy backfill (4 Dec 2026, Hiten 6:28 PM IST "All", tweaks 4 + 5). DRAFTS ONLY - never sends, never dials.

  python3 post_deploy_backfill.py            # report only (default)
  python3 post_deploy_backfill.py --apply    # create the DRAFT rows (approval queue) that are possible

Tweak 4 - catalogue "sent" with no send/delivery row: #2296 #2715 #1252 #2556 #2557. For each lead the state is
  printed. A catalogue EMAIL re-send DRAFT is created only when the lead has an email address and no
  open / SENT catalogue email draft; a WhatsApp re-send is never created here (needs consent + a human).
Tweak 5 - INTERESTED with no catalogue email: #2823 #2847 #2715 -> catalogue EMAIL DRAFT when an email is on file.
Idempotent: an open or SENT catalogue draft suppresses a new one. Phones are never printed (masked).
deploy.sh runs this with --apply only after a successful restart.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

RESEND_IDS = (2296, 2715, 1252, 2556, 2557)
INTERESTED_IDS = (2823, 2847, 2715)
RESEND_REASON = ("Catalogue marked sent but NO send/delivery row exists (4 Dec audit) - RE-SEND DRAFT for approval. "
                 "Never auto-sent. Confirm the address and channel before sending.")


def _mask(p) -> str:
    d = "".join(ch for ch in str(p or "") if ch.isdigit())
    return ("..." + d[-4:]) if d else "-"


def run(db, apply: bool) -> list[dict]:
    from app.models.models import B2BLead, EmailDraft
    from app.services.call_intelligence import catalogue_followup as CF
    from app.services.call_intelligence import catalogue_followup_call as C
    from app.services.call_intelligence import interested_catalogue_draft as ICD
    out = []
    for lid in sorted(set(RESEND_IDS) | set(INTERESTED_IDS)):
        l = db.query(B2BLead).filter(B2BLead.id == lid).first()
        if l is None:
            out.append({"lead_id": lid, "state": "NOT FOUND"})
            continue
        proof = C.delivery(db, l)[0] is not None
        unproven = C.unproven_catalogue_claim(db, l)
        has_email = bool((l.email or "").strip())
        open_or_sent = db.query(EmailDraft).filter(
            EmailDraft.lead_id == lid, EmailDraft.follow_up_type == CF.TYPE_CATALOGUE,
            EmailDraft.status.in_(["DRAFT", "PENDING", "EDITED", "FOUNDER_APPROVED", "QUEUED", "SENT"])).first()
        row = {"lead_id": lid, "company": (l.company or "")[:40], "phone": _mask(l.phone), "stage": l.outreach_stage,
               "status": l.status, "consent": l.consent_status, "last_outcome": l.call_outcome_last,
               "email_on_file": has_email, "delivery_proof": proof, "unproven_claim": unproven, "action": "none"}
        want_resend = lid in RESEND_IDS and not proof
        want_interested = lid in INTERESTED_IDS and _u(l.call_outcome_last) == "INTERESTED"
        if open_or_sent:
            row["action"] = "none: catalogue email draft already %s" % open_or_sent.status
        elif not (want_resend or want_interested):
            row["action"] = "none: nothing to re-send" if proof else "none"
        elif not has_email:
            row["action"] = "NO DRAFT: no email address on file (cannot draft an email; WhatsApp needs consent + a human)"
        elif not apply:
            row["action"] = "WOULD create catalogue email DRAFT"
        else:
            res = ICD.create_draft(db, l)
            if res.get("draft") and want_resend and not want_interested:
                new = (db.query(EmailDraft).filter(EmailDraft.lead_id == lid, EmailDraft.follow_up_type == CF.TYPE_CATALOGUE)
                       .order_by(EmailDraft.id.desc()).first())
                if new:
                    new.reason = RESEND_REASON + (" [" + (new.reason or "").split("| admission:")[-1].strip() + "]"
                                                  if "| admission:" in (new.reason or "") else "")
            if res.get("draft") == "DRAFT":
                row["action"] = "created DRAFT (approval queue)"
            elif res.get("draft"):
                row["action"] = "created %s (blocked by the draft-admission gate; address needs verifying, not actionable)" % res["draft"]
            else:
                row["action"] = "NO DRAFT: %s" % res.get("skipped")
        out.append(row)
    if apply:
        db.commit()
    return out


def _u(v) -> str:
    return (str(v or "")).strip().upper()


if __name__ == "__main__":
    from app.database.database import SessionLocal
    apply = "--apply" in sys.argv
    s = SessionLocal()
    try:
        for r in run(s, apply):
            print(r)
        print("applied" if apply else "report only (no --apply): nothing written")
    finally:
        s.close()
