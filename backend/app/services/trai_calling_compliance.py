"""Fail-closed TRAI compliance gate for India-originated promotional AI calls.

This gate is intentionally independent of per-lead consent and DNC checks.
A prospect's consent or a public business number does not replace the
originating-provider, DLT, 140-series, autodialer and DCA requirements.
"""
from __future__ import annotations

import os
import re
from typing import Mapping

_DIGITS = re.compile(r"\D+")


def _digits(value: str | None) -> str:
    return _DIGITS.sub("", str(value or ""))


def _flag(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name, "") or "").strip().lower() in {"1", "true", "yes", "on"}


def promotional_calling_refusal(env: Mapping[str, str] | None = None) -> str | None:
    """Return a refusal reason unless every required promotional-call control is evidenced."""
    e = env or os.environ
    actual = _digits(e.get("CALLER_ID") or e.get("VOBIZ_FROM_NUMBER") or e.get("PLIVO_FROM_NUMBER"))
    declared = _digits(e.get("TRAI_PROMOTIONAL_CALLER_ID"))
    if not re.fullmatch(r"(?:140\d{7}|91140\d{7})", actual) or not declared or actual != declared:
        return "TRAI_COMPLIANCE_BLOCKED: provider caller ID must match the assigned 140-series promotional number"
    required = (
        _flag(e, "TRAI_PROMOTIONAL_CALLING_COMPLIANT"),
        bool(str(e.get("TRAI_DLT_PE_ID", "") or "").strip()),
        bool(str(e.get("TRAI_DLT_TELEMARKETER_ID", "") or "").strip()),
        _flag(e, "TRAI_AUTODIALER_DECLARED"),
        bool(str(e.get("TRAI_AUTODIALER_DECLARATION_REF", "") or "").strip()),
        _flag(e, "TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED"),
        bool(str(e.get("TRAI_DCA_SCRUBBING_REF", "") or "").strip()),
        bool(str(e.get("TRAI_PROVIDER_APPROVAL_REF", "") or "").strip()),
    )
    if not all(required):
        return "TRAI_COMPLIANCE_BLOCKED: DLT PE/telemarketer registration, originating-provider autodialer declaration, DCA preference scrubbing and provider approval are not all evidenced"
    return None


def service_calling_refusal(env: Mapping[str, str] | None = None) -> str | None:
    """Separate fail-closed gate for transactional/service autodialer calls."""
    e = env or os.environ
    actual = _digits(e.get("CALLER_ID") or e.get("VOBIZ_FROM_NUMBER") or e.get("PLIVO_FROM_NUMBER"))
    declared = _digits(e.get("TRAI_SERVICE_CALLER_ID"))
    standard_1600 = bool(re.fullmatch(r"(?:1600\d{6}|911600\d{6})", declared))
    other_approved = _flag(e, "TRAI_SERVICE_OTHER_SERIES_APPROVED") and bool(
        str(e.get("TRAI_SERVICE_OTHER_SERIES_APPROVAL_REF", "") or "").strip()
    )
    if not actual or not declared or actual != declared or not (standard_1600 or other_approved):
        return "TRAI_COMPLIANCE_BLOCKED: service calls require a provider-matched 1600-series or formally approved service caller ID"
    required = (
        _flag(e, "TRAI_SERVICE_CALLING_COMPLIANT"),
        bool(str(e.get("TRAI_DLT_PE_ID", "") or "").strip()),
        bool(str(e.get("TRAI_DLT_TELEMARKETER_ID", "") or "").strip()),
        _flag(e, "TRAI_AUTODIALER_DECLARED"),
        bool(str(e.get("TRAI_AUTODIALER_DECLARATION_REF", "") or "").strip()),
        bool(str(e.get("TRAI_SERVICE_PROVIDER_APPROVAL_REF", "") or "").strip()),
    )
    if not all(required):
        return "TRAI_COMPLIANCE_BLOCKED: service-call DLT registration, autodialer declaration and provider approval are not evidenced"
    return None
