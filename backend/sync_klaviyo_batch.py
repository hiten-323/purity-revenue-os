import time, os, sys, json
from app.database.database import SessionLocal
from app.models.models import B2BLead
from app.services.klaviyo_sync import sync_lead, to_e164, _load_marker

session = SessionLocal()
synced_markers = _load_marker()

wholesaler_keywords = [
    "wholesale", "wholesaler", "distributor", "distribution", "agency", "agencies",
    "trader", "traders", "trading", "enterprise", "enterprises", "sales", "corporation",
    "karyana", "mart", "provision", "provisions", "fmcg", "foods", "grocers", "grocery", "supply"
]

# Query leads
leads = session.query(B2BLead).filter(B2BLead.phone != None, B2BLead.phone != "").all()

eligible = []
for l in leads:
    co = (l.company or "").lower()
    cat = (getattr(l, "category", "") or "").lower()
    is_w = any(k in co or k in cat for k in wholesaler_keywords)
    if is_w and str(l.id) not in synced_markers:
        phone = to_e164(l.whatsapp_number or l.phone)
        if phone:
            eligible.append(l)

print(f"Total eligible wholesalers to sync: {len(eligible)}")

batch_limit = int(sys.argv[1]) if len(sys.argv) > 1 else 50
to_sync = eligible[:batch_limit]
print(f"Starting Klaviyo WhatsApp sync for {len(to_sync)} wholesalers...")

success_count = 0
failed_count = 0

for idx, lead in enumerate(to_sync, 1):
    lead_dict = {
        "id": lead.id,
        "company": lead.company,
        "phone": lead.phone,
        "city": lead.city,
        "segment": "wholesaler_distributor",
        "contact_name": getattr(lead, "contact_name", "Sir/Madam")
    }
    try:
        res = sync_lead(lead_dict, force=False, send_event=True)
        if res.get("ok"):
            success_count += 1
            print(f"[{idx}/{len(to_sync)}] SUCCESS: Lead #{lead.id} ({lead.company}) in {lead.city} -> Synced to Klaviyo WA ({res.get('profile_id')})", flush=True)
        else:
            failed_count += 1
            print(f"[{idx}/{len(to_sync)}] FAILED: Lead #{lead.id} ({lead.company}) -> {res.get('error')}", flush=True)
    except Exception as e:
        failed_count += 1
        print(f"[{idx}/{len(to_sync)}] ERROR: Lead #{lead.id} -> {e}", flush=True)
    time.sleep(0.4)

print(f"\nBATCH COMPLETE: {success_count} wholesalers synced successfully, {failed_count} failed.", flush=True)
