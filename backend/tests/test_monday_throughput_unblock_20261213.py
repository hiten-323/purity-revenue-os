"""13 Dec 2026: cold email sequence + Monday throughput unblock tests."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base, EmailDraft
from app.services import auto_send, sequence_engine
from conftest import memory_engine

IST = ZoneInfo("Asia/Kolkata")


def _db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    return eng, sessionmaker(bind=eng)()


def test_sequence_due_now_cold_email_allows_verified_unknown_consent_and_blocks_dnc(monkeypatch):
    eng, db = _db()
    try:
        from app.services import outbound_cohort
        monkeypatch.setattr(outbound_cohort, "_cold_outreach_enabled", lambda: True)
        common = dict(
            email_trust="VERIFIED",
            email_confidence=85,
            email_source="WEBSITE",
            email_mx_valid=1,
            email_verified=1,
            email_verification_status="VALID",
            coffee_buying_score=85,
        )
        good = B2BLead(
            company="Hotel Alpine",
            email="stay@hotelalpine.example",
            consent_status="UNKNOWN",
            division="hotel",
            segment="horeca",
            **common,
        )
        wa_only = B2BLead(
            company="Cafe Only WA",
            email="hi@cafeonlywa.example",
            consent_status="NO_OBJECTION",
            consent_source="AI_CALL_WHATSAPP_REQUEST",
            division="cafe",
            segment="horeca",
            **common,
        )
        dnc = B2BLead(
            company="DNC Hotel",
            email="dnc@dnchotel.example",
            do_not_call=True,
            division="hotel",
            segment="horeca",
            **common,
        )
        db.add_all([good, wa_only, dnc])
        db.commit()

        due_ids = [x["lead_id"] for x in sequence_engine.due_now(db)]
        assert good.id in due_ids
        assert wa_only.id not in due_ids
        assert dnc.id not in due_ids
    finally:
        db.close()
        eng.dispose()


def test_prepare_due_drafts_skips_low_fit_draft_only(monkeypatch):
    eng, db = _db()
    try:
        from app.services import outbound_cohort
        monkeypatch.setattr(outbound_cohort, "_cold_outreach_enabled", lambda: True)
        low_fit = B2BLead(
            company="Random Auto Parts",
            email="sales@randomauto.example",
            email_trust="VERIFIED",
            email_confidence=85,
            email_source="WEBSITE",
            email_mx_valid=1,
            email_verified=1,
            email_verification_status="VALID",
            consent_status="UNKNOWN",
            division="corporate_office",
            segment="corporate_office",
            coffee_buying_score=15,
        )
        db.add(low_fit)
        db.commit()
        rep = sequence_engine.prepare_due_drafts(db, cap=10, auto_approve=False)
        assert rep["created"] == 0
        assert db.query(EmailDraft).count() == 0
    finally:
        db.close()
        eng.dispose()


def test_auto_send_category_day_kill_switch_unblocks_monday_keeps_sunday_closed(tmp_path, monkeypatch):
    eng, db = _db()
    try:
        monkeypatch.setenv("AUTO_SEND_CATEGORY_DAY_GATE", "0")
        monkeypatch.setenv("OUTREACH_AUTO_SEND", "1")
        monkeypatch.setenv("EMAIL_SENDING_ENABLED", "1")
        monkeypatch.setenv("EMAIL_DAILY_CAP", "15")
        monkeypatch.setenv("EMAIL_DAILY_STATE_FILE", str(tmp_path / "daily.json"))
        monkeypatch.setattr(auto_send, "lead_check", lambda *a, **k: (True, "ok"))
        monkeypatch.setattr(auto_send, "in_window", lambda now=None: True)
        lead = B2BLead(
            company="Cafe Monday",
            email="owner@cafemonday.example",
            email_trust="VERIFIED",
            email_confidence=85,
            email_source="WEBSITE",
            email_mx_valid=1,
            email_verified=1,
            email_verification_status="VALID",
            division="cafe",
            segment="horeca",
            coffee_buying_score=85,
        )
        db.add(lead)
        db.commit()
        draft = EmailDraft(
            lead_id=lead.id,
            subject="Direct factory pricing: Purity Beans instant coffee",
            body="Hi,\n\nPurica, Purista and Bold are pure coffee with no chicory.",
            status="DRAFT",
            recipient=lead.email,
        )
        db.add(draft)
        db.commit()

        mon = datetime(2026, 12, 14, 11, 0, tzinfo=IST)
        sun = datetime(2026, 12, 13, 11, 0, tzinfo=IST)
        rm = auto_send.evaluate_email(db, dry_run=True, now=mon)
        rs = auto_send.evaluate_email(db, dry_run=True, now=sun)
        assert rm["would_approve"] == [draft.id], rm
        assert rs["would_approve"] == [], rs
    finally:
        db.close()
        eng.dispose()
