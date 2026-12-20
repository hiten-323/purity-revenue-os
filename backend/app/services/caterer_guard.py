"""Caterer send-time guard (14 Nov 2026, Hiten 12:57 IST: "Restore the 4 Nov caterer pitch").

A caterer's introduction must be the approved caterer pitch. A generic intro draft for a
caterer is never sent:
  * not yet emailed  -> the draft is rewritten to the approved caterer intro and goes back to
                        DRAFT, so the normal auto-send gates approve it again on a later cycle;
  * already emailed  -> BLOCKED_COPY_MISMATCH (no second intro; follow-ups keep their timing).
Follow-up drafts (nudge/proof/ask/...) are not touched. Nothing is sent or deleted here.
"""
from app.services.outreach_engine import (is_caterer, caterer_intro, CATERER_PITCH_MARKER,
                                          DOMESTIC_INTRO_SUBJECT, domestic_intro_subject)

INTRO_TYPES = {"introduction", "intro", ""}


def is_intro(draft) -> bool:
    ft = str(getattr(draft, "follow_up_type", "") or "").strip().lower()
    subj = str(getattr(draft, "subject", "") or "")
    return ft in INTRO_TYPES or subj.startswith("Purity Beans instant coffee") or subj == DOMESTIC_INTRO_SUBJECT


def check_caterer_draft(lead, draft, prior_sends: int) -> tuple[bool, str]:
    if draft is None or not is_caterer(lead) or not is_intro(draft):
        return True, "ok"
    if CATERER_PITCH_MARKER in (getattr(draft, "body", "") or ""):
        return (True, "ok") if not prior_sends else (False, _block(draft, "caterer already emailed; no second intro"))
    if prior_sends:
        return False, _block(draft, "generic intro for an already-emailed caterer")
    from app.services.lead_quality import display_name
    subj, body = caterer_intro(display_name(getattr(lead, "company", "") or ""), getattr(lead, "contact_name", "") or "")
    subj = domestic_intro_subject(lead, subj)   # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intro subject
    draft.subject, draft.body, draft.status = subj, body, "DRAFT"
    draft.reason = ((draft.reason or "") + " | 14 Nov: generic caterer intro rewritten to the approved caterer pitch (Hiten 12:57 IST); re-approval via normal gates")[:1000]
    return False, "caterer intro rewritten to the approved caterer pitch; back to DRAFT"


def _block(draft, why):
    draft.status = "BLOCKED_COPY_MISMATCH"
    draft.reason = ((draft.reason or "") + f" | 14 Nov caterer guard: {why}")[:1000]
    return f"caterer guard: {why}"
