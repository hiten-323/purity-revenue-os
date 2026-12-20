"""Normalised business keys for the 7-day rule and holds (28 Nov 2026 CRO audit).

The 7-day rule matched only on domain or exact address, so the same business on a
webmail address was missed (The Sun Park: chandigarh@sunparkresorts.com on 25 Nov,
then thesunparkresort2024@gmail.com queued). name_key() folds a company name to a
comparable key; domain_name_key() does the same for a company email domain or
website host, so "The Sun Park Resort", "Sun Park Resorts" and sunparkresorts.com
all give "sunpark". phone_key() is the last 10 digits.
"""
from __future__ import annotations

import re

# Generic words that do not identify a business. Kept short on purpose: a word
# that is part of many real names (cafe, foods, bakery) stays, so two different
# cafes never collapse into one key.
_STOP = {
    "the", "and", "of", "pvt", "private", "ltd", "limited", "llp", "inc", "co", "company",
    "corp", "corporation", "india", "indian", "group", "resort", "resorts", "hotel", "hotels",
    "official", "online", "store", "shop",
}
_DOMAIN_TRAIL = ("resorts", "resort", "hotels", "hotel", "india", "group", "online", "official")
MIN_KEY_LEN = 5          # shorter keys ("abc") are too likely to collide


def name_key(company: str | None) -> str:
    s = re.sub(r"\(.*?\)", " ", (company or "").lower())
    s = re.split(r"\s[|\-–—:]\s", s)[0]               # "Sun Park | Chandigarh" -> "sun park"
    words = [w for w in re.findall(r"[a-z0-9]+", s) if w not in _STOP]
    k = "".join(words)
    k = re.sub(r"\d{4}$", "", k)                         # trailing year (thesunparkresort2024)
    return k if len(k) >= MIN_KEY_LEN else ""


def domain_name_key(domain_or_url: str | None) -> str:
    d = (domain_or_url or "").strip().lower()
    d = d.split("@")[-1].split("://", 1)[-1].split("/", 1)[0]
    if d.startswith("www."):
        d = d[4:]
    label = d.split(".")[0] if d else ""
    label = re.sub(r"[^a-z0-9]", "", label)
    if label.startswith("the") and len(label) > 3 + MIN_KEY_LEN:
        label = label[3:]
    label = re.sub(r"\d{2,4}$", "", label)
    changed = True
    while changed:
        changed = False
        for t in _DOMAIN_TRAIL:
            if label.endswith(t) and len(label) - len(t) >= MIN_KEY_LEN:
                label, changed = label[: -len(t)], True
    return label if len(label) >= MIN_KEY_LEN else ""


def phone_key(phone: str | None) -> str:
    d = re.sub(r"\D", "", str(phone or ""))
    return d[-10:] if len(d) >= 10 else ""


FREEMAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "rediffmail.com", "icloud.com", "me.com", "aol.com", "zoho.com", "zohomail.in",
    "protonmail.com", "proton.me", "ymail.com",
}
_GENERIC_LOCAL = {"info", "contact", "sales", "admin", "office", "hello", "support", "enquiry", "enquiries",
                  "booking", "bookings", "reservation", "reservations", "accounts", "purchase", "hr", "care",
                  "customercare", "mail", "team", "marketing"}


def email_name_key(email: str | None) -> str:
    """Business key of an address: the company domain, or for webmail the local part
    (thesunparkresort2024@gmail.com -> sunpark). Generic inboxes on webmail give ""."""
    e = (email or "").strip().lower()
    if "@" not in e:
        return ""
    local, dom = e.rsplit("@", 1)
    if dom in FREEMAIL:
        local = re.sub(r"[._+-]", "", local.split("+")[0])
        return "" if local in _GENERIC_LOCAL else domain_name_key(local)
    return domain_name_key(dom)
