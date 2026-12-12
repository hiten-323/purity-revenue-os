"""17 Nov 2026 (Hiten 11:10 PM IST "Yes, fix both"): festive_priority's name
regexes carried literal backspace bytes (\\x08) instead of \\b word boundaries,
so they never matched. These pin the fix."""
from types import SimpleNamespace
import pytest
from app.services import festive_priority as fp


def test_source_has_no_backspace_bytes():
    with open(fp.__file__, "rb") as f:
        assert b"\x08" not in f.read()


@pytest.mark.parametrize("rx", [fp.GIFTING_NAME_RE, fp.WHOLESALE_NAME_RE, fp.SUPERMARKET_NAME_RE])
def test_patterns_use_word_boundaries(rx):
    assert "\x08" not in rx.pattern
    assert rx.pattern.startswith(r"\b") and rx.pattern.endswith(r"\b")


@pytest.mark.parametrize("name", ["Sharma Gift Gallery", "Diwali Hampers Co", "Royal Gifts",
                                  "Festive Gifts Ludhiana", "Corporate Gifting Solutions",
                                  "GIFT HOUSE AMRITSAR"])
def test_gifting_names_match(name):
    assert fp.GIFTING_NAME_RE.search(name)
    assert fp.name_rank(name) == 1


@pytest.mark.parametrize("name", ["Bansal Wholesalers", "Gupta Super Stockist", "A. D. Distributors",
                                  "Metro Cash & Carry", "Punjab Food Distribution", "Wholesale Rate Grocery"])
def test_wholesale_names_match(name):
    assert fp.WHOLESALE_NAME_RE.search(name)
    assert fp.name_rank(name) == 1


@pytest.mark.parametrize("name", ["Easy Day Supermarket", "Vishal Mega Mart", "D-Mart",
                                  "Spencer's Hypermarket", "Kwality Super Mart"])
def test_supermarket_names_match(name):
    assert fp.SUPERMARKET_NAME_RE.search(name)
    assert fp.name_rank(name) == 2


@pytest.mark.parametrize("name", ["Radisson Hotel Chandigarh Zirakpur", "Smart Bazaar", "Giftsmith Cafe",
                                  "Starmart Cafe", "Martin Bakery", "Wholesomely Yours", "Supermarketing Agency",
                                  "Distribute Tech", "", None])
def test_non_matching_names_do_not_match(name):
    assert fp.name_rank(name) is None


def test_festive_rank_uses_name_when_category_is_weak():
    lead = SimpleNamespace(searched_category="", division="", segment="", company="Bansal Wholesalers")
    assert fp.festive_rank(lead) == 1
    lead = SimpleNamespace(searched_category="", division="", segment="", company="Radisson Hotel")
    assert fp.festive_rank(lead) == fp.FESTIVE_DEFAULT_RANK


def test_category_match_name_fallback():
    mk = lambda c: SimpleNamespace(searched_category="", division="", segment="", company=c)
    assert fp.is_category_match(mk("Bansal Wholesalers"), "distributor")
    assert fp.is_category_match(mk("Vishal Mega Mart"), "retail_chains")
    assert fp.is_category_match(mk("Royal Gifts"), "gifting")
    assert fp.is_category_match(mk("Punjab Rice Exporters"), "exports_institutional")
    assert not fp.is_category_match(mk("Radisson Hotel"), "distributor")
    assert not fp.is_category_match(mk("Smart Bazaar"), "retail_chains")
