import json
from datetime import datetime, timedelta, timezone

from app.models.models import OutboundWhatsApp
from app.services import klaviyo_sync
from tests.test_outbound_cohort_20261106 import _db, _lead


class _Response:
    def __init__(self, payload):
        self._payload = payload
    def json(self):
        return self._payload


def _event(event_id, event_at, phone, profile_id="profile-1", unique_id=None):
    attrs = {
        "datetime": event_at.isoformat(),
        "event_properties": {
            "$flow": "TUrAGc",
            "To Number": phone,
        },
    }
    if unique_id:
        attrs["unique_id"] = unique_id
    return {
        "id": event_id,
        "attributes": attrs,
        "relationships": {"profile": {"data": {"type": "profile", "id": profile_id}}},
    }


def test_delivery_reconciler_uses_event_unique_id_for_exact_local_row(monkeypatch):
    db, engine = _db()
    try:
        lead = _lead(db, company="Klaviyo exact id", phone="+919876543210",
                     whatsapp_number="+919876543210", consent_phone="+919876543210")
        send_ref = f"pb-wa-{lead.id}-draft-1"
        now = datetime.now(timezone.utc)
        db.add_all([
            OutboundWhatsApp(
                lead_id=lead.id, recipient="+919876543210", message="catalogue",
                whatsapp_message_id=send_ref, status="QUEUED_TO_KLAVIYO",
                whatsapp_response=json.dumps({"send_ref": send_ref}),
                created_at=now - timedelta(seconds=2), queued_at=now - timedelta(seconds=2),
            ),
            OutboundWhatsApp(
                lead_id=lead.id, recipient="+919876543210", message="older catalogue",
                whatsapp_message_id=f"pb-wa-{lead.id}-draft-0", status="QUEUED_TO_KLAVIYO",
                whatsapp_response="{}", created_at=now - timedelta(seconds=3),
                queued_at=now - timedelta(seconds=3),
            ),
        ])
        db.commit()

        event = _event("evt-exact", now, "+919876543210", unique_id=send_ref)
        included = [{
            "type": "profile", "id": "profile-1",
            "attributes": {"external_id": f"lead-{lead.id}", "phone_number": "+919876543210"},
        }]

        def fake_request(method, path):
            if "UtYn7N" in path:
                return _Response({"data": [], "included": []})
            return _Response({"data": [event], "included": included})

        monkeypatch.setattr(klaviyo_sync, "_request", fake_request)
        result = klaviyo_sync.sync_klaviyo_delivery_events(db)
        db.expire_all()
        target = db.query(OutboundWhatsApp).filter_by(whatsapp_message_id=send_ref).one()
        other = db.query(OutboundWhatsApp).filter_by(whatsapp_message_id=f"pb-wa-{lead.id}-draft-0").one()
        assert result["relayed_updated"] == 1
        assert target.status == "SENT"
        assert json.loads(target.whatsapp_response)["provider_event_id"] == "evt-exact"
        assert other.status == "QUEUED_TO_KLAVIYO"
    finally:
        db.close()
        engine.dispose()


def test_delivery_reconciler_allows_only_narrow_event_before_row_race(monkeypatch):
    db, engine = _db()
    try:
        lead = _lead(db, company="Klaviyo timestamp race", phone="+919876543211",
                     whatsapp_number="+919876543211", consent_phone="+919876543211")
        now = datetime.now(timezone.utc)
        event_at = now - timedelta(seconds=30)
        db.add(OutboundWhatsApp(
            lead_id=lead.id, recipient="+919876543211", message="catalogue",
            whatsapp_message_id=f"pb-wa-{lead.id}-draft-race", status="QUEUED_TO_KLAVIYO",
            whatsapp_response="{}", created_at=now, queued_at=now,
        ))
        db.commit()
        event = _event("evt-race", event_at, "+919876543211")
        included = [{
            "type": "profile", "id": "profile-1",
            "attributes": {"external_id": f"lead-{lead.id}", "phone_number": "+919876543211"},
        }]

        def fake_request(method, path):
            if "UtYn7N" in path:
                return _Response({"data": [], "included": []})
            return _Response({"data": [event], "included": included})

        monkeypatch.setattr(klaviyo_sync, "_request", fake_request)
        result = klaviyo_sync.sync_klaviyo_delivery_events(db)
        db.expire_all()
        row = db.query(OutboundWhatsApp).filter_by(
            whatsapp_message_id=f"pb-wa-{lead.id}-draft-race"
        ).one()
        assert result["relayed_updated"] == 1
        assert row.status == "SENT"
    finally:
        db.close()
        engine.dispose()
