r"""
Which voice agent places the call. One selection point, not two.

There is one voice adapter:

    nuraveda_provider  Nuraveda / Mesh Pilot, LiveKit + SIP or Twilio trunk

There were two. voice_provider (Bolna over Exotel) was removed once Nuraveda
became the voice agent; keeping a second adapter that nobody configures is how
a config gate ends up validating one provider while the code dials another.

This module stays even with one provider, because it owns two things that
should not move into an adapter: CallResult, and the rule that an unknown
VOICE_PROVIDER is refused rather than guessed.

Before this module the choice was made by whoever happened to be writing the
call site, which is how a system ends up dialling through one provider while
its configuration gate validates the other — precisely what
calling_agent.trigger_vapi_call did: it checked BOLNA credentials and then
POSTed to VAPI.

So the provider is named once, in config, and every dial goes through here.

    VOICE_PROVIDER=nuraveda    (default, and currently the only one)

What this module does NOT do
----------------------------
It does not decide who may be called. Neither do the adapters. Permission is
decided upstream, once, for every AI call:

    founder_call_pipeline.may_place_ai_call()

There is no separate consented-call path: email/WhatsApp consent is not
consent to be called. A router that also re-checked consent would be a second
opinion on one question, and the two would eventually disagree. Its whole job is to turn
"place this call" into the right adapter's idea of that sentence.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, timezone
from typing import Any


@dataclass(frozen=True)
class CallResult:
    """What a voice adapter reports back. One shape, so callers do not branch.

    This lived in voice_provider (the Bolna adapter). When Bolna was removed
    the contract had to outlive it — a shared result type owned by one of the
    implementations is a dependency waiting to break, which is exactly what
    happened here.

    `placed` means the provider ACCEPTED the call. It never means anyone
    answered.
    """
    placed: bool
    provider_call_id: str = ""
    error: str = ""
    raw: dict | None = None


NURAVEDA = "nuraveda"
PROVIDERS = (NURAVEDA,)


def active() -> str:
    """The configured provider. An unknown name is refused, not guessed."""
    return (os.getenv("VOICE_PROVIDER", "") or NURAVEDA).strip().lower()


def _adapter(name: str):
    from app.services import nuraveda_provider as mod
    return mod


def config_status() -> tuple[bool, str]:
    """Could a call actually be placed right now, and if not, what is missing?

    Reported for the ACTIVE provider only. Listing what the other one needs
    would be noise at best and a false green at worst.
    """
    name = active()
    if name not in PROVIDERS:
        return False, (f"VOICE_PROVIDER={name!r} is not a known provider; "
                       f"expected one of {', '.join(PROVIDERS)}")
    ok, detail = _adapter(name).config_status()
    return ok, f"{name}: {detail}"


def idempotency_key(lead) -> str:
    """One call per lead per day, stable across retries.

    Both services dedupe on a caller-supplied key, so an unstable one turns a
    retry into a second phone ringing in the same shop.
    """
    key = f"purity-lead-{getattr(lead, 'id', 'x')}-{date.today():%Y%m%d}"
    # 23 Nov 2026 (Hiten: "3 a day: 1 morning, 1 afternoon, 1 evening"): the
    # category-day retry policy allows one dial per slot, so the afternoon and
    # evening slots get their own key (the morning key is unchanged). Still one
    # ring per lead per slot; the per-lead gates decide whether a slot is used.
    try:
        from datetime import datetime as _dt
        from app.services import cold_retry_policy as _crp
        if _crp.enabled():
            _slot = _crp.slot_of(_crp.to_ist(_dt.utcnow()))
            if _slot:
                key += f"-s{_slot}"
    except Exception:  # noqa: BLE001 - keep the per-day key
        pass
    return key


def _flag(name: str, default: str = "0") -> bool:
    return (os.getenv(name, default) or default).strip().lower() in ("1", "true", "yes", "on")


def calling_switched_on() -> bool:
    """Process-wide arming switch. Default OFF.

    Distinct from AI_CALLING_KILL_SWITCH: that is an emergency stop.
    This is the production arm. Both must allow a dial.
    """
    return _flag("AI_CALLING_ENABLED")


def kill_switch_engaged() -> bool:
    """Global stop for every outbound AI voice call, cold or consented.

    Not a consent opinion — a consent opinion answers "may THIS lead be
    called"; this answers "is calling switched on for anyone right now".
    Checked here, in the one function every dial (cold and consented alike)
    already passes through, rather than in may_place_ai_call() — that gate
    only covers the cold path, and a kill switch that missed the consented
    path would not be one.
    """
    return _flag("AI_CALLING_KILL_SWITCH", default="")


def place_call(lead, *, context: dict[str, Any] | None = None,
               dry_run: bool = False, scheduled_at=None, db=None) -> CallResult:
    """Dial through whichever provider is configured.

    The lead is used for context and for the idempotency key. It is NOT used
    to decide permission — see the module docstring.

    scheduled_at is an explicit override of the provider's normal dispatch
    delay (nuraveda defaults to CALL_DELAY_MS, ~10 minutes, DND-rolled). It
    exists for an operator-requested immediate test call, not for routine
    dispatch — leaving it None preserves every existing call site's timing
    exactly as before this parameter was added.

    Business hours are enforced HERE as well as in calling_agent.check_eligibility:
    this is the single dial path, so a caller that skips the service (or a
    scheduler bug) still cannot ring during a closed window. The gate reads
    AI_CALL_BUSINESS_HOURS (default "1"), i.e. it is process-wide and on in
    production; dry-run and tests turn it off explicitly.
    """
    if kill_switch_engaged():
        return CallResult(placed=False, error="AI_CALLING_KILL_SWITCH is engaged — no outbound AI calls")
    if not calling_switched_on():
        return CallResult(placed=False, error="AI_CALLING_ENABLED is not set to 1 — no outbound AI calls")

    from app.services import founder_call_pipeline as _pipeline
    # Final-chokepoint callback invariant: no caller may bypass the stored
    # earliest contact time, even if it skipped the scheduler/eligibility path.
    now_utc = _pipeline._utcnow()
    retry_at = getattr(lead, "ai_retry_after", None)
    # 16 Dec 2026 (Hiten t926u "all"): a lead on today's MORNING CALL LIST whose ai_retry_after is only the
    # STANDARD +72 h retry stamp of its last unanswered / hung-up dial may get its first dial of the day.
    # morning_call_list.is_active() refuses any non-standard stamp and any lead-requested callback, so a
    # callback time or a hold set as a later retry time (e.g. #3228 until 28 Dec) is still enforced here.
    try:
        from app.services.call_intelligence import morning_call_list as _mcl_vr
        if retry_at is not None and _mcl_vr.is_active(lead, now_utc):
            retry_at = None
    except Exception:  # noqa: BLE001 - module fault: keep the stored earliest time
        pass
    if retry_at is not None:
        if getattr(retry_at, "tzinfo", None) is not None:
            retry_at = retry_at.astimezone(timezone.utc).replace(tzinfo=None)
        if now_utc < retry_at:
            return CallResult(placed=False, error=(
                "CALLBACK_NOT_DUE: earliest permitted call time is %sZ" % retry_at.isoformat()
            ))

    callback_outcome = (getattr(lead, "call_outcome_last", "") or "").upper()
    callback_stage = (getattr(lead, "outreach_stage", "") or "").upper()
    callback_requested = (
        callback_outcome in {"CALLBACK_REQUESTED", "HUMAN_HANDOFF", "MEETING_REQUESTED"}
        or callback_stage in {"AI_CALLBACK_REQUESTED", "FOUNDER_CALL_REQUESTED"}
    )
    if callback_requested:
        callback_text = (getattr(lead, "founder_callback_window", "") or "").strip()
        callback_at = _pipeline.parse_callback_datetime(callback_text, now=now_utc) if callback_text else None
        if callback_at is None and callback_text:
            try:
                from app.services.call_intelligence import named_callback_slot as _ncs
                if _ncs.enabled():
                    callback_at = _ncs.due_at(callback_text, now=now_utc)
            except Exception:
                callback_at = callback_at
        if callback_at is None:
            return CallResult(placed=False, error=(
                "CALLBACK_TIME_UNCONFIRMED: exact callback date/time missing or ambiguous; human clarification required"
            ))
        if getattr(callback_at, "tzinfo", None) is not None:
            callback_at = callback_at.astimezone(timezone.utc).replace(tzinfo=None)
        if now_utc < callback_at:
            return CallResult(placed=False, error=(
                "CALLBACK_NOT_DUE: prospect requested %sZ; early calling is blocked"
                % callback_at.isoformat()
            ))

    hours_ok, hours_why = _pipeline.call_hours_open(lead=lead)
    if not hours_ok:
        return CallResult(placed=False, error=f"business_hours_closed: {hours_why}")

    # Run the most specific permanent safety holds before the generic
    # cross-channel suppression check, so logs preserve the true refusal reason.
    from app.services.call_intelligence.standing_rules import call_blocked as _standing_block
    _sb = _standing_block(lead)
    if _sb:
        return CallResult(placed=False, error=f"DNC_BLOCKED: {_sb}")
    _dup = _pipeline.duplicate_phone_reason(lead)
    if _dup:
        return CallResult(placed=False, error=f"DUPLICATE_PHONE_ROW: {_dup}")
    _cs = (getattr(lead, "contact_status", "") or "").upper()
    if _cs in ("OPTED_OUT", "DO_NOT_CONTACT", "SUPPRESSED"):
        reason = (getattr(lead, "contact_status_reason", None) or f"contact_status={_cs}")
        return CallResult(placed=False, error=f"DNC_BLOCKED: {reason}")
    if getattr(lead, "do_not_call", 0) or getattr(lead, "do_not_call", False):
        dnc_why = getattr(lead, "dnc_reason", None) or "do_not_call flag set"
        return CallResult(placed=False, error=f"DNC_BLOCKED: {dnc_why}")

    from app.services.contact_coordinator import is_cross_channel_suppressed
    suppressed, sup_why = is_cross_channel_suppressed(lead, "call", db=db, now=now_utc)
    if suppressed:
        return CallResult(placed=False, error=f"SUPPRESSED: {sup_why}")

    phone = (getattr(lead, "phone", "") or "").strip()
    if not phone:
        return CallResult(placed=False, error="no phone on record")

    name = active()
    ok, detail = config_status()
    if not ok:
        return CallResult(placed=False, error=detail)
    # 3 Nov 2026 fix 2 (Hiten 11:49 IST): the final dial chokepoint refuses a
    # blocked phone_trust too (incl. QUARANTINED shared directory numbers), so
    # no caller that skips may_place_ai_call can ring one.
    _trust = (getattr(lead, "phone_trust", None) or "").upper()
    if _trust in _pipeline.PHONE_TRUST_BLOCKED:
        return CallResult(placed=False, error=f"phone_trust={_trust} - number blocked, not dialled")

    # 3 Nov 2026 fix 3: unproven scraped +91 6-series number held for verification.
    try:
        from app.services.call_intelligence.six_series_hold import hold_reason as _hold
        _h = _hold(None, lead)
    except Exception:  # noqa: BLE001
        _h = None
    if _h:
        return CallResult(placed=False, error=_h)

    # Voice calls have a separate CALL_AUTHORIZATION_RECORDED proof path.
    # evidence_refusal() is the WhatsApp subscription/evidence gate and must
    # not be applied to voice; doing so wrongly requires WhatsApp opt-in for a
    # separately authorised call. call_refusal() below checks the exact
    # destination, SHA-256 evidence, founder approval, allow-list, DNC and
    # revocation state at this final chokepoint.

    ctx = {
        "lead_id": getattr(lead, "id", "") or "",
        "company": getattr(lead, "company", "") or "",
        "contact": getattr(lead, "contact_name", "") or "",
        "city": getattr(lead, "city", "") or "",
        "segment": getattr(lead, "segment", "") or "",
        **(context or {}),
        # Set after caller context so this policy marker cannot be overridden.
        # The sidecar needs it to preserve the exact-callback exception.
        # 3 Nov 2026 dial-guard fix: only a callback due NOW lifts the sidecar's window.
        "explicit_callback": bool(_pipeline.explicit_callback_due(lead)[0]),
        # 7 Dec 2026: sidecar Sunday 11:00-18:00 window is only for retries/follow-ups/callbacks, never a first cold dial.
        "sunday_ok": bool(
            _pipeline.explicit_callback_due(lead)[0]
            or (getattr(lead, "ai_call_count", 0) or 0) > 0
            or getattr(lead, "last_call_date", None)
            or (getattr(lead, "outreach_stage", None) in (
                "AI_NO_ANSWER", "AI_CALL_ATTEMPTED", "WHATSAPP_SENT", "CATALOGUE_SENT_EMAIL",
                "AI_CALLBACK_REQUESTED"))
        ),
    }
    # Every dial must carry the disclosed opening. Call sites that omit it
    # (e.g. an early personal_test) used to hit a long Hindi profile fallback
    # that mismatched male TTS and got cut off mid-line on PSTN.
    if not (ctx.get("opening") or "").strip():
        from app.services import founder_call_pipeline as pipeline
        ctx["opening"] = pipeline.opening_for(lead)

    # 3 Dec 2026 (Hiten t830u): a due catalogue follow-up call carries its own
    # disclosed opening + follow-up script (call_mode=catalogue_followup). Adds
    # context only; every gate above and below still runs. Kill switch:
    # AI_CATALOGUE_FOLLOWUP_ENABLED=0 -> {} (normal context unchanged).
    try:
        from app.services.call_intelligence import catalogue_followup_call as _cfc
        _cfc_ctx = _cfc.dispatch_context(db, lead, now=now_utc)
    except Exception:  # noqa: BLE001
        _cfc_ctx = {}
    if _cfc_ctx:
        ctx.update(_cfc_ctx)

    from app.services.outbound_cohort import call_refusal
    refused = call_refusal(lead, db)
    if refused:
        return CallResult(placed=False, error=refused)

    # 18 Nov 2026 TA-12 (Hiten "Do all 5", plan step 5): dispatch-time warm-only
    # gate, the last refusal before the provider. A cold lead (no opt-in/consent,
    # reply or requested callback) or a founder-owned lead is never dialled by
    # the AI caller. Only ever refuses; every check above still runs first.
    # Kill switch: AI_CALL_WARM_ONLY=0 / warm_call_policy.WARM_ONLY_DEFAULT.
    from app.services.warm_call_policy import auto_dial_refusal as _warm_refusal
    _wr = _warm_refusal(lead, db, now=now_utc)
    if _wr:
        return CallResult(placed=False, error=_wr)

    mod = _adapter(name)
    result = mod.place_call(phone, context=ctx, dry_run=dry_run,
                            idempotency_key=idempotency_key(lead),
                            scheduled_at=scheduled_at)
    if _cfc_ctx and getattr(result, "placed", False):
        try:
            lead._catalogue_followup_dial = True
        except Exception:  # noqa: BLE001
            pass
    return result
