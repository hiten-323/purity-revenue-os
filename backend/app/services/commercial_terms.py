"""Single source of truth for approved Purity Beans B2B commercial terms.

Updated by Hiten 2026-12-20: branded jars carry 20% trade discount/margin
plus 5% cash discount, both calculated on MRP, equal to 25% total.
Net purchase price with both discounts is 75% of MRP.
Bulk pricing is separate and quoted on request; jar discounts do not apply to bulk.
"""
from decimal import Decimal

FIRM_NAME = "Pure Pantry Provisions"
LEGAL_FORM = "Proprietorship"
BRAND_NAME = "Purity Beans"

TRADE_DISCOUNT_PCT = Decimal("20")
CASH_DISCOUNT_PCT = Decimal("5")
TOTAL_DISCOUNT_PCT = TRADE_DISCOUNT_PCT + CASH_DISCOUNT_PCT
PURCHASE_PCT_WITH_BOTH = Decimal("100") - TOTAL_DISCOUNT_PCT

# Backwards-compatible names used by older callers.
RETAILER_MARGIN_PCT = TRADE_DISCOUNT_PCT
RETAILER_PURCHASE_PCT = PURCHASE_PCT_WITH_BOTH
DISTRIBUTOR_TRADE_DISCOUNT_PCT = TRADE_DISCOUNT_PCT
DISTRIBUTOR_CASH_DISCOUNT_PCT = CASH_DISCOUNT_PCT
DISTRIBUTOR_PERFORMANCE_INCENTIVE_PCT = Decimal("0")
DISTRIBUTOR_MAX_POTENTIAL_BENEFIT_PCT = TOTAL_DISCOUNT_PCT

WHOLESALE_MOQ_JARS = 12
BELOW_MOQ_REQUIRES_FOUNDER_APPROVAL = True
QUOTE_VALIDITY_DAYS = 3
FREIGHT_TERMS = "Freight at actuals, borne by the buyer."
BULK_TERMS = "Bulk pricing is separate and quoted on request; branded-jar discounts do not apply to bulk supply."

CASH_DISCOUNT_CONDITION = "only if payment is received within the agreed payment period"
PERFORMANCE_INCENTIVE_CONDITION = "not applicable under current terms"


def jar_terms_text() -> str:
    return (
        "20% trade discount on MRP + 5% cash discount on MRP "
        f"{CASH_DISCOUNT_CONDITION}, equal to 25% total discount on MRP "
        "for branded jars (net purchase price 75% of MRP with both discounts). "
        + BULK_TERMS
    )


def distributor_terms_text() -> str:
    return jar_terms_text()


def retailer_terms_text() -> str:
    return jar_terms_text()


def end_user_terms_text() -> str:
    return "Commercial pricing is quoted according to expected consumption, order volume and product selection. " + BULK_TERMS


def terms_for_customer_type(customer_type: str) -> str:
    kind = (customer_type or "").strip().lower()
    if kind in {"distributor", "wholesaler", "stockist", "reseller", "retailer", "kirana", "supermarket", "grocery"}:
        return jar_terms_text()
    return end_user_terms_text()
