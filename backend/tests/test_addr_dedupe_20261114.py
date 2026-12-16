"""Address-level dedupe for cold email (14 Nov 2026).

The queue deduped per LEAD, so 26 leads sharing one corporate inbox
(hello@more.in) produced 26 drafts - a duplicate-outreach breach. One
decision per recipient address, whatever the lead count.

Scope: only the dedupe bookkeeping is under test; content and lead gates are
stubbed OK so the assertion cannot drift with copy policy.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.database import Base
from app.models.models import B2BLead, EmailDraft
from app.services import auto_send

BODY = "Hello, attaching our trade rates for pure coffee. +91 90849 58495"


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setenv("EMAIL_SENDING_ENABLED", "1")
    monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
    monkeypatch.setattr(auto_send, "content_check", lambda *a, **k: ("OK", ""))
    monkeypatch.setattr(auto_send, "lead_check", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(auto_send, "in_window", lambda *a, **k: True)
    monkeypatch.setattr(auto_send, "room", lambda *a, **k: 20)
    try:
        yield s
    finally:
        s.close()


def _lead(db, email, name):
    lead = B2BLead(company=name, email=email, email_trust="VALIDATED",
                   email_verified=True, email_verification_status="VALID",
                   status="NEW", contact_status="ACTIVE")
    db.add(lead)
    db.flush()
    return lead


def _draft(db, lead):
    d = EmailDraft(lead_id=lead.id, recipient=lead.email,
                   subject="Purity Beans - trade rates", body=BODY, status="DRAFT")
    db.add(d)
    db.flush()
    # The ORM before-insert hook rewrites a low-trust draft to BLOCKED_LOW_TRUST.
    # Production rows reach DRAFT through the same kind of plain UPDATE, which
    # bypasses ORM events, so mirror that instead of fighting the hook.
    db.query(EmailDraft).filter(EmailDraft.id == d.id).update({"status": "DRAFT"})
    db.expire_all()
    return db.get(EmailDraft, d.id)


def test_one_decision_per_address(db):
    for i in range(3):
        _draft(db, _lead(db, "hello@example-corp.in", f"Branch {i}"))
    db.commit()

    rep = auto_send.evaluate_email(db, dry_run=True, limit=10)
    assert len(rep["would_approve"]) == 1, rep
    assert rep["skipped_dup_address"] == 2, rep


def test_different_addresses_are_not_reduced(db):
    for i in range(3):
        _draft(db, _lead(db, f"buyer{i}@example-{i}.in", f"Shop {i}"))
    db.commit()

    rep = auto_send.evaluate_email(db, dry_run=True, limit=10)
    assert len(rep["would_approve"]) == 3, rep
    assert rep["skipped_dup_address"] == 0, rep
