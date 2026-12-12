"""Shared UTM campaign tagging for outbound customer-facing links."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

IST_OFFSET = timedelta(hours=5, minutes=30)
UTM_CAMPAIGN_START_IST = date(2026, 12, 1)
_LINK_HOSTS = frozenset({"p3online.in", "www.p3online.in"})
_URL_RX = re.compile(r'https?://(?:www\.)?p3online\.in[^\s<>"\')\]]*', re.I)


def utm_campaign_for(now_utc: datetime | None = None) -> str | None:
    """Return YYYYMM campaign code (e.g. '202612') from 1 Dec 2026 IST onward."""
    ist_now = (now_utc or datetime.utcnow()) + IST_OFFSET
    if ist_now.date() >= UTM_CAMPAIGN_START_IST:
        return ist_now.strftime("%Y%m")
    return None


def add_utm_campaign(url: str, now_utc: datetime | None = None) -> str:
    """Attach utm_campaign=<YYYYMM> to p3online.in URLs from 1 Dec 2026 onward."""
    campaign = utm_campaign_for(now_utc)
    if not campaign or not url:
        return url
    parsed = urlparse(url)
    if parsed.netloc.lower() not in _LINK_HOSTS:
        return url
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "utm_campaign" in params:
        return url
    q = parse_qsl(parsed.query, keep_blank_values=True)
    q.append(("utm_campaign", campaign))
    return urlunparse(parsed._replace(query=urlencode(q)))


def apply_utm_campaign_to_text(text: str, now_utc: datetime | None = None) -> str:
    """Rewrite all p3online.in URLs in outbound text/HTML with utm_campaign from 1 Dec 2026."""
    if not text or not utm_campaign_for(now_utc):
        return text
    return _URL_RX.sub(lambda m: add_utm_campaign(m.group(0), now_utc=now_utc), text)


# ── 28 Nov 2026 re-audit (Tech & Automation): full UTM set on every p3online.in link ──
# tag_links() adds utm_source=b2b, utm_medium=<email|linkedin|whatsapp>, utm_campaign=YYYYMM of the
# SEND month in IST and utm_content=<category>. Used by email_sender at the send choke point; the
# campaign-only helpers above stay for their existing callers (they leave an existing utm_campaign alone).
from datetime import timezone as _tz
from urllib.parse import urlencode as _urlencode
IST = _tz(timedelta(hours=5, minutes=30))

SOURCE = "b2b"
MEDIA = ("email", "linkedin", "whatsapp")

# host must be exactly p3online.in or www.p3online.in; not preceded by '@', '.', a
# word char or '/' (so no emails, subdomains or other domains ending in it).
_LINK = re.compile(
    r"(?<![@\w./-])(?P<scheme>https?://)?(?P<host>(?:www\.)?p3online\.in)"
    r"(?![\w.-]*\w)(?P<path>/[^\s?#\"'<>)\]]*)?(?:\?(?P<query>[^\s#\"'<>)\]]*))?",
    re.I)


def campaign(now: datetime | None = None) -> str:
    """YYYYMM of the send month in IST. Naive datetimes are taken as UTC."""
    now = now or datetime.now(_tz.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_tz.utc)
    return now.astimezone(IST).strftime("%Y%m")


def _slug(v: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (v or "").strip().lower()).strip("_") or "outreach"


def tag_links(text: str, medium: str, content: str, now: datetime | None = None) -> str:
    """Return text with every p3online.in link carrying the full UTM set."""
    if not text or "p3online.in" not in text.lower():
        return text
    medium = medium if medium in MEDIA else "email"
    utms = {"utm_source": SOURCE, "utm_medium": medium,
            "utm_campaign": campaign(now), "utm_content": _slug(content)}
    # Vrini 28 Nov: utm_campaign starts with the December sends (1 Dec 2026 IST); before that the
    # link carries source/medium/content only.
    _n = now or datetime.now(_tz.utc)
    if (_n if _n.tzinfo else _n.replace(tzinfo=_tz.utc)).astimezone(IST).date() < UTM_CAMPAIGN_START_IST:
        utms.pop("utm_campaign")

    def sub(m):
        trail = ""
        path = m.group("path") or "/"
        while path[-1:] in ".,;:" and len(path) > 1:     # sentence punctuation is not part of the URL
            trail = path[-1] + trail
            path = path[:-1]
        q = m.group("query")
        if q is not None:
            while q[-1:] in ".,;:":
                trail = q[-1] + trail
                q = q[:-1]
        params = [(k, v) for k, v in parse_qsl(q or "", keep_blank_values=True) if not k.lower().startswith("utm_")]
        params += list(utms.items())
        return "https://www.p3online.in" + path + "?" + _urlencode(params) + trail

    return _LINK.sub(sub, text)
