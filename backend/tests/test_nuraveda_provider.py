"""
The voice adapter dials. It does not decide who may be dialled.

That split changed. This adapter used to take a lead and run a consent check on
it before dispatching, which read as defence in depth and was really a second
authority: once founder_call_pipeline owns permission for the cold
qualification call, an adapter that re-checks consent_status refuses every call
the pipeline just authorised -- every lead is UNKNOWN -- and two gates disagree
about one dial.

So place_call() now takes a PHONE. With no lead in scope it cannot form an
opinion about permission, the same way scrapling_dry_run cannot write because
it never receives a db handle. Structure beats a rule someone has to remember.

may_call() is gone too. It served a "consented call" path that treated
email/WhatsApp consent as permission to call; that path was removed, and every
AI call now goes through founder_call_pipeline.may_place_ai_call()
(test_outreach_e2e_contract pins that).
"""
from __future__ import annotations

import pytest

from app.services import nuraveda_provider as nv


class Lead:
    def __init__(self, **kw):
        self.id = kw.get("id", 1)
        self.phone = kw.get("phone", "+91-98765-43210")
        self.company = kw.get("company", "Test Traders")
        self.contact_name = kw.get("contact_name", "")
        self.city = kw.get("city", "Delhi")
        self.consent_status = kw.get("consent_status", "UNKNOWN")
        self.do_not_call = kw.get("do_not_call", False)


def _healthy_sidecar():
    return {
        "ok": True,
        "dispatch_mode": "live",
        "live": True,
        "dispatch_pause": {"paused": False},
    }


# ------------------------------------------------------------ configuration --

def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("NURAVEDA_ENABLED", raising=False)
    assert nv.enabled() is False
    ok, why = nv.config_status()
    assert ok is False and "NURAVEDA_ENABLED" in why


def test_unconfigured_refuses_before_any_network_request(monkeypatch):
    monkeypatch.delenv("NURAVEDA_ENABLED", raising=False)

    def explode(*a, **k):
        raise AssertionError("dialled while unconfigured")
    monkeypatch.setattr(nv, "_request", explode)

    result = nv.place_call("+91-98765-43210")
    assert result.placed is False
    assert "NURAVEDA_ENABLED" in result.error


# ------------------------------------------- the adapter cannot judge consent --

def test_place_call_takes_a_phone_not_a_lead():
    """Pinned deliberately: a lead-shaped signature is what let the adapter
    grow a consent opinion of its own."""
    import inspect
    params = list(inspect.signature(nv.place_call).parameters)
    assert params[0] == "phone", (
        "place_call must take a phone; a lead in scope invites a second "
        "consent authority")


def test_adapter_does_not_re_check_consent(monkeypatch):
    """A phone belonging to an UNKNOWN lead still dials, because permission was
    already decided upstream by founder_call_pipeline."""
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    monkeypatch.setattr(
        nv, "_request",
        lambda method, path, payload=None: (
            (200, _healthy_sidecar()) if path == "/health" else (200, {"id": "clx1"})
        ),
    )

    result = nv.place_call("+91-98765-43210")
    assert result.placed is True


# ------------------------------------------------------------- dispatch --

def test_dry_run_never_dispatches(monkeypatch):
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")

    def fake_request(method, path, payload=None):
        if method == "GET" and path == "/health":
            return 200, _healthy_sidecar()
        raise AssertionError("dry run attempted an outbound dispatch")
    monkeypatch.setattr(nv, "_request", fake_request)

    result = nv.place_call("+91-98765-43210", dry_run=True)
    assert result.placed is False
    assert "dry run" in result.error
    assert result.raw["payload"]["phone"] == "+91-98765-43210"


def test_dispatch_pause_is_unhealthy_even_when_sidecar_is_live(monkeypatch):
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    paused = {
        "ok": True,
        "dispatch_mode": "live",
        "live": True,
        "dispatch_pause": {
            "paused": True,
            "kind": "credits",
            "reason": "Sarvam TTS HTTP 402: No credits available",
        },
    }
    monkeypatch.setattr(nv, "_request", lambda method, path, payload=None: (200, paused))
    status = nv.health()
    assert status["reachable"] is True
    assert status["dispatch_paused"] is True
    assert status["healthy"] is False
    assert status["operational"] is False
    assert status["state"] == "paused"
    ok, detail = nv.config_status()
    assert ok is False
    assert "dispatch paused (credits)" in detail


def test_dispatch_pause_blocks_post_before_any_call_is_queued(monkeypatch):
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    seen = []
    paused = {
        "ok": True,
        "dispatch_mode": "live",
        "live": True,
        "dispatch_pause": {"paused": True, "kind": "credits", "reason": "TTS credits exhausted"},
    }
    def fake_request(method, path, payload=None):
        seen.append((method, path))
        if path == "/health":
            return 200, paused
        return 200, {"id": "must-not-be-queued"}
    monkeypatch.setattr(nv, "_request", fake_request)
    result = nv.place_call("+91-98765-43210")
    assert result.placed is False
    assert "dispatch paused" in result.error
    assert ("POST", "/calls/dispatch") not in seen


def test_missing_phone_is_refused():
    assert nv.place_call("").placed is False


def test_ok_without_an_id_is_not_a_placed_call(monkeypatch):
    """A service that answers politely has not necessarily done anything.
    Treating 2xx as 'dialled' invents an outcome -- the same rule the Bolna
    adapter had to learn."""
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    monkeypatch.setattr(
        nv, "_request",
        lambda method, path, payload=None: (
            (200, _healthy_sidecar()) if path == "/health" else (200, {"ok": True})
        ),
    )

    result = nv.place_call("+91-98765-43210")
    assert result.placed is False, "a 200 with no call id was treated as a placed call"


def test_a_real_dispatch_is_reported_as_placed(monkeypatch):
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    monkeypatch.setattr(
        nv, "_request",
        lambda method, path, payload=None: (
            (200, _healthy_sidecar()) if path == "/health"
            else (200, {"ok": True, "id": "clx123", "scheduledAt": "2026-09-09T10:00:00Z"})
        ),
    )

    result = nv.place_call("+91-98765-43210")
    assert result.placed is True
    assert result.provider_call_id == "clx123"


def test_caller_supplied_idempotency_key_is_used(monkeypatch):
    """The service dedupes on it, so an unstable key turns a retry into a
    second phone call to the same shopkeeper. The KEY now belongs to
    voice_router, which knows what 'the same call' means; the adapter just
    forwards it."""
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    seen = []
    def fake_request(method, path, payload=None):
        if path == "/health":
            return 200, _healthy_sidecar()
        seen.append(payload)
        return 200, {"id": "a"}
    monkeypatch.setattr(nv, "_request", fake_request)

    nv.place_call("+91-98765-43210", idempotency_key="purity-lead-42-20260909")
    assert seen[0]["idempotencyKey"] == "purity-lead-42-20260909"


def test_a_bare_call_still_dedupes_within_a_day(monkeypatch):
    """No key supplied must not mean no key -- that would let a retry ring
    twice."""
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    seen = []
    def fake_request(method, path, payload=None):
        if path == "/health":
            return 200, _healthy_sidecar()
        seen.append(payload)
        return 200, {"id": "a"}
    monkeypatch.setattr(nv, "_request", fake_request)

    nv.place_call("+91 98765 43210")
    nv.place_call("098765-43210")        # same number, written differently
    assert seen[0]["idempotencyKey"] == seen[1]["idempotencyKey"]


def test_unreachable_service_is_a_status_not_a_crash(monkeypatch):
    monkeypatch.setenv("NURAVEDA_ENABLED", "1")
    monkeypatch.setenv("NURAVEDA_TOOL_SECRET", "x")
    monkeypatch.setenv("NURAVEDA_URL", "http://127.0.0.1:9")  # nothing listens

    result = nv.place_call("+91-98765-43210")
    assert result.placed is False
    assert result.error




def test_explicit_null_dispatch_pause_means_clear_but_missing_field_fails_closed(monkeypatch):
    body = {'ok': True, 'dispatch_mode': 'live', 'live': True, 'dispatch_pause': None}
    monkeypatch.setattr(nv, '_request', lambda method, path, payload=None: (200, body))
    status = nv.health()
    assert status['reachable'] is True
    assert status['dispatch_pause_known'] is True
    assert status['dispatch_paused'] is False
    assert status['healthy'] is True
    assert status['operational'] is True

    body.pop('dispatch_pause')
    status = nv.health()
    assert status['dispatch_pause_known'] is False
    assert status['healthy'] is False
    assert status['operational'] is False
