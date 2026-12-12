from __future__ import annotations

from app.services.trai_calling_compliance import promotional_calling_refusal, service_calling_refusal


def _promotional_env(monkeypatch):
    values = {
        "CALLER_ID": "+911401234567",
        "TRAI_PROMOTIONAL_CALLER_ID": "+911401234567",
        "TRAI_PROMOTIONAL_CALLING_COMPLIANT": "1",
        "TRAI_DLT_PE_ID": "TEST-PE",
        "TRAI_DLT_TELEMARKETER_ID": "TEST-TM",
        "TRAI_AUTODIALER_DECLARED": "1",
        "TRAI_AUTODIALER_DECLARATION_REF": "TEST-OAP-REF",
        "TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED": "1",
        "TRAI_DCA_SCRUBBING_REF": "TEST-DCA-REF",
        "TRAI_PROVIDER_APPROVAL_REF": "TEST-140-APPROVAL",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_promotional_call_requires_140_series(monkeypatch):
    _promotional_env(monkeypatch)
    monkeypatch.setenv("CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_PROMOTIONAL_CALLER_ID", "+918031905525")
    assert "140-series" in promotional_calling_refusal()


def test_promotional_call_requires_all_dlt_and_provider_evidence(monkeypatch):
    _promotional_env(monkeypatch)
    monkeypatch.delenv("TRAI_DLT_PE_ID")
    assert "not all evidenced" in promotional_calling_refusal()


def test_mobile_cli_flag_cannot_bypass_trai_gate(monkeypatch):
    _promotional_env(monkeypatch)
    monkeypatch.setenv("CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_PROMOTIONAL_CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_ALLOW_MOBILE_CLI_COLD", "1")
    assert promotional_calling_refusal()


def test_promotional_call_passes_only_with_full_evidence(monkeypatch):
    _promotional_env(monkeypatch)
    assert promotional_calling_refusal() is None


def test_service_call_requires_1600_or_approved_series(monkeypatch):
    monkeypatch.setenv("CALLER_ID", "+911600123456")
    monkeypatch.setenv("TRAI_SERVICE_CALLER_ID", "+911600123456")
    monkeypatch.setenv("TRAI_SERVICE_CALLING_COMPLIANT", "1")
    monkeypatch.setenv("TRAI_DLT_PE_ID", "TEST-PE")
    monkeypatch.setenv("TRAI_DLT_TELEMARKETER_ID", "TEST-TM")
    monkeypatch.setenv("TRAI_AUTODIALER_DECLARED", "1")
    monkeypatch.setenv("TRAI_AUTODIALER_DECLARATION_REF", "TEST-OAP-REF")
    monkeypatch.setenv("TRAI_SERVICE_PROVIDER_APPROVAL_REF", "TEST-SERVICE-REF")
    assert service_calling_refusal() is None


def test_service_call_rejects_mobile_cli(monkeypatch):
    monkeypatch.setenv("CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_SERVICE_CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_SERVICE_CALLING_COMPLIANT", "1")
    monkeypatch.setenv("TRAI_DLT_PE_ID", "TEST-PE")
    monkeypatch.setenv("TRAI_DLT_TELEMARKETER_ID", "TEST-TM")
    monkeypatch.setenv("TRAI_AUTODIALER_DECLARED", "1")
    monkeypatch.setenv("TRAI_AUTODIALER_DECLARATION_REF", "TEST-OAP-REF")
    monkeypatch.setenv("TRAI_SERVICE_PROVIDER_APPROVAL_REF", "TEST-SERVICE-REF")
    assert "1600-series" in service_calling_refusal()


def test_scheduler_arm_fails_closed_without_trai_evidence(monkeypatch):
    monkeypatch.setenv("AUTO_AI_CALLING_ENABLED", "1")
    monkeypatch.setenv("CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_ALLOW_MOBILE_CLI_COLD", "1")
    from app.services.ai_call_cycle import armed
    assert armed() is False


def test_final_voice_router_chokepoint_blocks_before_provider(monkeypatch):
    monkeypatch.setenv("AI_CALLING_ENABLED", "1")
    monkeypatch.setenv("AI_CALLING_KILL_SWITCH", "0")
    monkeypatch.setenv("CALLER_ID", "+918031905525")
    monkeypatch.setenv("TRAI_ALLOW_MOBILE_CLI_COLD", "1")
    from types import SimpleNamespace
    from app.services.voice_router import place_call
    result = place_call(SimpleNamespace())
    assert result.placed is False
    assert "TRAI_COMPLIANCE_BLOCKED" in (result.error or "")
