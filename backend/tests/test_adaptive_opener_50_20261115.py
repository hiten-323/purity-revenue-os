"""15 Nov 2026 (Hiten via B-B OUTREACH 20:11 IST: "Yes, I asked for the opener to
adapt at 50%") - SUPERSEDED 17 Nov 2026 22:24 IST (Hiten, call audit, via
B-B OUTREACH): "All the calls should get vrini opener". The 50% split is
stopped; e4_micro (Vrini) is the opener on every dial. See
tests/test_call_audit_20261117.py. Original file kept in
/opt/purity-revenue-os/backups/call-audit-opener-rotation-20261117-2228/orig/tests/.
Offline only - no dials."""
import pathlib

from app.services.call_intelligence import variants as V

ROOT = pathlib.Path(__file__).resolve().parents[1]
APPROVED = "e4_micro,e2_stock_check,e3_hook"


def _env(monkeypatch):
    monkeypatch.delenv("CALL_OPENER_PINNED", raising=False)
    monkeypatch.setenv("CALL_OPENER_VARIANTS_APPROVED", APPROVED)
    monkeypatch.setenv("CALL_OPENER_PRIMARY", "e4_micro")
    monkeypatch.setenv("CALL_OPENER_PRIMARY_SHARE", "0.5")
    monkeypatch.setenv("CALL_VARIANT_EPSILON", "0.2")


def test_old_50pct_config_now_gives_e4_micro_everywhere(monkeypatch):
    _env(monkeypatch)
    picks = [V.select_opener(lead_id=i, attempt=1, rows=[], business_type="cafe") for i in range(1, 2001)]
    assert all(p["opener_variant"] == "e4_micro" for p in picks)
    assert {p["mode"] for p in picks} == {"all_calls_vrini_17nov"}


def test_live_env_is_e4_micro_only():
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("CALL_OPENER_") or line.startswith("CALL_VARIANT_"):
            k, _, v = line.partition("=")
            env[k] = v.strip()
    assert env.get("CALL_OPENER_VARIANTS_APPROVED") == "e4_micro"
    assert env.get("CALL_OPENER_PRIMARY") == "e4_micro"
    assert float(env.get("CALL_OPENER_PRIMARY_SHARE")) == 1.0


def test_opener_choice_is_stable_per_lead_attempt(monkeypatch):
    _env(monkeypatch)
    a = V.select_opener(lead_id=42, attempt=2, rows=[], business_type="grocery")
    b = V.select_opener(lead_id=42, attempt=2, rows=[], business_type="grocery")
    assert a["opener_variant"] == b["opener_variant"] == "e4_micro"
