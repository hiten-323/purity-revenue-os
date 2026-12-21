"""16 Dec 2026: First 100 B2B Customers engine + API tests."""
from __future__ import annotations

from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.api.first_100_router import router as first_100_router
from app.database.database import get_db
from app.models.models import B2BLead, B2BPayment, Base, EmailDraft, OutboundWhatsApp
from app.services import auto_send, first_100_customers as f100, wording_gate
from conftest import memory_engine


def _setup_db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    s.execute(text("CREATE TABLE IF NOT EXISTS call_results (id INTEGER PRIMARY KEY, outcome TEXT, objections TEXT)"))
    s.commit()
    return eng, s


def test_paid_goal_excludes_test_fixtures_and_counts_real_payments():
    eng, db = _setup_db()
    try:
        test_lead = B2BLead(company="Conversion Cafe 12ab", status="PAID_CONVERSION")
        real_lead = B2BLead(company="Royal Cafe Abohar", city="Abohar", status="DISCOVERED")
        won_lead = B2BLead(company="Star Hotel Malout", city="Malout", status="ORDER_WON")
        db.add_all([test_lead, real_lead, won_lead])
        db.commit()

        db.add(B2BPayment(
            lead_id=test_lead.id,
            payment_reference="UTR-DUP-999",
            amount_inr=2000.0,
            status="FOUNDER_VERIFIED",
        ))
        db.add(B2BPayment(
            lead_id=real_lead.id,
            payment_reference="UTR-REAL-001",
            amount_inr=877.0,
            status="FOUNDER_VERIFIED",
        ))
        db.commit()

        res = f100.paid_customers_summary(db)
        assert res["paid_b2b_customers"] == 2
        assert res["remaining_to_100"] == 98
        assert res["excluded_test_payment_rows"] == 1
        assert len(res["real_payments"]) == 1
    finally:
        db.close()
        eng.dispose()


def test_concentric_circles_and_wording_gate_compliance():
    eng, db = _setup_db()
    try:
        db.execute(text("INSERT INTO call_results (id, outcome, objections) VALUES (1, 'NOT_INTERESTED', :obj)"), {"obj": '["NO_NEED"]'})
        warm_fail_wa = B2BLead(
            company="Taste Buds",
            city="Abohar",
            distance_from_origin=1.7,
            phone="+91-9976521000",
            outreach_stage="AI_INTEREST_DETECTED",
            call_outcome_last="CATALOGUE_REQUESTED",
            segment="horeca",
            division="cafe",
            coffee_buying_score=85,
        )
        local_ring = B2BLead(
            company="Abohar Coffee Point",
            city="Abohar",
            distance_from_origin=2.5,
            phone="+91-9811100001",
            segment="retail",
            division="retail_kirana",
            coffee_buying_score=80,
        )
        dnc_lead = B2BLead(
            company="Blocked Place",
            city="Abohar",
            distance_from_origin=0.5,
            phone="+91-9811100002",
            do_not_call=True,
            outreach_stage="AI_INTEREST_DETECTED",
        )
        db.add_all([warm_fail_wa, local_ring, dnc_lead])
        db.commit()

        db.add(OutboundWhatsApp(
            lead_id=warm_fail_wa.id,
            recipient=warm_fail_wa.phone,
            message="hi",
            status="FAILED",
            whatsapp_response='{"vendor_error_code": "131049"}',
        ))
        db.commit()

        sp = f100.daily_sprint(db, limit_calls=10, limit_emails=10)
        ids = [x["lead_id"] for x in sp["call_and_whatsapp_sprint"]]
        assert ids == [warm_fail_wa.id, local_ring.id]
        assert dnc_lead.id not in ids
        for item in sp["call_and_whatsapp_sprint"]:
            assert item["wording_gate_ok"] is True
            assert wording_gate.check("Purity Beans", item["compliant_script"])[0] is True

        ob = f100.objection_playbook(db)
        assert ob["objection_counts"]["NO_NEED"] == 1
        assert all(row["wording_gate_ok"] for row in ob["playbook"])

        for seg in ("horeca", "retail", "distributor"):
            st = f100.stress_test_offer(db, seg)
            assert st["wording_gate_ok"] is True
            assert st["auto_send_content_check"][0] == "OK"
    finally:
        db.close()
        eng.dispose()


def test_stage_drafts_never_auto_approves_and_respects_consent_isolation(monkeypatch):
    eng, db = _setup_db()
    try:
        from app.services import outbound_cohort
        monkeypatch.setattr(outbound_cohort, "_cold_outreach_enabled", lambda: True)
        good = B2BLead(
            company="Hotel Plaza Fazilka",
            city="Fazilka",
            distance_from_origin=30.0,
            email="stay@hotelplaza.in",
            email_trust="VERIFIED",
            email_confidence=90,
            email_source="WEBSITE",
            email_mx_valid=1,
            email_verified=1,
            email_verification_status="VALID",
            consent_status="UNKNOWN",
            division="hotel",
            segment="horeca",
            coffee_buying_score=85,
        )
        wa_only = B2BLead(
            company="Cafe Consent Isolation",
            city="Abohar",
            distance_from_origin=1.0,
            email="waonly@cafeiso.in",
            email_trust="VERIFIED",
            email_confidence=90,
            email_source="WEBSITE",
            email_mx_valid=1,
            email_verified=1,
            email_verification_status="VALID",
            consent_status="NO_OBJECTION",
            consent_source="AI_CALL_WHATSAPP_REQUEST",
            division="cafe",
            segment="horeca",
            coffee_buying_score=85,
        )
        db.add_all([good, wa_only])
        db.commit()

        dry = f100.stage_compliant_drafts(db, limit=5, dry_run=True)
        assert dry["staged_count"] == 1
        assert db.query(EmailDraft).count() == 0

        real = f100.stage_compliant_drafts(db, limit=5, dry_run=False)
        assert real["staged_count"] == 1
        draft = db.query(EmailDraft).one()
        assert draft.lead_id == good.id
        assert draft.status == "DRAFT"
        assert draft.approved_at is None
        assert auto_send.content_check(draft.subject, draft.body) == ("OK", "")
    finally:
        db.close()
        eng.dispose()


def test_router_requires_admin_secret(monkeypatch):
    eng, db = _setup_db()
    try:
        app = FastAPI()
        app.include_router(first_100_router, prefix="/api/v1")
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app)

        monkeypatch.setenv("API_ADMIN_SECRET", "topsecret-first100")
        assert client.get("/api/v1/first-100/scoreboard").status_code == 503
        r = client.get("/api/v1/first-100/scoreboard", headers={"X-Api-Admin-Secret": "topsecret-first100"})
        assert r.status_code == 200
        assert r.json()["goal_progress"]["goal"] == 100
    finally:
        db.close()
        eng.dispose()
