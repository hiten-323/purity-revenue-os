import json
import uuid
from datetime import datetime, timedelta

import pytest

from app.database.database import SessionLocal
from app.models.models import B2BLead, OutboundWhatsApp, WorkflowEvent
from app.services.outbound_cohort import failed_or_blocked_whatsapp


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _lead(db):
    token = uuid.uuid4().hex[:8]
    phone = "98765" + str(int(token, 16) % 100000).zfill(5)
    lead = B2BLead(
        company="WA Failure Guard " + token,
        contact_name="Test Buyer",
        phone=phone,
        whatsapp_number=phone,
        consent_phone=phone,
        email=token + "@example.com",
        status="IN_CADENCE",
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead


def _failed_row(db, lead, code=None, age_days=0, age_hours=0):
    at = datetime.utcnow() - timedelta(days=age_days, hours=age_hours)
    response = {"provider": "klaviyo"}
    if code:
        response["vendor_error_code"] = str(code)
    row = OutboundWhatsApp(
        lead_id=lead.id,
        recipient=lead.phone,
        message="approved template",
        status="FAILED",
        whatsapp_response=json.dumps(response),
        created_at=at,
        failed_at=at,
    )
    db.add(row)
    db.commit()
    return row, at


def test_131026_is_permanent_until_same_number_is_founder_reverified(db, monkeypatch):
    monkeypatch.setenv("WA_BLOCK_COOLDOWN_HOURS", "72")
    lead = _lead(db)
    row, failed_at = _failed_row(db, lead, code="131026", age_days=40)
    assert failed_or_blocked_whatsapp(lead, db) is True

    db.add(WorkflowEvent(
        lead_id=lead.id,
        event_type="WHATSAPP_NUMBER_REVERIFIED",
        actor="FOUNDER",
        channel="whatsapp",
        payload={
            "consent_phone": lead.phone,
            "whatsapp_active": True,
            "verified_by": "founder",
            "evidence_sha256": "a" * 64,
        },
        occurred_at=datetime.utcnow(),
    ))
    db.commit()
    assert failed_or_blocked_whatsapp(lead, db) is False


def test_131026_reverification_for_different_number_does_not_clear_block(db):
    lead = _lead(db)
    _failed_row(db, lead, code="131026", age_days=40)
    db.add(WorkflowEvent(
        lead_id=lead.id,
        event_type="WHATSAPP_NUMBER_REVERIFIED",
        actor="FOUNDER",
        channel="whatsapp",
        payload={
            "consent_phone": "919999999999",
            "whatsapp_active": True,
            "verified_by": "founder",
            "evidence_sha256": "b" * 64,
        },
        occurred_at=datetime.utcnow(),
    ))
    db.commit()
    assert failed_or_blocked_whatsapp(lead, db) is True


def test_131049_uses_16_day_cooldown_not_72_hours(db, monkeypatch):
    monkeypatch.setenv("WA_BLOCK_COOLDOWN_HOURS", "72")
    monkeypatch.setenv("WA_131049_COOLDOWN_DAYS", "16")
    recent = _lead(db)
    _failed_row(db, recent, code="131049", age_days=10)
    assert failed_or_blocked_whatsapp(recent, db) is True

    old = _lead(db)
    _failed_row(db, old, code="131049", age_days=17)
    assert failed_or_blocked_whatsapp(old, db) is False


def test_other_provider_failures_keep_default_72_hour_cooldown(db, monkeypatch):
    monkeypatch.setenv("WA_BLOCK_COOLDOWN_HOURS", "72")
    recent = _lead(db)
    _failed_row(db, recent, code="500", age_days=1)
    assert failed_or_blocked_whatsapp(recent, db) is True

    old = _lead(db)
    _failed_row(db, old, code="500", age_days=4)
    assert failed_or_blocked_whatsapp(old, db) is False


def test_explicit_provider_consent_block_remains_permanent(db):
    lead = _lead(db)
    db.add(OutboundWhatsApp(
        lead_id=lead.id,
        recipient=lead.phone,
        message="approved template",
        status="BLOCKED_PROVIDER_CONSENT",
        whatsapp_response="{}",
        created_at=datetime.utcnow() - timedelta(days=60),
    ))
    db.commit()
    assert failed_or_blocked_whatsapp(lead, db) is True


def test_destination_level_failures_suppress_duplicate_leads_sharing_number(db):
    phone = "98765" + str(uuid.uuid4().int % 100000).zfill(5)
    first = _lead(db)
    second = _lead(db)
    first.phone = phone
    first.whatsapp_number = phone
    first.consent_phone = phone
    second.phone = phone
    second.whatsapp_number = phone
    second.consent_phone = phone
    db.commit()
    _failed_row(db, first, code="131026", age_days=30)
    assert failed_or_blocked_whatsapp(second, db) is True

