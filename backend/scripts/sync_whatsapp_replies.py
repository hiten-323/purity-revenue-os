"""Poll Klaviyo Received WhatsApp events; match to leads; record reply + founder task.
Klaviyo event has no message text, so text must be read in Klaviyo inbox.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from sqlalchemy import text
from app.database.database import SessionLocal
from app.models.models import B2BLead, WorkflowEvent, ActionQueue
from app.services.klaviyo_sync import _request

db = SessionLocal()
db.execute(text("""CREATE TABLE IF NOT EXISTS klaviyo_inbound_seen (
  provider_event_id TEXT PRIMARY KEY, lead_id INTEGER, event_at TEXT, recorded_at TEXT)"""))
db.commit()
since = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat()
filt = f"and(equals(metric_id,\"RurnbR\"),greater-than(datetime,{since}))"
payload = _request("GET", "/events?" + urlencode({"filter": filt, "include": "profile", "page[size]": "100", "sort": "-datetime"})).json()
profiles = {x.get("id"): x.get("attributes") or {} for x in payload.get("included", []) if x.get("type") == "profile"}
seen = matched = 0
for e in payload.get("data", []):
    eid = str(e.get("id") or "")
    if not eid or db.execute(text("SELECT 1 FROM klaviyo_inbound_seen WHERE provider_event_id=:i"), {"i": eid}).fetchone():
        continue
    attrs = e.get("attributes") or {}; props = attrs.get("event_properties") or {}
    rel = ((e.get("relationships") or {}).get("profile") or {}).get("data") or {}
    pa = profiles.get(rel.get("id"), {})
    ext = str(pa.get("external_id") or "")
    phone = str(pa.get("phone_number") or props.get("From Number") or "")
    digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
    lead = None
    if ext.isdigit():
        lead = db.get(B2BLead, int(ext))
    if lead is None and len(digits) == 10:
        lead = db.query(B2BLead).filter(B2BLead.phone.like(f"%{digits}")).first()
    db.execute(text("INSERT OR IGNORE INTO klaviyo_inbound_seen VALUES(:i,:l,:a,:n)"),
               {"i": eid, "l": lead.id if lead else None, "a": attrs.get("datetime"), "n": datetime.now(timezone.utc).isoformat()})
    seen += 1
    if lead:
        matched += 1
        lead.status = "REPLIED"
        lead.next_followup_date = datetime.now(timezone.utc).date()
        db.add(WorkflowEvent(lead_id=lead.id, event_type="WHATSAPP_REPLIED", actor="LEAD", channel="whatsapp",
                             payload={"provider_event_id": eid, "note": "reply received via Klaviyo; read text in Klaviyo inbox"},
                             occurred_at=datetime.utcnow()))
        db.add(ActionQueue(lead_id=lead.id, action_type="FOUNDER_CALLBACK_TODAY", status="PENDING",
                           due_date=datetime.now(timezone.utc)))
    db.commit()
print({"new_events": seen, "matched_leads": matched})
db.close()
