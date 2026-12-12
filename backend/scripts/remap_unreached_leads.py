"""
Enhanced Background Re-map & Alternate Maps Enrichment Worker.
Enriches b2b_leads freely across all categories with verified phones,
official websites, and emails from Google Maps & Search.
"""
from __future__ import annotations
import os, sys, time, argparse, sqlite3, logging
from datetime import datetime
from dotenv import load_dotenv

load_dotenv('/opt/purity-revenue-os/purity-revenue-os/backend/.env')
sys.path.insert(0, '/opt/purity-revenue-os/purity-revenue-os/backend')

from app.services.enrichment_engine import _find_via_serper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/opt/purity-revenue-os/logs/alternate_maps_enrichment.log", mode="a")
    ]
)
log = logging.getLogger("remap_worker")

DB_PATH = '/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db'

def run_enrichment(limit: int = 200, category: str = "all", batch_delay: float = 0.2):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    cat_clause = ""
    if category == "horeca":
        cat_clause = "AND (searched_category LIKE '%hotel%' OR searched_category LIKE '%restaurant%' OR searched_category LIKE '%horeca%' OR searched_category LIKE '%caterer%' OR division LIKE '%horeca%')"
    elif category == "distributor":
        cat_clause = "AND (searched_category LIKE '%distributor%' OR division LIKE '%distributor%')"
    elif category == "retail":
        cat_clause = "AND (searched_category LIKE '%supermarket%' OR searched_category LIKE '%kirana%' OR searched_category LIKE '%retail%' OR division LIKE '%retail%')"
    elif category == "office_gifting":
        cat_clause = "AND (searched_category LIKE '%office%' OR searched_category LIKE '%gift%' OR division LIKE '%gifting%' OR division LIKE '%office%')"

    query = f"""
        SELECT id, company, city, phone, email, website, call_status, qualification_notes
        FROM b2b_leads
        WHERE status NOT IN ('CLOSED_LOST', 'DO_NOT_CALL', 'DISQUALIFIED')
          AND do_not_call = 0
          AND (call_status IN ('DISPATCH_FAILED', 'NO_ANSWER', 'FAILED') OR phone IS NULL OR phone = '')
          {cat_clause}
        ORDER BY score DESC, id ASC
        LIMIT ?
    """
    leads = c.execute(query, (limit,)).fetchall()
    log.info(f"=== Starting Alternate Maps Enrichment: {len(leads)} target leads (category: {category}) ===")

    success_count = 0
    skipped_count = 0

    for i, r in enumerate(leads, 1):
        lid = r["id"]
        company = r["company"]
        city = r["city"] or ""
        old_phone = r["phone"] or ""
        old_email = r["email"] or ""
        old_web = r["website"] or ""

        log.info(f"[{i}/{len(leads)}] Lead #{lid}: '{company}' ({city}) | Current Phone: {old_phone or 'NONE'}")
        
        try:
            res = _find_via_serper(company, city)
            phones = res.get("phones", [])
            website = res.get("website") or old_web
            emails = res.get("emails", [])

            valid_phone = phones[0] if phones else None
            valid_email = emails[0] if (emails and not old_email) else None

            if not valid_phone and not valid_email and not website:
                log.info(f"  [{i}] No alternate data found for Lead #{lid}")
                skipped_count += 1
                continue

            success_count += 1
            log.info(f"  [{i}] MATCH: Phone={valid_phone or old_phone} | Email={valid_email or old_email} | Web={website}")

            notes = r["qualification_notes"] or ""
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            note_addition = f"\n[{stamp} Google Maps Re-mapped]: phone={valid_phone or old_phone}, web={website}, email={valid_email or old_email}"
            new_notes = (notes + note_addition).strip()

            target_phone = valid_phone if valid_phone else old_phone
            target_email = valid_email if valid_email else old_email

            c.execute("""
                UPDATE b2b_leads
                SET phone = ?,
                    email = ?,
                    website = ?,
                    phone_verified = CASE WHEN ? IS NOT NULL THEN 1 ELSE phone_verified END,
                    phone_trust = CASE WHEN ? IS NOT NULL THEN 'VERIFIED' ELSE phone_trust END,
                    outreach_stage = 'ELIGIBLE',
                    phone_source = 'google_maps_remap',
                    intelligence_status = 'ENRICHED',
                    call_status = NULL,
                    call_attempts = 0,
                    last_call_date = NULL,
                    qualification_notes = ?
                WHERE id = ?
            """, (target_phone, target_email, website, valid_phone, valid_phone, new_notes, lid))
            conn.commit()

            time.sleep(batch_delay)
        except Exception as e:
            log.error(f"  [{i}] Error Lead #{lid}: {e}")

    conn.close()
    log.info(f"=== Enrichment Completed: {success_count} enriched & unlocked, {skipped_count} skipped out of {len(leads)} ===")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--category", type=str, default="all")
    args = parser.parse_args()
    run_enrichment(limit=args.limit, category=args.category)