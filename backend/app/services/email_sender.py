"""
Gmail SMTP sender for Purity Beans outreach emails.
connect@purepantryprovisions.com is linked to Gmail.
Requires a Gmail App Password (16 chars) from myaccount.google.com → Security → App Passwords.
"""
from __future__ import annotations
import smtplib, os, re

# Load .env HERE rather than relying on the entry point to have done it.
# Reading the credential at import time with a bare os.getenv meant the value
# existed only in processes that happened to call load_dotenv first: the API
# had it, the worker did not. So the worker's reply poller reported
# "ZOHO_APP_PASSWORD not configured" on every cycle and never opened the inbox
# at all — which means our "0 replies" was partly a measurement failure, not
# a market verdict. A module that needs a secret should load it itself.
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "..", "..", ".env"))
except Exception as _e:
    print(f"[email_sender] .env load skipped: {_e}")
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr, getaddresses
from app.services.utm import apply_utm_campaign_to_text
from dataclasses import dataclass
from datetime import datetime
from sqlalchemy.orm import Session
from app.models.models import B2BLead, AgentLog
import logging

_log = logging.getLogger(__name__)

SMTP_HOST = "smtp.zoho.in"   # Zoho India server (zoho.com for non-India)
SMTP_PORT = 587              # STARTTLS

SENDER_EMAIL    = os.getenv("SENDER_EMAIL", "connect@purepantryprovisions.com")
SENDER_PASSWORD = os.getenv("ZOHO_APP_PASSWORD", "")   # Zoho App Password (NOT your login password)
SENDER_NAME     = os.getenv("SENDER_NAME", "Hiten Jain | Pure Pantry Provisions")

# ── The way out of this mailing list ─────────────────────────────────────────
#
# Cold B2B mail with no stated way out has two costs, and the compliance one is
# the smaller: a recipient who cannot find an opt-out uses the spam button
# instead, and that reputation is attached to the same domain and Zoho account
# the store's own mail goes through.
#
# The word is not free text. "unsubscribe" is a token
# reply_intelligence.DO_NOT_CONTACT matches, which sets next_action
# SUPPRESS_ACCOUNT, which decision_engine reads as suppression for the whole
# account -- so this sentence asks for the one reply the pipeline already
# honours. test_email_optout pins that round trip, because asking for a word
# nothing acts on would be a promise the system quietly breaks.
#
# mailto rather than a one-click https link: the unsubscribe URL would have to
# live on dashboard.p3online.in, which is not publicly reachable and should not
# be opened up to serve this. A mailto List-Unsubscribe is valid on its own;
# List-Unsubscribe-Post (one-click) is deliberately not claimed, because it
# requires an endpoint that would honour a POST and there is none.
OPT_OUT_SENTENCE = (
    'If you would rather not hear from us, reply "unsubscribe" and we will '
    "close your file."
)

# ── Asking for WhatsApp, which is the only lawful way that channel opens ────
#
# Enrichment finding a mobile number is not permission, and a business
# publishing a WhatsApp number is not permission either. The only things that
# open the channel are a business saying so on a call or saying so in a reply,
# and email is the one route that can ask at scale.
#
# The ask requests the WORD, not a bare "yes", so the reply carries its own
# evidence: "yes" in an inbox proves nothing on its own, while "yes please
# send it on WhatsApp" is the sentence that has to survive being questioned
# years later. reply_intelligence's WHATSAPP_OPT_IN pattern matches this
# phrasing, and a test pins the round trip.
WHATSAPP_ASK_SENTENCE = (
    'If WhatsApp is more convenient, I can share our catalogue and B2B pricing there. If you would like that, simply reply with your WhatsApp number — or let me know if we can use the number you provided.'
)


def whatsapp_ask(lead) -> str:
    """The ask, but only when it could be acted on.

    Asking a lead with no number is noise, and asking one that already
    consented is asking for permission we have — which reads as if nobody
    recorded the last answer.
    """
    if lead is None:
        return ""
    if (getattr(lead, "consent_status", "") or "").upper() in ("EXPLICIT", "OPTED_IN"):
        return ""
    if not ((getattr(lead, "whatsapp_number", None) or getattr(lead, "phone", None) or "")).strip():
        return ""
    return "\n\n" + WHATSAPP_ASK_SENTENCE
OPT_OUT_TEXT = "\n\n" + OPT_OUT_SENTENCE
OPT_OUT_HTML = (
    '<p style="color:#888;font-size:12px;margin-top:18px">' + OPT_OUT_SENTENCE + "</p>"
)


def _gate_failure(email: "OutreachEmail", reason: str, exc: Exception | None = None) -> "OutreachEmail":
    if exc is None:
        _log.warning("email safety gate refused send: %s", reason)
    else:
        _log.warning("email safety gate unavailable (%s): %s",
                     type(exc).__name__, reason)
    email.status = "failed"
    email.error = f"HELD: {reason}"
    return email


@dataclass
class OutreachEmail:
    to_email: str
    to_name: str
    company: str
    subject: str
    body_text: str
    body_html: str = ""
    sent_at: str = ""
    status: str = "pending"
    error: str = ""
    message_id: str = ""
    smtp_response: str = ""
    # Carried through so send_email can look the lead up and enforce the
    # verified-address gate. Previously lead_id reached build_outreach_email
    # but was used only for the tracking pixel and never stored here, so any
    # guard reading email.lead_id silently saw None and never fired.
    lead_id: int | None = None
    # 28 Nov 2026 re-audit: utm_content for p3online.in links (category/template);
    # filled from the lead's segment/division at send time when left blank.
    utm_content: str = ""


_DOMAIN_CHECK_STATE = {"unavailable": False}
import time

_SELFMX_CACHE: dict[str, bool] = {}

_PORT25_EGRESS = {"checked": 0.0, "ok": None}


def _port25_egress_available(timeout: float = 4.0) -> bool:
    """Can this host open ANY outbound TCP/25 connection?

    14 Nov 2026: Hostinger drops outbound port 25 at the network level (no
    local firewall rule; 443/587 fine; 25 to 1.1.1.1 and to Google both time
    out). When egress is blocked, a port-25 probe proves nothing about the
    recipient, so callers must fail OPEN instead of rejecting the domain.
    Cached for 10 minutes: the answer is a property of the host, not the lead.
    """
    import socket

    now = time.monotonic()
    if _PORT25_EGRESS["ok"] is not None and now - _PORT25_EGRESS["checked"] < 600:
        return bool(_PORT25_EGRESS["ok"])
    ok = False
    for host in ("1.1.1.1", "8.8.8.8"):
        try:
            with socket.create_connection((host, 25), timeout=timeout):
                ok = True
                break
        except OSError:
            continue
    _PORT25_EGRESS.update(ok=ok, checked=now)
    return ok


def _selfmx_allowed(domain: str, egress_ok: bool, probe_ok: bool) -> tuple[bool, str]:
    """Decide a self-MX domain from what the host could actually observe."""
    if probe_ok:
        return True, "self-MX answered 220 on port 25"
    if not egress_ok:
        return True, (
            "self-MX accepted: outbound port 25 is blocked on this host, so the "
            "probe proves nothing about the recipient")
    return False, (
        "MX points only at the bare web domain and no SMTP service answers on "
        "port 25")



def _smtp_answers(host: str, timeout: float = 8.0) -> bool:
    """True when host greets on port 25 with an SMTP 220 banner.

    14 Nov 2026: a self-MX (MX equal to the domain itself) is normal on
    cPanel/Exim hosters and was being rejected as "a web host with no mail
    server". Probed: hotelgreenpathankot.com and ssktraders.in both answer 220
    on port 25. Ask the server instead of guessing from DNS shape.

    The banner is rate-limited by some MTAs (greetdelay): a 4s read returned
    nothing on hotelgreenpathankot.com, so allow the full timeout and one retry.
    """
    import socket

    for attempt in range(2):
        try:
            with socket.create_connection((host, 25), timeout=timeout) as sock:
                sock.settimeout(timeout)
                if sock.recv(64).startswith(b"220"):
                    return True
        except OSError:
            pass
        time.sleep(1.0)
    return False


def domain_is_deliverable(email_addr: str, timeout: float = 5.0) -> bool:
    """
    Live DNS gate: True only if the recipient domain actually exists and can
    receive mail. Last line of defence against fabricated/guessed domains that
    bounce NXDOMAIN (5.4.4) and wreck sender reputation.

    NOTE: this host's system nameserver is unreliable (lookups time out), so we
    ask public DNS (8.8.8.8 / 1.1.1.1) for the MX. Never depend on the default
    resolver. 4 Nov 2026: requires a real MX; an A record alone no longer passes.
    """
    try:
        domain = email_addr.split("@", 1)[1].strip().lower()
    except (IndexError, AttributeError):
        return False
    if not domain or "." not in domain:
        return False

    # 4 Nov 2026 (Hiten approved the MX/trust fix): an A record alone is NOT
    # enough. guptageneralstore.com and mdsupermart.com resolved (web-only, no
    # MX) and passed this gate, then bounced. Now a real, usable MX is required.
    _DOMAIN_CHECK_STATE["reason"] = ""
    try:
        import dns.resolver
        r = dns.resolver.Resolver(configure=False)
        r.nameservers = ["8.8.8.8", "1.1.1.1"]
        r.lifetime = timeout
        r.timeout = timeout
        try:
            ans = r.resolve(domain, "MX")
        except dns.resolver.NXDOMAIN:
            _DOMAIN_CHECK_STATE["reason"] = "domain does not exist (NXDOMAIN)"
            return False
        except dns.resolver.NoAnswer:
            _DOMAIN_CHECK_STATE["reason"] = "domain has no MX record (A record alone is not enough)"
            return False
        hosts = [str(x.exchange).rstrip(".").lower() for x in ans]
        if not hosts or all(h in ("", ".") for h in hosts):
            _DOMAIN_CHECK_STATE["reason"] = "domain publishes a null MX (RFC 7505)"
            return False
        if all(h == domain for h in hosts):
            # 14 Nov 2026 (Vrini gaps, Hiten "fix all the gaps"): Hotel Green Pathankot was
            # MX-blocked 3 times (11:52-12:03 IST) and then sent at 12:10 after the port-25
            # probe below went live at 12:09. 14 Nov 12:57 IST Hiten: "Allow those domains" ->
            # backend/.env sets EMAIL_ALLOW_SELF_MX_SMTP=1 (code default stays OFF / fail closed).
            if os.getenv("EMAIL_ALLOW_SELF_MX_SMTP", "0").strip().lower() not in {"1", "true", "yes", "on"}:
                _DOMAIN_CHECK_STATE["reason"] = (
                    "MX points only at the bare web domain (4 Nov rule; self-MX probe "
                    "off until Hiten approves EMAIL_ALLOW_SELF_MX_SMTP=1)")
                return False
            # MX equal to the domain is a legitimate self-hosted mail setup.
            # Only reject when nothing actually answers SMTP on port 25.
            # 14 Nov 2026: only ask the server when the host can reach port 25 at
            # all. When egress is blocked the probe is skipped and the domain is
            # accepted: an unanswerable probe is not evidence of a dead mailbox.
            ok = _SELFMX_CACHE.get(domain)
            egress_ok = _port25_egress_available(timeout=max(3.0, timeout))
            if ok is None and egress_ok:
                ok = _smtp_answers(domain, timeout=max(timeout, 6.0))
                if ok:
                    _SELFMX_CACHE[domain] = True
            allowed, why = _selfmx_allowed(domain, egress_ok, bool(ok))
            if not allowed:
                _DOMAIN_CHECK_STATE["reason"] = why
                return False
            if not egress_ok:
                _log.warning("self-MX %s accepted without a probe: outbound port "
                             "25 is blocked on this host", domain)
            return True
        return True
    except Exception as _exc:
        _log.warning("email domain safety check unavailable (%s)",
                     type(_exc).__name__)
        # 6 Oct: remember that this False means "could not check", not
        # "does not exist", so send_email can DEFER instead of fail/send.
        _DOMAIN_CHECK_STATE["unavailable"] = True
        return False


def _sender_hard_guard() -> tuple[bool, str]:
    """28 Nov 2026 (Hiten "pause, fix, resume"): last check before SMTP, independent of every earlier gate.
    1. a LIVE slot reservation (human_pace.reserve_server_slot, the server's side of the shared send gate) must exist for this send;
       a caller that reached SMTP without reserving is refused. (Tests without a box ledger have no reservation system and skip this.)
    2. hard pace whoever calls: >= 180 s since the previous claimed send and <= 6 in any rolling hour (file under flock;
       SENDER_GUARD_FILE overrides the path for tests). Claimed at attempt time.
    """
    import json as _j, fcntl as _f, time as _t
    from app.services import human_pace as _hp
    try:
        _has_box = bool(_hp._box_ledger())
    except Exception:
        _has_box = True
    if _has_box and not getattr(_hp._slot, "rid", None):
        return False, "HELD: no live send-gate reservation for this send (reserve_server_slot not held); refusing SMTP"
    _live_guard = "/opt/purity-revenue-os/data/.sender_guard.json"
    _path = os.getenv("SENDER_GUARD_FILE") or _live_guard
    # 30 Nov 2026: tests / verification scripts never touch the live guard file.
    try:
        _tm = _hp._test_mode()
    except Exception:
        _tm = False
    if _tm and os.path.realpath(_path) == os.path.realpath(_live_guard):
        import tempfile as _tf
        _path = os.path.join(_tf.gettempdir(), f"test_sender_guard_{os.getpid()}.json")
    with open(_path + ".lock", "a") as _lk:
        _f.flock(_lk, _f.LOCK_EX)
        try:
            _s = [float(x) for x in _j.load(open(_path)).get("sends", [])]
        except Exception:
            _s = []
        _n = _t.time()
        _s = [x for x in _s if _n - 3600 < x <= _n + 5]
        if _s and _n - max(_s) < 180:
            return False, f"HELD: sender guard {int(_n - max(_s))}s since the last send (hard minimum 180s)"
        if len(_s) >= 6:
            return False, "HELD: sender guard 6 sends already in the last hour (hard maximum 6/h)"
        _s.append(_n)
        _tmp = _path + ".tmp"
        _j.dump({"sends": _s}, open(_tmp, "w"))
        os.replace(_tmp, _path)
    return True, "ok"


def send_email(email: OutreachEmail) -> OutreachEmail:
    """16 Nov 2026 (Hiten: total 30, domestic 20 / export 10, atomic check+log): the daily-cap
    check inside _send_email_impl RESERVES a domestic slot in the shared ledger; it is released
    here after every attempt (a sent email is already counted by record_daily_sent)."""
    try:
        return _send_email_impl(email)
    finally:
        try:
            from app.services import human_pace as _hpr
            _hpr.release_server_slot()
        except Exception:
            pass


def _send_email_impl(email: OutreachEmail) -> OutreachEmail:
    # Read identity at dispatch time so a long-running worker cannot retain a
    # stale/blank From identity after environment configuration changes.
    sender_email = (os.getenv("SENDER_EMAIL") or SENDER_EMAIL or "").strip()
    sender_name = (os.getenv("SENDER_NAME") or SENDER_NAME or "").strip()
    _to = (email.to_email or "").strip().lower()
    _is_self = _to == sender_email.lower()

    # Gate -1: email-only on/off switch, EMAIL_SENDING_ENABLED (default OFF / fail closed).
    # Off = every prospect email is HELD (retry later); founder self-previews exempt.
    if not _is_self:
        try:
            from app.services import human_pace as _hps
            _son, _swhy = _hps.email_sending_enabled()
        except Exception as _exc:
            return _gate_failure(email, "email on/off switch unavailable; email not sent", _exc)
        if not _son:
            return _gate_failure(email, _swhy)

    # Gate 0 (28 Oct): bounce / suppression guard, by ADDRESS, for every
    # prospect send with or without a lead_id. A bounced or suppressed address
    # is never retried (Hiten's rule). See app/services/bounce_guard.py.
    if not _is_self:
        try:
            from app.services.bounce_guard import check as _bounce_check
            _bok, _bwhy = _bounce_check(_to)
        except Exception as _exc:
            return _gate_failure(email, "bounce/suppression guard unavailable; email not sent", _exc)
        if not _bok:
            try:
                from app.observability import REFUSED, decision
                decision("email.bounce_guard", REFUSED, _bwhy,
                         lead=getattr(email, "lead_id", None), to=email.to_email)
            except Exception:
                pass
            _log.warning("bounce guard skipped send (no email sent): %s", _bwhy)
            email.status = "failed"
            email.error = f"BLOCKED: bounce guard - {_bwhy} - not sent"
            return email

    # Gate 0b (29 Oct): wording rules (no free samples, no "100%", Bold and
    # Ultra Blend are agglomerated not freeze-dried, Ultra Blend has chicory).
    if not _is_self:
        try:
            from app.services.wording_gate import check as _wording_check
            _wok, _wwhy = _wording_check(email.subject or "", email.body_text or "")
        except Exception as _exc:
            return _gate_failure(email, "wording gate unavailable; email not sent", _exc)
        if not _wok:
            _log.warning("wording gate blocked send (no email sent): %s", _wwhy)
            email.status = "failed"
            email.error = f"BLOCKED: wording gate - {_wwhy} - not sent"
            return email


    # All prospect sends are hard-held outside India business hours. Founder
    # previews/verification mail to the sender's own inbox are exempt.
    if not _is_self:
        try:
            from datetime import datetime as _dt
            from app.services import business_hours as _bh
            from app.services.business_hours import IST as _IST, is_open
            _n = _dt.now(_IST)
            _fu = False
            try:
                from app.services.human_pace import is_server_followup_email
                _fu = is_server_followup_email(email)
            except Exception:  # noqa: BLE001
                import re as _re_fu
                _fu = bool(_re_fu.match(r"(?i)(?:re|fw|fwd)\s*:", (email.subject or "").strip()))
            if _n.weekday() == 6 and os.getenv("EMAIL_ALLOW_SUNDAY", "0").strip().lower() not in {"1", "true", "yes", "on"}:
                # 7 Dec 2026 (Hiten 16:41 IST): Sunday follow-up emails 11:00-18:00; new/cold blocked.
                if not _fu:
                    return _gate_failure(email, "Sunday is follow-up only - no new/cold emails")
                if not _bh.sunday_followup_open(_n):
                    return _gate_failure(email, "outside Sunday follow-up hours (11:00-18:00 IST)")
            elif not is_open():
                return _gate_failure(email, "outside outreach business hours (Asia/Kolkata 09:30-19:30 Mon-Sat)")
            elif not ((_n.hour, _n.minute) >= (9, 30) and (_n.hour, _n.minute) < (19, 30)):  # 7 Dec 2026 (Hiten 2:45 PM IST "make outreach activity till 7:30"): window end 19:00 -> 19:30 IST.
                return _gate_failure(email, "outside email hours (09:30-19:30 IST Mon-Sat)")
            from app.services import human_pace as _hpd
            # 16 Nov 2026: reserve (atomic check) instead of a bare check, so a box
            # sender cannot take the same last slot between this check and the send.
            _cap_ok, _cap_why = _hpd.reserve_server_slot(kind=("followup" if _fu else ""))
            if not _cap_ok:
                return _gate_failure(email, _cap_why)
        except Exception as _exc:
            return _gate_failure(email, "business-hours gate unavailable; email not sent", _exc)
    else:
        # Founder previews / verification messages still consume Zoho's
        # mailbox quota even though they bypass prospect hours and consent gates.
        try:
            from app.services import human_pace as _hpi
            _cap_ok, _cap_why = _hpi.reserve_server_slot_any_lane()
            if not _cap_ok:
                return _gate_failure(email, _cap_why)
        except Exception as _exc:
            return _gate_failure(email, "shared Zoho quota gate unavailable; email not sent", _exc)

    if not sender_email or "@" not in sender_email:
        return _gate_failure(email, "invalid sender identity; email not sent")

    if not SENDER_PASSWORD:
        email.status = "failed"
        email.error = "ZOHO_APP_PASSWORD not set in .env — get it from accounts.zoho.in → Security → App Passwords"
        return email

    # Hard gate: never send to a domain without a real MX (NXDOMAIN, no MX,
    # null MX, or MX = bare web domain). 4 Nov 2026.
    _DOMAIN_CHECK_STATE["unavailable"] = False
    _deliverable = domain_is_deliverable(email.to_email)
    if not _deliverable and _DOMAIN_CHECK_STATE.get("unavailable"):
        # Guard (6 Oct): DNS safety check could not run -> DEFER (HELD is a
        # retry-later state; queue drain stops and retries next cycle).
        return _gate_failure(email, "email domain safety check unavailable (DNS) - send deferred, will retry")
    if not _deliverable:
        email.status = "failed"
        email.error = (f"BLOCKED: {_DOMAIN_CHECK_STATE.get('reason') or 'domain not deliverable (no MX)'}"
                       f" for {email.to_email} — not sent")
        return email

    # ── Governance gates, enforced at the single chokepoint ──
    #
    # Five endpoints call send_email (approve-journey/bg_send_emails,
    # send_approved_emails, one_click_execute, tender_approve_and_send,
    # push_distributor_draft). Gating them individually left two ungated, so
    # both checks live HERE — every path goes through this function, so there
    # is no way around them.
    #
    # Gate A: a prospect must have a VERIFIED address. An unverified address is
    # a guess, and guesses are what produced 63 NXDOMAIN failures and got the
    # Zoho account flagged. Mail addressed to the founder's own inbox (draft
    # previews) is exempt — that is not outbound to a prospect.
    if not _is_self and getattr(email, "lead_id", None):
        try:
            from app.database.database import SessionLocal
            from app.models.models import B2BLead
            _db = SessionLocal()
            try:
                _lead = _db.query(B2BLead).filter(B2BLead.id == email.lead_id).first()
                if _lead is not None:
                    if not email.utm_content:   # 28 Nov 2026 re-audit: UTM content = lead category
                        email.utm_content = getattr(_lead, "segment", None) or getattr(_lead, "division", None) or ""
                    # ONE authority on whether an address may be used. This
                    # block used to decide for itself and disagreed with the
                    # trust engine: the engine cleared 32 contacts and this
                    # refused 29 of them, so the queue advertised sends the
                    # sender would never make. That is the same defect that
                    # once put "3 email ready" on screen with zero sendable.
                    from app.services.trust_promoter import may_send as _may
                    _ok, _why = _may(_lead)
                    # Every refusal here was previously invisible: this module
                    # logs at DEBUG and nothing configured a handler, so the
                    # reason a send was blocked reached no file, no console and
                    # no operator. The verdict is now recorded with the reason
                    # trust_promoter itself returned.
                    from app.observability import ALLOWED, REFUSED, decision
                    decision("email.send_gate", ALLOWED if _ok else REFUSED, _why,
                             lead=_lead, to=email.to_email,
                             company=getattr(_lead, "company", ""))
                    if not _ok:
                        # On the lead's own record too. A blocked send is a real
                        # step in that business's history: someone tried, and
                        # this is the reason it did not go.
                        try:
                            from app.services import lead_journal as _journal
                            _journal.record(
                                _lead, _db, method=_journal.EMAIL,
                                outcome=_journal.BLOCKED,
                                remark=f"send to {email.to_email} refused: {_why}",
                                by="email_sender")
                            _db.commit()
                        except Exception:
                            pass          # never let the journal block the gate
                        email.status = "failed"
                        email.error = f"BLOCKED: {email.to_email} — {_why}"
                        return email
                    from app.services.outbound_cohort import _cold_outreach_enabled, email_refusal
                    if _cold_outreach_enabled():
                        _held = email_refusal(email, _db)
                    else:
                        from app.services.gate1_holds import evidence_refusal
                        _held = evidence_refusal(_lead, _db)
                    if _held:
                        email.status = "failed"
                        email.error = f"BLOCKED: {_held}"
                        return email
                    is_verified = True
                    # email_verification_status == "VALID" is deliberately NOT
                    # accepted on its own. 82 addresses were found carrying it
                    # having never passed the verifier — written into SQLite with
                    # no event, because this application is not the only writer.
                    # A column another process can set is not a trust signal.
                    if not is_verified:
                        email.status = "failed"
                        email.error = (f"BLOCKED: {email.to_email} is on file but not verified "
                                       f"(email_verified=false) — verify the address before sending")
                        return email

                    # The flag alone is not enough either, for the same reason.
                    # Re-verify HERE, at the last moment before the message
                    # leaves — the only check an out-of-band write cannot get
                    # ahead of. Trust the founder's own evidence: an address the
                    # buyer supplied on a call, or one that has already replied,
                    # is better proof than any DNS lookup.
                    _trust = (getattr(_lead, "email_verification_status", "") or "").upper()
                    if _trust not in ("FOUNDER_CALL_PROVIDED", "REPLIED"):
                        try:
                            from app.services.email_verifier import verify_email
                            # 4th arg is `website`; this passed it as `division`.
                            _v = verify_email(email.to_email, _lead.company or "",
                                              getattr(_lead, "division", "") or "",
                                              _lead.website or "")
                            _st = (_v.get("status") or "UNVERIFIED").upper()
                            # Block only on CONCLUSIVE failure. Requiring
                            # status == "VALID" rejected every catch-all
                            # domain, which is most of the Indian SMB book —
                            # 26 of 32 sendable contacts, all with valid MX.
                            if (_st == "INVALID" or not _v.get("mx_valid")
                                    or _v.get("is_disposable")):
                                email.status = "failed"
                                email.error = (
                                    f"BLOCKED: {email.to_email} conclusively "
                                    f"undeliverable at send time "
                                    f"({_v.get('reason')})")
                                return email
                        except Exception as _exc:
                            return _gate_failure(
                                email,
                                "trust verification unavailable; email not sent",
                                _exc,
                            )
            finally:
                _db.close()
        except Exception as _exc:
            return _gate_failure(
                email,
                "trust/lead safety lookup unavailable; email not sent",
                _exc,
            )

    # Gate A2: account-level governance. Suppression and the company frequency
    # cap are decided per ACCOUNT, not per contact, so no individual sender can
    # evaluate them correctly on its own.
    #
    # Seven call sites reach SMTP and five write EMAIL_SENT. Fixing them one by
    # one is what left two paths ungated the last time, so this lives at the
    # chokepoint every caller must pass. Cadence is deliberately NOT enforced
    # here — a reply response is not a scheduled touch, and blocking it would
    # silence us exactly when a buyer is talking. Cadence stays in the queue,
    # which knows the difference.
    if not _is_self and getattr(email, "lead_id", None):
        try:
            from app.database.database import SessionLocal
            from app.models.models import B2BLead, WorkflowEvent
            from app.services.account_graph import account_for
            _db = SessionLocal()
            try:
                _lead = _db.query(B2BLead).filter(B2BLead.id == email.lead_id).first()
                if _lead is None:
                    return _gate_failure(
                        email,
                        "account governance lead lookup unavailable; email not sent",
                    )
                _acct = account_for(_lead, _db)
                _ids = [x.id for x in _acct["leads"]]
                _stop = _db.query(WorkflowEvent).filter(
                    WorkflowEvent.lead_id.in_(_ids),
                    WorkflowEvent.event_type.in_(
                        ["UNSUBSCRIBED", "DO_NOT_CONTACT", "COMPLAINT"])).first()
                if _stop is not None:
                    email.status = "failed"
                    email.error = (f"BLOCKED: {_acct['name']} asked not to be "
                                   f"contacted ({_stop.event_type}) — suppression "
                                   "is account-wide and absolute")
                    return email
            finally:
                _db.close()
        except Exception as _exc:
            return _gate_failure(
                email,
                "account governance lookup unavailable; email not sent",
                _exc,
            )

    # Gate A3: repeat-send backstop (email_repeat_guard). At most one email per
    # lead (or mailbox) per EMAIL_LEAD_MIN_GAP_HOURS, default 72, unless the
    # buyer engaged after the last one — so replies still go out — plus the
    # EMAIL_HOLD_LEAD_IDS operator hold. AltSpace got 45 emails and FabHotel
    # 37, one per worker cycle, because no layer here asked "did we just email
    # them?". Fails closed.
    if not _is_self and getattr(email, "lead_id", None):
        try:
            from app.database.database import SessionLocal
            from app.services.email_repeat_guard import check as _repeat_check
            _db = SessionLocal()
            try:
                _rok, _rwhy = _repeat_check(_db, int(email.lead_id), to_email=email.to_email)
            finally:
                _db.close()
        except Exception as _exc:
            return _gate_failure(email, "repeat-send guard unavailable; email not sent", _exc)
        if not _rok:
            try:
                from app.observability import REFUSED, decision
                decision("email.repeat_guard", REFUSED, _rwhy, lead=email.lead_id, to=email.to_email)
            except Exception:
                pass
            if _rwhy.startswith("BLOCKED:"):
                email.status = "failed"
                email.error = _rwhy
                return email
            return _gate_failure(email, _rwhy.removeprefix("HELD: "))

    # Gate B: provider-level throttling / account blocks and our own volume,
    # pace and failure limits. Previously only bg_send_emails consulted this,
    # so the other four paths could hammer a flagged account.
    if not _is_self:
        try:
            from app.database.database import SessionLocal
            from app.services.deliverability import check_send_allowed
            _db = SessionLocal()
            try:
                _v = check_send_allowed(_db)
                if not _v.allowed:
                    return _gate_failure(email, f"HELD: {_v.reason}")
            finally:
                _db.close()
        except Exception as _exc:
            return _gate_failure(
                email,
                "deliverability/account safety validation unavailable; email not sent",
                _exc,
            )

    # Preserve a caller-supplied Message-ID (so the DB record and the actually
    # sent header match for IMAP reconciliation); only generate one if absent.
    from email.utils import make_msgid
    msg_id = email.message_id or make_msgid(domain="purepantryprovisions.com")
    email.message_id = msg_id

    # Opt-out, applied HERE rather than in the templates. There are nine
    # subject/body templates across four modules and three callers that build an
    # OutreachEmail directly; adding a footer to each is the "N call sites"
    # pattern that has already caused three bugs in this file. Every send passes
    # through this function, so this is the only place it cannot be missed.
    #
    # Mail addressed to the founder's own inbox (draft previews, verification
    # sends) is exempt: it is not outbound to a prospect, and an opt-out line on
    # a preview would end up quoted inside the real email later.
    if not _is_self and OPT_OUT_SENTENCE not in (email.body_text or ""):
        email.body_text = (email.body_text or "").rstrip() + OPT_OUT_TEXT
        if email.body_html:
            email.body_html = (
                email.body_html.replace("</body>", OPT_OUT_HTML + "</body>")
                if "</body>" in email.body_html
                else email.body_html + OPT_OUT_HTML
            )

    # 15 Nov 2026 (Hiten, 20:11 IST: keep the business number in outreach): the
    # 14 Nov swap is reverted. An older draft that still carries the founder's
    # personal number in place of the business number is corrected here, the
    # one place every send passes through. Founder self/preview sends are exempt.
    from app.services.business_contact import scrub_old_number
    if not _is_self:
        email.body_text = scrub_old_number(email.body_text or "")
        if email.body_html:
            email.body_html = scrub_old_number(email.body_html)

    # 28 Nov 2026 re-audit (Sr. Domestic SM on Hiten's instruction): every
    # p3online.in link carries utm_source/medium/campaign(=send month, IST)/content.
    # One place, every send; founder self/preview sends are exempt like the scrub.
    if not _is_self:
        from app.services.utm import tag_links
        _uc = email.utm_content or "outreach"
        email.body_text = tag_links(email.body_text or "", "email", _uc)
        if email.body_html:
            email.body_html = tag_links(email.body_html, "email", _uc)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = email.subject
    from_header = formataddr((sender_name, sender_email))
    parsed_from = getaddresses([from_header])
    if len(parsed_from) != 1 or parsed_from[0][1].strip().lower() != sender_email.lower():
        return _gate_failure(email, "invalid RFC5322 From header; email not sent")
    msg["From"]    = from_header
    msg["To"]      = f"{email.to_name} <{email.to_email}>" if email.to_name else email.to_email
    msg["Reply-To"] = sender_email
    msg["Message-ID"] = msg_id
    if not _is_self:
        msg["List-Unsubscribe"] = f"<mailto:{sender_email}?subject=unsubscribe>"

    _body_text = apply_utm_campaign_to_text(email.body_text)
    _body_html = apply_utm_campaign_to_text(email.body_html or _text_to_html(_body_text))
    msg.attach(MIMEText(_body_text, "plain", "utf-8"))
    msg.attach(MIMEText(_body_html, "html", "utf-8"))

    if not _is_self:
        try:
            from app.database.database import SessionLocal as _CohortSession
            from app.services.outbound_cohort import email_refusal
            _cdb = _CohortSession()
            try:
                _email_why = email_refusal(email, _cdb)
            finally:
                _cdb.close()
        except Exception as _exc:
            return _gate_failure(email, "email allow-list check unavailable; email not sent", _exc)
        if _email_why:
            return _gate_failure(email, _email_why)

    if not _is_self:
        try:
            _gok, _gwhy = _sender_hard_guard()
        except Exception as _exc:
            return _gate_failure(email, "sender guard unavailable; email not sent", _exc)
        if not _gok:
            return _gate_failure(email, _gwhy)

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(sender_email, SENDER_PASSWORD)
            smtp.sendmail(sender_email, email.to_email, msg.as_string())
        email.status = "sent"
        # Every SMTP-accepted message consumes Zoho account quota, including
        # founder self-previews and verification messages.
        try:
            from app.services import human_pace as _hpd2
            _hpd2.record_daily_sent()
        except Exception:
            _log.exception("could not persist Zoho daily send count after SMTP acceptance")
        try:   # recipient-level log is mirrored into the shared box send ledger
            from app.services import human_pace as _hpd3
            _hpd3.log_server_send(email.to_email, email.subject, getattr(email, "lead_id", None), msg_id)
        except Exception:
            _log.exception("could not persist Zoho send ledger row after SMTP acceptance")
        email.sent_at = datetime.utcnow().isoformat()
        email.smtp_response = "250 OK - Accepted for delivery"
        print(f"SMTP sent successfully. MsgID: {msg_id}")
        # Record the consent-request context only after SMTP accepts the message.
        if not _is_self and getattr(email, "lead_id", None):
            try:
                from app.database.database import SessionLocal
                from app.models.models import B2BLead, WorkflowEvent
                _db = SessionLocal()
                _lead = _db.query(B2BLead).filter(B2BLead.id == email.lead_id).first()
                if _lead and whatsapp_ask(_lead):
                    _db.add(WorkflowEvent(lead_id=_lead.id, event_type="WHATSAPP_CONSENT_REQUESTED", actor="SYSTEM", channel="email", payload={"message_id": msg_id, "request": WHATSAPP_ASK_SENTENCE}, occurred_at=datetime.utcnow()))
                    _db.commit()
                _db.close()
            except Exception as _exc:
                _log.warning("WhatsApp consent request audit failed: %s", _exc)
    except smtplib.SMTPAuthenticationError:
        email.status = "failed"
        email.error = "Zoho auth failed — use App Password from accounts.zoho.in, not your login password"
    except smtplib.SMTPException as e:
        email.status = "failed"
        email.error = str(e)
    except Exception as e:
        email.status = "failed"
        email.error = str(e)

    return email


def send_batch(emails: list[OutreachEmail]) -> list[OutreachEmail]:
    return [send_email(e) for e in emails]


def catalogue_url() -> str:
    """
    The catalogue link, for the CATALOGUE_REQUESTED path only.

    Returns "" when unconfigured, so callers omit the line rather than sending
    a placeholder. A broken or invented link in a B2B email costs more than no
    link at all.

    PURITY_BEANS_CATALOGUE_URL is the canonical name; CATALOGUE_URL is accepted
    as an alias so an existing .env keeps working.
    """
    for key in ("PURITY_BEANS_CATALOGUE_URL", "CATALOGUE_URL"):
        v = (os.getenv(key, "") or "").strip()
        if v.lower().startswith(("http://", "https://")):
            return v
    return ""


def build_outreach_email(
    to_email: str,
    to_name: str,
    company: str,
    subject: str,
    body: str,
    lead_id: int | None = None,
) -> OutreachEmail:
    # SENDER_NAME is "Hiten Jain | Pure Pantry Provisions", so a hardcoded
    # company line repeated it in every email:
    #     Hiten Jain | Pure Pantry Provisions
    #     Pure Pantry Provisions
    # Add the company line only when the sender name does not already carry it.
    _company = "Pure Pantry Provisions"
    _sig = [SENDER_NAME]
    if _company.lower() not in (SENDER_NAME or "").lower():
        _sig.append(_company)
    _sig.append(SENDER_EMAIL)

    # Website in the SIGNATURE, so every template carries it from one place.
    # Nine subject/body templates exist across four modules; adding a link to
    # each is the "N call sites" pattern that has already caused three bugs
    # here. Verified reachable: p3online.in 301s to https://www.p3online.in/
    # (200). purepantryprovisions.com does not resolve at all, so it is not a
    # candidate however plausible it looks.
    _site = (os.getenv("WEBSITE_URL", "https://www.p3online.in") or "").strip()
    if _site:
        _sig.append(_site)

    # The catalogue link is deliberately NOT here.
    #
    # This signature is on every outbound email, so putting it here would have
    # attached the catalogue to cold first touches — breaking the locked rule
    # that the catalogue follows CATALOGUE_REQUESTED, never precedes it.
    #
    # It also guts the conversion mechanic: "Would you like me to send the
    # catalogue?" is a hollow ask when the catalogue is already linked three
    # lines below it. The YES is the step the whole lifecycle turns on, and it
    # has to be worth something.
    #
    # Use catalogue_url() from the catalogue-fulfilment path instead.

    # 23 Oct 2026: founder-mandated signature on ALL outreach emails.
    _FOUNDER_SIG = "Regards,\nHiten Jain\nFounder, Purity Beans | p3online.in\nCall +91 90849 58495\nWhatsApp +91 98555 93323"
    if "Business phone: +91 90849 58495" in (body or ""):
        body_text = body
    else:
        body_text = (body or "").rstrip() + "\n\n" + _FOUNDER_SIG

    # Embed tracking pixel in HTML version
    # Must be a host that is actually reachable from the RECIPIENT's mail
    # client, not just from this machine. The previous default,
    # api.p3online.in, has no DNS record at all — so the pixel in every email
    # ever sent pointed at a dead host and no open could ever be recorded.
    # dashboard.p3online.in is the live cloudflared tunnel and serves this path
    # (verified: 200, content-type image/gif).
    api_base = os.getenv("API_BASE_URL", "https://dashboard.p3online.in")
    pixel_html = ""
    if lead_id:
        pixel_html = f'<img src="{api_base}/api/v1/b2b/track/open/{lead_id}" width="1" height="1" style="display:none" alt="" />'

    body_text = apply_utm_campaign_to_text(body_text)
    html_body = _text_to_html(body_text) + pixel_html

    return OutreachEmail(
        to_email=to_email,
        to_name=to_name,
        company=company,
        subject=subject,
        body_text=body_text,
        body_html=html_body,
        lead_id=lead_id,
    )


def _text_to_html(text: str) -> str:
    lines = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html_body = "<br>".join(lines.splitlines())
    return (
        '<html><body style="font-family:Arial,sans-serif;font-size:14px;'
        'color:#333;line-height:1.7;max-width:600px">'
        f"{html_body}"
        "</body></html>"
    )

from app.services.crm_tracker import CRMTrackerService

# Prices live in ONE place: outreach_engine.SKUS, from the Product Catalogue
# 2026. MRP is uniform for a variant across every channel, so there is no second
# price list to keep in step.
#
# The table that used to sit here quoted Ultra Blend 50 g at ₹302.40 as an
# "institutional" rate against a catalogue MRP of ₹209 — above retail, and
# contradicting Purica, which ran the other way. It was dead code, referenced
# nowhere, which is exactly why it survived: a stale price list nothing renders
# is invisible until someone wires it back in and quotes it to a customer.

# ── Segment-specific one-liners (no unverified claims) ───────────────────────
_SEGMENT_CONTEXT = {
    "corporate":    "We understand {company} manages pantry services for a significant number of employees across its offices.",
    "horeca":       "We understand {company} maintains high hospitality standards where morning coffee directly shapes the guest experience.",
    "distributor":  "We understand {company} serves regional wholesale and retail networks where fast-moving, high-margin SKUs drive business.",
    "wholesale":    "We understand {company} serves regional wholesale and retail networks where fast-moving, high-margin SKUs drive business.",
    "retail":       "We understand {company} caters to quality-conscious consumers where clean-label products command premium shelf space.",
    "government":   "We understand {company} serves a wide network of employees and consumers through its institutional and retail operations.",
    "gifting":      "We understand {company} curates premium gifting solutions where product quality and presentation are paramount.",
}

_SEGMENT_FOCUS = {
    "corporate":   (
        "For office pantry supply we offer:\n"
        "• Direct wholesale contract pricing\n"
        "• Bulk packs for high-volume consumption\n"
        "• PAN India dispatch with next-day shipping on orders above minimum quantity"
    ),
    "horeca":      (
        "For hospitality supply we offer:\n"
        "• Single-serve sachets and bulk jars\n"
        "• Dispenser-compatible formats\n"
        "• Bulk pricing for breakfast service and in-room amenities"
    ),
    "distributor": (
        "For distribution partnerships we offer:\n"
        "• 8% trade discount on MRP + 2% cash discount on MRP only if payment is received within the agreed payment period + up to 2% performance incentive on MRP only after the agreed performance target is achieved (maximum potential benefit is 12%; performance incentive is not deducted upfront)\n"
        "• Wholesale MOQ 12 jars; freight at actuals, borne by the buyer\n"
        "• Fast-moving SKUs with strong shelf rotation"
    ),
    "wholesale":   (
        "For wholesale partnerships we offer:\n"
        "• 8% trade discount on MRP + 2% cash discount on MRP only if payment is received within the agreed payment period + up to 2% performance incentive on MRP only after the agreed performance target is achieved (maximum potential benefit is 12%; performance incentive is not deducted upfront)\n"
        "• Wholesale MOQ 12 jars; freight at actuals, borne by the buyer\n"
        "• Consistent supply with PAN India logistics"
    ),
    "retail":      (
        "For retail supply we offer:\n"
        "• Clean-label premium positioning\n"
        "• Display-ready packaging (wholesale MOQ 12 jars; freight at actuals, borne by the buyer)\n"
        "• 20% retailer margin; retailer purchase price is 80% of MRP, with replenishment support"
    ),
    "government":  (
        "For institutional supply we offer:\n"
        "• GeM-listed and direct procurement options\n"
        "• Bulk institutional pricing with volume discounts\n"
        "• FSSAI-licensed supply chain"
    ),
    "gifting":     (
        "For gifting supply we offer:\n"
        "• Premium gift-ready packaging\n"
        "• Custom assortment boxes\n"
        "• Bulk corporate gifting pricing"
    ),
}

def _greeting_for(lead: B2BLead) -> str:
    """
    Safe greeting rules:
    - Government / GeM leads: always 'Dear Procurement Team,' or 'Dear Purchase Officer,'
      (never assume a name or title from scraped data; institutional contacts change often)
    - Corporate / HORECA: use first name if known, else 'Dear Sir/Madam,'
    - Distributor / Retail / Wholesale / Gifting: use first name if known, else 'Dear Sir/Madam,'
    """
    div = (lead.division or "corporate").lower()
    if div == "government":
        named = "Dear Procurement Team,"
    else:
        name = (lead.contact_name or "").strip()
        first_name = name.split()[0] if name else ""
        named = f"Dear {first_name}," if first_name else "Dear Sir/Madam,"
    # 17 Nov 2026 (Hiten, via CRO): generic inboxes greet the business, not a name.
    from app.services.email_greeting import outreach_greeting
    return outreach_greeting(getattr(lead, "email", "") or "", getattr(lead, "company", "") or "", named)


def _closing_for(lead: B2BLead) -> str:
    """
    GeM is a platform, not the buyer — closing line must reflect that.
    All other companies: 'work with your organisation.'
    """
    company_lower = lead.company.lower()
    if "gem" in company_lower or "government e-marketplace" in company_lower:
        return (
            "We look forward to supporting government departments and "
            "public sector organisations through the GeM platform."
        )
    return "We look forward to the opportunity to work with your organisation."


def get_personalized_intro(lead: B2BLead) -> str:
    """Return a safe, verifiable opening — no unverified expansion claims."""
    greeting = _greeting_for(lead)
    div = (lead.division or "").lower()
    # Falling back to the corporate line is what told "Balaji's Mart", a kirana,
    # that it "manages pantry services for employees across its offices" — the
    # classifier emits grocery / hotel_canteen / wholesaler_agglo and this map
    # has none of them, so nearly every draft became the pantry pitch. The
    # category pitches now live in outreach_engine, keyed on what the classifier
    # actually produces; an unmapped category raises there rather than guessing.
    from app.services.outreach_engine import pitch_for, UnmappedCategory
    try:
        context = pitch_for(div).context.format(company=lead.company)
    except UnmappedCategory:
        # Say nothing about their business rather than something wrong about it.
        context = "I am writing from Pure Pantry Provisions about Purity Beans instant coffee."
    return f"{greeting}\n\n{context}"


# ── Category-aware email profiles ─────────────────────────────────────────────
# Each category gets its own subject hook, "why we selected you" framing, value
# angle (the benefit THAT category cares about), use case, and next step. Every
# line uses only verified product facts + the lead's real fields — no invented
# claims about the recipient. Expected annual opportunity stays INTERNAL and is
# never written into the email.

_CATEGORY_PROFILE: dict[str, dict] = {
    "distributor": {
        "subject": "Direct factory pricing on Purity Beans instant coffee",
        "why": "we're expanding our distribution network{loc} and are looking for established partners with experience in the instant coffee category.",
        "angle": "Why distributors partner with Purity Beans",
        "bullets": ["Healthy trade margins on fast-moving freeze-dried SKUs",
                    "Selective regional territory and dealer support",
                    "Consistent PAN-India supply and strong shelf rotation"],
        "use_case": "supplying retailers, kirana networks, and institutional buyers in your territory",
        "next_step": "we'd be glad to share the dealer margin sheet",
    },
    "corporate": {
        "subject": "Office Pantry Coffee Supply — {company}",
        "why": "we work with offices{loc} that want dependable, premium pantry coffee for their teams.",
        "angle": "Why corporate offices choose Purity Beans",
        "bullets": ["Consistent premium quality for staff and guest pantries",
                    "Reliable replenishment with transparent contract pricing",
                    "Simple procurement — single point of contact, PAN-India dispatch"],
        "use_case": "office pantry supply, employee beverage programs, and meeting-room refreshments",
        "next_step": "we can share pantry pricing for your team",
    },
    "hotel": {
        "subject": "Premium Coffee Supply for {company}",
        "why": "we supply hospitality businesses{loc} where the morning coffee directly shapes the guest experience.",
        "angle": "Why hotels choose Purity Beans",
        "bullets": ["Premium, consistent taste guests remember",
                    "Single-serve sachets and bulk jars for breakfast and in-room service",
                    "Dependable supply so you never run short in season"],
        "use_case": "in-room amenities, breakfast service, and banquet/conference catering",
        "next_step": "we'd be happy to share our range and pricing with your F&B team",
    },
    "cafe": {
        "subject": "Coffee Supply Partnership — {company}",
        "why": "we work with cafés{loc} that care about beverage quality and repeat customers.",
        "angle": "Why cafés choose Purity Beans",
        "bullets": ["Pure coffee, no chicory (Purica, Purista, Bold) - a clean, premium cup",
                    "Freeze-dried Arabica & Robusta options for your menu",
                    "Consistent supply that keeps your regulars coming back"],
        "use_case": "your instant/base coffee menu and high-volume service",
        "next_step": "we can share our range so your team can compare it",
    },
    "retail": {
        "subject": "Stock Purity Beans Coffee — {company}",
        "why": "we're placing our range with quality-focused retailers{loc}.",
        "angle": "Why retailers stock Purity Beans",
        "bullets": ["Clean-label premium positioning with strong sell-through",
                    "Display-ready packaging with shelf appeal",
                    "20% retailer margin; retailer purchase price is 80% of MRP, with replenishment support"],
        "use_case": "shelf placement, promotions, and repeat consumer purchase",
        "next_step": "we can share the retail margin sheet",
    },
    "facility_management": {
        "subject": "Multi-Site Coffee Supply — {company}",
        "why": "we support facility and pantry-management companies{loc} that run beverage supply across multiple client sites.",
        "angle": "Why facility management companies choose Purity Beans",
        "bullets": ["Centralised, multi-site supply with a single point of contact",
                    "Consolidated billing and transparent contract pricing",
                    "Reliable PAN-India dispatch across all your locations"],
        "use_case": "centralised pantry supply across the sites you manage",
        "next_step": "we can put together a multi-site supply proposal",
    },
    "hospital": {
        "subject": "Reliable Pantry Coffee Supply — {company}",
        "why": "we supply institutional pantries{loc} that need dependable, hygienic beverage supply.",
        "angle": "Why healthcare institutions choose Purity Beans",
        "bullets": ["FSSAI-licensed, hygienic supply chain",
                    "Reliable replenishment for staff, admin, and cafeteria pantries",
                    "Bulk formats with transparent institutional pricing"],
        "use_case": "staff pantries, administrative areas, and cafeteria service",
        "next_step": "we'd be glad to share institutional pricing",
    },
    "government": {
        "subject": "Institutional Coffee Supply — {company}",
        "why": "we serve institutional and government buyers{loc} through compliant, direct and GeM procurement.",
        "angle": "Why institutions choose Purity Beans",
        "bullets": ["FSSAI-licensed, MSME-registered",
                    "GeM-listed and direct procurement options",
                    "Bulk institutional pricing with documented compliance"],
        "use_case": "canteen, pantry, and institutional catering requirements",
        "next_step": "we can share our compliance documents and institutional price list",
    },
    "gifting": {
        "subject": "Premium Coffee Gifting — {company}",
        "why": "we work with gifting and event companies{loc} that curate premium assortments.",
        "angle": "Why gifting companies choose Purity Beans",
        "bullets": ["Premium, gift-ready presentation",
                    "Custom assortment boxes and festive packs",
                    "Bulk corporate-gifting pricing and dependable timelines"],
        "use_case": "festive hampers, corporate gifting, and event packs",
        "next_step": "we can share gifting formats and pricing",
    },
    "education": {
        "subject": "Campus Pantry Coffee Supply — {company}",
        "why": "we supply educational institutions{loc} across their staff rooms, cafeterias, and administration.",
        "angle": "Why institutions choose Purity Beans",
        "bullets": ["Consistent premium quality for staff and faculty pantries",
                    "Bulk formats for cafeterias and canteens",
                    "Reliable supply with transparent institutional pricing"],
        "use_case": "staff rooms, cafeterias, and administrative pantries",
        "next_step": "we'd be happy to share institutional pricing",
    },
}
_CATEGORY_PROFILE["wholesale"] = _CATEGORY_PROFILE["distributor"]
_CATEGORY_PROFILE["horeca"] = _CATEGORY_PROFILE["hotel"]

_CATEGORY_KEYWORDS = [
    ("hospital",            ("hospital", "clinic", "medical", "healthcare", "nursing")),
    ("education",           ("school", "college", "university", "institute", "academy", "vidyalaya", "campus", "coaching")),
    ("facility_management", ("facility", "facilities", "management services", "housekeeping", "pantry management")),
    ("cafe",                ("cafe", "café", "coffee house", "bakery", "bistro", "brew")),
    ("hotel",               ("hotel", "resort", "inn", "residency", "hospitality", "banquet")),
    ("gifting",             ("gift", "hamper")),
]


def _resolve_email_category(lead: B2BLead) -> str:
    """Map a lead to its finest email category using verified fields + name
    signals. Falls back to the broad division/segment, then 'corporate'."""
    seg = (lead.segment or lead.division or "").lower()
    try:   # re-audit 29 Oct: a shop named as a shop gets the retail intro
        from app.services.outreach_engine import retail_by_name, RESELLER_DIVS
        if retail_by_name(lead.company or "") and seg not in RESELLER_DIVS \
                and (lead.division or "").lower() not in RESELLER_DIVS:
            return "retail"
    except Exception:
        pass
    if seg in _CATEGORY_PROFILE and seg not in ("corporate", "horeca"):
        return seg
    hay = f"{lead.company or ''} {lead.industry or ''} {lead.division or ''} {lead.segment or ''}".lower()
    # Word-boundary match so "hospitality" does not trip the "hospital" keyword.
    for cat, kws in _CATEGORY_KEYWORDS:
        if any(re.search(rf"\b{re.escape(k)}\b", hay) for k in kws):
            return cat
    if seg in _CATEGORY_PROFILE:
        return seg
    return "corporate"


def _caterer_prior_sends(lead):
    """EMAIL_SENT events for this lead, or None if it cannot be counted (treated as 'already emailed')."""
    try:
        from app.database.database import SessionLocal
        from app.models.models import WorkflowEvent
        _db = SessionLocal()
        try:
            return _db.query(WorkflowEvent).filter(WorkflowEvent.lead_id == lead.id,
                                                   WorkflowEvent.event_type == "EMAIL_SENT").count()
        finally:
            _db.close()
    except Exception:
        return None


class NoPitchError(ValueError):
    """14 Nov 2026 (Hiten "Restore the 4 Nov caterer pitch"): raised instead of falling back
    to the generic intro for a caterer that has already been emailed. No draft is made."""


# Range list for the legacy fallback body only (15 Nov 2026). "Pure" only for the
# pure varieties; Ultra Blend is rich agglomerated coffee that contains chicory.
_FALLBACK_RANGE_LINES = (
    "\u2022 Purica (arabica, freeze-dried): pure coffee, no chicory",
    "\u2022 Purista (robusta, freeze-dried): pure coffee, no chicory",
    "\u2022 Bold (agglomerated): pure coffee, no chicory",
    "\u2022 Prima (agglomerated): pure coffee",
    "\u2022 Gourmet Duo (Purista + Purica): Arabica & Robusta pure coffee",
    "\u2022 Ultra Blend (agglomerated): 70% Robusta coffee : 30% chicory",
    "\u2022 Variety Box: an assortment from the range, it contains chicory",
)


def generate_b2b_pitch_email(lead: B2BLead) -> tuple[str, str]:
    """
    Every EmailDraft in the system is created through this one function, so it
    is where the category engine belongs. Routing it here fixed all four draft
    creators at once — and it is why "Quality Mart", a grocery, sat in the
    Approval Center with a pantry pitch: the draft had been generated on 01 Jul
    by the old path and stored, so fixing the generator alone changed nothing
    that was already written.

    Falls through to the legacy body only for a category the engine has no pitch
    for, which raises there rather than guessing.
    """
    from app.services.email_greeting import has_usable_business_name
    if not has_usable_business_name(getattr(lead, "company", "") or ""):
        raise NoPitchError(
            f"lead {getattr(lead, 'id', '?')}: no usable company name — will not draft until a real name is on file"
        )
    try:
        from app.services.outreach_engine import build_draft, relationship
        from app.services.outreach_templates import SIGNATURE
        from app.database.database import SessionLocal
        from app.models.models import WorkflowEvent, LeadInteraction

        db = SessionLocal()
        try:
            ev = db.query(WorkflowEvent).filter(WorkflowEvent.lead_id == lead.id).all()
            inter = db.query(LeadInteraction).filter(
                LeadInteraction.lead_id == lead.id,
                LeadInteraction.superseded_by_id.is_(None)).all()
            rel = relationship(ev, inter)
            mem = {}
            for i in sorted(inter, key=lambda x: x.occurred_at or datetime.min):
                for fld in ("decision_maker", "current_supplier", "preferred_contact_time",
                            "monthly_consumption_kg"):
                    v = getattr(i, fld, None)
                    if v not in (None, ""):
                        mem[fld] = v
            for fld in ("decision_maker", "current_supplier"):
                if not mem.get(fld) and getattr(lead, fld, None):
                    mem[fld] = getattr(lead, fld)
            sent = [e for e in ev if e.event_type == "EMAIL_SENT"]
            replied = any("REPLI" in (e.event_type or "") for e in ev)
            days = (datetime.utcnow() - max(e.occurred_at for e in sent)).days if sent else None
            # 16 Nov 2026: in-thread replies answer the thread's actual subject.
            _last_subj = ""
            for _e in sorted(sent, key=lambda x: x.occurred_at or datetime.min):
                _p = _e.payload if isinstance(_e.payload, dict) else {}
                if _p.get("subject"):
                    _last_subj = str(_p.get("subject"))
            d = build_draft(lead, mem, len(sent), replied, days, SIGNATURE, rel=rel,
                            last_subject=_last_subj or None)
            return d["subject"], d["body"]
        finally:
            db.close()
    except Exception as _e:
        # Silence here cost real drafts: every email fell back to the generic
        # body and nobody could see why. Log it, keep falling through.
        import logging
        logging.getLogger(__name__).warning(
            "category engine unavailable for lead %s (%s) — using legacy body: %s: %s",
            getattr(lead, "id", "?"), getattr(lead, "division", "?"),
            type(_e).__name__, _e)
        # 14 Nov 2026: caterers NEVER get the generic legacy body. Not yet emailed ->
        # the approved caterer intro; already emailed -> no draft (follow-ups keep their
        # normal timing through sequence_engine/send_queue).
        from app.services.outreach_engine import is_caterer as _is_cat, caterer_intro as _cat_intro
        if _is_cat(lead):
            _prior = _caterer_prior_sends(lead)
            if _prior == 0:
                from app.services.lead_quality import display_name as _dn
                _cs, _cb = _cat_intro(_dn(getattr(lead, "company", "") or ""), getattr(lead, "contact_name", "") or "",
                                      email=getattr(lead, "email", "") or "")
                # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intro subject (caterers are domestic).
                from app.services.outreach_engine import domestic_intro_subject as _dis
                return _dis(lead, _cs), _cb
            raise NoPitchError(f"lead {getattr(lead, 'id', '?')}: caterer already emailed "
                               f"({_prior if _prior is not None else 'unknown'}); no generic fallback") from _e

    """
    Category-aware B2B outreach email. Picks the finest matching category
    (distributor / corporate / hotel / cafe / retail / facility_management /
    hospital / government / gifting / education) and tailors the subject, the
    'why we selected you' line, the value angle, use case, and next step to it.

    Rules enforced:
      - Only verified product facts + the lead's real fields (company, city,
        decision-maker name if known) — never invents claims about the recipient
      - Expected annual opportunity is INTERNAL — never written into the email
      - No 'We manufacture' (brand/trader), no founder story, no MRP
      - Role-safe greeting; institutional buyers get a neutral salutation
    """
    cat = _resolve_email_category(lead)
    # Customer-facing name, not the raw directory string. This produced
    # "A sample for WrkPod | Coworking Space in Coimbatore | Shared Office
    # Space?" as a live subject line — a scraped listing shown to a buyer, and
    # an unmistakable signal that nobody wrote the message. The raw value stays
    # on the record for provenance; only what the buyer reads is cleaned.
    try:
        from app.services.lead_quality import display_name
        company = display_name(lead.company or "")
    except Exception:
        company = (lead.company or "").strip()
    greeting = _greeting_for(lead)
    city_part = f" in {lead.city}" if lead.city else ""
    from app.services.email_greeting import came_across_line

    is_verified = cat not in ("", "unknown", "needs_reclassification")
    
    if is_verified:
        if cat in ("distributor", "wholesale", "wholesaler"):
            why_line = came_across_line(company, lead.city, "while researching food distribution businesses in your region.")
            prop_line = "We are exploring distribution opportunities for Purity Beans and wanted to see whether the range could be relevant to your network."
            cta = "Would you be open to reviewing our catalogue and distributor pricing?"
        elif cat in ("retail_kirana", "retail", "grocery_chain"):
            why_line = came_across_line(company, lead.city, "while researching retail stores in your region.")
            prop_line = "We are expanding retail availability of Purity Beans and wanted to explore whether the range could be relevant for your store."
            cta = "May I share our catalogue and retailer pricing?"
        elif cat in ("supermarket", "modern_trade"):
            why_line = came_across_line(company, lead.city, "while researching modern trade and supermarket outlets in your region.")
            prop_line = "We are expanding the retail presence of Purity Beans and would like to explore a potential listing with your stores."
            cta = "Would it be useful if I shared our product catalogue and trade terms?"
        elif cat in ("corporate_office", "office_pantry", "manufacturing", "facility_management", "hospital", "school", "college", "government", "institutional_buyer"):
            why_line = came_across_line(company, lead.city, "while researching organizations and workspace facility networks in your region.")
            prop_line = "We supply instant coffee for workplace and pantry requirements and wanted to understand whether this may be relevant to your organisation."
            cta = "May I share our institutional range for consideration?"
        elif cat in ("hotel", "restaurant", "cafe", "horeca"):
            why_line = came_across_line(company, lead.city, "while researching hospitality and F&B venues in your region.")
            prop_line = "We wanted to explore whether Purity Beans could be relevant to your instant coffee requirements."
            cta = "Would you be open to reviewing our range and trade pricing?"
        else:
            why_line = came_across_line(company, lead.city, "while researching businesses in your region.")
            prop_line = "We are reaching out to explore potential opportunities to work with your organization."
            cta = "Would you be open to reviewing our catalogue and trade pricing?"
    else:
        why_line = came_across_line(company, lead.city, "while researching businesses in your region that may have a potential requirement for our instant coffee range.")
        prop_line = "We are reaching out to explore whether our instant coffee portfolio is relevant to your operations."
        cta = "Would you be open to reviewing our catalogue and trade pricing?"

    subject = f"Purity Beans instant coffee — {company}"
    # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intro subject; export leads keep the above.
    from app.services.outreach_engine import domestic_intro_subject
    subject = domestic_intro_subject(lead, subject)

    from app.services.outreach_engine import margin_line
    # 15 Nov 2026: outreach_engine has no FULL_RANGE_LINES, so this fallback
    # crashed on import every time. Use the engine's list if it ever gains one,
    # else the local list below. The main path (build_draft) is unchanged.
    try:
        from app.services.outreach_engine import FULL_RANGE_LINES
    except ImportError:
        FULL_RANGE_LINES = _FALLBACK_RANGE_LINES
    _ml = margin_line(cat)
    # 28 Nov 2026: the factory line carries 25% trade + 5% cash on jars (no commission),
    # so that offer is not repeated next to it.
    # margin line for retail and distributors stays.
    from app.services.email_factory_line import FACTORY_RATES_LINE as _FL
    _ml = f"{_ml}\n\n{_FL}\n\n" if _ml else f"{_FL}\n\n"
    _range = "\n".join(FULL_RANGE_LINES)
    body = f"""{greeting}

I hope you are doing well.

{why_line} {prop_line}

{_ml}Purity Beans is the premium instant coffee range from Pure Pantry Provisions, with zero artificial flavors and no additives. The full range:
{_range}

We're FSSAI Licensed, MSME Registered, GST Compliant, with reliable PAN-India supply.

{cta}

Regards,
Hiten Jain
Founder, Purity Beans | p3online.in
Call +91 90849 58495
WhatsApp +91 98555 93323"""

    return subject, body


# ── Email quality gate ────────────────────────────────────────────────────────
# Red flags that should block or warn before any email is sent.

_QUALITY_FLAGS = [
    {
        "id": "unverified_claim",
        "label": "Unverified claim",
        "patterns": [
            "i noticed", "i heard", "i saw that", "i read that",
            "is expanding", "is growing", "is opening", "is launching",
            "recently raised", "just announced",
        ],
        "severity": "block",
        "tip": "Remove unverified claims about the recipient's activities. Use factual segment context instead.",
    },
    {
        "id": "false_manufacturer_claim",
        "label": "False manufacturer claim",
        "patterns": [
            "we manufacture", "our factory", "our manufacturing", "manufactured by us",
            "we produce", "our production facility",
        ],
        "severity": "block",
        "tip": "Pure Pantry Provisions is a brand/trader, not a manufacturer. Use 'We offer' or 'We supply' instead.",
    },
    {
        "id": "gem_closing_error",
        "label": "GeM addressed as buyer",
        "patterns": [
            "look forward to working with gem",
            "look forward to work with gem",
            "opportunity to work with gem",
        ],
        "severity": "block",
        "tip": "GeM is a platform, not the buyer. Use: 'We look forward to supporting government departments through the GeM platform.'",
    },
    {
        "id": "founder_story",
        "label": "Founder personal story",
        "patterns": [
            "coma", "medical accident", "survived", "recovery", "personal note",
        ],
        "severity": "block",
        "tip": "Remove the founder story from first outreach. Move it to your website or company profile.",
    },
    {
        "id": "mrp_shown",
        "label": "MRP shown to buyer",
        "patterns": ["mrp ₹", "mrp rs", "mrp rs.", "m.r.p"],
        "severity": "block",
        "tip": "Institutional buyers should only see institutional price, not MRP.",
    },
    {
        "id": "too_long",
        "label": "Email too long",
        "patterns": [],   # checked by word count
        "word_limit": 260,
        "severity": "warn",
        "tip": "Keep first-touch emails under 220–260 words. Procurement managers skim; shorter wins.",
    },
    {
        "id": "generic_greeting",
        "label": "Generic greeting",
        "patterns": ["hi md,", "hi md ", "dear md,", "dear sir or madam", "to whom it may concern", "hi there,"],
        "severity": "warn",
        "tip": "Use the recipient's name or 'Dear Procurement Team,' — never 'Hi MD'.",
    },
    {
        "id": "numbered_reply_prompt",
        "label": "Numbered reply prompt",
        "patterns": ["reply with:\n1.", "reply with:\n\n1.", "1. sample required", "2. call back required"],
        "severity": "warn",
        "tip": "Replace numbered reply options with a single, natural CTA: 'Let us know a convenient time for a short call.'",
    },
]


def validate_email_quality(subject: str, body: str) -> dict:
    """
    Run the automated quality gate on a draft email.
    Returns:
      {
        "score": int (0–100),
        "grade": "A" | "B" | "C" | "F",
        "blocks": [...],   # must-fix issues that should prevent sending
        "warnings": [...], # should-fix issues
        "passed": bool,    # False if any block-level issue found
      }
    """
    text = (subject + "\n" + body).lower()
    blocks: list[dict] = []
    warnings: list[dict] = []

    for flag in _QUALITY_FLAGS:
        if flag["id"] == "too_long":
            word_count = len(body.split())
            if word_count > flag["word_limit"]:
                entry = {
                    "id": flag["id"],
                    "label": flag["label"],
                    "tip": flag["tip"],
                    "detail": f"{word_count} words (limit {flag['word_limit']})",
                }
                warnings.append(entry)
            continue

        matched = [p for p in flag["patterns"] if p in text]
        if matched:
            entry = {
                "id": flag["id"],
                "label": flag["label"],
                "tip": flag["tip"],
                "detail": f"Found: {', '.join(matched[:3])}",
            }
            if flag["severity"] == "block":
                blocks.append(entry)
            else:
                warnings.append(entry)

    deductions = len(blocks) * 20 + len(warnings) * 5
    score = max(0, 100 - deductions)

    if score >= 90:
        grade = "A"
    elif score >= 75:
        grade = "B"
    elif score >= 50:
        grade = "C"
    else:
        grade = "F"

    return {
        "score": score,
        "grade": grade,
        "blocks": blocks,
        "warnings": warnings,
        "passed": len(blocks) == 0,
    }

def run_bulk_outreach(
    db: Session,
    simulate: bool = True,
    custom_body: str | None = None,
    statuses: list[str] | None = None,
) -> dict:
    target_statuses = statuses or ["DISCOVERED", "QUALIFIED"]
    leads = db.query(B2BLead).filter(
        B2BLead.email.like("%@%"),
        B2BLead.status.in_(target_statuses)
    ).all()

    report = {
        "total_leads_found": len(leads),
        "emails_processed": 0,
        "emails_sent_real": 0,
        "emails_simulated": 0,
        "failed_leads": [],
        "details": []
    }

    zoho_password = os.getenv("ZOHO_APP_PASSWORD", "")
    is_smtp_available = bool(zoho_password and zoho_password != "your_zoho_app_password_here" and zoho_password.strip() != "")

    from app.services.email_greeting import has_usable_business_name
    for lead in leads:
        if not has_usable_business_name(getattr(lead, "company", "") or ""):
            report["failed_leads"].append({
                "company": lead.company,
                "error": "no usable company name — will not draft until a real name is on file",
            })
            continue
        if custom_body:
            if lead.contact_name:
                body = custom_body.replace("Hi {contact_name},", f"Hi {lead.contact_name},").replace("{contact_name}", lead.contact_name)
            else:
                body = custom_body.replace("Hi {contact_name},", "Hi,").replace("{contact_name}", "")
            body = body.replace("{company}", lead.company)
            subject = f"Premium Pantry Coffee Supply Proposal for {lead.company}"
            # 16 Nov 2026 10:24 PM IST (Hiten, card t112s540): domestic intro subject; export keeps the above.
            from app.services.outreach_engine import domestic_intro_subject as _dis_bulk
            subject = _dis_bulk(lead, subject)
        else:
            subject, body = generate_b2b_pitch_email(lead)
        # 17 Nov 2026 (Hiten, via CRO): generic inboxes greet the business, not a name.
        from app.services.email_greeting import apply_generic_inbox_greeting
        body = apply_generic_inbox_greeting(lead.email, lead.company or "", body)

        email_obj = build_outreach_email(lead.email, lead.contact_name, lead.company, subject, body)
        
        sent_real = False
        error_msg = ""
        
        if is_smtp_available and not simulate:
            result_email = send_email(email_obj)
            if result_email.status == "sent":
                sent_real = True
            else:
                error_msg = result_email.error
        
        if sent_real:
            report["emails_sent_real"] += 1
            lead.status = "EMAIL_SENT"
            lead.recommended_action = "[OUTREACH SENT] Introduction email sent via Zoho. Awaiting reply or call booking."
            lead.qualification_notes = f"Outreach email successfully sent on {datetime.utcnow().strftime('%d %b %Y')}."
            lead.last_updated = datetime.utcnow()
        elif simulate or not is_smtp_available:
            report["emails_simulated"] += 1
            lead.status = "EMAIL_SENT"
            lead.recommended_action = "[OUTREACH SIMULATED] Introduction email drafted for Zoho sending. Awaiting reply."
            lead.qualification_notes = f"Outreach email generated and logged in pipeline (simulated delivery) on {datetime.utcnow().strftime('%d %b %Y')}."
            lead.last_updated = datetime.utcnow()
        else:
            report["failed_leads"].append({"company": lead.company, "error": error_msg})
            continue

        CRMTrackerService.recalculate_lead_score_and_action(lead)
        db.commit()

        # Log agent activity
        db.add(AgentLog(
            agent_name="B2B Outreach Agent",
            action="Sent Bulk B2B Outreach Email",
            timestamp=datetime.utcnow(),
            payload={
                "company": lead.company,
                "to_email": lead.email,
                "subject": subject,
                "real_delivery": sent_real,
                "body_snippet": body[:120]
            }
        ))
        db.commit()

        report["emails_processed"] += 1
        report["details"].append({
            "company": lead.company,
            "to_email": lead.email,
            "subject": subject,
            "body": body,
            "real_delivery": sent_real
        })

    return report


def reconcile_sent_emails_via_imap(db: Session) -> dict:
    from app.models.models import EmailDraft, B2BLead
    import imaplib
    import email as pyemail
    import logging
    from datetime import datetime, timedelta
    
    report = {
        "status": "success",
        "processed": 0,
        "matched": 0,
        "errors": []
    }
    
    sender_email = os.getenv("SENDER_EMAIL", "connect@purepantryprovisions.com")
    password = os.getenv("ZOHO_APP_PASSWORD", "")
    
    if not password or password == "your_zoho_app_password_here" or password.strip() == "":
        report["status"] = "error"
        report["errors"].append("ZOHO_APP_PASSWORD not set or placeholder.")
        return report
        
    try:
        # Connect to Zoho IMAP
        imap_host = "imap.zoho.in"
  # Explicit timeout: imaplib inherits the global socket default, which
        # is None unless something else happened to set it, so a silent
        # network stall blocks forever. The worker's main loop went 5h40m
        # without completing a cycle (heartbeat cadence is 600s) while its
        # auto-warm daemon thread kept logging — so pm2 read 'online' and
        # nothing reported a problem.
        mail = imaplib.IMAP4_SSL(imap_host, 993, timeout=30)
        mail.login(sender_email, password)
        
        # Select Sent folder
        status, folder_data = mail.select("Sent")
        if status != 'OK':
            status, folder_data = mail.select("[Zoho]/Sent")
            
        if status != 'OK':
            report["status"] = "error"
            report["errors"].append("Could not select Sent folder in Zoho IMAP.")
            return report
            
        # Search for recent messages in the last 7 days
        since_date = (datetime.utcnow() - timedelta(days=7)).strftime("%d-%b-%Y")
        status, data = mail.search(None, f'SINCE {since_date}')
        
        if status != 'OK':
            report["status"] = "error"
            report["errors"].append("Failed to search sent emails.")
            return report
            
        mail_ids = data[0].split()
        report["processed"] = len(mail_ids)
        
        # Fetch the Message-ID for each recent sent email
        for m_id in mail_ids[-50:]:  # Process up to last 50 emails
            status, msg_data = mail.fetch(m_id, '(BODY[HEADER.FIELDS (MESSAGE-ID DATE SUBJECT TO)])')
            if status != 'OK' or not msg_data:
                continue
                
            raw_headers = msg_data[0][1]
            if not raw_headers:
                continue
                
            msg = pyemail.message_from_bytes(raw_headers)
            msg_id_header = msg.get("Message-ID")
            if not msg_id_header:
                continue
                
            zoho_msg_id = msg_id_header.strip()
            
            # Find matching draft in DB
            draft = db.query(EmailDraft).filter(EmailDraft.zoho_message_id == zoho_msg_id).first()
            if draft:
                if draft.status != "SENT":
                    draft.status = "SENT"
                    draft.delivery_status = "PROVIDER_ACCEPTED"
                    draft.sent_at = datetime.utcnow()
                    
                    # Update lead status
                    lead = db.query(B2BLead).filter(B2BLead.id == draft.lead_id).first()
                    if lead and lead.status != "EMAIL_SENT":
                        lead.status = "EMAIL_SENT"
                        lead.last_updated = datetime.utcnow()
                        
                    report["matched"] += 1
                    print(f"Matched draft {draft.id} with Zoho Sent mail.")
                    
        db.commit()
        mail.close()
        mail.logout()
        
    except Exception as e:
        report["status"] = "error"
        report["errors"].append(str(e))
        logging.error(f"IMAP Reconciler error: {str(e)}")
        
    return report



def reconcile_inbound_replies_via_imap(db) -> dict:
    from app.models.models import B2BLead, LeadInteraction, EmailDraft
    from app.services.pipeline_tracker import track
    import imaplib
    import email as pyemail
    import logging
    import os
    import re
    from datetime import datetime, timedelta
    
    report = {
        "status": "success",
        "processed": 0,
        "matched": 0,
        "errors": []
    }
    
    sender_email = os.getenv("SENDER_EMAIL", "connect@purepantryprovisions.com")
    password = os.getenv("ZOHO_APP_PASSWORD", "")
    
    if not password or password == "your_zoho_app_password_here" or password.strip() == "":
        report["status"] = "error"
        report["errors"].append("ZOHO_APP_PASSWORD not set or placeholder.")
        return report
        
    try:
        imap_host = "imap.zoho.in"
  # Explicit timeout: imaplib inherits the global socket default, which
        # is None unless something else happened to set it, so a silent
        # network stall blocks forever. The worker's main loop went 5h40m
        # without completing a cycle (heartbeat cadence is 600s) while its
        # auto-warm daemon thread kept logging — so pm2 read 'online' and
        # nothing reported a problem.
        mail = imaplib.IMAP4_SSL(imap_host, 993, timeout=30)
        mail.login(sender_email, password)
        
        status, folder_data = mail.select("INBOX")
        if status != 'OK':
            report["status"] = "error"
            report["errors"].append("Could not select INBOX folder in Zoho IMAP.")
            return report
            
        # Search for recent messages in the last 7 days
        since_date = (datetime.utcnow() - timedelta(days=7)).strftime("%d-%b-%Y")
        status, data = mail.search(None, f'SINCE {since_date}')
        
        if status != 'OK':
            report["status"] = "error"
            report["errors"].append("Failed to search inbox emails.")
            return report
            
        mail_ids = data[0].split()
        report["processed"] = len(mail_ids)
        
        def classify_intent(text_content: str) -> str:
            text_lower = text_content.lower()
            if any(k in text_lower for k in ("sample", "samples", "tasting", "taste", "test kit", "sample kit")):
                return "SAMPLE_REQUEST"
            if any(k in text_lower for k in ("price", "pricing", "cost", "quote", "quotation", "rate", "rates", "discount")):
                return "PRICING_REQUEST"
            if any(k in text_lower for k in ("call me", "phone", "mobile", "number", "talk", "schedule", "meet", "meeting", "call later", "busy")):
                return "CALL_REQUEST"
            if any(k in text_lower for k in ("already buy", "current supplier", "existing supplier", "buying from")):
                return "EXISTING_SUPPLIER"
            if any(k in text_lower for k in ("not interested", "no thanks", "don't need", "unsubscribe", "remove", "stop emailing")):
                return "NOT_INTERESTED"
            if any(k in text_lower for k in ("wrong person", "not correct person", "not responsible")):
                return "WRONG_PERSON"
            if any(k in text_lower for k in ("no requirement", "no need", "don't require")):
                return "NO_REQUIREMENT"
            if any(k in text_lower for k in ("interest", "info", "details", "catalogue", "catalog")):
                return "INTERESTED"
            return "UNKNOWN"

        for m_id in mail_ids[-50:]:  # Process up to last 50 inbox emails
            status, msg_data = mail.fetch(m_id, '(RFC822)')
            if status != 'OK' or not msg_data:
                continue
                
            raw_email = msg_data[0][1]
            if not raw_email:
                continue
                
            msg = pyemail.message_from_bytes(raw_email)
            
            # Parse From address
            from_header = msg.get("From", "")
            email_match = re.search(r'[\w\.-]+@[\w\.-]+', from_header)
            if not email_match:
                continue
            sender_addr = email_match.group(0).lower().strip()
            
            # Skip if sender is ourselves
            if sender_addr == sender_email.lower().strip():
                continue
                
            # Find lead
            lead = db.query(B2BLead).filter(B2BLead.email.ilike(sender_addr)).first()
            if not lead:
                continue
                
            # Get body content
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = str(part.get("Content-Disposition"))
                    if content_type == "text/plain" and "attachment" not in content_disposition:
                        try:
                            body = part.get_payload(decode=True).decode(errors="ignore")
                        except Exception as _exc:
                            # Swallowed on purpose — this path must not break the
                            # caller — but never silently: a failure with no name is
                            # how the category engine fell back for hours unnoticed.
                            _log.debug('suppressed: %s: %s', type(_exc).__name__, _exc)
                        break
            else:
                try:
                    body = msg.get_payload(decode=True).decode(errors="ignore")
                except Exception as _exc:
                    # Swallowed on purpose — this path must not break the
                    # caller — but never silently: a failure with no name is
                    # how the category engine fell back for hours unnoticed.
                    _log.debug('suppressed: %s: %s', type(_exc).__name__, _exc)
                    
            intent = classify_intent(body or msg.get("Subject", ""))
            # A reply to the dedicated WhatsApp request can grant consent.
            try:
                from app.services.whatsapp_consent import capture_email_reply
                consent_result = capture_email_reply(
                    lead, db, body or "",
                    message_id=msg.get("Message-ID", ""),
                    subject=str(msg.get("Subject", "") or ""),
                    # Headers are the reliable machine signal (Auto-Submitted,
                    # X-Autoreply); body text alone misses auto-replies that
                    # do not say "out of office".
                    headers={k: v for k, v in msg.items()},
                )
                if consent_result.get("recorded"):
                    print(f"WhatsApp consent captured for {lead.company}: {consent_result.get('consent_phone')}")
                    # 7 Dec 2026 (Hiten 2:43 PM IST): an email yes / WhatsApp number now reaches
                    # Klaviyo the same way a call yes does (subscribe -> verified -> paced draft).
                    try:
                        db.flush()
                        from app.services import klaviyo_sync as _ks
                        _ks.schedule(lead, call_ref=(msg.get("Message-ID", "") or None),
                                     consented_at=getattr(lead, "consent_timestamp", None),
                                     consent_source="EMAIL_REPLY_WHATSAPP_REQUEST")
                    except Exception as _kexc:
                        _log.warning("Klaviyo sync after email consent failed: %s", _kexc)
            except Exception as _exc:
                _log.warning("WhatsApp consent capture failed: %s", _exc)
            
            # Register interaction + pause sequence
            existing_inter = db.query(LeadInteraction).filter(
                LeadInteraction.lead_id == lead.id,
                LeadInteraction.method == "email",
                LeadInteraction.outcome == "replied",
                LeadInteraction.remark.like("Inbound email reply: %")
            ).first()
            
            if not existing_inter:
                before_status = lead.status
                lead.status = "REPLIED"
                lead.last_updated = datetime.utcnow()
                
                draft = db.query(EmailDraft).filter(EmailDraft.lead_id == lead.id).order_by(EmailDraft.id.desc()).first()
                if draft:
                    draft.reply_status = "REPLIED"
                    draft.replied_at = datetime.utcnow()
                    
                inter = LeadInteraction(
                    lead_id=lead.id,
                    method="email",
                    outcome="replied",
                    remark=f"Inbound email reply: {msg.get('Subject', '')} - Classified intent: {intent}",
                    occurred_at=datetime.utcnow(),
                    lead_owner="SYSTEM_IMAP"
                )
                db.add(inter)
                
                # Delete any open OutreachReminders to halt future follow-ups
                from app.models.models import OutreachReminder
                db.query(OutreachReminder).filter(
                    OutreachReminder.lead_id == lead.id,
                    OutreachReminder.status == "OPEN"
                ).delete()
                
                track(db, "EMAIL_REPLIED", lead_id=lead.id, actor="SYSTEM", channel="email",
                      before_status=before_status, after_status="REPLIED",
                      payload={"subject": msg.get("Subject", ""), "intent": intent, "body_snippet": (body or "")[:200]})
                      
                report["matched"] += 1
                print(f"IMAP Reply Sync: Lead {lead.company} replied! Paused outbound sequences.")
                
        db.commit()
        mail.close()
        mail.logout()
        
    except Exception as e:
        report["status"] = "error"
        report["errors"].append(str(e))
        logging.error(f"IMAP Inbox Reply Reconciler error: {str(e)}")
        
    return report
