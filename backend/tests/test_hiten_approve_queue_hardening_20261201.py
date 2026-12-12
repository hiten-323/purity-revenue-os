"""1 Dec 2026 (Hiten 6:43 PM IST "Fix all else"): adversarial tests for the hardened server
approve-first queue. Temp queue files only; SERVER_APPROVE_QUEUE is set only inside each test
(the live flag stays OFF). Never sends, never reads .env."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services import hiten_approve_queue as hq  # noqa: E402

TO, SUBJ, BODY = "cafe@example.in", "Coffee terms", "Dear team,\n\nHello.\n"
SRC = "https://example.in/contact"
HITEN = {"approved_by": "Hiten", "founder_ref": "pt360u"}


@pytest.fixture
def q(monkeypatch, tmp_path):
    for k in ("SERVER_APPROVE_QUEUE_FLAGS", "OUTREACH_FLAGS_FILE", "APPROVE_QUEUE_PATH", "SERVER_BACKEND_ROOT",
              "SERVER_APPROVE_QUEUE_KEY_FILE"):
        monkeypatch.delenv(k, raising=False)
    path = tmp_path / "approve_queue.jsonl"
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_PATH", str(path))
    monkeypatch.setenv("SERVER_APPROVE_QUEUE_NOW", "2026-12-01 11:00:00")
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    return path


def _approved(src=SRC, ts="2026-12-01 11:00:00", **who):
    ev = hq.submit_email_draft(TO, SUBJ, BODY, draft_id=1, source_url=src, ts=ts)
    ap = hq.approve(ev["id"], "yes", ts=ts, **(who or HITEN))
    return ev, ap


# ---------------------------------------------------------------- a) founder identity
@pytest.mark.parametrize("who,frag", [({}, "approved_by=Hiten"), ({"approved_by": "SERVER_AUTO_SEND", "founder_ref": "pt360u"}, "only the founder"),
                                      ({"approved_by": "B-B Conversion", "founder_ref": "pt360u"}, "only the founder"),
                                      ({"approved_by": "Hiten"}, "founder_ref"), ({"approved_by": "Hiten", "founder_ref": "ok ok"}, "not a recognised")])
def test_a_unverified_approval_refused(q, who, frag):
    ev = hq.submit_email_draft(TO, SUBJ, BODY, source_url=SRC)
    r = hq.approve(ev["id"], "yes", **who)
    assert r["status"] == "refused" and frag in r["reason"], r
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC).startswith("BLOCK")


def test_a_one_word_founder_approval_passes(q):
    ev, ap = _approved()
    assert ap["status"] == "approved" and ap["yes_words"] == "yes" and ap["sig"]
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC) is None


def test_a_hand_appended_unsigned_approval_refused(q):
    ev = hq.submit_email_draft(TO, SUBJ, BODY, source_url=SRC)
    with q.open("a") as f:
        f.write(json.dumps({"event": "approve", "id": ev["id"], "status": "approved", "to": TO, "sha256": ev["sha256"],
                            "expires_at_ist": "2026-12-01 19:00:00", "yes_words": "yes"}) + "\n")
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC).startswith("BLOCK approval record needs")


def test_a_forged_signature_refused(q):
    ev, ap = _approved()
    forged = dict(ap, sig="f" * 64)
    with q.open("a") as f:
        f.write(json.dumps(forged) + "\n")
    assert "signature invalid" in hq.gate_block(TO, SUBJ, BODY, source_url=SRC)


@pytest.mark.parametrize("field,val", [("approved_by", "SERVER_AUTO_SEND"), ("founder_ref", "pt1u"),
                                       ("expires_at_ist", "2026-12-31 19:00:00"), ("yes_words", "no")])
def test_a_tampered_fields_refused(q, field, val):
    ev, ap = _approved()
    lines = [json.loads(l) for l in q.read_text().splitlines() if l.strip()]
    for e in lines:
        if e.get("event") == "approve":
            e[field] = val
    q.write_text("".join(json.dumps(e) + "\n" for e in lines))
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC).startswith("BLOCK")


def test_a_missing_key_fails_closed(q):
    ev, ap = _approved()
    hq.key_path().unlink()
    assert "key missing" in hq.gate_block(TO, SUBJ, BODY, source_url=SRC)


def test_a_key_mode_600(q):
    _approved()
    assert (hq.key_path().stat().st_mode & 0o777) == 0o600


# ---------------------------------------------------------------- b) source_url in hash
def test_b_source_url_change_voids(q):
    _approved()
    assert hq.gate_block(TO, SUBJ, BODY, source_url="https://unrelated-site.com/list").startswith("BLOCK approval hash mismatch")
    assert hq.gate_block(TO, SUBJ, BODY, source_url="").startswith("BLOCK approval hash mismatch")
    assert hq.gate_block(TO, SUBJ, BODY, source_url="HTTPS://Example.in/contact/?utm_source=x#a") is None


def test_b_body_subject_recipient_change_voids(q):
    _approved()
    assert hq.gate_block(TO, SUBJ, BODY + "x", source_url=SRC).startswith("BLOCK")
    assert hq.gate_block(TO, SUBJ + "!", BODY, source_url=SRC).startswith("BLOCK")
    assert hq.gate_block("other@example.in", SUBJ, BODY, source_url=SRC).startswith("BLOCK")


def test_b_send_time_block_uses_lead_source(q):
    _approved(src="https://example.in")
    lead = SimpleNamespace(email=TO, website="https://example.in/")
    draft = SimpleNamespace(recipient=TO, subject=SUBJ, body=BODY, follow_up_type="")
    moved = SimpleNamespace(email=TO, website="https://elsewhere.in")
    assert hq.send_time_block(moved, draft).startswith("BLOCK")
    assert hq.send_time_block(lead, draft) is None


# ---------------------------------------------------------------- c) single use
def test_c_send_consumes_once(q):
    _approved()
    lead = SimpleNamespace(email=TO, website=SRC)
    draft = SimpleNamespace(recipient=TO, subject=SUBJ, body=BODY, follow_up_type="")
    assert hq.send_time_block(lead, draft) is None
    r = hq.send_time_block(lead, draft)
    assert r and r.startswith("BLOCK"), r
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC).startswith("BLOCK")


def test_c_consume_is_atomic_under_concurrency(q):
    ev, ap = _approved()
    res = []
    th = [threading.Thread(target=lambda: res.append(hq.consume(ev["id"], ap["approval_hash"]))) for _ in range(12)]
    [t.start() for t in th]; [t.join() for t in th]
    assert sum(1 for r in res if r is None) == 1, res


def test_c_replayed_approve_event_cannot_revive(q):
    ev, ap = _approved()
    assert hq.consume(ev["id"], ap["approval_hash"]) is None
    with q.open("a") as f:
        f.write(json.dumps(ap) + "\n")       # replay the signed approval after use
    assert "single-use" in hq.gate_block(TO, SUBJ, BODY, source_url=SRC)


def test_c_corrupt_consumed_ledger_fails_closed(q):
    _approved()
    hq.consumed_path().write_text("{bad\n")
    assert "unreadable" in hq.gate_block(TO, SUBJ, BODY, source_url=SRC)


def test_c_approve_twice_refused(q):
    ev, ap = _approved()
    assert hq.approve(ev["id"], "yes", **HITEN)["status"] == "refused"


# ---------------------------------------------------------------- d) IST carry-over expiry (matches the box)
@pytest.mark.parametrize("t,exp", [
    ("2026-11-30 10:00:00", "2026-11-30 19:00:00"), ("2026-11-30 18:59:59", "2026-11-30 19:00:00"),
    ("2026-11-30 19:00:00", "2026-12-01 19:00:00"), ("2026-11-30 22:00:00", "2026-12-01 19:00:00"),
    ("2026-12-05 18:00:00", "2026-12-05 19:00:00"), ("2026-12-05 20:00:00", "2026-12-07 19:00:00"),
    ("2026-12-06 12:00:00", "2026-12-07 19:00:00"), ("2026-12-06 23:59:00", "2026-12-07 19:00:00"),
    ("2026-12-04 21:00:00", "2026-12-05 19:00:00"),
])
def test_d_expiry(t, exp):
    assert hq.expire_at_ist(t) == exp


def test_d_saturday_night_approval_lives_until_monday_1900(q):
    ev, ap = _approved(ts="2026-12-05 21:00:00")
    assert ap["expires_at_ist"] == "2026-12-07 19:00:00"
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC, ts="2026-12-07 18:59:00") is None
    assert hq.gate_block(TO, SUBJ, BODY, source_url=SRC, ts="2026-12-07 19:00:00").startswith("BLOCK")


# ---------------------------------------------------------------- e) flag OFF stays inert; never overrides other gates
def test_e_flag_off_inert(q, monkeypatch):
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "0")
    assert hq.gate_block(TO, SUBJ, BODY) is None


def test_e_live_flag_file_is_well_formed():
    # 1 Dec 2026 7:26 PM IST: Hiten flipped SERVER_APPROVE_QUEUE=1 ("Fix all", t361u). The live
    # flag may only be on inside the marked fixes-20261201-1926 block, and only once.
    ff = ROOT / "config" / "outreach_flags.env"
    if ff.exists():
        text = ff.read_text()
        lines = [l.strip() for l in text.splitlines() if l.strip().startswith("SERVER_APPROVE_QUEUE=")]
        assert len(lines) <= 1, lines
        if lines and lines[0].split("=", 1)[1].strip() == "1":
            assert ">>> fixes-20261201-1926 SERVER_APPROVE_QUEUE" in text
            assert "<<< fixes-20261201-1926 SERVER_APPROVE_QUEUE" in text


def test_e_approval_does_not_bypass_wording_or_lead_checks(q, monkeypatch):
    from app.services import auto_send
    _approved()
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    monkeypatch.setattr(auto_send, "content_check", lambda s, b: ("BLOCK", "bad copy"))
    draft = SimpleNamespace(subject=SUBJ, body=BODY, recipient=TO, follow_up_type="")
    ok, why = auto_send.send_time_check(None, SimpleNamespace(email=TO, id=1, website=SRC), draft)
    assert ok is False and "content" in why


def test_e_module_never_sends():
    src = (ROOT / "app/services/hiten_approve_queue.py").read_text()
    assert "smtplib" not in src and "send_email" not in src and "load_dotenv" not in src
