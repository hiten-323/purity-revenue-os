"""17 Nov 2026 (Hiten 11:10 PM IST "Yes, fix both"): /health reported lead
1751's 14 Nov approval as 25 days stuck because queue_health aged the queue by
the oldest OUTREACH_APPROVED of ANY age/actor (a revoked 23 Oct AUTO_WORKER
one). It also called a queue the send gate was deliberately holding (outside
hours, lane cap) "stalled". These pin both fixes; no gate is loosened."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from conftest import memory_engine
from app.database.database import Base
from app.models.models import B2BLead, WorkflowEvent
from app.services import send_queue as sq
from app.services import heartbeat as hb


@pytest.fixture
def db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()
    eng.dispose()


def _lead(db):
    l = B2BLead(company="Test Hotel", city="Delhi", email="info@testhotel.example")
    db.add(l); db.commit()
    return l


def _ev(db, lead, typ, actor, when, payload=None):
    db.add(WorkflowEvent(lead_id=lead.id, event_type=typ, actor=actor,
                         channel="approval" if "APPROV" in typ else "email",
                         payload=payload or {}, occurred_at=when))
    db.commit()


def _setup_1751_shape(db):
    now = datetime.utcnow()
    l = _lead(db)
    _ev(db, l, "OUTREACH_APPROVED", "AUTO_WORKER", now - timedelta(days=25))
    _ev(db, l, "OUTREACH_APPROVED", "AUTO_WORKER", now - timedelta(days=22))
    _ev(db, l, "APPROVAL_REVOKED", "TECH_AUTOMATION", now - timedelta(days=19))
    _ev(db, l, "APPROVAL_REVOKED", "TECH_AUTOMATION", now - timedelta(days=19))
    _ev(db, l, "OUTREACH_APPROVED", "FOUNDER", now - timedelta(days=3))
    return l, now


def test_age_is_the_live_approval_not_a_revoked_one(db):
    l, now = _setup_1751_shape(db)
    assert [x.id for x in sq.pending(db)] == [l.id]
    t = sq.oldest_live_approval(db, sq.pending(db))
    assert abs((now - t).total_seconds() - 3 * 86400) < 60
    q = hb.queue_health(db)
    assert q["pending"] == 1
    assert 3 * 86400 - 60 < q["oldest_pending_seconds"] < 3 * 86400 + 60
    st = sq.status(db)
    assert 71 < st["waiting_hours"] < 73


def test_second_live_approval_after_a_send_ages_from_itself(db):
    now = datetime.utcnow()
    l = _lead(db)
    _ev(db, l, "OUTREACH_APPROVED", "FOUNDER", now - timedelta(days=5))
    _ev(db, l, "EMAIL_SENT", "QUEUE_DRAIN", now - timedelta(days=4), {"to": l.email, "message_id": "<t1@test>", "smtp_response": "250 OK"})
    _ev(db, l, "OUTREACH_APPROVED", "FOUNDER", now - timedelta(hours=5))
    t = sq.oldest_live_approval(db, sq.pending(db))
    assert abs((now - t).total_seconds() - 5 * 3600) < 60


def test_nothing_pending_has_no_age(db):
    assert sq.oldest_live_approval(db, []) is None
    q = hb.queue_health(db)
    assert q["pending"] == 0 and q["oldest_pending_seconds"] is None and not q["stalled"]


def test_unheld_old_queue_is_still_stalled(db):
    _setup_1751_shape(db)
    q = hb.queue_health(db)
    assert q["stalled"] is True
    assert "held_by_gate" not in q


def test_fresh_gate_hold_is_waiting_not_stalled(db):
    l, now = _setup_1751_shape(db)
    _ev(db, l, "EMAIL_FAILED", "QUEUE_DRAIN", now - timedelta(minutes=4),
        {"to": l.email, "smtp_error": "HELD: outside outreach business hours (Asia/Kolkata 09:30-19:30 Mon-Sat)"})
    q = hb.queue_health(db)
    assert q["stalled"] is False
    assert q["held_by_gate"].startswith("HELD: outside")
    assert q["last_gate_hold_seconds_ago"] < 600
    # the email itself is still pending - nothing was consumed or revoked
    assert [x.id for x in sq.pending(db)] == [l.id]


def test_stale_gate_hold_or_real_failure_still_stalls(db):
    l, now = _setup_1751_shape(db)
    _ev(db, l, "EMAIL_FAILED", "QUEUE_DRAIN", now - timedelta(hours=3),
        {"to": l.email, "smtp_error": "HELD: domestic lane cap 20 reached"})
    _ev(db, l, "EMAIL_FAILED", "QUEUE_DRAIN", now - timedelta(minutes=2),
        {"to": l.email, "smtp_error": "550 mailbox unavailable"})
    q = hb.queue_health(db)
    assert q["stalled"] is True
