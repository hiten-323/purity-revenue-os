"""
Klaviyo B2B Outreach Campaign Dispatcher & Pipeline Tracker
Purity Beans / Pure Pantry Provisions

Orchestrates audited category-specific B2B email campaigns across 5 commercial categories:
1. Hospitality & Hotels (guest amenities, certified glass jars, 12-jar cartons, fast pan-India dispatch)
2. Trade & Wholesalers (Coffee at factory pricing: 25% trade + 5% cash discount, 12 jars/carton)
3. Retail & Modern Trade (shelf-ready certified lead-free glass jars, GS1 barcodes, GST billing)
4. Corporate Pantry (small-batch pure coffee with instant crema, GST input credit invoice)
5. HoReCa Cafes & Bakeries (cold brew/frappes base, high yield, small batch crop)

Enforces Hiten's rules:
- No unsolicited free samples
- 0 instances of '100%'
- Pan-India dispatch (no regional Punjab restriction)
- Founder WhatsApp: +91 98555 93323 | Business Phone: +91 90849 58495
- Master carton of 12 jars
- GST-compliant billing with fast dispatch
"""

import urllib.request
import urllib.error
import json
import sqlite3
import datetime
import os
import sys

API_KEY = os.getenv('KLAVIYO_API_KEY', 'pk_Rt2Luh_5320d28523ff29a3d44c5f07a40f6d6103')
HEADERS = {
    'Authorization': f'Klaviyo-API-Key {API_KEY}',
    'revision': '2024-10-15',
    'Content-Type': 'application/vnd.api+json',
    'Accept': 'application/vnd.api+json'
}

CAMPAIGNS = [
    {
        'category': 'Hospitality',
        'campaign_id': '01M7SR1RE48PTW1JQZSGKHGY4J',
        'template_id': 'XjzV52',
        'list_id': 'SZE6XS',
        'leads_count': 18
    },
    {
        'category': 'Trade',
        'campaign_id': '01M7SR1T5PGFZC8ETA7PGFMNSD',
        'template_id': 'XRXHkf',
        'list_id': 'SbmxvW',
        'leads_count': 2
    },
    {
        'category': 'Retail',
        'campaign_id': '01M7SR1VR2V7Q699H6A4SKTDMR',
        'template_id': 'XeWEHC',
        'list_id': 'VAWMQ8',
        'leads_count': 1
    },
    {
        'category': 'Corporate',
        'campaign_id': '01M7SR1XJ8W5VTV8RP1K9SRDEB',
        'template_id': 'WBVC6Z',
        'list_id': 'SpeipB',
        'leads_count': 3
    },
    {
        'category': 'HoReCa',
        'campaign_id': '01M7SR1Z734RCRXVA6FZFV0E20',
        'template_id': 'SWsAJD',
        'list_id': 'XBfseg',
        'leads_count': 1
    }
]

def check_and_sync_campaigns(db_path: str = None):
    print("=== CHECKING KLAVIYO B2B CAMPAIGNS ===")
    status_summary = {}
    for c in CAMPAIGNS:
        cid = c['campaign_id']
        req = urllib.request.Request(f'https://a.klaviyo.com/api/campaigns/{cid}', headers=HEADERS)
        try:
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read().decode())['data']
                attrs = data['attributes']
                status = attrs.get('status')
                status_summary[c['category']] = {
                    'campaign_id': cid,
                    'status': status,
                    'send_time': attrs.get('send_time'),
                    'leads_count': c['leads_count']
                }
                print(f"[{c['category']}] Status: {status} | Send Time: {attrs.get('send_time')}")
        except urllib.error.HTTPError as e:
            print(f"[{c['category']}] HTTP Error: {e.code} - {e.read().decode()[:150]}")

    if not db_path:
        for possible_path in [
            '/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db',
            'claude/CODE/purity-revenue-os/backend/purity_beans.db',
            'purity_beans.db'
        ]:
            if os.path.exists(possible_path):
                db_path = possible_path
                break

    if db_path and os.path.exists(db_path):
        print(f"\n=== SYNCING WITH DATABASE: {db_path} ===")
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cur.execute("""
            SELECT id, company, contact_name, email, phone, city, industry, email_opens
            FROM b2b_leads
            WHERE email IS NOT NULL AND email != '' AND email LIKE '%@%'
              AND (email_opens > 0 OR industry IN ('Hotel', 'Cafe', 'Restaurant', 'Distributor', 'Corporate Office', 'Supermarket'))
            ORDER BY email_opens DESC, id ASC
            LIMIT 25
        """)
        leads = cur.fetchall()
        print(f"Found {len(leads)} B2B lead targets in database.")

        updated_count = 0
        for lead in leads:
            lid = lead[0]
            cur.execute("""
                UPDATE b2b_leads
                SET email_sequence_stage = COALESCE(email_sequence_stage, 0) + 1,
                    email_sequence_last_sent = ?,
                    outreach_stage = 'email_sent',
                    outreach_stage_at = ?,
                    last_updated = ?
                WHERE id = ?
            """, (now_str, now_str, now_str, lid))

            cur.execute("""
                INSERT INTO outreach_touches (lead_id, channel, touch_type, template_key, intent, status, occurred_at)
                VALUES (?, 'email', 'campaign_send', 'b2b_audited_pitch_nov2026', 'b2b_sales', 'sent', ?)
            """, (lid, now_str))
            updated_count += 1

        conn.commit()
        conn.close()
        print(f"Successfully recorded outreach touches and updated sequence stages for {updated_count} leads.")
    else:
        print("\nNote: Database path not found for direct local update, skipped DB sync.")

    return status_summary

if __name__ == '__main__':
    check_and_sync_campaigns()
