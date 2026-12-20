"""
Email verification service.
Checks MX records, disposable domains, format validity, and domain-company alignment.
Returns a confidence score 0-100. Anything below 85 is flagged for manual approval.
Government leads always require manual approval regardless of score.
"""
import re
import socket
from typing import Optional

try:
    import dns.resolver  # pip install dnspython

    _HAS_DNS = True
except ImportError:  # pragma: no cover
    dns = None  # type: ignore
    _HAS_DNS = False

# ── Disposable / Blacklisted domains ──────────────────────────────────────────
DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "tempmail.com", "throwaway.email",
    "yopmail.com", "sharklasers.com", "trashmail.com", "dispostable.com",
    "fakeinbox.com", "maildrop.cc", "mailnull.com", "spamgourmet.com",
    "throwam.com", "10minutemail.com", "minutemail.com", "getairmail.com",
    "spamherelots.com", "tempr.email", "discard.email",
}

GENERIC_PREFIXES = {
    "info", "contact", "hello", "webmaster", "postmaster", "abuse", "test",
    "noreply", "no-reply", "donotreply", "do-not-reply", "enquiry", "enquiries",
}

GOV_DOMAINS = {
    "gov.in", "nic.in", "ias.nic.in", "gem.gov.in", "irctc.co.in",
    "csd.gov.in", "csdindia.gov.in", "kendriyabhandar.net",
    "ntpc.co.in", "ntpc.com", "powergrid.in", "sbi.co.in",
    "aai.aero", "coalindia.in", "ongc.co.in", "iocl.com",
    "bhel.com", "hpcl.co.in", "bpcl.in",
}

# Anchored: this module validates ONE address, it does not scan text.
from app.services.identity import EMAIL_EXACT_RE as EMAIL_RE


def _check_mx(domain: str, timeout: float = 5.0) -> bool:
    """True if the domain can receive mail. Falls back to A-record when dns missing."""
    if not _HAS_DNS:
        return _check_mx_fallback(domain)
    try:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
        resolver.lifetime = timeout
        resolver.timeout = timeout
        for rtype in ("MX", "A"):
            try:
                if resolver.resolve(domain, rtype):
                    return True
            except dns.resolver.NXDOMAIN:
                return False
            except dns.resolver.NoAnswer:
                continue
        return False
    except dns.resolver.NXDOMAIN:
        return False
    except Exception:
        return _check_mx_fallback(domain)


def _check_mx_fallback(domain: str) -> bool:
    try:
        socket.setdefaulttimeout(3)
        socket.getaddrinfo(domain, None)
        return True
    except Exception:
        return False


def verify_email(
    email: str,
    company_name: str = "",
    division: str = "",
    website: str = "",
) -> dict:
    email = (email or "").strip().lower()

    if not email or not EMAIL_RE.match(email):
        return _result("INVALID", 0, False, False, False, False, "Invalid email format", division)

    local, domain = email.rsplit("@", 1)

    if domain in DISPOSABLE_DOMAINS:
        return _result("INVALID", 0, False, True, False, False, "Disposable email domain", division)

    mx_ok = _check_mx(domain)
    if not mx_ok:
        mx_ok = _check_mx_fallback(domain)
    if not mx_ok:
        return _result("INVALID", 5, False, False, False, False, "No MX / DNS record found for domain", division)

    is_generic = local in GENERIC_PREFIXES
    domain_match = _domain_matches_company(domain, company_name, website)
    is_gov_domain = any(domain.endswith(gd) for gd in GOV_DOMAINS)

    score = 60
    if domain_match:
        score += 20
    if is_gov_domain:
        score += 10
    if not is_generic:
        score += 10
    if is_generic:
        score -= 15
    if not domain_match and not is_gov_domain:
        score -= 10
    score = max(0, min(100, score))

    if score >= 85:
        status = "VALID"
        reason = "MX record valid, domain matches, high confidence"
    elif score >= 60:
        status = "CATCH_ALL"
        reason = "MX record valid but email cannot be fully verified — likely deliverable"
    else:
        status = "RISKY"
        reason = "Low confidence — generic prefix or domain mismatch"

    if is_generic:
        reason = f"Generic email prefix '{local}' — may not reach a decision maker"

    return _result(status, score, mx_ok, False, is_generic, domain_match, reason, division)


def _domain_matches_company(domain: str, company: str, website: str) -> bool:
    if not company:
        return False
    domain_core = domain.split(".")[0].lower()
    company_words = re.sub(r"[^a-z0-9 ]", "", company.lower()).split()
    if website:
        site = re.sub(r"https?://(www\.)?", "", website.lower()).split("/")[0]
        if domain in site or site in domain:
            return True
    for word in company_words:
        if len(word) >= 4 and word in domain_core:
            return True
    return False


def _result(
    status: str,
    confidence: int,
    mx_valid: bool,
    is_disposable: bool,
    is_generic: bool,
    domain_match: bool,
    reason: str,
    division: str,
) -> dict:
    requires_approval = (
        division in ("government", "gov")
        or confidence < 90
        or status in ("RISKY", "CATCH_ALL")
    )
    return {
        "status": status,
        "confidence": confidence,
        "mx_valid": mx_valid,
        "is_disposable": is_disposable,
        "is_generic": is_generic,
        "domain_match": domain_match,
        "reason": reason,
        "requires_approval": requires_approval,
    }


def generate_email_preview(lead) -> dict:
    name = lead.contact_name or "Procurement Team"
    # Customer-facing name, never the raw directory string. Nine subject
    # templates across four modules interpolate this, and one produced
    # "A sample for WrkPod | Coworking Space in Coimbatore | Shared Office
    # Space?" as a live subject. Cleaning at each derivation keeps the raw
    # value on the record for provenance while nothing customer-facing sees it.
    from app.services.lead_quality import display_name
    company = display_name(lead.company or "") or "your organization"
    division = (lead.division or "corporate").lower()
    city = lead.city or "your city"

    if division == "government":
        subject = f"Premium Instant Coffee Supply — {company}"
    elif division == "distributor":
        subject = "Direct factory rates for distributors — Purity Beans"
    elif division in ("horeca", "hotel", "cafe", "restaurant"):
        subject = f"Specialty Coffee Supply for {company} — Purity Beans"
    elif division == "gifting":
        subject = f"Corporate Coffee Gift Sets — Purity Beans × {company}"
    else:
        subject = f"Pure Instant Coffee Supply — {company}"
    # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intro subject; export leads keep the above.
    from app.services.outreach_engine import domestic_intro_subject
    subject = domestic_intro_subject(lead, subject)

    greeting = f"Dear {name},"
    body = (
        f"{greeting}\n\nI am reaching out from Pure Pantry Provisions regarding "
        f"Purity Beans for {company} in {city}.\n\n"
        "Direct factory rates from Pure Pantry Provisions: no middleman, transparent segment commercial terms (wholesale MOQ 12 jars; freight at actuals, borne by the buyer).\n\n"
        f"Would you like the catalogue?\n\n"
        "Regards,\nHiten Jain\nFounder, Purity Beans | p3online.in\nCall +91 90849 58495\nWhatsApp +91 98555 93323"
    )
    return {
        "to_name": name,
        "to_email": lead.email or "",
        "subject": subject,
        "body": body,
    }

# ── Live mailbox probe (14 Nov 2026) ─────────────────────────────────────────
# verify_email() above is a heuristic: it proves the DOMAIN accepts mail, never
# that the MAILBOX exists. A dead mailbox on a live domain scores as CATCH_ALL
# and then bounces on send, which is where hard bounces come from. This asks the
# receiving server directly (RCPT TO) and remembers the answer.
#
# One connection per domain, RCPT batching, 8s timeout. The probe originates
# from the same host that already sends this domain real mail, so it adds no
# new exposure; it removes bounces instead of creating them.

import json as _json
import os as _os
import time as _time


def _mx_hosts(domain: str, timeout: float = 6.0) -> list:
    hosts = []
    if _HAS_DNS:
        try:
            resolver = dns.resolver.Resolver(configure=False)
            resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
            resolver.lifetime = timeout
            resolver.timeout = timeout
            for rr in sorted(resolver.resolve(domain, "MX"),
                             key=lambda r: r.preference):
                hosts.append(str(rr.exchange).rstrip("."))
        except Exception:
            pass
    if not hosts:
        try:
            socket.getaddrinfo(domain, 25)
            hosts = [domain]
        except Exception:
            return []
    return hosts


def _recv_line(sock, limit: int = 4096) -> str:
    buf = b""
    while not buf.endswith(b"\n") and len(buf) < limit:
        chunk = sock.recv(1)
        if not chunk:
            break
        buf += chunk
    return buf.decode("utf-8", "replace").strip()


def _recv_reply(sock) -> tuple:
    """Read one SMTP reply, following 250- continuation lines."""
    line = _recv_line(sock)
    code = line[:3]
    lines = [line]
    while len(line) > 3 and line[3] == "-":
        line = _recv_line(sock)
        lines.append(line)
    try:
        return int(code), " ".join(lines)
    except ValueError:
        return 0, " ".join(lines)


_CACHE_PATH = (_os.environ.get("MAILBOX_PROBE_CACHE")
               or _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                "..", "data", "mailbox_probe_cache.json"))
_PROBE_TTL = {"ACCEPTED": 7 * 86400, "CATCH_ALL": 7 * 86400,
              "NO_MAILBOX": 30 * 86400, "GREYLISTED": 3600,
              # Domains whose MX does not answer on port 25 are the bulk of
              # the wall-clock cost; cache the verdict briefly so a resume
              # does not re-pay the timeout for every one of them.
              "INCONCLUSIVE": 2 * 3600}


def _cache_load() -> dict:
    try:
        with open(_CACHE_PATH, "r", encoding="utf-8") as fh:
            raw = _json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _cache_save(cache: dict) -> None:
    try:
        _os.makedirs(_os.path.dirname(_CACHE_PATH), exist_ok=True)
        tmp = _CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump(cache, fh)
        _os.replace(tmp, _CACHE_PATH)
    except Exception:
        pass


def _cache_get(email: str):
    rec = _cache_load().get(email)
    if not rec:
        return None
    status, code, ts = rec.get("status"), rec.get("code"), rec.get("ts") or 0
    ttl = _PROBE_TTL.get(status or "", 0)
    if not ttl or _time.time() - ts > ttl:
        return None
    return {"status": status, "code": code, "mx": rec.get("mx") or "", "cached": True}


def _cache_put(email: str, status: str, code: str, mx: str) -> None:
    if status not in _PROBE_TTL:
        return
    cache = _cache_load()
    cache[email] = {"status": status, "code": code, "mx": mx, "ts": _time.time()}
    _cache_save(cache)


def probe_mailbox(
    email: str,
    helo: str = "mail.p3online.in",
    sender: str = "connect@purepantryprovisions.com",
    timeout: float = 8.0,
    use_cache: bool = True,
) -> dict:
    """Ask the recipient's MX server whether this mailbox exists.

    status: ACCEPTED | NO_MAILBOX | CATCH_ALL | GREYLISTED | INCONCLUSIVE
    NO_MAILBOX is the only answer worth acting on: it will hard bounce.
    """
    email = (email or "").strip().lower()
    if use_cache:
        hit = _cache_get(email)
        if hit:
            return hit

    if not email or "@" not in email:
        return {"status": "INCONCLUSIVE", "code": "0", "mx": "", "reason": "bad address"}
    domain = email.rsplit("@", 1)[1]
    hosts = _mx_hosts(domain)
    if not hosts:
        return {"status": "INCONCLUSIVE", "code": "0", "mx": "", "reason": "no MX"}

    mx = hosts[0]
    result = {"status": "INCONCLUSIVE", "code": "0", "mx": mx}
    sock = None
    try:
        sock = socket.create_connection((mx, 25), timeout=timeout)
        code, text = _recv_reply(sock)
        if code != 220:
            result["code"] = str(code)
            return result
        sock.sendall(f"EHLO {helo}\r\n".encode())
        code, _ = _recv_reply(sock)
        if code != 250:
            sock.sendall(f"HELO {helo}\r\n".encode())
            _recv_reply(sock)
        sock.sendall(f"MAIL FROM:<{sender}>\r\n".encode())
        code, text = _recv_reply(sock)
        if code not in (250, 251):
            result.update(code=str(code), reason=text[:120])
            return result

        sock.sendall(f"RCPT TO:<{email}>\r\n".encode())
        code, text = _recv_reply(sock)
        result["code"] = str(code)
        if code in (250, 251):
            # Catch-all detection: a random local part answering 250 means the
            # server accepts everything, so ACCEPTED proves nothing there.
            probe = "zz-probe-9f3c1a@%s" % domain
            sock.sendall(f"RCPT TO:<{probe}>\r\n".encode())
            c2, _ = _recv_reply(sock)
            result["status"] = "CATCH_ALL" if c2 in (250, 251) else "ACCEPTED"
        elif code in (550, 551, 553, 554):
            result["status"] = "NO_MAILBOX"
            result["reason"] = text[:120]
        elif code in (450, 451, 452):
            result["status"] = "GREYLISTED"
            result["reason"] = text[:120]
        else:
            result["reason"] = text[:120]
        try:
            sock.sendall(b"QUIT\r\n")
        except Exception:
            pass
    except Exception as exc:
        result["reason"] = type(exc).__name__
        return result
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    _cache_put(email, result["status"], result.get("code") or "0", mx)
    return result


def probe_domain(addresses: list, **kwargs) -> dict:
    """Probe many addresses on one domain over one connection.

    Returns {email: result}. Used by scripts/verify_contacts.py so a domain with
    40 leads costs one connection, not 40.
    """
    addresses = [a.strip().lower() for a in addresses if a and "@" in a]
    out = {}
    pending = []
    for a in addresses:
        hit = _cache_get(a) if kwargs.get("use_cache", True) else None
        if hit:
            out[a] = hit
        else:
            pending.append(a)
    if not pending:
        return out

    domain = pending[0].rsplit("@", 1)[1]
    hosts = _mx_hosts(domain)
    if not hosts:
        for a in pending:
            out[a] = {"status": "INCONCLUSIVE", "code": "0", "mx": "", "reason": "no MX"}
        return out

    helo = kwargs.get("helo", "mail.p3online.in")
    sender = kwargs.get("sender", "connect@purepantryprovisions.com")
    timeout = kwargs.get("timeout", 4.0)
    mx = hosts[0]
    sock = None
    try:
        sock = socket.create_connection((mx, 25), timeout=timeout)
        code, _ = _recv_reply(sock)
        if code != 220:
            raise RuntimeError("banner %s" % code)
        sock.sendall(f"EHLO {helo}\r\n".encode())
        code, _ = _recv_reply(sock)
        if code != 250:
            sock.sendall(f"HELO {helo}\r\n".encode())
            _recv_reply(sock)
        sock.sendall(f"MAIL FROM:<{sender}>\r\n".encode())
        code, text = _recv_reply(sock)
        if code not in (250, 251):
            raise RuntimeError("mail from %s" % code)

        catch_all = None
        for a in pending:
            sock.sendall(f"RCPT TO:<{a}>\r\n".encode())
            c, t = _recv_reply(sock)
            if c in (250, 251):
                if catch_all is None:
                    probe = "zz-probe-9f3c1a@%s" % domain
                    sock.sendall(f"RCPT TO:<{probe}>\r\n".encode())
                    c2, _ = _recv_reply(sock)
                    catch_all = c2 in (250, 251)
                status = "CATCH_ALL" if catch_all else "ACCEPTED"
                out[a] = {"status": status, "code": str(c), "mx": mx}
            elif c in (550, 551, 553, 554):
                out[a] = {"status": "NO_MAILBOX", "code": str(c), "mx": mx,
                          "reason": t[:120]}
            elif c in (450, 451, 452):
                out[a] = {"status": "GREYLISTED", "code": str(c), "mx": mx,
                          "reason": t[:120]}
            else:
                out[a] = {"status": "INCONCLUSIVE", "code": str(c), "mx": mx,
                          "reason": t[:120]}
            _cache_put(a, out[a]["status"], out[a]["code"], mx)
        try:
            sock.sendall(b"QUIT\r\n")
        except Exception:
            pass
    except Exception as exc:
        for a in pending:
            if a not in out:
                out[a] = {"status": "INCONCLUSIVE", "code": "0", "mx": mx,
                          "reason": type(exc).__name__}
                _cache_put(a, "INCONCLUSIVE", "0", mx)
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return out
