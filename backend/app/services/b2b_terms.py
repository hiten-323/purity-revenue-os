"""Domestic B2B terms and product rules — one block for every buyer-facing draft.

Conflicting older figures are not restated here. Ultra Blend is a chicory
blend and is never described as pure coffee. The Variety Box is a paid
starter pack, not a sample.
"""
from __future__ import annotations

import re

TRADE_DISCOUNT_PCT = 25
CASH_DISCOUNT_PCT = 5
MAX_COMBINED_DISCOUNT_PCT = TRADE_DISCOUNT_PCT + CASH_DISCOUNT_PCT  # 30

# The single commercial sentence. "no MOQ" is the policy; a bare MOQ claim
# is still rejected by the quality gate.
DOMESTIC_B2B_TERMS = (
    "25% trade + 5% cash discount on MRP (up to 30%), "
    "direct factory rates, any quantity / no MOQ"
)

ULTRA_BLEND_COMPOSITION = "80% Arabica / 20% chicory"
PURE_COFFEE_FROM_RS_PER_CUP = 3
VARIETY_BOX_STARTER_PACK_RS = 877


def buyer_product_facts() -> str:
    """Product rules that buyer-facing copy must not contradict."""
    return (
        f"Ultra Blend is {ULTRA_BLEND_COMPOSITION} and is not a pure coffee. "
        f"Pure coffee starts at about ₹{PURE_COFFEE_FROM_RS_PER_CUP} a cup. "
        f"The Variety Box starter pack is ₹{VARIETY_BOX_STARTER_PACK_RS} "
        "and is not a sample."
    )


def buyer_offer_block() -> str:
    """Terms plus the product rules, for email and longer drafts."""
    return f"{DOMESTIC_B2B_TERMS}.\n\n{buyer_product_facts()}"


_SAMPLE_OK = {"need_sample", "sample_requested"}

# Currency after an MRP token. Bare "on MRP" in the terms sentence is allowed.
_MRP_AMOUNT = re.compile(
    r"m\s*\.?\s*r\s*\.?\s*p\s*\.?\s*(?:rs\.?|₹|inr)\b"
    r"|mrp\s*₹"
    r"|mrp₹",
    re.IGNORECASE,
)

_SAMPLE_OFFER = re.compile(
    r"free\s+samples?|sample\s+kits?|sample\s+packs?|tasting\s+kits?|"
    r"free\s+tastings?|tasting\s+sessions?|complimentary\s+samples?|"
    r"complimentary\s+tastings?|send\s+(?:you\s+)?(?:a\s+)?samples?|"
    r"arrange\s+a\s+sample|trial\s+pack|sampling\s+kit",
    re.IGNORECASE,
)


def sample_offer_allowed(last_outcome: str | None) -> bool:
    """A sample or tasting kit may be offered only after the buyer asked."""
    return (last_outcome or "").strip().lower() in _SAMPLE_OK


def buyer_copy_blocks(text: str, last_outcome: str | None = None) -> list[dict]:
    """Block-level quality findings for one buyer-facing subject+body."""
    raw = text or ""
    low = raw.lower()
    blocks: list[dict] = []

    if _MRP_AMOUNT.search(low):
        blocks.append({
            "id": "mrp_shown",
            "label": "MRP shown to buyer",
            "tip": "Quote the domestic trade terms, not an MRP rupee amount.",
            "detail": "Found an MRP currency amount",
        })
    if "100%" in low:
        blocks.append({
            "id": "hundred_percent_claim",
            "label": "100% claim",
            "tip": "Do not call the range 100% coffee. Ultra Blend is 80% Arabica / 20% chicory.",
            "detail": "Found: 100%",
        })

    moq_text = re.sub(r"\bno\s+moq\b", " ", low)
    moq_text = re.sub(r"\bno\s+minimum\s+order\b", " ", moq_text)
    if re.search(r"\bmoq\b", moq_text) or re.search(r"\bminimum\s+order\b", moq_text):
        blocks.append({
            "id": "minimum_order_claim",
            "label": "Minimum order claim",
            "tip": "There is no MOQ. Say any quantity / no MOQ.",
            "detail": "Found a minimum-order claim",
        })

    if "factory in punjab" in low:
        blocks.append({
            "id": "factory_in_punjab",
            "label": "Factory location claim",
            "tip": "Do not claim a factory in Punjab.",
            "detail": "Found: factory in punjab",
        })
    if "our own factory" in low:
        blocks.append({
            "id": "our_own_factory",
            "label": "Own-factory claim",
            "tip": "Pure Pantry Provisions is a brand/trader. Do not claim our own factory.",
            "detail": "Found: our own factory",
        })

    if _SAMPLE_OFFER.search(low) and not sample_offer_allowed(last_outcome):
        blocks.append({
            "id": "unsolicited_sample",
            "label": "Unsolicited sample or tasting kit",
            "tip": "Offer a sample only after the buyer asks (need_sample or SAMPLE_REQUESTED).",
            "detail": "Found an unsolicited sample or tasting-kit offer",
        })
    return blocks
