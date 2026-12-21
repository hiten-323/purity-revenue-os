"""First-touch Purity Beans intro emails: skip the founder approve-first step.

17 Dec 2026 (Hiten 2:09 PM IST, pt447u): "emailing them for pb introduction does not
need my approval"; confirmed "All first-touch intro emails go without my approval".

Flag FIRST_TOUCH_INTRO_NO_APPROVAL (env, else config/outreach_flags.env). Default OFF.

When ON, a draft skips ONLY the founder-approval requirement, and only if it is a
first-touch intro:
  * follow_up_type is 'intro' or 'introduction' (nudge/proof/ask/breakup/warm_* never);
  * the lead has no earlier sent email: no EMAIL_SENT workflow event, no SENT draft,
    and no earlier email touch;
  * the recipient address was never emailed before by the server or the box
    (EMAIL_SENT events of any lead with that address, data/server_email_sends.jsonl,
    data/box_email_sends.jsonl which stores sha1 of the address);
  * the lead is not warm (status REPLIED / WARM / HOT).
Anything unknown (unreadable ledger, lookup error) -> NOT first touch -> approval still
required (fail closed). Every other gate (wording/copy, suppression, holds, DNC/opt-out,
domain rule, caps, pacing, window, category rules) is unchanged and still runs.
Never sends mail.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

FLAG = "FIRST_TOUCH_INTRO_NO_APPROVAL"
INTRO_TYPES = {"intro", "introduction"}
WARM_STATUSES = {"REPLIED", "WARM", "HOT"}
PROVEN_SEND = ("SENT", "PROVIDER_ACCEPTED", "DELIVERED", "READ", "sent")
# Unproven send records still mean the lead may already have been written to: count them.
SENT_EVENTS = ("EMAIL_SENT", "EMAIL_SENT_UNPROVEN")


def _flags_file() -> Path:
    override = os.environ.get("SERVER_APPROVE_QUEUE_FLAGS") or os.environ.get("OUTREACH_FLAGS_FILE")
    if override:
        return Path(override)
    return Path(os.environ.get("SERVER_BACKEND_ROOT") or ".") / "config/outreach_flags.env"


def enabled() -> bool:
    v = os.environ.get(FLAG)
    if v is not None:
        return v.strip() == "1"
    try:
        for raw in _flags_file().read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, val = line.split("=", 1)
            if k.strip() == FLAG:
                return val.strip().strip("'").strip('"') == "1"
    except OSError:
        return False
    return False


def _data_dir() -> Path:
    return Path(os.environ.get("SERVER_BACKEND_ROOT") or ".") / "data"


def _box_ledger_has(addr: str) -> bool:
    p = Path(os.environ.get("FIRST_TOUCH_BOX_LEDGER") or (_data_dir() / "box_email_sends.jsonl"))
    if not p.exists():
        raise FileNotFoundError(str(p))
    want = hashlib.sha1(addr.encode("utf-8")).hexdigest()
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)          # corrupt -> exception -> not first touch
        if str(row.get("rcpt_sha1") or "").lower() == want:
            return True
    return False


def _server_ledger_has(addr: str) -> bool:
    p = Path(os.environ.get("FIRST_TOUCH_SERVER_LEDGER") or (_data_dir() / "server_email_sends.jsonl"))
    if not p.exists():
        return False                   # server ledger is optional evidence; DB events still checked
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        if str(row.get("to") or "").strip().lower() == addr:
            return True
    return False


def first_touch_intro(db, lead, draft) -> tuple[bool, str]:
    """(True, 'first-touch intro') or (False, why not). Never raises."""
    try:
        if lead is None or draft is None:
            return False, "lead or draft missing"
        fut = (getattr(draft, "follow_up_type", "") or "").strip().lower()
        if fut not in INTRO_TYPES:
            return False, f"follow_up_type={fut or '(none)'} is not an intro"
        if (getattr(lead, "status", "") or "").strip().upper() in WARM_STATUSES:
            return False, "lead is warm"
        from app.models.models import B2BLead, EmailDraft, WorkflowEvent
        lid = lead.id
        if db.query(WorkflowEvent.id).filter(WorkflowEvent.lead_id == lid,
                                             WorkflowEvent.event_type.in_(SENT_EVENTS)).first():
            return False, "lead already emailed (EMAIL_SENT event)"
        if db.query(EmailDraft.id).filter(EmailDraft.lead_id == lid, EmailDraft.status == "SENT").first():
            return False, "lead already emailed (SENT draft)"
        try:
            from app.services.smart_outreach import OutreachTouch
            if db.query(OutreachTouch.id).filter(OutreachTouch.lead_id == lid,
                                                 OutreachTouch.channel == "email",
                                                 OutreachTouch.status.in_(PROVEN_SEND)).first():
                return False, "lead already emailed (email touch)"
        except ImportError:
            pass
        addr = ((getattr(draft, "recipient", "") or "") or (getattr(lead, "email", "") or "")).strip().lower()
        if not addr:
            return False, "no recipient"
        # Same mailbox on any lead (duplicate records / branches), any time in the past.
        for (ev_lid, payload) in db.query(WorkflowEvent.lead_id, WorkflowEvent.payload).filter(
                WorkflowEvent.event_type.in_(SENT_EVENTS)).all():
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    payload = None
            if isinstance(payload, dict) and (payload.get("to") or "").strip().lower() == addr:
                return False, "address already emailed (EMAIL_SENT event)"
        others = [x.id for x in db.query(B2BLead).filter(B2BLead.email.isnot(None)).all()
                  if (x.email or "").strip().lower() == addr and x.id != lid]
        if others and db.query(EmailDraft.id).filter(EmailDraft.lead_id.in_(others),
                                                     EmailDraft.status == "SENT").first():
            return False, "address already emailed via another lead"
        if _server_ledger_has(addr):
            return False, "address already emailed (server send ledger)"
        if _box_ledger_has(addr):
            return False, "address already emailed by a box bot (box send ledger)"
        return True, "first-touch intro"
    except Exception as e:  # noqa: BLE001 - fail closed
        return False, f"first-touch check unavailable ({e.__class__.__name__})"


def skip_approval(db, lead, draft) -> bool:
    return enabled() and first_touch_intro(db, lead, draft)[0]
