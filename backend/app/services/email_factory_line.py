"""Direct-factory-rates line for outreach EMAIL copy.

15 Nov 2026, 8:50 PM IST, Hiten: "For the outreach email. should mention direct
factory rates up to thirty percent off. Losing on the middleman. So that we can
increase the share to our partners."

Email only. WhatsApp templates and voice scripts do not use this line.
Pure functions, no I/O. add_factory_line() puts the line in an email once,
near the offer/pitch paragraph, and is a no-op when it is already there.
"""
from __future__ import annotations

import re

DISCOUNT_PHRASE = "direct sourcing and segment commercial terms on Purity Beans jars and jar packs"
# Commercial terms single source of truth: app.services.commercial_terms
FACTORY_RATES_LINE = (
    "Direct factory rates from Pure Pantry Provisions: no middleman, transparent segment "
    "commercial terms (wholesale MOQ 12 jars; freight at actuals, borne by the buyer)."
)

# Older lines that already say the same offer ("up to 30% off" when bought
# direct). They are replaced in place by the factory line instead of
# duplicating the "up to 30% off" claim.
_EQUIV_RX = re.compile(
    r"^(?P<bullet>[ \t]*(?:\u2022|-|\*)[ \t]*)?"
    r"(?:When (?:bought|you buy) directly from us, you get up to 30% off MRP(?: on event volumes)?\.?"
    r"|Up to 30% off MRP on event volumes when you buy directly from us\.?"
    r"|Corporate pricing: up to 30% off\.?"
    r"|Direct factory rates: 25% trade \+ 5% cash discount on Purity Beans jars and jar packs\. No middleman, so more of the margin goes to you, our partner\.?"
    r"|Direct factory rates, up to 30% off\. No middleman, so more of the margin goes to you, our partner\.?)[ \t]*$",
    re.I | re.M)

_SIG_RX = re.compile(
    r"^\s*(warm\s+regards|kind\s+regards|best\s+regards|regards|best|thanks|thank\s+you|"
    r"sincerely|cheers|warm\s+wishes)\b[^\n]{0,20}(\n|$)|^\s*hiten(\s+jain)?\s*(\n|$|\|)",
    re.I)
_MARGIN_RX = re.compile(
    r"30\s*%\s*(gross\s+)?margin|margin[^\n.]{0,25}30\s*%|trade\s+discount", re.I)
_PITCH_RX = re.compile(
    r"^\s*(Purity Beans is (a|the) premium|I am writing from Pure Pantry|We are Purity Beans|"
    r"We make pure instant coffee|We supply instant coffee|We would love to supply)", re.I)
_BULLET_RX = re.compile(r"^\s*(\u2022|-|\*)\s+")


def has_factory_line(text: str) -> bool:
    return FACTORY_RATES_LINE.lower() in (text or "").lower()


def _is_bullets(p: str) -> bool:
    lines = [ln for ln in p.splitlines() if ln.strip()]
    return bool(lines) and all(_BULLET_RX.match(ln) for ln in lines)


def add_factory_line(body: str, *, min_paragraphs: int = 2) -> str:
    """Return body with the factory line in it exactly once.

    Placement, first match wins:
      1. an older equivalent "up to 30% off" line is replaced in place;
      2. after the paragraph with the 30% margin / trade-discount offer;
      3. after the pitch paragraph (and its bullet list, if one follows);
      4. before the closing question (the call to action);
      5. before the signature.
    A body with fewer than ``min_paragraphs`` content paragraphs and no pitch
    paragraph (a one-line note such as "Following up on sample") is returned
    unchanged.
    """
    if not body or not body.strip() or has_factory_line(body):
        return body
    if _EQUIV_RX.search(body):
        return _EQUIV_RX.sub(lambda m: (m.group("bullet") or "") + FACTORY_RATES_LINE, body, count=1)

    parts = re.split(r"(\n[ \t]*\n+)", body)
    paras, seps = parts[0::2], parts[1::2]
    sig = len(paras)
    for i in range(1, len(paras)):
        if _SIG_RX.match(paras[i]):
            sig = i
            break
    content = [i for i in range(1, sig) if paras[i].strip()]
    if len(content) < min_paragraphs and not any(_PITCH_RX.match(paras[i]) for i in content):
        return body

    at = None
    for i in reversed(content):
        if _MARGIN_RX.search(paras[i]):
            at = i + 1
            break
    if at is None:
        for i in content:
            if _PITCH_RX.match(paras[i]):
                at = i + 1
                if at < sig and _is_bullets(paras[at]):
                    at += 1
                break
    if at is None:
        for i in reversed(content):
            if paras[i].rstrip().endswith("?") and i != content[0]:
                at = i
                break
    if at is None:
        at = sig
    paras.insert(at, FACTORY_RATES_LINE)
    seps.insert(min(at - 1, len(seps)), "\n\n")
    out = paras[0]
    for s, p in zip(seps, paras[1:]):
        out += s + p
    return out
