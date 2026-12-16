"""Open and finalize CallResult rows; guaranteed call_status writeback.

open_call_attempt()  -- at dial time (after the provider accepted the dispatch)
finalize_call()      -- on EVERY termination path; idempotent per call_id.

finalize_call never raises into the caller's outcome path: the pipeline's
state machine stays the authority for outreach_stage, this module only makes
sure (a) lead.call_status leaves CALLING, (b) the open CallHistory ledger rows
are concluded, and (c) a structured result + ledger event exist.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import inspect

from app.services.call_intelligence.classifier import classify_call, plain_summary
from app.services.call_intelligence.taxonomy import NEVER_RANG_TERMINATIONS
from app.services.call_intelligence.models import CallResult, ensure_for_session
from app.services.call_intelligence.taxonomy import (
    FOLLOW_UP_OUTCOMES, STOP_OUTCOMES, hour_bucket, terminal_call_status_for,
)

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

# Precedence when two sources disagree about the same call: a real report
# from the agent/engine always beats the reconciler's UNKNOWN_NO_RESULT, and a
# founder correction beats everything.
_SOURCE_RANK = {"reconciler": 0, "engine": 1, "voice_agent": 2, "founder": 3}


def new_call_ref(lead_id: int | None) -> str:
    return f"ppp-{lead_id or 0}-{uuid.uuid4().hex[:12]}"


def _utcnow() -> datetime:
    return datetime.utcnow()


def _parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    try:
        s = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    except Exception:  # noqa: BLE001
        try:
            return datetime.utcfromtimestamp(float(value) / (1000.0 if float(value) > 1e11 else 1.0))
        except Exception:  # noqa: BLE001
            return None


def _segment_of(lead) -> tuple[str | None, str | None]:
    bt = (getattr(lead, "segment", None) or getattr(lead, "division", None) or "").strip().lower() or None
    city = (getattr(lead, "city", None) or "").strip().title() or None
    return bt, city


def _local_hour(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(IST).hour


def _has_table(db, name: str) -> bool:
    try:
        return bool(inspect(db.connection()).has_table(name))
    except Exception:  # noqa: BLE001
        return False


def find_result(db, call_id: str | None) -> CallResult | None:
    if not call_id or not ensure_for_session(db):
        return None
    return db.query(CallResult).filter(CallResult.call_id == str(call_id)).first()


def latest_open_result(db, lead_id: int) -> CallResult | None:
    if not ensure_for_session(db):
        return None
    return (db.query(CallResult)
            .filter(CallResult.lead_id == lead_id, CallResult.status == "OPEN")
            .order_by(CallResult.id.desc()).first())


def open_call_attempt(db, lead, *, call_ref: str | None = None, provider: str | None = None,
                      provider_call_id: str | None = None, opener_variant: str | None = None,
                      script_variant: str | None = None, brief: dict | None = None,
                      started_at: datetime | None = None) -> CallResult | None:
    """Record that a dial went out. Idempotent on call_ref."""
    if not ensure_for_session(db):
        return None
    call_ref = call_ref or new_call_ref(getattr(lead, "id", None))
    row = find_result(db, call_ref)
    if row is not None:
        return row
    bt, city = _segment_of(lead)
    started = started_at or _utcnow()
    row = CallResult(
        call_id=call_ref, lead_id=lead.id, provider=provider,
        provider_call_id=(str(provider_call_id) if provider_call_id else None),
        attempt_number=(getattr(lead, "ai_call_count", 0) or 0) + 1,
        status="OPEN", started_at=started, opener_variant=opener_variant,
        script_variant=script_variant, business_type=bt, city=city,
        hour_bucket=hour_bucket(_local_hour(started)),
        brief=_compact_brief(brief), source="dialer", confidence=None,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except Exception:
        return find_result(db, call_ref)
    return row


def _compact_brief(brief: dict | None) -> dict | None:
    if not brief:
        return None
    keep = ("opener_variant", "script_variant", "avoid_openers", "handle_objections",
            "callback", "best_time_window", "prior_call_count", "segment_lessons_used",
            "skip", "prompt_block")
    return {k: brief.get(k) for k in keep if k in brief}


def _conclude_call_history(db, lead, *, fsm_key: str | None, connected: bool | None,
                           duration: float | None, transcript: str | None,
                           summary: str | None, reconciled: bool) -> int:
    """Close any CallHistory row still marked CALLING for this lead."""
    try:
        from app.models.models import CallHistory
    except Exception:  # noqa: BLE001
        return 0
    rows = (db.query(CallHistory)
            .filter(CallHistory.lead_id == lead.id, CallHistory.call_status == "CALLING")
            .order_by(CallHistory.id.desc()).all())
    for i, row in enumerate(rows):
        if reconciled:
            row.call_status = "RECONCILED"
            continue
        row.call_status = "COMPLETED" if connected else "ENDED"
        if i == 0:
            if fsm_key and (row.status or "") == "AI_CALL_ATTEMPTED":
                row.status = f"AI_{fsm_key}"
            if duration is not None and not row.duration:
                row.duration = float(duration)
            if transcript and not getattr(row, "call_transcript", None):
                row.call_transcript = transcript[:20000]
            if summary and not row.summary:
                row.summary = summary[:1000]
    return len(rows)


def _turns_to_text(turns) -> str:
    lines = []
    for t in turns or []:
        if isinstance(t, dict) and str(t.get("role")) in {"user", "assistant"}:
            lines.append(f"{t.get('role')}: {t.get('text') or ''}")
    return "\n".join(lines)


def _next_action(outcome: str, *, callback_window: str | None, lead,
                 now: datetime) -> tuple[str | None, datetime | None]:
    if outcome in STOP_OUTCOMES:
        return "STOP", None
    if outcome == "CALLBACK_REQUESTED":
        when = None
        if callback_window:
            try:
                from app.services.founder_call_pipeline import parse_callback_datetime
                when = parse_callback_datetime(callback_window, now)
            except Exception:  # noqa: BLE001
                when = None
        return "CALLBACK", when or getattr(lead, "ai_retry_after", None)
    if outcome == "SAMPLE_REQUESTED":
        return "FOUNDER_SEND_SAMPLE", None
    if outcome == "CATALOGUE_REQUESTED":
        return "SEND_CATALOGUE", None
    if outcome == "INTERESTED":
        return "FOUNDER_FOLLOW_UP", None
    if outcome in {"NO_ANSWER", "BUSY", "VOICEMAIL", "FAILED", "DISPATCH_FAILED"}:
        return "RETRY_PER_POLICY", getattr(lead, "ai_retry_after", None)
    return "FOUNDER_REVIEW", None


def finalize_call(db, lead, *, fsm_key: str | None = None,
                  termination_reason: str | None = None,
                  source: str = "voice_agent",
                  meta: dict | None = None,
                  transcript: str | None = None,
                  turns: list | None = None,
                  summary: str | None = None,
                  details: dict | None = None,
                  callback_window: str | None = None,
                  sip_status_code: int | None = None,
                  now: datetime | None = None,
                  result_override: dict | None = None) -> CallResult | None:
    """Write the terminal state for this lead's current call. Idempotent.

    Always clears call_status=CALLING, even if the CallResult table cannot
    be written (the writeback is the guarantee; the record is the bonus).
    """
    meta = dict(meta or {})
    now = now or _utcnow()
    reconciled = source == "reconciler"
    turns = turns if turns is not None else meta.get("turns")
    if not transcript and turns:
        transcript = _turns_to_text(turns)

    cls = classify_call(
        fsm_key=fsm_key, termination_reason=termination_reason, turns=turns,
        transcript=transcript, summary=summary, details=details,
        language_hint=meta.get("language"),
        answered=bool(meta.get("answered_at")) or None,
        opener_variant=meta.get("opener_variant"),
    )
    # 13 Nov 2026: transcript mining. Turn what the customer actually said
    # into lessons the NEXT dial's brief carries. Merge-only: never overwrites
    # a tag the classifier already produced, never blocks the writeback.
    try:
        from app.services.call_intelligence.listening import mine as _mine_transcript
        mined = _mine_transcript(transcript)
        if mined:
            if not cls.get("objections") and mined.get("objections"):
                cls["objections"] = list(mined["objections"])
            lessons = dict(cls.get("lessons") or {})
            merged = {}
            for kind in ("worked", "failed"):
                vals = list(lessons.get(kind) or [])
                for v in (mined.get("lessons") or {}).get(kind) or []:
                    if v not in vals:
                        vals.append(v)
                merged[kind] = vals[:8]
            cls["lessons"] = merged
            ev = dict(cls.get("evidence") or {})
            ev.update(mined.get("evidence") or {})
            if mined.get("dnc_request"):
                ev["dnc_request"] = True
            cls["evidence"] = ev
    except Exception as exc:  # noqa: BLE001
        log.warning("transcript mining failed for lead %s: %s", getattr(lead, "id", None), exc)

    if result_override:
        cls.update({k: v for k, v in result_override.items() if v is not None})

    # 1. The guarantee: this lead is no longer CALLING.
    try:
        lead.call_status = terminal_call_status_for(
            cls["outcome"], connected=cls["connected"], reconciled=reconciled)
    except Exception:  # noqa: BLE001
        lead.call_status = "UNKNOWN_NO_RESULT"
    started = _parse_dt(meta.get("started_at"))
    answered = _parse_dt(meta.get("answered_at"))
    ended = _parse_dt(meta.get("ended_at")) or (None if reconciled else now)
    duration = meta.get("duration_seconds")
    if duration is None and answered and ended:
        duration = max(0.0, (ended - answered).total_seconds())
    try:
        if duration is not None:
            lead.call_duration_seconds = float(duration)
        lead.human_answered = bool(cls["connected"]) if cls["connected"] is not None else lead.human_answered
    except Exception:  # noqa: BLE001
        pass
    try:
        _conclude_call_history(db, lead, fsm_key=(fsm_key or "").upper() or None,
                               connected=cls["connected"], duration=duration,
                               transcript=transcript, summary=summary,
                               reconciled=reconciled)
    except Exception as exc:  # noqa: BLE001
        log.warning("call_history conclude failed for lead %s: %s", getattr(lead, "id", None), exc)

    # 2. The structured record.
    if not ensure_for_session(db):
        return None
    call_id = meta.get("call_ref") or meta.get("call_id")
    row = find_result(db, call_id) if call_id else None
    if row is None:
        row = latest_open_result(db, lead.id)
        if row is not None and call_id and row.call_id != call_id:
            # A different attempt's report; only adopt the open row when the
            # caller could not identify its call.
            row = None
    # 23 Oct: the voice server's real SIP result (busy/declined/carrier
    # rejected) is authoritative; the agent's generic "not answered" report
    # that lands after it must never overwrite it.
    if (row is not None and row.status == "FINAL" and source == "voice_agent"
            and sip_status_code is None and cls.get("outcome") == "NO_ANSWER"
            and is_authoritative_sip(row.sip_status_code)):
        lead.call_status = ("DISPATCH_FAILED" if row.outcome == "DISPATCH_FAILED"
                            else terminal_call_status_for(row.outcome, connected=False))
        return row
    # 22 Oct: a call that RANG (agent saw ringing, "not answered: rang Ns") is a
    # NO_ANSWER, never PRE_RING_FAILURE, whichever report lands first.
    _rang = lambda s: (s or "").startswith("not answered: rang")
    if row is not None and row.status == "FINAL":
        if cls.get("termination_reason") in NEVER_RANG_TERMINATIONS and _rang(row.summary):
            return row
        if (_rang(summary) and (row.termination_reason or "") in NEVER_RANG_TERMINATIONS
                and not is_authoritative_sip(row.sip_status_code)):
            cls.update({"outcome": "NO_ANSWER", "termination_reason": "NOT_ANSWERED", "connected": False})
            row.status = "OPEN"
    if row is not None and row.status == "FINAL":
        old_rank = _SOURCE_RANK.get(row.source or "", 1)
        new_rank = _SOURCE_RANK.get(source, 1)
        if new_rank < old_rank or (new_rank == old_rank and row.outcome == cls["outcome"]):
            return row  # duplicate / lower-precedence report: no-op
    if row is None:
        bt, city = _segment_of(lead)
        fallback_id = call_id or (
            f"lead{lead.id}-a{getattr(lead, 'ai_call_count', 0) or 0}-"
            f"{(fsm_key or termination_reason or 'UNKNOWN').upper()}-{now:%Y%m%d%H%M%S}")
        existing = find_result(db, fallback_id)
        if existing is not None:
            return existing
        row = CallResult(call_id=str(fallback_id)[:96], lead_id=lead.id,
                         status="OPEN", business_type=bt, city=city,
                         started_at=started or getattr(lead, "last_call_date", None),
                         attempt_number=getattr(lead, "ai_call_count", None),
                         opener_variant=meta.get("opener_variant"),
                         script_variant=meta.get("script_variant"))
        row.hour_bucket = hour_bucket(_local_hour(row.started_at))
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except Exception:
            existing = find_result(db, fallback_id)
            if existing is not None:
                row = existing

    row.status = "FINAL"
    row.source = source
    row.provider = row.provider or meta.get("provider")
    row.provider_call_id = row.provider_call_id or meta.get("provider_call_id")
    row.room_name = meta.get("room_name") or row.room_name
    row.sip_call_id = meta.get("sip_call_id") or row.sip_call_id
    row.started_at = row.started_at or started
    row.answered_at = answered or row.answered_at
    row.ended_at = ended or row.ended_at
    row.duration_seconds = float(duration) if duration is not None else row.duration_seconds
    row.sip_status_code = sip_status_code if sip_status_code is not None else row.sip_status_code
    row.opener_variant = row.opener_variant or meta.get("opener_variant")
    row.script_variant = row.script_variant or meta.get("script_variant")
    for f in ("outcome", "raw_outcome", "termination_reason", "connected",
              "reached_decision_maker", "objections", "drop_off_turn",
              "drop_off_stage", "turn_count", "user_turn_count", "language",
              "sentiment", "rude_or_complaint", "lessons", "evidence", "confidence"):
        setattr(row, f, cls.get(f))
    # 22 Oct: a decline (SIP 486/600/603 or BUSY termination) is BUSY even when the
    # agent's "rang, not answered" report lands after the dispatcher's busy report.
    if row.outcome == "NO_ANSWER" and (row.sip_status_code in (486, 600, 603) or (row.termination_reason or "") == "BUSY"):
        row.outcome, row.termination_reason = "BUSY", "BUSY"
    na, na_at = _next_action(cls["outcome"], callback_window=callback_window, lead=lead, now=now)
    row.next_action, row.next_action_at = na, na_at
    # 21 Oct: exact final label + score (taxonomy.final_label); low score -> founder review.
    try:
        from app.services.call_intelligence.taxonomy import final_label, LABEL_REVIEW_BELOW
        lbl, score = final_label(outcome=cls.get("outcome"), raw_outcome=cls.get("raw_outcome"),
                                 termination=cls.get("termination_reason"), connected=cls.get("connected"),
                                 objections=cls.get("objections"), confidence=cls.get("confidence"),
                                 details=details or {})
        ev = dict(row.evidence or {})
        ev["final_label"], ev["label_score"] = lbl, round(float(score), 2)
        row.evidence = ev
        if score < LABEL_REVIEW_BELOW and na in ("RETRY_PER_POLICY", None, "FOUNDER_REVIEW"):
            row.next_action = "FOUNDER_REVIEW"
    except Exception as exc:  # noqa: BLE001
        log.warning("final_label failed for lead %s: %s", getattr(lead, "id", None), exc)
    if na == "SEND_CATALOGUE":  # 13 Oct: write back spoken email + approval-queue draft
        try:
            from app.services.call_intelligence.catalogue_followup import on_catalogue_outcome
            on_catalogue_outcome(db, lead, summary=summary, transcript=transcript, details=details)
        except Exception as exc:  # noqa: BLE001
            log.warning("catalogue follow-up failed for lead %s: %s", getattr(lead, "id", None), exc)
    row.summary = plain_summary(cls, summary)
    row.updated_at = now
    db.flush()

    # 14 Oct: log every call where the agent offered the 35% (negotiated) margin.
    try:
        log_margin_35(db, lead, row, turns, transcript)
    except Exception as exc:  # noqa: BLE001
        log.warning("margin-35 check failed for lead %s: %s", getattr(lead, "id", None), exc)

    # 14 Oct: same-day founder callback for a positive call (interest,
    # catalogue/rates/sample request, callback). One PENDING item per lead;
    # surfaced in the hourly-check "attention" data. Kill: FOUNDER_SAMEDAY_CALLBACK=0
    try:
        create_sameday_callback(db, lead, row, now=now)
    except Exception as exc:  # noqa: BLE001
        log.warning("same-day founder callback failed for lead %s: %s", getattr(lead, "id", None), exc)

    # 3. Learning feed (advisory; failures never undo the writeback).
    try:
        feed_ledger(db, row, lead)
    except Exception as exc:  # noqa: BLE001
        log.warning("call result ledger feed failed for lead %s: %s", lead.id, exc)
    return row


def feed_ledger(db, row: CallResult, lead=None, *, update_aggregates: bool = True) -> None:
    """Mirror a FINAL CallResult into the PR #33 event ledger + aggregates."""
    if not _has_table(db, "outreach_events"):
        return
    from app.services.outreach_intelligence.event_ledger import record_event
    from app.services.outreach_intelligence.models import OutreachEvent
    conf = row.confidence or "LOW_CONFIDENCE"
    ledger_conf = "OBSERVED" if conf in {"OBSERVED", "HUMAN_CORRECTED"} else (
        "INFERRED" if conf == "INFERRED" else "LOW_CONFIDENCE")
    idem = f"call_result:{row.id}:{row.outcome}:{ledger_conf}"
    if db.query(OutreachEvent.id).filter(OutreachEvent.idempotency_key == idem).first():
        return  # already mirrored; never double-count an aggregate
    ev = record_event(
        db,
        event_type="CALL_RESULT_RECONCILED" if row.source == "reconciler" else "CALL_RESULT_CAPTURED",
        lead_id=row.lead_id, company=getattr(lead, "company", None), channel="call",
        occurred_at=row.ended_at or row.updated_at, outcome=row.outcome,
        confidence=ledger_conf, message_version=row.opener_variant,
        template_version_id=row.script_variant,
        next_action=row.next_action,
        metadata_json={
            "source": "call_results", "call_result_id": row.id, "call_id": row.call_id,
            "connected": row.connected, "reached_decision_maker": row.reached_decision_maker,
            "objections": row.objections, "drop_off_stage": row.drop_off_stage,
            "drop_off_turn": row.drop_off_turn, "language": row.language,
            "business_type": row.business_type, "city": row.city,
            "hour_bucket": row.hour_bucket, "summary": row.summary,
            "raw_outcome": row.raw_outcome,
        },
        idempotency_key=idem,
    )
    # Reconciled rows are never fed into aggregates (they were either already
    # mirrored from call_outcome_last, or they are "we don't know").
    if (update_aggregates and ledger_conf == "OBSERVED" and row.source != "reconciler"
            and _has_table(db, "outreach_experience_aggregates")):
        from app.services.outreach_intelligence.learning_loop import on_outreach_event
        on_outreach_event(db, ev)


def follow_up_needed(row: CallResult) -> bool:
    return (row.outcome or "") in FOLLOW_UP_OUTCOMES


SAMEDAY_ACTION_TYPE = "FOUNDER_CALLBACK_TODAY"


def create_sameday_callback(db, lead, row, *, now=None):
    """Create a PENDING founder-action item, due end of today IST, when this
    call result is positive. Never for DNC/opted-out leads; idempotent."""
    import os
    from datetime import timedelta
    from app.models.models import ActionQueue
    from app.services.call_intelligence.taxonomy import POSITIVE_OUTCOMES
    if os.getenv("FOUNDER_SAMEDAY_CALLBACK", "1").strip() == "0":
        return None
    if (row.outcome or "") not in POSITIVE_OUTCOMES or row.source == "reconciler":
        return None
    if getattr(lead, "do_not_call", False):
        return None
    existing = (db.query(ActionQueue)
                .filter(ActionQueue.lead_id == lead.id,
                        ActionQueue.action_type == SAMEDAY_ACTION_TYPE,
                        ActionQueue.status == "PENDING").first())
    if existing is not None:
        return existing
    now = now or _utcnow()
    ist = now + timedelta(hours=5, minutes=30)
    due = (ist.replace(hour=21, minute=0, second=0, microsecond=0)
           - timedelta(hours=5, minutes=30))  # 21:00 IST today, stored UTC
    if due <= now:
        due = now + timedelta(hours=2)
    item = ActionQueue(lead_id=lead.id, action_type=SAMEDAY_ACTION_TYPE,
                       priority_score=100.0, due_date=due, status="PENDING",
                       created_at=now)
    db.add(item)
    db.flush()
    try:
        from app.observability import decision as _dec
        _dec("founder.sameday_callback", "CREATED",
             "positive call %s (%s) -> founder callback due %s UTC"
             % (row.call_id, row.outcome, due.strftime("%Y-%m-%d %H:%M")), lead=lead)
    except Exception:  # noqa: BLE001
        pass
    return item


_M35 = __import__("re").compile(r"35\s*(%|percent|pratishat|prateeshat)|paint[ie]+s\s*(%|percent|pratishat)", __import__("re").I)


def log_margin_35(db, lead, row, turns, transcript):
    """Record (decision log + WorkflowEvent MARGIN_35_OFFERED) any call where
    the AGENT said 35%. Distributor-only, cash-linked ceiling; founder audits."""
    said = []
    for t in (turns or []):
        if isinstance(t, dict) and str(t.get("role", "")).lower() == "assistant" and _M35.search(str(t.get("text") or "")):
            said.append(str(t.get("text"))[:300])
    if not said and not turns and transcript and _M35.search(transcript):
        said.append("(transcript) " + transcript[:300])
    if not said:
        return False
    from app.models.models import WorkflowEvent
    db.add(WorkflowEvent(lead_id=lead.id, event_type="MARGIN_35_OFFERED", actor="AI_CALL",
                         channel="phone", payload={"call_id": row.call_id, "segment": getattr(lead, "segment", None),
                                                   "lines": said[:5]},
                         occurred_at=_utcnow()))
    try:
        from app.observability import decision as _dec
        _dec("ai_call.margin_35", "OFFERED", "35%% margin offered on call %s (segment=%s)"
             % (row.call_id, getattr(lead, "segment", None)), lead=lead)
    except Exception:  # noqa: BLE001
        pass
    return True


# 23 Oct: voice-server SIP finals that mean "did not simply ring out".
# 408/480/487 are genuine ring-outs (NO_ANSWER) and are NOT authoritative here.
RING_OUT_SIP = frozenset({408, 480, 487})
BUSY_SIP = frozenset({486, 600, 603})


def is_authoritative_sip(code) -> bool:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return False
    return 400 <= c < 700 and c not in RING_OUT_SIP


def pre_ring_summary(code, term: str = "PRE_RING_FAILURE", old: str | None = None) -> str:
    """3 Nov fix 1: the call-log wording for a dial that failed before ringing."""
    head = f"PRE_RING_FAILURE: SIP {code}" if code is not None else f"PRE_RING_FAILURE ({term or 'no SIP code'})"
    txt = head + " - carrier rejected/failed the call before it rang; not a no-answer"
    if old:
        txt += f" [agent had logged: {old[:120]}]"
    return txt[:1000]


def relabel_pre_ring_history(db, lead, *, code=None, term: str = "PRE_RING_FAILURE",
                             around=None, window_min: int = 15) -> int:
    """Relabel the agent's NO_ANSWER call_history row ("not answered: ...") of a
    dial the voice server reports as never rang. Only rows within window_min of
    the call result and still saying "not answered" are touched. Idempotent."""
    from app.models.models import CallHistory
    around = around or _utcnow()
    lo, hi = around - timedelta(minutes=window_min), around + timedelta(minutes=window_min)
    rows = (db.query(CallHistory)
              .filter(CallHistory.lead_id == lead.id,
                      CallHistory.status == "AI_NO_ANSWER",
                      CallHistory.summary.like("not answered:%"),
                      CallHistory.call_date >= lo, CallHistory.call_date <= hi)
              .order_by(CallHistory.id.desc()).limit(1).all())
    for h in rows:
        h.summary = pre_ring_summary(code, term, h.summary)
        h.status = "DISPATCH_FAILED"
        h.call_status = "DISPATCH_FAILED"
    return len(rows)


def _is_generic_no_answer(row) -> bool:
    return (row is not None and row.status == "FINAL" and row.source == "voice_agent"
            and row.outcome == "NO_ANSWER" and row.sip_status_code is None
            and (row.termination_reason or "") in ("", "NOT_ANSWERED"))


def correct_generic_no_answer(db, lead, *, call_ref: str, reason: str,
                              sip_status_code=None, detail: str | None = None,
                              now: datetime | None = None) -> dict | None:
    """23 Oct: the agent's generic NO_ANSWER landed before the voice server's
    real SIP result. Relabel the row with the authoritative result:
      * BUSY / 486 / 600 / 603  -> BUSY (it rang; attempt stays counted)
      * never-rang / carrier reject (PRE_RING_FAILURE, SIP_ERROR 4xx/5xx)
        -> DISPATCH_FAILED, attempt given back once, SIP 400/404/484 and
        repeated 503 quarantine exactly like release_never_rang()
      * 408/480/487 -> stays NO_ANSWER, SIP code filled in.
    Idempotent. Returns None when nothing to correct."""
    from app.services.call_intelligence.never_rang import (
        SIP_INVALID, SIP_NUMBER_REJECTED, retry_hours, sip_reject_is_final)
    row = find_result(db, call_ref) if call_ref else None
    if row is None or row.lead_id != lead.id or not _is_generic_no_answer(row):
        return None
    try:
        code = int(sip_status_code) if sip_status_code is not None else None
    except (TypeError, ValueError):
        code = None
    reason = (reason or "").upper()
    now = now or _utcnow()
    ev = dict(row.evidence or {})
    ev["corrected_from"] = {"outcome": row.outcome, "termination_reason": row.termination_reason,
                            "at": now.isoformat(), "by": "voice_server_sip"}
    if reason == "BUSY" or code in BUSY_SIP:
        row.outcome, row.termination_reason = "BUSY", "BUSY"
        row.sip_status_code = code if code is not None else row.sip_status_code
        lead.call_status = terminal_call_status_for("BUSY", connected=False)
        kind = "BUSY"
    elif reason in NEVER_RANG_TERMINATIONS or (reason == "SIP_ERROR" and is_authoritative_sip(code)):
        term = reason if reason in NEVER_RANG_TERMINATIONS else "PRE_RING_FAILURE"
        row.outcome, row.termination_reason = "DISPATCH_FAILED", term
        row.connected, row.confidence = False, "LOW_CONFIDENCE"
        row.sip_status_code = code
        if not ev.get("attempt_released"):
            cnt = getattr(lead, "ai_call_count", 0) or 0
            if cnt > 0:
                lead.ai_call_count = cnt - 1
            ev["attempt_released"] = True
        lead.ai_retry_after = now + timedelta(hours=retry_hours())
        lead.call_status = "DISPATCH_FAILED"
        trust = getattr(lead, "phone_trust", None) or ""
        if trust not in ("INVALID", "SHARED_QUARANTINE"):
            if code in SIP_NUMBER_REJECTED and sip_reject_is_final(db, lead, code, now=now, exclude_id=row.id):
                lead.phone_trust = SIP_INVALID
            elif code == 503:
                prior = (db.query(CallResult).filter(CallResult.lead_id == lead.id,
                         CallResult.sip_status_code == 503, CallResult.id != row.id).count())
                # 3 Nov fix 1: same rule as release_never_rang - never if it ever rang.
                from app.services.call_intelligence.never_rang import number_has_rung
                if prior >= 1 and not number_has_rung(db, lead, exclude_id=row.id):
                    lead.phone_trust = SIP_INVALID
        # 3 Nov 2026 fix 1 (Hiten 11:49 IST): the agent's "not answered: rang Ns"
        # call_history row for this dial is relabelled too, so the call log shows
        # the SIP code / PRE_RING_FAILURE instead of a no-answer that never rang.
        try:
            ev["history_relabelled"] = relabel_pre_ring_history(
                db, lead, code=code, term=term, around=row.created_at or now)
        except Exception as exc:  # noqa: BLE001
            log.warning("call_history relabel failed for lead %s: %s", lead.id, exc)
        kind = "DISPATCH_FAILED"
    elif code in RING_OUT_SIP:
        row.sip_status_code = code
        kind = "NO_ANSWER"
    else:
        return None
    row.evidence = ev
    if detail:
        row.summary = (f"{kind}: {detail}")[:1000]
    row.updated_at = now
    db.flush()
    log.info("call %s relabelled NO_ANSWER -> %s from voice-server SIP %s", call_ref, kind, code)
    return {"corrected": kind, "sip_status_code": code}
