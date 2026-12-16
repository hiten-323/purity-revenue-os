from app.services import quotation_sample_engine as qse


def _fake_prices(sku="PB-BLD-100", mrp="369.00", price="329.00"):
    return {sku: {"sku": sku, "mrp": float(mrp), "price": float(price)}}


def test_distributor_quote_applies_only_eight_percent_trade_upfront(monkeypatch):
    monkeypatch.setattr(qse, "fetch_shopify_variant_prices", lambda: _fake_prices())
    quote = qse.QuotationSampleEngine.generate_wholesale_quotation(
        "PB-BLD-100", quantity_units=12, customer_type="distributor",
        cash_discount_eligible=False, performance_target_achieved=False,
    )
    gross = 369 * 12
    assert quote.unit_mrp == 369
    assert quote.unit_selling_price == 329
    assert quote.trade_discount_pct == 8
    assert quote.trade_discount_amount == round(gross * 0.08, 2)
    assert quote.cash_discount_pct == 2
    assert quote.cash_discount_amount == 0
    assert quote.cash_discount_potential_amount == round(gross * 0.02, 2)
    assert quote.performance_incentive_pct == 2
    assert quote.performance_incentive_amount == 0
    assert quote.maximum_potential_benefit_pct == 12
    assert quote.final_invoice_amount == round(gross * 0.92, 2)
    assert quote.founder_approval_required is False


def test_distributor_cash_discount_requires_eligibility_and_incentive_is_not_upfront(monkeypatch):
    monkeypatch.setattr(qse, "fetch_shopify_variant_prices", lambda: _fake_prices())
    quote = qse.QuotationSampleEngine.generate_wholesale_quotation(
        "PB-BLD-100", quantity_units=12, customer_type="distributor",
        cash_discount_eligible=True, performance_target_achieved=True,
    )
    gross = 369 * 12
    assert quote.cash_discount_amount == round(gross * 0.02, 2)
    assert quote.performance_incentive_amount == round(gross * 0.02, 2)
    assert quote.final_invoice_amount == round(gross * 0.90, 2)


def test_retailer_quote_is_twenty_percent_margin_not_distributor_discount(monkeypatch):
    monkeypatch.setattr(qse, "fetch_shopify_variant_prices", lambda: _fake_prices())
    quote = qse.QuotationSampleEngine.generate_wholesale_quotation(
        "PB-BLD-100", quantity_units=12, customer_type="retailer",
    )
    gross = 369 * 12
    assert quote.retailer_margin_pct == 20
    assert quote.retailer_margin_amount == round(gross * 0.20, 2)
    assert quote.trade_discount_pct == 0
    assert quote.cash_discount_pct == 0
    assert quote.final_invoice_amount == round(gross * 0.80, 2)


def test_below_moq_requires_founder_approval(monkeypatch):
    monkeypatch.setattr(qse, "fetch_shopify_variant_prices", lambda: _fake_prices())
    quote = qse.QuotationSampleEngine.generate_wholesale_quotation(
        "PB-BLD-100", quantity_units=6, customer_type="distributor",
    )
    assert quote.founder_approval_required is True
    assert quote.approval_status == "PENDING_FOUNDER_APPROVAL"


def test_starter_offer_uses_live_shopify_prices(monkeypatch):
    prices = {
        "PB-VARIETY-4x50": {
            "sku": "PB-VARIETY-4x50", "mrp": 1012.0, "price": 877.0
        }
    }
    monkeypatch.setattr(qse, "fetch_shopify_variant_prices", lambda: prices)
    offer = qse.QuotationSampleEngine.generate_starter_offer("VARIETY_BOX")
    assert offer["price"] == 877.0
    assert offer["mrp"] == 1012.0
    assert offer["price_source"] == "LIVE_SHOPIFY"
    assert "chicory" in offer["blend_disclosure"].lower()
