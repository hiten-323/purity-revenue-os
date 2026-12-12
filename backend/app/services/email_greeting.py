"""Greeting for outreach emails to generic inboxes.

17 Nov 2026, 12:29 PM IST — Hiten (voice-typed in CRO's chat, user cu:413692930):
"For children, name boxes, address to the business, rather than a name."

Read as: keep sending to generic inboxes (info@, reservation@, booking@, ...),
but greet the business ("Dear {Business} team,"), not a person's name.
Named contacts keep their existing name greeting. Subject, body and caps are
unchanged. Generic inboxes are not filtered out.

The safe fallback when no usable business name is available is the existing
generic: "Dear Sir/Madam,".
"""
from __future__ import annotations

import re

from app.services.identity import ROLE_PREFIX, split_address
from app.services.lead_quality import display_name

SAFE_GENERIC = "Dear Sir/Madam,"

# Function mailboxes not in ROLE_PREFIX but clearly not a person.
_EXTRA_GENERIC_LOCAL = frozenset({
    "customercare", "customer-care", "customer_care",
    "customerservice", "customer-service", "customer_service",
    "customersupport", "customer-support", "customer_support",
    "accounts", "purchase", "purchases", "procurement",
    "marketing", "reception", "frontdesk", "front-desk", "front_desk",
    "reachout", "webmaster", "noreply", "no-reply", "no_reply",
})

_GENERIC_LOCAL = ROLE_PREFIX | _EXTRA_GENERIC_LOCAL

# Placeholders some composers use when company is missing.
_UNUSABLE_COMPANY = frozenset({
    "", "your company", "your business", "company", "unknown", "n/a", "na", "-",
})

# Leading greeting token only (the rest of the line / body is preserved).
_OPENING_GREETING = re.compile(
    r"^(?:Dear\s+[^\n]+,|Hello\s+[^\n]+,|Hi\s+[^\n]+,"
    r"|Namaste(?:\s+[^\n]+)?,|Sir/Madam,)",
    re.I,
)


def is_generic_inbox(address: str) -> bool:
    """True when the mailbox local-part is a function, not a person.

    Matches an exact local-part in the role/generic list, and also
    reservation.neemleaf@gmail.com / jiomartb2b.care@ril.com, where the first
    or last token (split on . _ - +) is a role word. Does not change
    identity.is_role_address, which stays an exact-local-part check used by
    trust scoring.
    """
    lp, _dom = split_address(address)
    if not lp:
        return False
    if lp in _GENERIC_LOCAL:
        return True
    tokens = [t for t in re.split(r"[._+\-]", lp) if t]
    if not tokens:
        return False
    return tokens[0] in _GENERIC_LOCAL or tokens[-1] in _GENERIC_LOCAL


def business_greeting(company: str) -> str:
    """'Dear {Business} team,' or SAFE_GENERIC if the name is not usable."""
    biz = display_name(company or "")
    if not biz or biz.strip().lower() in _UNUSABLE_COMPANY:
        return SAFE_GENERIC
    return f"Dear {biz} team,"


def outreach_greeting(email: str, company: str, named_greeting: str) -> str:
    """Business greeting for a generic inbox; otherwise named_greeting unchanged."""
    if is_generic_inbox(email):
        return business_greeting(company)
    return named_greeting


def replace_opening_greeting(body: str, new_greeting: str) -> str:
    """Replace only the opening greeting token; leave the rest of the body as-is."""
    if not body or not new_greeting:
        return body
    m = _OPENING_GREETING.match(body)
    if not m:
        return body
    return new_greeting + body[m.end():]


def apply_generic_inbox_greeting(email: str, company: str, body: str) -> str:
    """If the recipient is a generic inbox, swap the opening greeting only."""
    if not is_generic_inbox(email):
        return body
    return replace_opening_greeting(body, business_greeting(company))


def has_usable_business_name(company: str) -> bool:
    """True when a customer-facing company name can be used in a sentence.

    Empty values and the placeholders composers historically substituted
    ("your company", "your business", …) are not usable. Used by draft
    admission and generators to block *new* drafts/emails until a real
    name is on the lead. Existing stored drafts are not affected: the
    EmailDraft before_insert hook does not run on update, and send paths
    use the stored body.
    """
    biz = display_name(company or "")
    return bool(biz) and biz.strip().lower() not in _UNUSABLE_COMPANY


def usable_business_name(company: str) -> str:
    """display_name(company) if usable, otherwise empty."""
    biz = display_name(company or "")
    if not biz or biz.strip().lower() in _UNUSABLE_COMPANY:
        return ""
    return biz


def came_across_line(company: str, city: str | None, while_clause: str) -> str:
    """Build the historical 'I came across {company}{city_part} {while_clause}' line.

    When `company` is non-empty the result is byte-identical to
    f"I came across {company}{city_part} {while_clause}" with
    city_part = f" in {city}" if city else "".

    When `company` is empty, the company clause is dropped and the
    sentence is rephrased so there is no double space or dangling
    preposition. If a city is present, "in your region" in the clause
    is replaced with "in {city}".
    """
    city_part = f" in {city}" if city else ""
    if company:
        return f"I came across {company}{city_part} {while_clause}"
    text = (while_clause or "").strip()
    if city:
        if " in your region that " in text:
            text = text.replace(" in your region that ", f" in {city} that ", 1)
        elif text.endswith("in your region."):
            text = text[: -len("in your region.")] + f"in {city}."
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    return text

