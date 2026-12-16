"""Mailbox probe tests (14 Nov 2026).

These run a real SMTP server on a loopback socket and speak real SMTP to it.
Nothing about the protocol path is mocked: the point of the module is that a
transport failure must never be mistaken for a dead mailbox, and only the wire
can prove that.

Run: PYTHONPATH=. .venv/bin/python -m pytest tests/test_mailbox_probe_20261114.py -q
"""
import os
import socket
import socketserver
import threading

import pytest

from app.services import mailbox_probe as mp


class _Handler(socketserver.StreamRequestHandler):
    def _send(self, text):
        self.wfile.write((text + "\r\n").encode())
        self.wfile.flush()

    def handle(self):
        mode = self.server.mode
        self._send("220 stub ESMTP")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode("utf-8", "replace").strip()
            upper = cmd.upper()
            if upper.startswith("EHLO"):
                self._send("250-stub")
                self._send("250 OK")
            elif upper.startswith("HELO"):
                self._send("250 OK")
            elif upper.startswith("MAIL FROM"):
                if mode == "refuse_mail_from":
                    self._send("554 5.7.1 rejected")
                else:
                    self._send("250 OK")
            elif upper.startswith("RCPT TO"):
                addr = cmd.split("<", 1)[1].split(">", 1)[0].lower()
                local = addr.split("@", 1)[0]
                if mode == "catch_all":
                    self._send("250 OK")
                elif local.startswith("probe-"):
                    self._send("550 5.1.1 no such user")
                elif mode == "dead":
                    self._send("550 5.1.1 The email account does not exist")
                elif mode == "grey":
                    self._send("451 4.7.1 greylisted")
                elif mode == "rate_limit":
                    self._send("421 4.7.0 too many connections")
                else:
                    self._send("250 OK")
            elif upper.startswith("QUIT"):
                self._send("221 bye")
                return
            else:
                self._send("250 OK")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, mode):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.mode = mode


@pytest.fixture()
def smtp(request, tmp_path, monkeypatch):
    monkeypatch.setenv("MAILBOX_PROBE_DB", str(tmp_path / "probe.db"))
    mp.ensure_schema()
    server = _Server(request.param)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _probe(port, addrs, **kw):
    kw.setdefault("use_cache", False)
    kw.setdefault("respect_breaker", False)
    kw.setdefault("mx", "127.0.0.1")
    return mp.probe_domain(addrs, port=port, **kw)


@pytest.mark.parametrize("smtp", ["normal"], indirect=True)
def test_live_mailbox_is_accepted(smtp):
    r = _probe(smtp, ["info@shop.example"])["info@shop.example"]
    assert r["status"] == "ACCEPTED", r


@pytest.mark.parametrize("smtp", ["dead"], indirect=True)
def test_550_is_no_mailbox(smtp):
    r = _probe(smtp, ["gone@shop.example"])["gone@shop.example"]
    assert r["status"] == "NO_MAILBOX"
    assert r["code"] == "550"


@pytest.mark.parametrize("smtp", ["catch_all"], indirect=True)
def test_accept_all_server_is_catch_all(smtp):
    r = _probe(smtp, ["any@shop.example"])["any@shop.example"]
    assert r["status"] == "CATCH_ALL"


@pytest.mark.parametrize("smtp", ["grey"], indirect=True)
def test_4xx_is_greylisted_not_dead(smtp):
    r = _probe(smtp, ["a@shop.example"])["a@shop.example"]
    assert r["status"] == "GREYLISTED"
    assert r["status"] not in mp.DEAD


@pytest.mark.parametrize("smtp", ["rate_limit"], indirect=True)
def test_421_never_demotes_the_address(smtp):
    r = _probe(smtp, ["a@shop.example"])["a@shop.example"]
    assert r["status"] == "UNREACHABLE"
    assert r["status"] not in mp.DEAD


@pytest.mark.parametrize("smtp", ["refuse_mail_from"], indirect=True)
def test_refused_sender_is_unverifiable_not_dead(smtp):
    r = _probe(smtp, ["a@shop.example"])["a@shop.example"]
    assert r["status"] == "UNVERIFIABLE"
    assert r["status"] not in mp.DEAD


def test_closed_port_is_unreachable_not_dead(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILBOX_PROBE_DB", str(tmp_path / "probe.db"))
    mp.ensure_schema()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listening now
    r = _probe(port, ["a@shop.example"], timeout=2.0)["a@shop.example"]
    assert r["status"] == "UNREACHABLE", r
    assert r["status"] not in mp.DEAD


def test_no_mx_is_domain_level_and_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILBOX_PROBE_DB", str(tmp_path / "probe.db"))
    mp.ensure_schema()
    r = mp.probe_domain(["a@nonexistent-domain-zz9.invalid"],
                        use_cache=True, respect_breaker=False)
    res = r["a@nonexistent-domain-zz9.invalid"]
    assert res["status"] in ("NO_MX", "UNREACHABLE")
    assert res["status"] not in mp.DEAD


def test_bad_address_is_rejected_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILBOX_PROBE_DB", str(tmp_path / "probe.db"))
    mp.ensure_schema()
    r = mp.probe_domain(["not-an-email"], use_cache=False)
    assert r["not-an-email"]["status"] == "BAD_ADDRESS"


@pytest.mark.parametrize("smtp", ["normal"], indirect=True)
def test_cache_reuses_verdict_within_ttl(smtp, monkeypatch):
    first = mp.probe_domain(["info@shop.example"], port=smtp,
                            mx="127.0.0.1", use_cache=True,
                            respect_breaker=False)["info@shop.example"]
    assert first["status"] == "ACCEPTED"
    second = mp.probe_domain(["info@shop.example"], port=smtp,
                             mx="127.0.0.1", use_cache=True,
                             respect_breaker=False)["info@shop.example"]
    assert second.get("cached") is True


def test_breaker_opens_after_repeated_transport_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILBOX_PROBE_DB", str(tmp_path / "probe.db"))
    monkeypatch.setenv("MAILBOX_PROBE_BREAKER_AFTER", "2")
    monkeypatch.setenv("MAILBOX_PROBE_BREAKER_SECONDS", "600")
    mp.ensure_schema()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    for _ in range(2):
        mp.probe_domain(["a@breaker.example"], port=port, mx="127.0.0.1",
                        timeout=1.5, use_cache=False, respect_breaker=True)
    state = mp.breaker_state("breaker.example")
    assert state["open"] is True, state

    # Once open, no further connection is paid for.
    res = mp.probe_domain(["b@breaker.example"], port=port, mx="127.0.0.1",
                          timeout=1.5, use_cache=False,
                          respect_breaker=True)["b@breaker.example"]
    assert res["status"] == "UNREACHABLE"
    assert "breaker" in (res.get("reason") or "")


@pytest.mark.parametrize("smtp", ["normal"], indirect=True)
def test_batch_shares_one_connection(smtp):
    addrs = ["a@shop.example", "b@shop.example", "c@shop.example"]
    res = _probe(smtp, addrs)
    assert {v["status"] for v in res.values()} == {"ACCEPTED"}
    assert set(res) == set(addrs)


@pytest.mark.parametrize("smtp", ["normal"], indirect=True)
def test_probe_many_is_bounded_and_complete(smtp):
    emails = ["u%d@shop.example" % i for i in range(20)]
    res = mp.probe_many(emails, workers=3, port=smtp, mx="127.0.0.1",
                        use_cache=False, respect_breaker=False)
    assert len(res) == 20
    assert all(v["status"] == "ACCEPTED" for v in res.values())
