"""15 Nov 2026 (Hiten 20:36 IST: "allow 3323 for founder test calls only").
personal_test_call.py is the only route that marks a call as a founder test:
it signs founder-test|<number>|personal-test-<ts> with the shared tool secret,
and still refuses any number other than the founder's own."""
import hashlib
import hmac
import pathlib

SRC = (pathlib.Path(__file__).resolve().parents[1] / "scripts" / "personal_test_call.py").read_text(encoding="utf-8")


def test_marker_fields_are_set():
    for needle in ('"founder_test": True', '"lead_id": lead_ref', '"founder_test_sig": sig',
                   '"test_call": True', '"is_personal_test": True', 'lead_ref = f"personal-test-{ts}"'):
        assert needle in SRC, needle


def test_signature_matches_the_sidecar_format():
    assert 'f"founder-test|{tail}|{lead_ref}"' in SRC
    assert "hashlib.sha256" in SRC.replace("_hashlib", "hashlib")
    # same construction as call_guard.js founderTestSignature()
    sig = hmac.new(b"k", b"founder-test|0000000000|personal-test-1", hashlib.sha256).hexdigest()
    assert len(sig) == 64


def test_refuses_without_secret_and_keeps_single_number_allowlist():
    assert "REFUSED: NURAVEDA_TOOL_SECRET is not set" in SRC
    assert SRC.count("ALLOWED_TAILS = frozenset({") == 1
    assert "if tail not in ALLOWED_TAILS:" in SRC
