"""Single source of truth for approved Purity Beans B2B commercial terms.

Percentages are calculated on MRP. Conditional incentives are never deducted
from an invoice before their conditions are met.
"""
from decimal import Decimal

FIRM_NAME = "Pure Pantry Provisions"
LEGAL_FORM = "Proprietorship"
BRAND_NAME = "Purity Beans"

RETAILER_MARGIN_PCT = Decimal("20")
RETAILER_PURCHASE_PCT = Decimal("80")

DISTRIBUTOR_TRADE_DISCOUNT_PCT = Decimal("8")
DISTRIBUTOR_CASH_DISCOUNT_PCT = Decimal("2")
DISTRIBUTOR_PERFORMANCE_INCENTIVE_PCT = Decimal("2")
DISTRIBUTOR_MAX_POTENTIAL_BENEFIT_PCT = (
    DISTRIBUTOR_TRADE_DISCOUNT_PCT
    + DISTRIBUTOR_CASH_DISCOUNT_PCT
    + DISTRIBUTOR_PERFORMANCE_INCENTIVE_PCT
)

WHOLESALE_MOQ_JARS = 12
BELOW_MOQ_REQUIRES_FOUNDER_APPROVAL = True
QUOTE_VALIDITY_DAYS = 3
FREIGHT_TERMS = "Freight at actuals, borne by the buyer."

CASH_DISCOUNT_CONDITION = "only if payment is received within the agreed payment period"
PERFORMANCE_INCENTIVE_CONDITION = "only after the agreed performance target is achieved"


def distributor_terms_text() -> str:
    return (
        "8% trade discount on MRP + 2% cash discount on MRP "
        f"{CASH_DISCOUNT_CONDITION} + up to 2% performance incentive on MRP "
        f"{PERFORMANCE_INCENTIVE_CONDITION}. Maximum potential benefit is 12%; "
        "the performance incentive is not deducted upfront."
    )


def retailer_terms_text() -> str:
    return "20% retailer margin; retailer purchase price is 80% of MRP."


def end_user_terms_text() -> str:
    return "Commercial pricing is quoted according to expected consumption, order volume and product selection."


def terms_for_customer_type(customer_type: str) -> str:
    kind = (customer_type or "").strip().lower()
    if kind in {"distributor", "wholesaler", "stockist", "reseller"}:
        return distributor_terms_text()
    if kind in {"retailer", "kirana", "supermarket", "grocery"}:
        return retailer_terms_text()
    return end_user_terms_text()
