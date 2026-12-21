"""
Automatic outreach approval (29 Oct 2026, Hiten 3:21 PM IST, relayed by architect):
"Fully automatic: send emails and WhatsApp without my approval, within the limits".

This does NOT impersonate the founder. It is a separate, explicit, env-gated
path that marks a draft AUTO_APPROVED (approved_by=APPROVED_BY) and records an
OUTREACH_APPROVED event with actor AUTO_ACTOR -- only after every gate below
passes. send_queue counts AUTO_ACTOR approvals and AUTO_APPROVED drafts only
while OUTREACH_AUTO_SEND=1, and re-runs these gates at send time, so the
rollback is: set OUTREACH_AUTO_SEND=0 (restart purity-worker/purity-api).

  OUTREACH_AUTO_SEND        0   master switch (default OFF)
  AUTO_SEND_HOLD_LEAD_IDS       extra comma list held out of automatic sends
  WA_AUTO_TEMPLATES         pb_b2b_fullrange_hinglish  Meta-approved template(s)

Gates (all fail closed):
  content  : wording_gate (samples, 100%, freeze-dried Bold/Ultra, Ultra no-chicory)
             + any 'sample'/'tasting' + Ultra Blend / Variety Box never 'pure' or
             'no chicory' + Ultra Blend must be described with chicory
             + no 'small/paid first order', no 'no MOQ'
             + warm_followup extra rules (no trial orders, no 'replace supplier')
             + any '[[' marker -> HOLD for Hiten (never sent)
  lead     : email on file, recipient matches, not do_not_call, not opted out,
             not supplier, trust may_send, bounce/suppression guard, phone not on
             block list / DND / hard block, 7-day per-domain rule, hold lists,
             lead 1245 always held, decision engine says SEND
  volume   : only 09:30-19:00 IST Mon-Sat; never more outstanding approvals than
             EMAIL_DAILY_CAP minus today's sends (pacing itself stays in
             human_pace / email_sender / send_queue.drain)
Statuses BLOCKED_* (incl. the 385 BLOCKED_AUTO_APPROVAL / BLOCKED_NOT_SENDABLE
and BLOCKED_LOW_TRUST) are never read: only DRAFT / PENDING / EDITED are candidates.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
AUTO_ACTOR = "AUTO_SEND"
APPROVED_BY = "auto (Hiten 29 Oct 3:21 PM)"
AUTO_STATUS = "AUTO_APPROVED"
CANDIDATE_STATUSES = ("DRAFT", "PENDING", "EDITED")
LIVE_APPROVED = ("FOUNDER_APPROVED", "APPROVED", "QUEUED", "SENDING", AUTO_STATUS)
ALWAYS_HELD = {1245}          # do_not_call, blocked (Hiten)
# 14 Nov 2026, 18:37 IST (Hiten): the auto-send window ends at 19:00 IST.
# It had been tightened to 18:30 earlier that day (commit a079587); Hiten
# confirmed 7 PM is the intended end. 09:30-19:00 IST Mon-Sat.
START, END = dtime(9, 30), dtime(19, 30)  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.


def _on(name, default="0") -> bool:
    return (os.getenv(name, default) or default).strip().lower() in {"1", "true", "yes", "on"}


def enabled() -> bool:
    return _on("OUTREACH_AUTO_SEND", "0")


def hiten_queue_on() -> bool:
    """Hiten approve-first queue. Default OFF. Not stored in .env.
    30 Nov 2026 staging: see hiten_approve_queue.py. Live deploy only after 19:00 IST.
    """
    try:
        from app.services.hiten_approve_queue import enabled as _hq
        return _hq()
    except Exception:
        # Module missing: honour the env/file only if explicitly on (fail closed
        # at send time via send_time_check when the flag is 1).
        return _on("SERVER_APPROVE_QUEUE", "0")


def hold_ids() -> set:
    out = set(ALWAYS_HELD)
    for var in ("AUTO_SEND_HOLD_LEAD_IDS", "EMAIL_HOLD_LEAD_IDS"):
        for x in (os.getenv(var, "") or "").split(","):
            x = x.strip()
            if x.isdigit():
                out.add(int(x))
    return out


def in_window(now=None) -> bool:
    n = (now or datetime.now(IST)).astimezone(IST)
    if n.weekday() == 6:
        try:
            from app.services.business_hours import sunday_followup_open
            return sunday_followup_open(n)
        except Exception:  # noqa: BLE001
            return dtime(11, 0) <= n.time() < dtime(18, 0)
    return n.weekday() <= 5 and START <= n.time() < END


# ------------------------------------------------------------------ content
_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n")
_ULTRA = re.compile(r"\bultra\s*blend\b", re.I)
_VARIETY = re.compile(r"\bvariety\s*(box|pack)\b", re.I)
_PURE = re.compile(r"\bpure\b|\bno\s+chicory\b|\bchicory[\s-]*free\b|\bwithout\s+chicory\b|\bzero\s+chicory\b", re.I)
_CHICORY = re.compile(r"chicory", re.I)
_BANNED = [
    (re.compile(r"\bsamples?\b", re.I), "mentions samples (never offered)"),
    (re.compile(r"\btasting\b", re.I), "mentions tasting (never offered)"),
    (re.compile(r"100\s*(%|percent|per\s*cent)", re.I), "says 100% (say 'pure coffee')"),
    (re.compile(r"\b(small\s+)?(paid\s+)?first\s+order\b", re.I), "'first order' line is not used"),
    (re.compile(r"\bno\s+moq\b|\bno\s+minimum\s+order", re.I), "'no MOQ' line is not used"),
]


def content_check(subject: str, body: str) -> tuple[str, str]:
    """('OK'|'HOLD'|'BLOCK', why). HOLD = needs Hiten (markers); BLOCK = bad copy."""
    text = f"{subject or ''}\n{body or ''}"
    if "[[" in text or "]]" in text:
        return "HOLD", "contains a [[ ]] marker for Hiten to fill"
    try:
        from app.services import wording_gate
        ok, why = wording_gate.check(subject or "", body or "")
    except Exception as exc:  # noqa: BLE001
        return "BLOCK", f"wording gate unavailable ({exc.__class__.__name__})"
    if not ok:
        return "BLOCK", why
    for rx, why in _BANNED:
        if rx.search(text):
            return "BLOCK", why
    try:
        from app.services.warm_followup import _EXTRA_BANNED
        for rx, why in _EXTRA_BANNED:
            if rx.search(text):
                return "BLOCK", why
    except Exception:  # noqa: BLE001
        return "BLOCK", "warm wording rules unavailable"
    ultra_ok = False
    for s in (x.strip() for x in _SPLIT.split(text)):
        if not s:
            continue
        if _ULTRA.search(s):
            if _PURE.search(s):
                return "BLOCK", "Ultra Blend called pure / no chicory (it contains chicory)"
            if _CHICORY.search(s):
                ultra_ok = True
        if _VARIETY.search(s) and _PURE.search(s):
            return "BLOCK", "Variety Box called pure / no chicory (it includes Ultra Blend)"
    if _ULTRA.search(text) and not ultra_ok:
        return "BLOCK", "Ultra Blend mentioned without saying it contains chicory"
    return "OK", ""


# ------------------------------------------------------------------ lead
def lead_check(db, lead, recipient: str = "", decision: bool = True) -> tuple[bool, str]:
    if lead is None:
        return False, "lead not found"
    if lead.id in hold_ids():
        return False, "on the hold list"
    email = (getattr(lead, "email", "") or "").strip().lower()
    if not email:
        return False, "no email on file"
    if recipient and recipient.strip().lower() != email:
        return False, "draft recipient differs from the lead's current email"
    if bool(getattr(lead, "do_not_call", False)):
        return False, "do_not_call"
    for attr, bad in (("contact_status", {"OPTED_OUT", "DO_NOT_CONTACT"}),
                      ("status", {"OPT_OUT", "DO_NOT_CONTACT", "UNSUBSCRIBED"}),
                      ("consent_status", {"OPT_OUT", "REVOKED"})):
        if (getattr(lead, attr, "") or "").upper() in bad:
            return False, f"{attr}={(getattr(lead, attr, '') or '').upper()}"
    # Channel-specific authorization is mandatory: general CRM trust or
    # WhatsApp/call consent must never authorize email to this address.
    try:
        from types import SimpleNamespace
        from app.services.outbound_cohort import email_refusal
        refusal = email_refusal(SimpleNamespace(lead_id=lead.id, to_email=email), db)
        if refusal:
            return False, f"email channel authorization: {refusal}"
    except Exception as exc:  # fail closed if evidence lookup is unavailable
        return False, f"email authorization gate unavailable ({exc.__class__.__name__})"
    try:
        from app.services.supplier_guard import is_supplier
        sup, why = is_supplier(lead)
        if sup:
            return False, f"supplier ({why})"
        from app.services.trust_promoter import may_send
        ok, why = may_send(lead)
        if not ok:
            return False, f"trust: {why}"
        from app.services.bounce_guard import check as bounce
        ok, why = bounce(email, db)
        if not ok:
            return False, f"bounce/suppression: {why}"
        from app.services.whatsapp_pacer import number_suppressed
        for num in {getattr(lead, a, "") for a in ("phone", "whatsapp_number", "consent_phone")}:
            if num:
                why = number_suppressed(num)
                if why in ("hard-blocked", "on the block list / DND"):
                    return False, f"phone {why}"
        from app.services import domain_rule
        ok, why = domain_rule.check(db, email)
        if not ok:
            return False, why
        if decision:
            from app.services.decision_engine import evaluate_next_action
            d = evaluate_next_action(lead, db)
            if d.get("action") != "SEND":
                return False, f"decision engine: {d.get('action')} ({str(d.get('reason'))[:120]})"
    except Exception as exc:  # noqa: BLE001  fail closed
        return False, f"gate unavailable ({exc.__class__.__name__})"
    return True, "ok"


# ------------------------------------------------------------------ email
def outstanding(db) -> int:
    """Auto approvals not yet sent or revoked."""
    from app.models.models import EmailDraft
    return db.query(EmailDraft).filter(EmailDraft.status == AUTO_STATUS).count()


def room(db) -> int:
    from app.services import human_pace
    if not human_pace.email_sending_enabled()[0]:
        return 0  # 3 Nov: EMAIL_SENDING_ENABLED off -> approve nothing
    # 16 Nov 2026 (Hiten 9:13/9:14 PM IST): server approvals use the DOMESTIC lane
    # (20, or lower via EMAIL_DAILY_CAP) inside the 30/day total; live reservations count.
    res = human_pace.reserved_counts()
    dom_left = human_pace.domestic_cap() - human_pace.domestic_count() - res["DOMESTIC"]
    tot_left = human_pace.EMAIL_DAILY_HARD_MAX - human_pace.daily_count() - res["DOMESTIC"] - res["EXPORT"]
    return max(0, min(dom_left, tot_left) - outstanding(db))


def evaluate_email(db, dry_run: bool = True, now=None, limit: int | None = None) -> dict:
    """Walk open drafts; approve (or, in dry_run, report) the ones that pass."""
    from app.models.models import B2BLead, EmailDraft
    rep = {"window_open": in_window(now), "room": room(db), "approved": [], "would_approve": [],
           "held_markers": [], "blocked_content": [], "blocked_lead": [], "skipped_dup_lead": 0,
           "skipped_dup_address": 0}
    from app.services.ai_call_cycle import BUYING_INTENT_CASE
    from app.services.lead_ordering import ring_category_small_order_clauses
    # Ordering: ring > category > new/small, then buying intent & draft age
    drafts = (db.query(EmailDraft)
              .outerjoin(B2BLead, EmailDraft.lead_id == B2BLead.id)
              .filter(EmailDraft.status.in_(CANDIDATE_STATUSES))
              .order_by(*ring_category_small_order_clauses(now_utc=now),
                        BUYING_INTENT_CASE.asc(),
                        EmailDraft.created_at.asc(), EmailDraft.id.asc()).all())
    seen = set()
    # 14 Nov 2026: dedupe by RECIPIENT ADDRESS, not just by lead. 26 leads shared
    # hello@more.in and each got its own draft, so the same inbox could be
    # contacted 26 times. One decision per mailbox, whatever the lead count.
    seen_addr = set()
    addr_blocked = set()
    for (raw,) in (db.query(B2BLead.email)
                   .join(EmailDraft, EmailDraft.lead_id == B2BLead.id)
                   .filter(EmailDraft.status.in_(LIVE_APPROVED),
                           B2BLead.email.isnot(None))):
        if raw:
            addr_blocked.add(raw.strip().lower())
    try:
        from datetime import timedelta
        gap_h = float(os.getenv("EMAIL_LEAD_MIN_GAP_HOURS", "72") or 72)
        cutoff = datetime.utcnow() - timedelta(hours=gap_h)
        for (raw,) in (db.query(B2BLead.email)
                       .join(EmailDraft, EmailDraft.lead_id == B2BLead.id)
                       .filter(EmailDraft.status == "SENT",
                               EmailDraft.sent_at.isnot(None),
                               EmailDraft.sent_at >= cutoff,
                               B2BLead.email.isnot(None))):
            if raw:
                addr_blocked.add(raw.strip().lower())
    except Exception:  # a broken gap read must not stop approvals
        pass
    budget = rep["room"] if limit is None else min(rep["room"], limit)
    for d in drafts:
        verdict, why = content_check(d.subject, d.body)
        if verdict == "HOLD":
            rep["held_markers"].append(d.id); continue
        if verdict == "BLOCK":
            rep["blocked_content"].append((d.id, why)); continue
        if d.lead_id in seen:
            rep["skipped_dup_lead"] += 1; continue
        if db.query(EmailDraft.id).filter(EmailDraft.lead_id == d.lead_id,
                                          EmailDraft.status.in_(LIVE_APPROVED)).first():
            rep["skipped_dup_lead"] += 1; continue
        lead = db.query(B2BLead).filter(B2BLead.id == d.lead_id).first()
        addr = ((d.recipient or getattr(lead, "email", "") or "") or "").strip().lower()
        if addr and (addr in seen_addr or addr in addr_blocked):
            rep["skipped_dup_address"] += 1; continue
        ok, why = lead_check(db, lead, d.recipient or "")
        if not ok:
            rep["blocked_lead"].append((d.id, why)); continue
        # 23 Nov 2026: HoReCa automatic emails go out ONLY on Wednesday.
        # Replies to warm leads still go out on any day.
        from app.services.festive_priority import is_category_match
        is_horeca = is_category_match(lead, "horeca")
        is_warm = (getattr(d, "follow_up_type", "") in ("warm_reply", "warm_followup")
                   or (getattr(lead, "status", "") or "").upper() in ("REPLIED", "WARM", "HOT"))
        now_ist = (now or datetime.now(IST)).astimezone(IST)
        if now_ist.weekday() == 6 and not is_warm:
            rep["blocked_lead"].append((d.id, "Sunday is follow-up only - no new/cold emails"))
            continue
        if is_horeca and not is_warm and _on("AUTO_SEND_CATEGORY_DAY_GATE", "1") and now_ist.weekday() != 2:
            rep["blocked_lead"].append((d.id, "HoReCa automatic emails go out only on Wednesday"))
            continue
        # 2 Dec 2026 (Hiten t372u, funnel fix 3): cold automatic emails follow the
        # SAME category day as calling (config/category_call_days.json via
        # cold_retry_policy.category_call_day); ordering above is already
        # ring > category-day > new/small. Leads whose category has no day stay
        # eligible (ordered last) - only a known OTHER day defers a draft, and
        # bean/espresso-only specialty cafes are held. Warm replies are exempt.
        # Kill switch: AUTO_SEND_CATEGORY_DAY_GATE=0.
        if not is_warm and _on("AUTO_SEND_CATEGORY_DAY_GATE", "1"):
            try:
                from app.services import cold_retry_policy as _crp
                if _crp.is_bean_only_cafe(lead):
                    rep["blocked_lead"].append((d.id, "bean/espresso-only specialty cafe - not an instant-coffee fit"))
                    continue
                # B2BLead.segment defaults to "corporate"; a lead with no
                # searched_category/division and only that default has no
                # real category, so it is not deferred (stays eligible, last).
                _explicit = any((str(getattr(lead, _a, "") or "").strip().lower() not in ("", "unknown"))
                                for _a in ("searched_category", "division"))
                _seg = str(getattr(lead, "segment", "") or "").strip().lower()
                if not _explicit and _seg in ("", "unknown", "corporate"):
                    _day, _grp = None, "default segment only"
                else:
                    _day, _grp = _crp.category_call_day(lead)
            except Exception:  # noqa: BLE001 - fail closed for this draft only
                rep["blocked_lead"].append((d.id, "category day unavailable - deferred"))
                continue
            _days = getattr(_crp, "category_call_days", None)
            if callable(_days):
                _ds, _grp2 = _days(lead)
                _grp = _grp2 or _grp
                if _ds and now_ist.weekday() not in _ds:
                    names = "/".join(_crp.DAY_NAMES[i] for i in _ds)
                    rep.setdefault("deferred_category_day", []).append((d.id, "%s day is %s" % (_grp, names)))
                    continue
            elif _day is not None and _day != now_ist.weekday():
                rep.setdefault("deferred_category_day", []).append((d.id, "%s day is %s" % (_grp, _crp.DAY_NAMES[_day])))
                continue
        seen.add(d.lead_id)
        if addr:
            seen_addr.add(addr)
        rep["would_approve"].append(d.id)
        if dry_run or not enabled() or not rep["window_open"] or len(rep["approved"]) >= budget:
            continue
        if hiten_queue_on():
            # 17 Dec 2026 (Hiten 2:09 PM IST, pt447u): first-touch PB intro emails need no
            # founder approval. Flag FIRST_TOUCH_INTRO_NO_APPROVAL (default OFF). Every gate
            # above has already passed; follow-ups and anything not provably first-touch
            # still go to the approve-first queue exactly as before.
            try:
                from app.services import first_touch_intro as _fti
                _ft_skip = _fti.skip_approval(db, lead, d)
            except Exception:  # noqa: BLE001 - fail closed: keep the approval requirement
                _ft_skip = False
            if _ft_skip:
                approve_email(db, lead, d)
                d.reason = ((d.reason or "") + " | first-touch intro: founder approval not required (Hiten 17 Dec 2:09 PM IST)")[:1000]
                rep["approved"].append(d.id)
                rep.setdefault("first_touch_intro_auto", []).append(d.id)
                continue
            # Do not AUTO_APPROVE. Queue the exact draft for Hiten. Not a send.
            try:
                from app.services.hiten_approve_queue import submit_email_draft
                addr = addr or ((d.recipient or getattr(lead, "email", "") or "") or "").strip().lower()
                from app.services.hiten_approve_queue import lead_source_url
                ev = submit_email_draft(addr, d.subject, d.body, bot="SERVER_AUTO_SEND",
                                        lead_id=getattr(lead, "id", None),
                                        draft_id=getattr(d, "id", None),
                                        source_url=lead_source_url(lead, d))
                rep.setdefault("queued_for_hiten", []).append({"draft_id": d.id, "queue_id": ev.get("id")})
            except Exception as e:
                # Fail closed: leave the draft as a candidate, do not AUTO_APPROVE.
                rep.setdefault("queue_submit_failed", []).append((d.id, e.__class__.__name__))
            continue
        approve_email(db, lead, d)
        rep["approved"].append(d.id)
    if not dry_run and rep["approved"]:
        db.commit()
    return rep


def approve_email(db, lead, draft) -> None:
    from app.models.models import WorkflowEvent
    now = datetime.utcnow()
    draft.status = AUTO_STATUS
    draft.approved_at = now
    draft.reason = ((draft.reason or "") + f" | approved_by: {APPROVED_BY}")[:1000]
    db.add(WorkflowEvent(lead_id=lead.id, event_type="OUTREACH_APPROVED", actor=AUTO_ACTOR,
                         channel="approval",
                         payload={"to": lead.email, "touch": draft.follow_up_type or "",
                                  "draft_id": draft.id, "approved_by": APPROVED_BY,
                                  "approved_at": now.isoformat()},
                         occurred_at=now))


def send_time_check(db, lead, draft) -> tuple[bool, str]:
    """Re-run every gate immediately before an AUTO_APPROVED draft is sent."""
    if not enabled():
        return False, "OUTREACH_AUTO_SEND is off"
    verdict, why = content_check(draft.subject, draft.body)
    if verdict != "OK":
        return False, f"content {verdict}: {why}"
    if hiten_queue_on():
        blocked = None
        try:
            from app.services import first_touch_intro as _fti
            _ft_skip = _fti.skip_approval(db, lead, draft)
        except Exception:  # noqa: BLE001 - fail closed
            _ft_skip = False
        if _ft_skip:
            # first-touch intro: no founder approval needed; all other send-time gates still run below
            return lead_check(db, lead, draft.recipient or "", decision=False)
        try:
            from app.services.hiten_approve_queue import send_time_block
            blocked = send_time_block(lead, draft)
        except Exception as e:
            blocked = (f"BLOCK approval queue unreadable ({e.__class__.__name__}) "
                       f"- not sending while SERVER_APPROVE_QUEUE=1")
        if blocked:
            return False, blocked
    return lead_check(db, lead, draft.recipient or "", decision=False)


# ------------------------------------------------------------------ whatsapp
def wa_templates() -> set:
    base = {t.strip() for t in (os.getenv("WA_AUTO_TEMPLATES", "pb_b2b_fullrange_hinglish") or "").split(",")
            if t.strip()}
    # 14 Nov 2026: the office template joins only once Meta-approved AND routed in the flow.
    from app.services.wa_template_router import with_office
    return with_office(base)


def evaluate_whatsapp(db, dry_run: bool = True, only_source: str | None = None, only_ids=None) -> dict:
    """Auto-approve PENDING WhatsApp drafts that are the FIRST message to a
    call-consented lead and use a Meta-approved template. Nudges stay with Hiten.
    The pacer tick (cron) still sends at most one per tick with 3-12 min gaps."""
    from app.models.models import B2BLead
    from app.services import whatsapp_drafts, whatsapp_pacer
    rep = {"approved": [], "would_approve": [], "blocked": []}
    default_tpl = sorted(wa_templates())[0] if wa_templates() else ""
    for did, v in whatsapp_drafts.all_drafts().items():
        if v.get("status") != "PENDING":
            continue
        if only_source and (v.get("params") or {}).get("source") != only_source:
            continue
        if only_ids is not None and did not in only_ids:
            continue
        if not dry_run and not in_window():
            rep["blocked"].append((did, "outside 09:30-19:30 IST Mon-Sat")); continue
        lead = db.query(B2BLead).filter(B2BLead.id == v.get("lead_id")).first()
        params = v.get("params") or {}
        ftype = params.get("followup_type") or "first"
        if lead is None:
            rep["blocked"].append((did, "lead not found")); continue
        if lead.id in hold_ids():
            rep["blocked"].append((did, "on the hold list")); continue
        # 15 Dec 2026 (Hiten pt441u): a lead who asks for the catalogue on WhatsApp again on a
        # later AI call gets it after that call (call_catalogue_autosend); every gate below stays.
        if ftype not in ("first", "warm_followup", "call_catalogue_request"):
            rep["blocked"].append((did, f"{ftype}: nudges stay with Hiten")); continue
        if params.get("flags"):
            rep["blocked"].append((did, "has founder-fill flags")); continue
        tpl = v.get("template_key") or ""
        if tpl not in wa_templates():
            if ftype == "warm_followup" and default_tpl:
                tpl = default_tpl          # the first warm message goes out as the approved full-range template
            else:
                rep["blocked"].append((did, f"template {tpl!r} is not Meta-approved")); continue
        ok, why = whatsapp_pacer.eligible(db, lead)
        if not ok:
            rep["blocked"].append((did, why)); continue
        rep["would_approve"].append(did)
        if dry_run or not enabled():
            continue
        whatsapp_drafts.auto_approve(did, APPROVED_BY, tpl)
        rep["approved"].append(did)
    return rep
