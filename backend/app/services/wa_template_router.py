"""Which approved WhatsApp template a lead's first message uses (14 Nov 2026).

Hiten, 18:37 IST: "Yes, do set an office version." Offices, pantries, corporates
and institutions get the office template (direct factory-rate wording) instead of the
shops/distributors template (margin wording).

Approval-aware and fail-safe. The office template is used ONLY when both are on:
  WA_OFFICE_TEMPLATE_APPROVED=1  Meta approved the template in Klaviyo
  WA_OFFICE_FLOW_ROUTED=1        the live Klaviyo flow sends it when the event's
                                 template_key names it (a split on template_key)
Until then every lead keeps the current template, exactly as before.
Pure functions, no I/O: the same lead always gets the same answer (idempotent).
"""
from __future__ import annotations

import os

DEFAULT_TEMPLATE = "pb_b2b_fullrange_hinglish"
OFFICE_TEMPLATE_DEFAULT = "pb_b2b_office_hinglish_v2"  # 15 Nov 2026: v1 (Xh3bJw) deleted; v2 = Klaviyo Tf7yek, number +91 90849 58495

# division is the reliable field; B2BLead.segment defaults to "corporate" for
# everyone (restaurants, caterers, unknowns), so a bare segment="corporate" is
# NOT taken as an office signal.
OFFICE_DIVISIONS = frozenset({
    "corporate_office", "corporate", "facility_management", "institutional_buyer",
    "institution", "school", "college", "university", "hospital", "government",
    "office", "office_pantry", "coworking",
})
OFFICE_SEGMENTS = frozenset({
    "corporate_office", "facility_management", "institutional_buyer", "institution",
    "office", "office_pantry", "coworking", "government",
})


def _on(name: str) -> bool:
    return (os.getenv(name, "0") or "0").strip().lower() in {"1", "true", "yes", "on"}


def office_template() -> str:
    return (os.getenv("WA_OFFICE_TEMPLATE", OFFICE_TEMPLATE_DEFAULT) or "").strip() or OFFICE_TEMPLATE_DEFAULT


def office_template_live() -> bool:
    return _on("WA_OFFICE_TEMPLATE_APPROVED") and _on("WA_OFFICE_FLOW_ROUTED")


def _get(lead, key):
    if isinstance(lead, dict):
        return lead.get(key)
    return getattr(lead, key, None)


def _norm(v) -> str:
    return str(v or "").strip().lower().replace("-", "_").replace(" ", "_")


def is_office_lead(lead) -> bool:
    div = _norm(_get(lead, "division"))
    if div and div != "unknown":
        return div in OFFICE_DIVISIONS
    return _norm(_get(lead, "segment")) in OFFICE_SEGMENTS


def template_for(lead, default: str | None = None) -> str:
    base = (default or "").strip() or DEFAULT_TEMPLATE
    if office_template_live() and is_office_lead(lead):
        return office_template()
    return base


def with_office(approved: set) -> set:
    """The auto-send allow-list, plus the office template once it is live."""
    out = set(approved)
    if office_template_live():
        out.add(office_template())
    return out
