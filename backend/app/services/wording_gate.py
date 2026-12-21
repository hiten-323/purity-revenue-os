"""Pre-send copy gate for approved Purity Beans product and commercial claims.

Pure function: no I/O. All outbound email/call/WhatsApp copy must pass this gate.
"""
from __future__ import annotations

import re

_SAMPLE = [
    r"\b(free|complimentary|trial|tasting)\s+(\w+\s+){0,2}(samples?|jars?|kits?|packs?)\b",
    r"\bsample\s+(kits?|jars?|packs?|boxe?s?|sachets?)\b",
    r"\b(send|sending|sent|ship|courier|dispatch|offer|share)\s+(you\s+)?(a\s+|some\s+|the\s+|our\s+)?samples?\b",
    r"\ba\s+sample\s+for\b",
    r"\bsamples?\s+(we|i)\s+(sent|shared|couriered|dispatched)\b",
    r"\b(try|taste)\s+(a\s+)?samples?\b",
    r"\bsamples?\s+(is|are)\s+(free|on\s+us|complimentary)\b",
]
_SAMPLE_RX = [re.compile(p, re.I) for p in _SAMPLE]
_PCT_RX = re.compile(r"100\s*(%|percent|per\s*cent)", re.I)

_TAX_CREDIT_RX = re.compile(r"\b(input\s+(tax\s+)?credit|itc(\s+benefit)?|tax[\s-]*credit|claim\s+input\s+credit)\b", re.I)
_FALSE_GST_RX = re.compile(r"\b(gst[\s-]*free|no\s+gst(\s+at\s+all)?|without\s+gst)\b", re.I)
_ALLOWED_GST_FACT_RX = re.compile(r"\b(gst(in)?\s+(invoice|compliant|registered|billing|bill)|(issue|provide|with)\s+(a\s+)?gst(in)?\s+invoice|gst[\s-]compliant|full\s+gstin\s+invoice)\b", re.I)
_GST_GENERIC_RX = re.compile(r"\bGST(IN)?\b|goods\s+and\s+services\s+tax", re.I)

_FD_RX = re.compile(r"freeze[\s-]*dried", re.I)
_RANGE_RX = re.compile(r"(all\s+(of\s+)?our|our\s+(entire|whole|full)?\s*range|entire\s+range|whole\s+range|full\s+range|every\s+(variant|variety|jar|blend)|all\s+(variants|varieties|blends|products|coffees|jars)|the\s+range)", re.I)
_BOLD_RX = re.compile(r"\bbold\b", re.I)
_ULTRA_RX = re.compile(r"\bultra(\s*blend)?\b", re.I)
_PRIMA_RX = re.compile(r"\bprima\b", re.I)
_VARIETY_RX = re.compile(r"\bvariety\s*box\b", re.I)
_DUO_RX = re.compile(r"\bgourmet\s+duo(\s+mini)?\b", re.I)
_SAFE_NO_CHICORY_PRODUCTS_RX = re.compile(r"\b(bold|purista|purica)\b", re.I)
_OTHER_PRODUCT_RX = re.compile(r"\b(ultra(\s*blend)?|prima|variety\s*box|gourmet\s+duo(\s+mini)?|starter\s+carton)\b", re.I)
_NOCHIC_RX = re.compile(r"\b(no|zero|without|free\s+of|free\s+from)\s+(added\s+)?chicory\b|chicory[\s-]*free", re.I)
_ULTRA_WRONG_RATIO_RX = re.compile(r"70\s*%|70\s*[:/]\s*30", re.I)

_OLD_TRADE_RX = re.compile(r"\b25\s*%\s*(trade|retailer|retail)\s*(discount|margin)\b|\b8\s*%\s*trade\s*discount\b", re.I)
_OLD_CASH_RX = re.compile(r"\b2\s*%\s*cash\s*discount\b", re.I)
_OLD_30_OFFER_RX = re.compile(r"30\s*%\s*(off|discount|margin|total\s+discount|total\s+benefit|trade\s+discount)|(up[\s-]*to|upto)\s*30\s*%\s*(off|discount|margin|benefit)", re.I)
_OLD_COMMISSION_RX = re.compile(r"\b20\s*%\s*trade\b.{0,80}\b5\s*%\s*cash\b.{0,80}\b10\s*%\s*(commission|incentive)\b", re.I)
_WRONG_RETAILER_RX = re.compile(r"\b(25|30)\s*%\s*retailer\s+margin\b", re.I)
_UNQUALIFIED_12_RX = re.compile(r"\b12\s*%\s*(discount|off|upfront|instant)\b", re.I)
_CASH_2_RX = re.compile(r"\b5\s*%\s*cash\s*discount\b", re.I)
_PERFORMANCE_2_RX = re.compile(r"\b\d+\s*%\s*performance\s+incentive\b", re.I)
_8_TRADE_RX = re.compile(r"\b20\s*%\s*trade\s+discount\b", re.I)
_CASH_CONDITION_RX = re.compile(r"(within.{0,50}agreed.{0,30}payment|payment.{0,40}period|paid.{0,30}within)", re.I)
_PERFORMANCE_CONDITION_RX = re.compile(r"(performance.{0,30}target|target.{0,40}achiev|after.{0,30}target)", re.I)
_NO_MOQ_RX = re.compile(r"\b(no\s+moq|zero\s+moq|no\s+minimum\s+order|without\s+minimum\s+order)\b", re.I)
_WRONG_ENTITY_RX = re.compile(r"\bPure\s+Pantry\s+Provisions\s+(Pvt\.?\s*Ltd\.?|Private\s+Limited)\b", re.I)
_ROASTED_BEANS_RX = re.compile(r"\b(freshly\s+roasted|roasted\s+coffee\s+beans|espresso\s+beans|ground\s+coffee)\b", re.I)
_PODS_RX = re.compile(r"\bcoffee\s+pods?\b", re.I)
_CUP498_RX = re.compile(r"(?<![\d.])4\s*[.,]\s*98(?!\d)")
_FACTORY_PUNJAB_RX = re.compile(
    r"\bfactor(?:y|ies)\b(?:\s+(?:is|are|was))?(?:\s+(?:located|based|situated|set\s+up))?\s+(?:in|at)\s+(?:[\w.'-]+,?\s+){0,3}?punjab\b"
    r"|\bpunjab(?:[\s-]+based)?(?:'s)?\s+(?:own\s+)?factor(?:y|ies)\b", re.I
)
_SENT_SPLIT = re.compile(r"(?<=[.!?\n])\s+|\n")


def _sentences(text: str):
    for sentence in _SENT_SPLIT.split(text or ""):
        sentence = sentence.strip()
        if sentence:
            yield sentence


def check(subject: str, body: str) -> tuple[bool, str]:
    text = f"{subject or ''}\n{body or ''}"

    for rx in _SAMPLE_RX:
        match = rx.search(text)
        if match:
            return False, f"sample offer ({match.group(0)!r}); samples are never offered"

    match = _TAX_CREDIT_RX.search(text)
    if match:
        return False, f"Tax credit claim ({match.group(0)!r}) is not allowed in outbound copy"
    match = _FALSE_GST_RX.search(text)
    if match:
        return False, f"False GST claim ({match.group(0)!r}) is not allowed in outbound copy"
    if _GST_GENERIC_RX.search(text):
        stripped = _ALLOWED_GST_FACT_RX.sub("", text)
        rem = _GST_GENERIC_RX.search(stripped)
        if rem:
            return False, f"GST claim ({rem.group(0)!r}) is not allowed in outbound copy"

    for rx, reason in (
        (_OLD_TRADE_RX, "superseded trade terms; current branded-jar terms are 20% trade + 5% cash on MRP (25% total), bulk separate on request"),
        (_OLD_CASH_RX, "superseded 2% cash discount; current cash discount is 5% on MRP, conditional on the agreed payment period"),
        (_OLD_30_OFFER_RX, "superseded 30% offer; current branded-jar benefit is 20% trade + 5% cash on MRP (25% total)"),
        (_OLD_COMMISSION_RX, "superseded 20% + 5% + 10% commission scheme"),
        (_WRONG_RETAILER_RX, "incorrect retailer terms; current branded-jar terms are 20% trade + 5% cash on MRP (25% total)"),
        (_UNQUALIFIED_12_RX, "12% is not an upfront discount; it is the maximum potential distributor benefit"),
        (_NO_MOQ_RX, "incorrect MOQ claim; standard wholesale MOQ is 12 jars, smaller orders require founder approval"),
        (_WRONG_ENTITY_RX, "legal entity is Pure Pantry Provisions, a proprietorship—not Pvt. Ltd."),
        (_ROASTED_BEANS_RX, "Purity Beans is an instant-coffee range; do not offer roasted beans or ground coffee"),
        (_PODS_RX, "we do not sell coffee pods"),
        (_CUP498_RX, "dropped 4.98-a-cup figure; do not use this pricing claim"),
        (_FACTORY_PUNJAB_RX, "do not claim the factory is in Punjab; say direct sourcing or factory rates only"),
    ):
        match = rx.search(text)
        if match:
            return False, f"{reason}: {match.group(0)!r}"

    if _8_TRADE_RX.search(text) and not _CASH_2_RX.search(text):
        return False, "20% trade discount must not be presented without the conditional 5% cash term"
    if _CASH_2_RX.search(text) and not _CASH_CONDITION_RX.search(text):
        return False, "5% cash discount must state that it applies only within the agreed payment period"
    if _PERFORMANCE_2_RX.search(text) and not _PERFORMANCE_CONDITION_RX.search(text):
        return False, "performance incentive is not part of current terms (20% trade + 5% cash on MRP)"

    for sentence in _sentences(text):
        if _ULTRA_RX.search(sentence) and _ULTRA_WRONG_RATIO_RX.search(sentence):
            return False, "Ultra Blend ratio is 80% Arabica coffee : 20% chicory, not 70:30"
        if _FD_RX.search(sentence):
            if _BOLD_RX.search(sentence):
                return False, "Bold is agglomerated, not freeze-dried"
            if _ULTRA_RX.search(sentence):
                return False, "Ultra Blend is agglomerated, not freeze-dried"
            if _PRIMA_RX.search(sentence):
                return False, "Prima is agglomerated, not freeze-dried"
            if _VARIETY_RX.search(sentence) or _DUO_RX.search(sentence):
                return False, "mixed packs (Variety Box / Gourmet Duo) are not wholly freeze-dried"
            if _RANGE_RX.search(sentence):
                return False, "the full range is not freeze-dried; Bold and Ultra Blend are agglomerated"
        if _NOCHIC_RX.search(sentence):
            if not _SAFE_NO_CHICORY_PRODUCTS_RX.search(sentence):
                return False, "no-chicory claim must name Bold, Purista or Purica"
            if _OTHER_PRODUCT_RX.search(sentence):
                return False, "no-chicory copy may reference Bold, Purista and Purica only"
        if _PCT_RX.search(sentence):
            if not _SAFE_NO_CHICORY_PRODUCTS_RX.search(sentence) or _OTHER_PRODUCT_RX.search(sentence):
                return False, "100% pure-coffee wording may be used only with Bold, Purista or Purica"

    return True, "ok"
