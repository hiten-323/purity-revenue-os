"""8591977190 is never dialled, enriched, stored or messaged, in any format. 15 Dec 2026 10:53 PM IST (Hiten): 7011988348 is unblocked everywhere."""
import inspect
from types import SimpleNamespace

import pytest

from app.services import contact_eligibility, enrichment_engine, gatekeeper_altnum, contact_enricher
from app.services.call_intelligence import catalogue_followup_call as cfc
from app.services.call_intelligence import unanswered_retry_followup as urf

VARIANTS = []
for n in ("8591977190",):
    VARIANTS += [n, "+91" + n, "91" + n, "0" + n, "+91 %s %s" % (n[:5], n[5:]), "+91-%s-%s-%s" % (n[:3], n[3:6], n[6:])]


@pytest.mark.parametrize("num", VARIANTS)
def test_voice_eligibility_refuses(num):
    ok, why = contact_eligibility.check_voice_eligibility(SimpleNamespace(id=1, phone=num))
    assert not ok and "hard-blocked" in why


@pytest.mark.parametrize("num", VARIANTS)
def test_enrichment_never_returns_it(num):
    assert enrichment_engine._clean_phone(num) is None


@pytest.mark.parametrize("num", VARIANTS)
def test_gatekeeper_alt_number_forbidden(num):
    assert gatekeeper_altnum.excluded_reason(gatekeeper_altnum._ten(num)) == "forbidden number"


@pytest.mark.parametrize("num", VARIANTS)
def test_followup_calls_never_dial(num):
    assert cfc.never_dial(num)
    lead = SimpleNamespace(phone=num, whatsapp_number=None)
    want = "never-dial number %s" % cfc._digits10(num)
    assert want.endswith("8591977190")
    assert cfc.exclusion(lead) == want and urf.exclusion(lead) == want


def test_sets_hold_both_and_others_pass():
    for s in (contact_eligibility.HARD_BLOCK, enrichment_engine.HARD_BLOCK, cfc.NEVER_DIAL, gatekeeper_altnum.FORBIDDEN_ALL):
        assert "8591977190" in set(s) and "7011988348" not in set(s)
    assert enrichment_engine._clean_phone("+91 98765 00001") is not None
    assert not cfc.never_dial("+919876500001")
    for n in ("7011988348", "+917011988348", "+91 70119 88348", "07011988348"):
        assert not cfc.never_dial(n)
        assert enrichment_engine._clean_phone(n) is not None
        assert gatekeeper_altnum.excluded_reason(gatekeeper_altnum._ten(n)) != "forbidden number"
        ok, why = contact_eligibility.check_voice_eligibility(SimpleNamespace(id=1, phone=n))
        assert "hard-blocked" not in (why or "")
    assert gatekeeper_altnum.excluded_reason("9876500001") != "forbidden number"


def test_enricher_scrape_filter_uses_last_ten_digits_and_both_numbers():
    src = inspect.getsource(contact_enricher)
    assert 'HARD_BLOCK = {"8591977190"}' in src and '"7011988348"' not in src
    assert 're.sub(r"\\D", "", p)[-10:] not in HARD_BLOCK' in src
