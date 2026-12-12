"""15 Nov 2026 11:47 PM IST, Hiten: "Put 'GST invoice' back as a plain fact, no tax-credit or margin claims." """
import inspect
import pytest
from app.services.wording_gate import check


@pytest.mark.parametrize("text", [
    "FSSAI licensed, MSME registered, GST invoice, PAN-India dispatch in 3-4 days.",
    "We can issue a GST invoice.",
    "Full GSTIN invoice",
])
def test_plain_gst_invoice_allowed(text):
    assert check("", text)[0]


@pytest.mark.parametrize("text", [
    "we provide full GST input tax credit invoices",
    "backed by full GST invoicing for input tax credit.",
    "at factory-direct rates with 100% GST tax credit.",
    "You can claim input credit on every order.",
    "Tax-credit available on all purchases.",
    "ITC benefit on every invoice",
])
def test_tax_credit_claims_blocked(text):
    ok, why = check("", text)
    assert not ok, text


def test_inbound_touch3_has_no_tax_credit_or_margin():
    from app.services import inbound_lead_engine as ile
    src = inspect.getsource(ile)
    assert "input tax credit" not in src.lower()
    assert "28.75" not in src
    assert "we issue a GST invoice" in src


def test_scenario_playbook_has_no_tax_credit():
    from app.services import scenario_playbook_engine as sp
    src = inspect.getsource(sp).lower()
    assert "tax credit" not in src and "100% gst" not in src
