"""Bounded, fault-tolerant SMTP mailbox validation.

Hardening rules (14 Nov 2026)
-----------------------------
1. A transport failure is NEVER evidence of a dead mailbox. Only an explicit
   5xx reply to ``RCPT TO`` is. A blocked port 25, a timeout or a refused
   connection says something about the network, not about the address.
2. One connection per domain, RCPTs batched, hard wall-clock deadline per
   domain, so a single unreachable MX can never stall the pipeline.
3. Circuit breaker per domain, persisted, so an unreachable MX is not re-paid
   every cycle. Breaker state is domain-level; individual addresses are not
   punished for their domain being unreachable.
4. Concurrency is bounded (MAILBOX_PROBE_WORKERS, default 6).
5. Every verdict is cached with a TTL and keeps its raw evidence, so "why did
   we skip this lead" is answerable months later.

Verdicts
--------
ACCEPTED     RCPT 250/251, random RCPT refused  -> mailbox exists
CATCH_ALL    RCPT 250 and a random RCPT also 250 -> server accepts anything
NO_MAILBOX   RCPT 5xx                             -> will hard bounce
GREYLISTED   RCPT 4xx                             -> retryable, address fine
UNVERIFIABLE MX answered but refused/would not talk to us (5xx at EHLO/MAIL)
UNREACHABLE  connect timeout / refused / 421      -> domain-level breaker
NO_MX        no MX or A record                    -> domain-level, 7 days
BAD_ADDRESS  syntactically invalid

Only NO_MAILBOX and BAD_ADDRESS may demote a lead.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

try:
    import dns.resolver as _dns_resolver
    _HAS_DNS = True
except Exception:  # pragma: no cover - dnspython is installed on the VPS
    _dns_resolver = None  # type: ignore
    _HAS_DNS = False

ADDR_RE = re.compile(r"^[A-Za-z0-9._%+\-']+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

ALIVE = ("ACCEPTED", "CATCH_ALL")
DEAD = ("NO_MAILBOX", "BAD_ADDRESS")
RETRYABLE = ("GREYLISTED",)
DOMAIN_LEVEL = ("UNREACHABLE", "NO_MX", "UNVERIFIABLE")

# TTL: how long a verdict may be reused. Env-overridable per status.
_DEFAULT_TTL = {
    "ACCEPTED": 7 * 86400,
    "CATCH_ALL": 7 * 86400,
    "NO_MAILBOX": 30 * 86400,
    "BAD_ADDRESS": 30 * 86400,
    "GREYLISTED": 6 * 3600,
    "UNREACHABLE": 1800,
    "NO_MX": 7 * 86400,
    "UNVERIFIABLE": 24 * 3600,
}

BREAKER_AFTER = int(os.getenv("MAILBOX_PROBE_BREAKER_AFTER", "3"))
BREAKER_SECONDS = int(os.getenv("MAILBOX_PROBE_BREAKER_SECONDS", str(6 * 3600)))
DEFAULT_WORKERS = int(os.getenv("MAILBOX_PROBE_WORKERS", "3"))
# The host provider throttles bursts of new outbound SMTP connections, and that
# throttle does not spare the real mail queue. Probing is therefore budgeted
# globally, not just per domain.
DEFAULT_MAX_PER_MINUTE = int(os.getenv("MAILBOX_PROBE_MAX_PER_MINUTE", "20"))

_rate_lock = threading.Lock()
_last_connect = [0.0]


def _rate_gate() -> None:
    """Space outbound SMTP connects to stay under the provider's burst limit."""
    per_min = DEFAULT_MAX_PER_MINUTE
    try:
        per_min = max(1, int(os.getenv("MAILBOX_PROBE_MAX_PER_MINUTE",
                                       DEFAULT_MAX_PER_MINUTE)))
    except ValueError:
        pass
    gap = 60.0 / per_min
    with _rate_lock:
        wait = _last_connect[0] + gap - time.monotonic()
        if wait > 0:
            time.sleep(min(wait, gap))
        _last_connect[0] = time.monotonic()


def _breaker_after() -> int:
    """Read at call time: the value is tunable per run and in tests."""
    try:
        return max(1, int(os.getenv("MAILBOX_PROBE_BREAKER_AFTER", BREAKER_AFTER)))
    except ValueError:
        return BREAKER_AFTER


def _breaker_window() -> int:
    try:
        return max(60, int(os.getenv("MAILBOX_PROBE_BREAKER_SECONDS", BREAKER_SECONDS)))
    except ValueError:
        return BREAKER_SECONDS

_lock = threading.Lock()


def _db_path() -> str:
    return (os.getenv("MAILBOX_PROBE_DB")
            or os.getenv("PURITY_DB_PATH")
            or os.path.join(os.getcwd(), "purity_beans.db"))


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def ensure_schema(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    conn = conn or _conn()
    conn.executescript(
        """
        create table if not exists email_probe_cache (
            email text primary key,
            status text not null,
            code text,
            mx text,
            reason text,
            checked_at real not null
        );
        create table if not exists email_probe_domains (
            domain text primary key,
            state text not null,
            failures integer not null default 0,
            last_error text,
            blocked_until real,
            updated_at real not null
        );
        create index if not exists idx_probe_checked on email_probe_cache(checked_at);
        create index if not exists idx_probe_domain_state on email_probe_domains(state);
        """
    )
    connector = conn
    connector.commit()
    if own:
        connector.close()


def _now() -> float:
    return time.time()


def _ttl(status: str) -> float:
    env = os.getenv("MAILBOX_PROBE_TTL_" + status)
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    return float(_DEFAULT_TTL.get(status, 3600))


# ── cache ────────────────────────────────────────────────────────────────────

def cache_get(email: str) -> dict | None:
    email = (email or "").strip().lower()
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                "select status, code, mx, reason, checked_at from email_probe_cache "
                "where email = ?", (email,)).fetchone()
        finally:
            conn.close()
    if not row:
        return None
    status, code, mx, reason, checked = row
    if _now() - float(checked or 0) > _ttl(status):
        return None
    return {"email": email, "status": status, "code": code, "mx": mx,
            "reason": reason, "cached": True}


def cache_put(result: dict) -> None:
    email = (result.get("email") or "").strip().lower()
    status = result.get("status")
    if not email or status not in _DEFAULT_TTL:
        return
    with _lock:
        conn = _conn()
        try:
            conn.execute(
                "insert into email_probe_cache(email,status,code,mx,reason,checked_at) "
                "values(?,?,?,?,?,?) on conflict(email) do update set "
                "status=excluded.status, code=excluded.code, mx=excluded.mx, "
                "reason=excluded.reason, checked_at=excluded.checked_at",
                (email, status, str(result.get("code") or ""), result.get("mx") or "",
                 result.get("reason") or "", _now()))
            conn.commit()
        finally:
            conn.close()


# ── breaker ──────────────────────────────────────────────────────────────────

def breaker_state(domain: str) -> dict:
    domain = (domain or "").strip().lower()
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                "select state, failures, last_error, blocked_until from "
                "email_probe_domains where domain = ?", (domain,)).fetchone()
        finally:
            conn.close()
    if not row:
        return {"domain": domain, "open": False, "failures": 0}
    state, failures, last_error, blocked_until = row
    open_ = bool(blocked_until and float(blocked_until) > _now())
    return {"domain": domain, "open": open_, "state": state,
            "failures": failures or 0, "last_error": last_error,
            "blocked_until": blocked_until}


def _breaker_record(domain: str, ok: bool, reason: str = "") -> None:
    domain = (domain or "").strip().lower()
    if not domain:
        return
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                "select failures from email_probe_domains where domain = ?",
                (domain,)).fetchone()
            failures = int(row[0]) if row else 0
            if ok:
                conn.execute(
                    "insert into email_probe_domains(domain,state,failures,last_error,"
                    "blocked_until,updated_at) values(?,?,0,?,NULL,?) "
                    "on conflict(domain) do update set state='ok', failures=0, "
                    "last_error=NULL, blocked_until=NULL, updated_at=excluded.updated_at",
                    (domain, "ok", "", _now()))
            else:
                failures += 1
                blocked = (_now() + _breaker_window()
                           if failures >= _breaker_after() else None)
                conn.execute(
                    "insert into email_probe_domains(domain,state,failures,last_error,"
                    "blocked_until,updated_at) values(?,?,?,?,?,?) "
                    "on conflict(domain) do update set state=excluded.state, "
                    "failures=excluded.failures, last_error=excluded.last_error, "
                    "blocked_until=excluded.blocked_until, updated_at=excluded.updated_at",
                    (domain, "failing", failures, reason[:200], blocked, _now()))
            conn.commit()
        finally:
            conn.close()


# ── DNS ──────────────────────────────────────────────────────────────────────

def mx_hosts(domain: str, timeout: float = 6.0) -> list:
    hosts = []
    if _HAS_DNS:
        try:
            resolver = _dns_resolver.Resolver(configure=False)
            resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
            resolver.lifetime = timeout
            resolver.timeout = timeout
            for rr in sorted(resolver.resolve(domain, "MX"),
                             key=lambda r: getattr(r, "preference", 0)):
                host = str(getattr(r, "exchange", rr)).rstrip(".")
                if host and host != ".":
                    hosts.append(host)
        except Exception:
            pass
    if not hosts:
        try:
            socket.getaddrinfo(domain, 25)
            hosts = [domain]
        except Exception:
            return []
    return hosts


# ── SMTP ─────────────────────────────────────────────────────────────────────

class _Smtp:
    def __init__(self, host: str, port: int, timeout: float,
                 connect_timeout: float | None = None):
        self.deadline = time.monotonic() + timeout
        cto = connect_timeout or float(os.getenv("MAILBOX_PROBE_CONNECT_TIMEOUT", "6"))
        # Connect to ONE address. socket.create_connection with a hostname walks
        # every A/AAAA record at full timeout each, so a dead multi-A host used
        # to cost 5x the timeout and stall the whole run.
        info = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        ip = info[0][4][0] if info else host
        self.sock = socket.create_connection((ip, port), timeout=min(cto, timeout))
        self.sock.settimeout(max(1.0, timeout))

    def _left(self) -> float:
        return max(0.5, self.deadline - time.monotonic())

    def _line(self) -> str:
        self.sock.settimeout(self._left())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = self.sock.recv(1)
            if not chunk:
                break
            buf += chunk
        return buf.decode("utf-8", "replace").strip()

    def reply(self) -> tuple:
        line = self._line()
        code = line[:3]
        text = line
        while len(line) > 3 and line[3] == "-":
            line = self._line()
            text += " " + line
        try:
            return int(code), text
        except ValueError:
            return 0, text

    def cmd(self, line: str) -> tuple:
        self.sock.settimeout(self._left())
        self.sock.sendall((line + "\r\n").encode())
        return self.reply()

    def close(self) -> None:
        try:
            self.sock.settimeout(2.0)
            self.sock.sendall(b"QUIT\r\n")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def _random_local() -> str:
    return "probe-%s" % os.urandom(5).hex()


def probe_domain(
    addresses: list,
    port: int | None = None,
    helo: str | None = None,
    sender: str | None = None,
    timeout: float = 20.0,
    use_cache: bool = True,
    respect_breaker: bool = True,
    mx: str | None = None,
) -> dict:
    """Probe many addresses of ONE domain over one connection.

    ``mx`` pins the destination host (used by tests and by callers that resolve
    the MX themselves).
    """
    port = int(port or os.getenv("MAILBOX_PROBE_PORT", "25"))
    helo = helo or os.getenv("MAILBOX_PROBE_HELO", "mail.p3online.in")
    sender = sender or os.getenv("MAILBOX_PROBE_SENDER",
                                 "connect@purepantryprovisions.com")
    addrs = []
    for a in addresses:
        a = (a or "").strip().lower()
        if a and a not in addrs:
            addrs.append(a)
    out: dict = {}

    if use_cache:
        pending = []
        for a in addrs:
            hit = cache_get(a)
            if hit:
                out[a] = hit
            else:
                pending.append(a)
    else:
        pending = list(addrs)

    bad = [a for a in pending if not ADDR_RE.match(a)]
    for a in bad:
        out[a] = {"email": a, "status": "BAD_ADDRESS", "code": "0", "mx": "",
                  "reason": "syntax"}
        cache_put(out[a])
    pending = [a for a in pending if a not in bad]
    if not pending:
        return out

    domain = pending[0].rsplit("@", 1)[1]
    if respect_breaker:
        st = breaker_state(domain)
        if st.get("open"):
            for a in pending:
                out[a] = {"email": a, "status": "UNREACHABLE", "code": "0", "mx": "",
                          "reason": "breaker open until %s" % st.get("blocked_until"),
                          "cached": False}
            return out

    hosts = [mx] if mx else mx_hosts(domain)
    if not hosts:
        for a in pending:
            out[a] = {"email": a, "status": "NO_MX", "code": "0", "mx": "",
                      "reason": "no MX/A record"}
            cache_put(out[a])
        _breaker_record(domain, False, "NO_MX")
        return out

    smtp = None
    transport_error = ""
    try:
        _rate_gate()
        smtp = _Smtp(hosts[0], port, timeout)
        code, text = smtp.reply()
        if code != 220:
            raise RuntimeError("banner %s" % code)
        code, _ = smtp.cmd("EHLO %s" % helo)
        if code != 250:
            code, _ = smtp.cmd("HELO %s" % helo)
            if code != 250:
                raise RuntimeError("helo %s" % code)
        code, text = smtp.cmd("MAIL FROM:<%s>" % sender)
        if code not in (250, 251):
            # The server refuses to talk to us at all. That is about us, not
            # about the recipient address.
            for a in pending:
                out[a] = {"email": a, "status": "UNVERIFIABLE", "code": str(code),
                          "mx": hosts[0], "reason": text[:180]}
                cache_put(out[a])
            _breaker_record(domain, False, "mail_from %s" % code)
            return out

        catch_all = None
        for a in pending:
            code, text = smtp.cmd("RCPT TO:<%s>" % a)
            if code in (250, 251):
                if catch_all is None:
                    catch_all = smtp.cmd("RCPT TO:<%s@%s>" % (_random_local(), domain))[0] in (250, 251)
                out[a] = {"email": a,
                          "status": "CATCH_ALL" if catch_all else "ACCEPTED",
                          "code": str(code), "mx": hosts[0], "reason": text[:180]}
            elif code in (550, 551, 553, 554):
                out[a] = {"email": a, "status": "NO_MAILBOX", "code": str(code),
                          "mx": hosts[0], "reason": text[:180]}
            elif code in (450, 451, 452):
                out[a] = {"email": a, "status": "GREYLISTED", "code": str(code),
                          "mx": hosts[0], "reason": text[:180]}
            elif code == 421:
                out[a] = {"email": a, "status": "UNREACHABLE", "code": str(code),
                          "mx": hosts[0], "reason": text[:180]}
            else:
                out[a] = {"email": a, "status": "UNVERIFIABLE", "code": str(code),
                          "mx": hosts[0], "reason": text[:180]}
            cache_put(out[a])

        statuses = {v["status"] for v in out.values() if v.get("email") in pending}
        if statuses & set(ALIVE) | set(("GREYLISTED", "NO_MAILBOX")):
            _breaker_record(domain, True)
        return out
    except Exception as exc:
        transport_error = "%s: %s" % (type(exc).__name__, exc)
        for a in pending:
            if a not in out:
                out[a] = {"email": a, "status": "UNREACHABLE", "code": "0",
                          "mx": hosts[0] if hosts else "", "reason": transport_error[:180]}
                cache_put(out[a])
        _breaker_record(domain, False, transport_error)
        return out
    finally:
        if smtp is not None:
            smtp.close()


def probe_many(
    emails: list,
    workers: int | None = None,
    port: int | None = None,
    timeout: float = 20.0,
    use_cache: bool = True,
    respect_breaker: bool = True,
    progress=None,
    mx: str | None = None,
) -> dict:
    """Probe addresses across domains, bounded concurrency, breaker-aware."""
    workers = int(workers or DEFAULT_WORKERS)
    ensure_schema()
    by_domain: dict = {}
    out: dict = {}
    for e in emails:
        e = (e or "").strip().lower()
        if not e:
            continue
        if "@" not in e:
            out[e] = {"email": e, "status": "BAD_ADDRESS", "code": "0", "mx": "",
                      "reason": "syntax"}
            continue
        by_domain.setdefault(e.rsplit("@", 1)[1], []).append(e)

    done = 0
    total = len(by_domain)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(probe_domain, addrs, port=port, timeout=timeout,
                        use_cache=use_cache, respect_breaker=respect_breaker,
                        mx=mx): domain
            for domain, addrs in by_domain.items()
        }
        for fut in as_completed(futures):
            domain = futures[fut]
            try:
                out.update(fut.result() or {})
            except Exception as exc:  # never let one domain kill the run
                for a in by_domain[domain]:
                    out[a] = {"email": a, "status": "UNREACHABLE", "code": "0",
                              "mx": "", "reason": "%s" % type(exc).__name__}
            done += 1
            if progress:
                try:
                    progress(done, total, domain, out)
                except Exception:
                    pass
    return out


def probe_mailbox(email: str, **kwargs) -> dict:
    res = probe_many([email], workers=1, **kwargs)
    return res.get((email or "").strip().lower(),
                   {"email": email, "status": "UNVERIFIABLE", "code": "0", "mx": ""})


def summarize(results: dict) -> dict:
    tally: dict = {}
    for r in results.values():
        tally[r.get("status", "UNKNOWN")] = tally.get(r.get("status", "UNKNOWN"), 0) + 1
    return tally


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
