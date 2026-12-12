from app.services.daily_target_controller import diagnose_conversion_bottlenecks
from tests.test_outbound_cohort_20261106 import _db, _lead


def test_closed_orphan_sample_request_is_not_counted_as_active_bottleneck():
    db, engine = _db()
    try:
        active = _lead(
            db, company="Active Sample Buyer", phone="+919876543210",
            status="DISCOVERED", contact_status="CONTACTABLE",
            sample_requested=True, do_not_call=False,
        )
        closed = _lead(
            db, company="Closed Orphan Sample", phone="+919876543211",
            status="CLOSED_UNRECOVERABLE", contact_status="QUARANTINED",
            sample_requested=True, do_not_call=False,
        )
        db.commit()

        bottleneck, details = diagnose_conversion_bottlenecks(db)
        assert details["sample_requests_active"] == 1
        assert active.id in details["sample_request_lead_ids"]
        assert closed.id not in details["sample_request_lead_ids"]
        assert "active sample requests" in bottleneck
    finally:
        db.close()
        engine.dispose()
