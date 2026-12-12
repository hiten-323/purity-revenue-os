import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

from app.database.database import Base
from app.models.models import BuyerOpportunity


def test_buyer_opportunity_defaults_to_hold_and_research_tier():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        row = BuyerOpportunity(
            company_name="Example Cafe",
            company_normalized="example cafe",
            evidence_url="https://example.com/buying-requirement",
            evidence_collected_at="2026-12-06T12:00:00Z",
            source_hash="sha256-example-1",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        assert row.country_code == "IN"
        assert row.is_end_user == 1
        assert row.intent_tier == "C_RESEARCH"
        assert row.review_status == "NEEDS_REVIEW"
        assert row.outreach_status == "HOLD"
    finally:
        db.close()
        engine.dispose()


def test_buyer_opportunity_rejects_invalid_intent_score():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        db.add(BuyerOpportunity(
            company_name="Invalid Cafe",
            company_normalized="invalid cafe",
            evidence_url="https://example.com",
            evidence_collected_at="2026-12-06T12:00:00Z",
            source_hash="sha256-example-2",
            intent_score=101,
        ))
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.close()
        engine.dispose()
