"""14 Nov 2026 (Vrini gaps, Hiten "fix all the gaps"): cap 15, persisted email gap, bare-domain MX block."""
import importlib, os, sqlite3, time, types
from datetime import datetime, timezone

import pytest


@pytest.fixture
def hp(tmp_path, monkeypatch):
    monkeypatch.setenv("EMAIL_PACE_STATE_FILE", str(tmp_path / "pace.json"))
    monkeypatch.setenv("EMAIL_DAILY_STATE_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setenv("EMAIL_BOX_LEDGER_FILE", str(tmp_path / "box.jsonl"))
    monkeypatch.setenv("HUMAN_PACE_ENABLED", "1")
    monkeypatch.delenv("EMAIL_DAILY_DB_FILE", raising=False)
    from app.services import human_pace
    m = importlib.reload(human_pace)
    return m


def test_cap_can_never_exceed_30(hp, monkeypatch):
    # 14 Nov 12:57 IST Hiten: "set the cap to 30"
    for v in ("30", "35", "100", "0", ""):
        monkeypatch.setenv("EMAIL_DAILY_CAP", v)
        assert hp.effective_daily_cap() == 30
    monkeypatch.setenv("EMAIL_DAILY_CAP", "10")
    assert hp.effective_daily_cap() == 10


def test_cap_is_combined_with_box_ledger(hp, tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("EMAIL_DAILY_CAP", "30")
    day = hp._today()
    with open(tmp_path / "daily.json", "w") as f:
        json.dump({"day": day, "count": 28}, f)
    with open(tmp_path / "box.jsonl", "w") as f:
        f.write(json.dumps({"day": day, "id": "a"}) + "\n" + json.dumps({"day": day, "id": "b"}) + "\n")
    ok, why = hp.daily_cap_ok()
    assert not ok and "30" in why


def test_gap_survives_restart(hp, monkeypatch):
    monkeypatch.setenv("EMAIL_GAP_MIN_SECONDS", "180")
    monkeypatch.setenv("EMAIL_GAP_MAX_SECONDS", "720")
    t0 = 1_800_000_000.0
    hp.record_email_sent(now=t0)
    # simulate a pm2 restart: in-memory state wiped
    hp._state.update(email_last=None, email_gap=0.0, email_hour=None, email_hour_count=0, email_hour_cap=None)
    ok, why = hp.may_send_email(now=t0 + 76)
    assert not ok and "gap" in why
    ok, _ = hp.may_send_email(now=t0 + 721)
    assert ok


def test_db_last_send_is_a_floor(hp, tmp_path, monkeypatch):
    db = tmp_path / "pb.db"
    con = sqlite3.connect(db)
    con.execute("create table email_drafts (id integer, status text, sent_at text)")
    now = time.time()
    sent = datetime.fromtimestamp(now - 60, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    con.execute("insert into email_drafts values (1,'SENT',?)", (sent,))
    con.commit(); con.close()
    monkeypatch.setenv("EMAIL_DAILY_DB_FILE", str(db))
    monkeypatch.setenv("EMAIL_GAP_MIN_SECONDS", "180")
    monkeypatch.setenv("EMAIL_GAP_MAX_SECONDS", "720")
    ok, why = hp.may_send_email(now=now)          # no state file, fresh process
    assert not ok and "gap" in why
    ok2, _ = hp.may_send_email(now=now + 30)      # gap drawn once, persisted, not redrawn
    assert not ok2
    ok3, _ = hp.may_send_email(now=now + 700)
    assert ok3


def _fake_resolver(hosts):
    import dns.resolver

    class R:
        def __init__(self, configure=False):
            self.nameservers = []
        def resolve(self, domain, rtype):
            return [types.SimpleNamespace(exchange=h + ".") for h in hosts(domain)]
    return R


def test_bare_domain_mx_blocked_by_default(monkeypatch):
    import dns.resolver
    from app.services import email_sender as es
    monkeypatch.setattr(dns.resolver, "Resolver", _fake_resolver(lambda d: [d]))
    monkeypatch.delenv("EMAIL_ALLOW_SELF_MX_SMTP", raising=False)
    probed = []
    monkeypatch.setattr(es, "_smtp_answers", lambda *a, **k: probed.append(1) or True)
    assert es.domain_is_deliverable("info@hotelgreenpathankot.com") is False
    assert "bare web domain" in es._DOMAIN_CHECK_STATE["reason"]
    assert probed == []   # no port-25 probe when the allowance is off


def test_self_mx_probe_only_when_hiten_turns_it_on(monkeypatch):
    import dns.resolver
    from app.services import email_sender as es
    monkeypatch.setattr(dns.resolver, "Resolver", _fake_resolver(lambda d: [d]))
    monkeypatch.setenv("EMAIL_ALLOW_SELF_MX_SMTP", "1")
    es._SELFMX_CACHE.clear()
    monkeypatch.setattr(es, "_smtp_answers", lambda *a, **k: True)
    assert es.domain_is_deliverable("info@selfhosted-example.in") is True


def test_real_mx_still_passes(monkeypatch):
    import dns.resolver
    from app.services import email_sender as es
    monkeypatch.setattr(dns.resolver, "Resolver", _fake_resolver(lambda d: ["mx.zoho.in"]))
    monkeypatch.delenv("EMAIL_ALLOW_SELF_MX_SMTP", raising=False)
    assert es.domain_is_deliverable("info@company-example.in") is True


def test_email_window_closes_at_1900(monkeypatch):
    """19:00-19:30 IST used to be open for prospect email (shared business_hours ends 19:30)."""
    import datetime as _real
    from app.services import email_sender as es, business_hours as bh
    IST = bh.IST

    class FakeDT(_real.datetime):
        @classmethod
        def now(cls, tz=None):
            return _real.datetime(2026, 11, 16, 19, 10, tzinfo=IST)   # Monday 19:10 IST
    monkeypatch.setattr(_real, "datetime", FakeDT)
    monkeypatch.setattr(bh, "is_open", lambda *a, **k: True)
    monkeypatch.setenv("EMAIL_SENDING_ENABLED", "1")
    monkeypatch.setattr("app.services.bounce_guard.check", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr("app.services.wording_gate.check", lambda *a, **k: (True, "ok"))
    e = es.OutreachEmail(to_email="buyer@company-example.in", to_name="", company="X",
                         subject="Hello", body_text="Hello", lead_id=None)
    r = es.send_email(e)
    assert r.status != "sent" and "19:00" in (r.error or "")
