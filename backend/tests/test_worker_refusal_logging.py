def test_worker_logs_each_candidate_refusal_with_reason_and_lead_id(monkeypatch):
    import worker

    emitted = []
    monkeypatch.setattr(
        worker.logging, "warning",
        lambda message, *args: emitted.append(message % args),
    )
    cycle = {
        "refused": [
            {"lead_id": 417, "reason": "dispatch paused (credits): Sarvam TTS HTTP 402"},
            {"lead_id": 418, "reason": "DNC_BLOCKED: contact opted out"},
        ]
    }
    worker._log_ai_call_refusals(cycle, phase="test")
    output = "\n".join(emitted)

    assert "lead_id=417" in output
    assert "dispatch paused (credits)" in output
    assert "lead_id=418" in output
    assert "DNC_BLOCKED" in output
