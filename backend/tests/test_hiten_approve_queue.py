"""Server approve-first queue: default off, fail closed, no sends."""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import hiten_approve_queue as hq  # noqa: E402


def _clean(monkeypatch, tmp_path):
    monkeypatch.delenv("SERVER_APPROVE_QUEUE", raising=False)
    monkeypatch.delenv("SERVER_APPROVE_QUEUE_FLAGS", raising=False)
    monkeypatch.delenv("OUTREACH_FLAGS_FILE", raising=False)
    monkeypatch.delenv("SERVER_APPROVE_QUEUE_PATH", raising=False)
    monkeypatch.delenv("APPROVE_QUEUE_PATH", raising=False)
    monkeypatch.delenv("SERVER_BACKEND_ROOT", raising=False)
    q = tmp_path / "approve_queue.jsonl"
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_PATH", str(q))
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_NOW", "2026-11-30 18:00:00")
    return q


def test_flag_default_off_does_not_block(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    # no flags file, no env
    assert hq.enabled() is False
    assert hq.gate_block("a@b.com", "Hi", "Hello") is None


def test_flag_file_on_blocks_without_approval(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    ff = tmp_path / "flags.env"
    ff.write_text("SERVER_APPROVE_QUEUE=1\n")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_FLAGS", str(ff))
    assert hq.enabled() is True
    reason = hq.gate_block("a@b.com", "Hi", "Hello there")
    assert reason and reason.startswith("BLOCK no live approval")


def test_env_overrides_file(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    ff = tmp_path / "flags.env"
    ff.write_text("SERVER_APPROVE_QUEUE=1\n")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_FLAGS", str(ff))
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "0")
    assert hq.enabled() is False
    assert hq.gate_block("a@b.com", "Hi", "Hello") is None


def test_approved_exact_draft_passes_and_edit_blocks(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    to, subj, body = "cafe@example.in", "Coffee terms", "Dear team,\n\nHello.\n"
    ev = hq.submit_email_draft(to, subj, body, draft_id=99)
    # 1 Dec 2026: approvals are recorded by hq.approve with founder proof (a hand-appended
    # unsigned approve event no longer counts - see test_hiten_approve_queue_hardening_20261201.py)
    ap = hq.approve(ev["id"], "yes", approved_by="Hiten", founder_ref="pt360u")
    assert ap["status"] == "approved" and ap["expires_at_ist"] == "2026-11-30 19:00:00"
    assert hq.gate_block(to, subj, body) is None
    # edited body -> hash mismatch
    reason = hq.gate_block(to, subj, body + "P.S. edited")
    assert reason and "no live approval" in reason


def test_expired_approval_blocks(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_NOW", "2026-11-30 19:00:00")
    to, subj, body = "cafe@example.in", "Coffee terms", "Dear team,\n"
    ev = hq.submit_email_draft(to, subj, body)
    rec = {
        "event": "approve", "id": ev["id"], "status": "approved",
        "to": to, "sha256": ev["sha256"], "expires_at_ist": "2026-11-30 19:00:00",
    }
    q.write_text(q.read_text() + json.dumps(rec) + "\n")
    reason = hq.gate_block(to, subj, body)
    assert reason and "no live approval" in reason


def test_unreadable_queue_fail_closed(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    q.write_text("{not-json\n")
    reason = hq.gate_block("a@b.com", "Hi", "Hello")
    assert reason and "unreadable" in reason


def test_replies_skip_queue(monkeypatch, tmp_path):
    q = _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    assert hq.gate_block("a@b.com", "Re: hi", "Thanks", kind="reply") is None
    draft = SimpleNamespace(recipient="a@b.com", subject="Re: hi", body="Thanks",
                            follow_up_type="warm_reply")
    assert hq.send_time_block(SimpleNamespace(email="a@b.com"), draft) is None


def test_auto_send_send_time_check_requires_approval_when_flag_on(monkeypatch, tmp_path):
    _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    from app.services import auto_send
    monkeypatch.setattr(auto_send, "content_check", lambda s, b: ("OK", ""))
    draft = SimpleNamespace(subject="Coffee for Test Cafe", body="Dear team,\nHello.\n",
                            recipient="cafe@example.in", follow_up_type="")
    lead = SimpleNamespace(email="cafe@example.in", id=1)
    ok, why = auto_send.send_time_check(None, lead, draft)
    assert ok is False
    assert "no live approval" in why or "live approval" in why or "approve-first" in why


def test_auto_send_send_time_check_flag_off_skips_queue(monkeypatch, tmp_path):
    _clean(monkeypatch, tmp_path)
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "0")
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    from app.services import auto_send
    monkeypatch.setattr(auto_send, "content_check", lambda s, b: ("OK", ""))
    monkeypatch.setattr(auto_send, "lead_check", lambda db, lead, recipient="", decision=True: (True, "ok"))
    draft = SimpleNamespace(subject="Coffee for Test Cafe", body="Dear team,\nHello.\n",
                            recipient="cafe@example.in", follow_up_type="")
    lead = SimpleNamespace(email="cafe@example.in", id=1)
    ok, why = auto_send.send_time_check(None, lead, draft)
    assert ok is True


def test_hiten_queue_on_false_by_default(monkeypatch, tmp_path):
    _clean(monkeypatch, tmp_path)
    from app.services import auto_send
    monkeypatch.setattr(auto_send, "_on", lambda name, default="0": False)
    # enabled() of hiten module is off
    assert auto_send.hiten_queue_on() is False


def test_evaluate_email_does_not_auto_approve_when_flag_on_is_wired():
    src = (ROOT / "app/services/auto_send.py").read_text()
    assert "if hiten_queue_on():" in src
    assert "submit_email_draft" in src
    assert "approve_email(db, lead, d)" in src
    # auto-approve still present for flag-off path
    assert src.index("if hiten_queue_on():") < src.index("approve_email(db, lead, d)")


def test_no_smtp_or_env_file_reads():
    src = (ROOT / "app/services/hiten_approve_queue.py").read_text()
    assert "smtplib" not in src
    assert "send_email" not in src
    assert "smtplib" not in src and "load_dotenv" not in src
    assert "open(\".env\")" not in src and "open('.env')" not in src
