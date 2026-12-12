"""Gift buying-signal classifier: prefix names and Maps gift types.

15 Nov 2026: save_discovered_leads rejected Gifttology / Gifting Concept
because _name_hit required a word boundary after "gift", and "Gift shop" /
"Corporate gift supplier" / "Gift basket store" were missing from the
verified Maps type list. Crockery rejection is unchanged.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.database import Base
from app.services.evidence_collector import disqualifying_signal
from app.services.lead_discovery import (
    _name_hit,
    classify_business,
    save_discovered_leads,
)


@pytest.fixture(name="db")
def db_fixture():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


def test_gift_name_matches_prefix_and_gifting():
    positives = [
        "Gifttology",
        "Giftsmith",
        "Gifting Concept",
        "gift-hamper",
        "Paramount Gifts",
        "Royal Gift Centre",
        "DALER GIFTS & NOVELTIES",
        "GIFTTOLOGY",  # case-insensitive
    ]
    for name in positives:
        assert _name_hit("gift", name), f"expected gift name hit for {name!r}"
        res = classify_business(None, name)
        assert res["division"] == "corporate_gifting", (name, res)
        assert res["coffee_buying_score"] >= 70, (name, res)


def test_gift_name_does_not_over_match_unrelated_words():
    negatives = [
        "Significant Trading",
        "Magnificent Stores",
        "Regifting Warehouse",  # interior 'gift', not a gift-prefixed token
        "Progift Industries",   # gift is a suffix, not a prefix
        "Gupta Industries",
        "CBS Kitchenware",
    ]
    for name in negatives:
        assert not _name_hit("gift", name), f"gift must not match {name!r}"
        res = classify_business(None, name)
        assert res["division"] != "corporate_gifting", (name, res)


def test_kitchen_still_does_not_match_kitchenware():
    # Regression: the left-unanchored, end-boundary rule must stay for
    # every keyword other than gift.
    assert _name_hit("kitchen", "Kitchen King")
    assert not _name_hit("kitchen", "CBS Kitchenware")
    res = classify_business(None, "CBS Kitchenware")
    assert res["division"] != "restaurant"


def test_maps_gift_types_are_verified_corporate_gifting():
    cases = [
        (["Gift shop"], "Printyourstyle"),
        (["Corporate gift supplier"], "Sethi Engraved Emotions"),
        (["Gift basket store"], "Hamper House Ludhiana"),
        (["GIFT SHOP"], "Crayon box India"),  # case-insensitive type labels
    ]
    for types, name in cases:
        res = classify_business(types, name)
        assert res["division"] == "corporate_gifting", (types, name, res)
        assert res["verified"] is True, (types, name, res)
        assert res["source"] == "Google Maps Types", (types, name, res)
        assert res["coffee_buying_score"] >= 70, (types, name, res)


def test_pahwa_crockery_and_gift_house_is_still_rejected(db):
    company = "pahwa Crockery And Gift House"
    # Name contains "Gift", but crockery is a non-coffee trade. The Maps
    # type is Novelty store, which is not a qualifying gift type, so the
    # crockery rule still fires.
    sig = disqualifying_signal(company, ["Novelty store"])
    assert sig is not None
    assert sig[0] == "WRONG_CATEGORY"
    assert sig[1] == "crockery"

    res = save_discovered_leads(
        [{
            "company": company,
            "city": "Ludhiana",
            "address": "664, GHUMAR MANDI, Ludhiana, Punjab 141001",
            "phone": "9814178375",
            "types": ["Novelty store"],
            "segment": "corporate_gifting",
            "lead_source": "Google Maps",
            "place_id": "test-pahwa-crockery-20261115",
        }],
        db,
        origin_city="Ludhiana",
    )
    assert res["inserted"] == 0
    assert res["rejected_not_coffee_buyers"] == 1
    reasons = " ".join(r["reason"] for r in res["rejected"])
    assert "crockery" in reasons.lower()


def test_save_accepts_gift_prefix_and_maps_types_but_not_no_signal(db):
    raw = [
        {
            "company": "Gifttology",
            "city": "Ludhiana",
            "address": "Model Town, Ludhiana, Punjab",
            "phone": "9357775678",
            "types": ["Gift shop"],
            "segment": "corporate_gifting",
            "lead_source": "Google Maps",
            "place_id": "test-gifttology-20261115",
            "maps_rating": 5,
            "maps_reviews_count": 10,
        },
        {
            "company": "Printyourstyle",
            "city": "Ludhiana",
            "address": "Ajit Nagar, Ludhiana, Punjab",
            "phone": "9988966811",
            "types": ["Gift shop"],
            "segment": "corporate_gifting",
            "lead_source": "Google Maps",
            "place_id": "test-printyourstyle-20261115",
        },
        {
            "company": "Gifting Concept",
            "city": "Ludhiana",
            "address": "Sunder Nagar, Ludhiana, Punjab",
            "types": [],
            "segment": "corporate_gifting",
            "lead_source": "Google Maps",
            "place_id": "test-gifting-concept-20261115",
        },
        {
            "company": "No Signal Traders",
            "city": "Ludhiana",
            "address": "Ludhiana, Punjab",
            "types": [],
            "segment": "corporate_gifting",
            "lead_source": "Google Maps",
            "place_id": "test-no-signal-20261115",
        },
    ]
    res = save_discovered_leads(raw, db, origin_city="Ludhiana")
    assert res["inserted"] == 3, res
    assert res["rejected_not_coffee_buyers"] == 1, res
    rejected_names = {r["company"] for r in res["rejected"]}
    assert any("No Signal" in n for n in rejected_names)
    reasons = " ".join(r["reason"] for r in res["rejected"])
    assert "NO_BUYING_SIGNAL" in reasons
