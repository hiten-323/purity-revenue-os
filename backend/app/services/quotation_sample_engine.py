"""Live-price quotation and sample tracking for Purity Beans."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional

from sqlalchemy.orm import Session

from app.services.commercial_terms import (
    DISTRIBUTOR_TRADE_DISCOUNT_PCT,
    DISTRIBUTOR_CASH_DISCOUNT_PCT,
    DISTRIBUTOR_PERFORMANCE_INCENTIVE_PCT,
    DISTRIBUTOR_MAX_POTENTIAL_BENEFIT_PCT,
    RETAILER_MARGIN_PCT,
    WHOLESALE_MOQ_JARS,
    QUOTE_VALIDITY_DAYS,
    FREIGHT_TERMS,
    CASH_DISCOUNT_CONDITION,
    PERFORMANCE_INCENTIVE_CONDITION,
)
from app.services.product_fit_engine import ProductFitEngine
from app.services.shopify_price_catalogue import (
    fetch_shopify_variant_prices,
    get_live_variant_price,
)

_log = logging.getLogger("quotation_sample_engine")
GST_RATE = 0.18


@dataclass
class WholesaleQuotation:
    quote_id: str
    sku: str
    product_name: str
    customer_type: str
    unit_mrp: float
    unit_selling_price: float
    quantity_units: int
    gross_mrp_total: float
    retailer_margin_pct: float
    retailer_margin_amount: float
    base_discount_pct: float
    base_discount_amount: float
    trade_discount_pct: float
    trade_discount_amount: float
    cash_discount_pct: float
    cash_discount_potential_amount: float
    cash_discount_amount: float
    cash_discount_eligible: bool
    performance_incentive_pct: float
    performance_incentive_potential_amount: float
    performance_incentive_amount: float
    performance_target_achieved: bool
    maximum_potential_benefit_pct: float
    maximum_potential_benefit_amount: float
    invoice_discount_amount: float
    net_taxable_value: float
    gst_rate_pct: float
    gst_amount: float
    final_invoice_amount: float
    effective_unit_cost: float
    effective_margin_pct: float
    payment_terms: str
    cash_discount_condition: str
    performance_incentive_condition: str
    dispatch_lead_days: Optional[int]
    dispatch_note: str
    validity_days: int
    blend_disclosure: str
    freight_terms: str
    founder_approval_required: bool
    approval_status: str
    below_reference_quantity: bool


class QuotationSampleEngine:
    """Creates quotes using live Shopify MRP; fails closed if Shopify is unavailable."""

    @staticmethod
    def _blend_disclosure(sku: str, details: Dict[str, Any]) -> str:
        family = str(details.get("family") or "").strip().lower()
        if sku == "PB-ULT-50" or sku == "PB-ULT-100":
            return "Contains chicory: 80% Arabica coffee and 20% chicory."
        if sku == "PB-VARIETY-4x50":
            return "Includes Ultra Blend (80% Arabica coffee, 20% chicory), plus Bold, Purista and Purica."
        if sku in {"PB-BLD-50", "PB-BLD-100", "PB-PST-50", "PB-PST-100", "PB-PCA-50", "PB-PCA-100"}:
            return "Pure coffee; no chicory."
        if sku == "PB-GOURMET-DUO-50":
            return "Two-jar assortment: Purista 50g + Purica 50g."
        if sku == "PB-GOURMET-DUO-100":
            return "Two-jar assortment: Purista 100g + Purica 100g."
        if "prima" in family:
            return "Agglomerated Arabica instant coffee."
        return "See product specification for composition."

    @classmethod
    def generate_wholesale_quotation(
        cls,
        sku: str,
        quantity_units: int = WHOLESALE_MOQ_JARS,
        payment_terms: str = "AS_AGREED",
        customer_type: str = "distributor",
        cash_discount_eligible: bool = False,
        performance_target_achieved: bool = False,
    ) -> WholesaleQuotation:
        details = ProductFitEngine.get_sku_details(sku)
        if not details:
            raise ValueError(f"Unknown wholesale SKU: {sku}")
        if quantity_units <= 0:
            raise ValueError("quantity_units must be greater than zero")

        # Live Shopify lookup is mandatory. No stale static price fallback.
        live = get_live_variant_price(sku, fetch_shopify_variant_prices())
        unit_mrp = float(live["mrp"])
        unit_selling_price = float(live["price"])
        gross = round(unit_mrp * quantity_units, 2)
        kind = (customer_type or "distributor").strip().lower()

        retailer_margin_pct = 0.0
        retailer_margin_amount = 0.0
        trade_pct = 0.0
        trade_amount = 0.0
        cash_pct = 0.0
        cash_potential = 0.0
        cash_applied = 0.0
        performance_pct = 0.0
        performance_potential = 0.0
        performance_earned = 0.0
        max_benefit_pct = 0.0
        invoice_discount = 0.0

        if kind in {"distributor", "wholesaler", "stockist", "reseller", "retailer", "kirana", "supermarket", "grocery"}:
            trade_pct = float(DISTRIBUTOR_TRADE_DISCOUNT_PCT)
            cash_pct = float(DISTRIBUTOR_CASH_DISCOUNT_PCT)
            performance_pct = float(DISTRIBUTOR_PERFORMANCE_INCENTIVE_PCT)
            trade_amount = round(gross * trade_pct / 100, 2)
            cash_potential = round(gross * cash_pct / 100, 2)
            cash_applied = cash_potential if cash_discount_eligible else 0.0
            performance_potential = round(gross * performance_pct / 100, 2)
            performance_earned = performance_potential if performance_target_achieved else 0.0
            max_benefit_pct = float(DISTRIBUTOR_MAX_POTENTIAL_BENEFIT_PCT)
            invoice_discount = round(trade_amount + cash_applied, 2)
        elif kind in {"retailer_legacy_disabled"}:
            retailer_margin_pct = float(RETAILER_MARGIN_PCT)
            retailer_margin_amount = round(gross * retailer_margin_pct / 100, 2)
            invoice_discount = retailer_margin_amount
            max_benefit_pct = retailer_margin_pct
        else:
            # Cafes, hotels, offices, institutions and other direct consumers
            # receive a volume/product-specific quotation, not reseller margins.
            max_benefit_pct = 0.0

        final_invoice = round(gross - invoice_discount, 2)
        net_taxable = round(final_invoice / (1 + GST_RATE), 2)
        gst_amount = round(final_invoice - net_taxable, 2)
        effective_unit_cost = round(final_invoice / quantity_units, 2)
        effective_margin = round((invoice_discount / gross) * 100, 2) if gross else 0.0

        below_moq = quantity_units < WHOLESALE_MOQ_JARS
        founder_approval = below_moq
        approval_status = "PENDING_FOUNDER_APPROVAL" if below_moq else "NOT_REQUIRED"
        quote_id = f"Q-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{sku}-{quantity_units}"

        return WholesaleQuotation(
            quote_id=quote_id,
            sku=sku,
            product_name=f"{details['family']} {details['variant']}",
            customer_type=kind,
            unit_mrp=unit_mrp,
            unit_selling_price=unit_selling_price,
            quantity_units=quantity_units,
            gross_mrp_total=gross,
            retailer_margin_pct=retailer_margin_pct,
            retailer_margin_amount=retailer_margin_amount,
            base_discount_pct=trade_pct if trade_pct else retailer_margin_pct,
            base_discount_amount=trade_amount if trade_amount else retailer_margin_amount,
            trade_discount_pct=trade_pct,
            trade_discount_amount=trade_amount,
            cash_discount_pct=cash_pct,
            cash_discount_potential_amount=cash_potential,
            cash_discount_amount=cash_applied,
            cash_discount_eligible=bool(cash_discount_eligible),
            performance_incentive_pct=performance_pct,
            performance_incentive_potential_amount=performance_potential,
            performance_incentive_amount=performance_earned,
            performance_target_achieved=bool(performance_target_achieved),
            maximum_potential_benefit_pct=max_benefit_pct,
            maximum_potential_benefit_amount=round(gross * max_benefit_pct / 100, 2),
            invoice_discount_amount=invoice_discount,
            net_taxable_value=net_taxable,
            gst_rate_pct=GST_RATE * 100,
            gst_amount=gst_amount,
            final_invoice_amount=final_invoice,
            effective_unit_cost=effective_unit_cost,
            effective_margin_pct=effective_margin,
            payment_terms=payment_terms,
            cash_discount_condition=CASH_DISCOUNT_CONDITION if cash_pct else "",
            performance_incentive_condition=PERFORMANCE_INCENTIVE_CONDITION if performance_pct else "",
            dispatch_lead_days=None,
            dispatch_note="Dispatch timing is confirmed against stock and delivery location before order acceptance.",
            validity_days=QUOTE_VALIDITY_DAYS,
            blend_disclosure=cls._blend_disclosure(sku, details),
            freight_terms=FREIGHT_TERMS,
            founder_approval_required=founder_approval,
            approval_status=approval_status,
            below_reference_quantity=below_moq,
        )

    @classmethod
    def generate_starter_offer(cls, pack_code: str = "VARIETY_BOX") -> Dict[str, Any]:
        packs = {
            "GOURMET_DUO_MINI": {
                "sku": "PB-GOURMET-DUO-50",
                "name": "Gourmet Duo Mini (Purista 50g + Purica 50g)",
                "url": "https://www.p3online.in/products/gourmet-duo-mini",
            },
            "VARIETY_BOX": {
                "sku": "PB-VARIETY-4x50",
                "name": "Variety Box (4 x 50g: Purica, Purista, Bold, Ultra Blend)",
                "url": "https://www.p3online.in/products/variety-box",
            },
            "GOURMET_DUO_FULL": {
                "sku": "PB-GOURMET-DUO-100",
                "name": "Gourmet Duo (Purista 100g + Purica 100g)",
                "url": "https://www.p3online.in/products/gourmet-duo",
            },
            "STARTER_CARTON": {
                "sku": "PB-STARTER-5x50",
                "name": "Starter Carton (5 x 50g assortment)",
                "url": "https://www.p3online.in/products/starter-carton",
            },
        }
        key = (pack_code or "VARIETY_BOX").strip().upper()
        if key not in packs:
            raise ValueError(f"Unknown starter pack: {pack_code}")
        pack = packs[key]
        live = get_live_variant_price(pack["sku"], fetch_shopify_variant_prices())
        return {
            "sku": pack["sku"],
            "name": pack["name"],
            "price": float(live["price"]),
            "mrp": float(live["mrp"]),
            "shipping": "Shipping as displayed at Shopify checkout",
            "payment_modes": ["Cash on Delivery (COD)", "UPI / Cards / Net Banking"],
            "url": pack["url"],
            "blend_disclosure": cls._blend_disclosure(pack["sku"], ProductFitEngine.get_sku_details(pack["sku"]) or {}),
            "price_source": "LIVE_SHOPIFY",
        }

    @classmethod
    def record_sample_dispatch(
        cls,
        lead_id: int,
        sample_sku: str,
        courier_name: str,
        awb_number: str,
        db: Session,
    ) -> Dict[str, Any]:
        from app.models.models import LeadInteraction
        now = datetime.utcnow()
        feedback_due = now + timedelta(days=5)
        interaction = LeadInteraction(
            lead_id=lead_id,
            channel="manual",
            direction="outbound",
            outcome="SAMPLE_DISPATCHED",
            notes=(
                f"Commercial sample dispatched: SKU={sample_sku}, Courier={courier_name}, "
                f"AWB={awb_number}. Feedback SLA due: {feedback_due.strftime('%Y-%m-%d')}"
            ),
            created_at=now,
        )
        db.add(interaction)
        db.commit()
        return {
            "lead_id": lead_id,
            "sample_sku": sample_sku,
            "courier_name": courier_name,
            "awb_number": awb_number,
            "dispatch_date": now.isoformat(),
            "feedback_due_date": feedback_due.strftime("%Y-%m-%d"),
            "status": "SAMPLE_IN_TRANSIT",
        }
