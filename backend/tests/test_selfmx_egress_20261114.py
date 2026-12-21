"""Self-MX handling when the host cannot reach port 25 (14 Nov 2026).

Hostinger drops outbound TCP/25 at the network level: no local firewall rule,
443 and 587 work, port 25 to 1.1.1.1 and to Google both time out. The self-MX
gate added earlier today therefore could not confirm anything and rejected
every self-MX domain in production. A probe that cannot run must not be read as
a negative verdict.
"""
from app.services import email_sender


def test_selfmx_allowed_when_probe_answers():
    ok, why = email_sender._selfmx_allowed("shop.example", egress_ok=True, probe_ok=True)
    assert ok is True
    assert "220" in why


def test_selfmx_rejected_when_probe_runs_and_fails():
    ok, why = email_sender._selfmx_allowed("shop.example", egress_ok=True, probe_ok=False)
    assert ok is False
    assert "no SMTP service" in why


def test_selfmx_fails_open_when_port25_egress_is_blocked():
    ok, why = email_sender._selfmx_allowed("shop.example", egress_ok=False, probe_ok=False)
    assert ok is True, "a blocked egress must never be read as a dead mailbox"
    assert "port 25" in why


def test_egress_probe_is_cached(monkeypatch):
    calls = []

    def fake_connect(addr, timeout=None):
        calls.append(addr)
        raise OSError("blocked")

    import socket
    monkeypatch.setattr(socket, "create_connection", fake_connect)
    email_sender._PORT25_EGRESS.update(ok=None, checked=0.0)
    first = email_sender._port25_egress_available(timeout=0.2)
    second = email_sender._port25_egress_available(timeout=0.2)
    assert first is False and second is False
    # one probe round only: the verdict is cached for 10 minutes
    assert len(calls) <= 2
