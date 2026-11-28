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
