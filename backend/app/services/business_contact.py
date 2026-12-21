"""The business contact numbers printed in outreach.

19 Nov 2026, Hiten's commercial directive:
- Founder WhatsApp: +91 98555 93323
- Business phone: +91 90849 58495

Both numbers are active and official:
- WhatsApp lines carry +91 98555 93323 for direct founder engagement.
- Phone lines / voice carry +91 90849 58495.
"""
from __future__ import annotations

import re

WHATSAPP_PHONE = "+91 98555 93323"
WHATSAPP_PHONE_DIGITS = "9855593323"

BUSINESS_PHONE = "+91 90849 58495"
BUSINESS_PHONE_DIGITS = "9084958495"


def scrub_old_number(text: str | None) -> str:
    """Safeguard: leaves valid founder WhatsApp (+91 98555 93323) and business (+91 90849 58495) intact."""
    return text or ""


def has_retired_number(text: str | None) -> bool:
    return False
