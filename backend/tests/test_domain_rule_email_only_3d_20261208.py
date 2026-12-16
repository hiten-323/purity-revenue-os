"""Regression tests for 2026-12-08 Option A: domain_rule.check() is 3-day email-only."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.database.database import Base
from app.models.models import B2BLead, CallHistory, EmailDraft, OutboundWhatsApp
from app.services import domain_rule as DR
from app.services.smart_outreach import OutreachTouch
from tests.conftest import memory_engine


@pytest.fixture()
def db():
    engine = memory_engine()
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _lead(db, **kw):
    row = B2BLead(
        company=kw.pop("company", "Test Mart"),
        email=kw.pop("email", "buyer@testmart.in"),
        website=kw.pop("website", "https://testmart.in"),
        phone=kw.pop("phone", "+919876543210"),
        division=kw.pop("division", "retail"),
        segment=kw.pop("segment", "grocery"),
        status=kw.pop("status", "QUALIFIED"),
        email_trust=kw.pop("email_trust", "TRUSTED"),
        email_verified=kw.pop("email_verified", True),
        **kw,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_call_and_whatsapp_do_not_block_email_domain_rule(db):
    now = datetime(2026, 12, 8, 12, 0, 0)
    lead = _lead(db)
    db.add(CallHistory(lead_id=lead.id, call_date=now - timedelta(hours=2), status="NO_ANSWER"))
    db.add(OutboundWhatsApp(lead_id=lead.id, recipient=lead.phone, message="hi", status="SENT", sent_at=now - timedelta(hours=4)))
    db.add(OutreachTouch(lead_id=lead.id, channel="linkedin", touch_type="INTRO", status="SENT", occurred_at=now - timedelta(hours=6)))
    db.commit()

    ok, why = DR.check(db, lead.email, now=now)
    assert ok, f"expected call/WA/linkedin not to block email, got {why}"
    assert DR.recent_business_touch(db, lead, now=now) is None  # same lead alone is excluded

    sibling = _lead(db, company="Test Mart Branch 2", email="b2@testmart.in", phone="+919811111111")
    assert DR.recent_business_touch(db, sibling, now=now) == "call"


def test_email_to_same_business_blocks_for_3_days_then_clears(db):
    now = datetime(2026, 12, 8, 12, 0, 0)
    first = _lead(db, company="Alpha Foods", email="info@alphafoods.in", website="https://alphafoods.in")
    second = _lead(db, company="Alpha Foods Branch", email="sales@alphafoods.in", website="https://alphafoods.in")

    db.add(EmailDraft(lead_id=first.id, follow_up_type="INTRO", subject="S", body="B", recipient=first.email, status="SENT", sent_at=now - timedelta(days=2, hours=23)))
    db.commit()
    ok, why = DR.check(db, second.email, now=now)
    assert not ok and "last 3 days" in why

    # Once older than 3 days, check passes
    db.query(EmailDraft).filter(EmailDraft.lead_id == first.id).update({"sent_at": now - timedelta(days=3, seconds=1)})
    db.commit()
    ok2, why2 = DR.check(db, second.email, now=now)
    assert ok2, why2
