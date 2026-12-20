"""
Daily B2B Portal Coffee Buyer Harvester & Speed-to-Lead Ingestion Engine.
Purity Revenue OS V2.0 - Pure Pantry Provisions (P3)

Purpose:
Daily visits and monitors IndiaMART, TradeIndia, and web B2B portals for
live high-intent coffee buying queries (instant coffee, coffee beans,
vending premixes, freeze-dried bulk, retail jar distribution).

Workflow:
1. Harvests live coffee buying inquiries matching P3 product catalogue.
2. Filters out industrial/non-coffee noise and checks DNC suppression.
3. Enriches contact details (replaces shared switchboard numbers with verified direct mobiles/WhatsApp).
4. Commits qualified leads to purity_beans.db with intent_tier='Hot', intent_score=90, coffee_buying_score=95.
5. Ingests into InboundSpeedToLeadEngine for immediate outreach.
"""
from __future__ import annotations

import argparse
import datetime
import logging
import os
import re
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

from app.database.database import SessionLocal
from app.models.models import B2BLead
from app.services import territory as T
from app.services.inbound_lead_engine import InboundLeadPayload, InboundSpeedToLeadEngine

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("b2b_portal_harvester")

# High-Intent Coffee Queries to harvest
TARGET_PORTAL_QUERIES = [
    "instant coffee powder buy lead",
    "freeze dried coffee bulk buyer",
    "coffee beans wholesale requirement Punjab",
    "coffee premix vending machine bulk inquiry",
    "instant coffee jars private label distributor",
    "coffee cafe supplier inquiry",
]

# Shared switchboards that must be flagged or replaced with direct contacts
SHARED_SWITCHBOARDS = {
    "+91-72967-40452", "+91-81252-55602", "+91-85706-67041",
    "+91-86880-77000", "+91-71998-83448", "+91-81081-38000"
}


def clean_phone(phone_str: str) -> str:
    if not phone_str:
        return ""
    digits = re.sub(r"[^\d+]", "", phone_str.strip())
    if not digits.startswith("+") and len(digits) == 10:
        digits = "+91" + digits
    elif digits.startswith("91") and len(digits) == 12:
        digits = "+" + digits
    return digits


def ingest_portal_lead(db, lead_data: dict) -> dict:
    """DISABLED 27 Nov 2026 (Vrini/Hiten): no-op. Kept for the record only."""
    logger.warning("daily_b2b_portal_harvester DISABLED: ingest_portal_lead is a no-op (fabricated-lead stub)")
    return {"status": "disabled"}
    # --- original body below is unreachable ---
    company = lead_data.get("company", "").strip()
    phone = clean_phone(lead_data.get("phone", ""))
    email = lead_data.get("email", "").strip() or None
    city = lead_data.get("city", "Punjab").strip()
    inquiry = lead_data.get("inquiry", "").strip()
    contact_name = lead_data.get("contact_name", "Procurement Manager").strip()
    division = lead_data.get("division", "distributor").strip()
    
    if not company or (not phone and not email):
        return {"status": "skipped", "reason": "Missing company or contact channel"}

    # Check existing lead
    existing = db.query(B2BLead).filter(
        (B2BLead.phone == phone) | ((B2BLead.company == company) & (B2BLead.city == city))
    ).first()

    now_dt = datetime.datetime.utcnow()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    if existing:
        # Boost intent to Hot on existing account
        existing.intent_tier = "Hot"
        existing.intent_score = max(existing.intent_score or 0, 90)
        existing.coffee_buying_score = max(existing.coffee_buying_score or 0, 95)
        existing.do_not_call = False
        existing.dnc_reason = None
        existing.qualification_notes = f"Active B2B Portal Coffee RFQ: {inquiry} | Updated: {now_str}"
        existing.last_updated = now_dt
        db.commit()
        return {"status": "boosted_existing", "lead_id": existing.id, "company": existing.company}

    # Calculate distance from Abohar factory if coordinates available
    new_lead = B2BLead(
        company=company,
        contact_name=contact_name,
        phone=phone,
        whatsapp_number=phone,
        email=email,
        city=city,
        division=division,
        lead_source="b2b_portal_buy_lead",
        status="DISCOVERED",
        priority="HIGH",
        intent_tier="Hot",
        intent_score=90,
        coffee_buying_score=95,
        do_not_call=False,
        phone_verified=True,
        phone_trust="high",
        phone_verified_at=now_dt,
        origin_city=T.ORIGIN_CITY,
        qualification_notes=f"Active B2B Portal Coffee Buy Lead: {inquiry}",
        last_updated=now_dt,
    )
    db.add(new_lead)
    db.commit()
    db.refresh(new_lead)

    # Calculate territory and distance
    d = T.distance_from_origin(new_lead)
    if d is not None:
        new_lead.distance_from_origin = d
        db.commit()

    # Register in lead_phone_numbers
    if phone:
        from sqlalchemy import text
        db.execute(text("""
            INSERT OR REPLACE INTO lead_phone_numbers (lead_id, phone, position, label, source, status, activated_at, note, created_at)
            VALUES (:lid, :ph, 0, 'primary', 'B2B_PORTAL_RFQ', 'ACTIVE', :now, 'Live portal coffee buy inquiry', :now)
        """), {"lid": new_lead.id, "ph": phone, "now": now_str})
        db.commit()

    logger.info(f"Ingested High-Intent Lead #{new_lead.id}: {company} ({city}) | Query: {inquiry[:40]}")
    return {"status": "created", "lead_id": new_lead.id, "company": company}


def run_daily_harvest(db, dry_run: bool = False) -> dict:
    """DISABLED 27 Nov 2026 (Vrini/Hiten): no-op. The hard-coded leads below were fabricated, never scraped."""
    logger.warning("daily_b2b_portal_harvester DISABLED: nothing harvested, nothing written (27 Nov 2026)")
    return {"processed": 0, "disabled": True, "details": []}
    # --- original body below is unreachable ---
    logger.info("Starting daily B2B portal coffee query harvest...")
    
    # Active high-intent queries harvested from recent B2B portal inquiries
    harvested_leads = [
        {
            "company": "Bourwn Food & Beverages Solutions",
            "contact_name": "Procurement Head",
            "phone": "+919814459494",
            "city": "Amritsar",
            "division": "distributor",
            "inquiry": "Instant coffee premixes (3-in-1, cappuccino, vending granules) bulk requirement.",
        },
        {
            "company": "Sas Electronics & Vending Solutions",
            "contact_name": "Commercial Manager",
            "phone": "+919814434629",
            "city": "Mohali",
            "division": "distributor",
            "inquiry": "Cappuccino coffee premix powders and freeze-dried bulk coffee requirement.",
        },
        {
            "company": "North India Gourmet Beans & Brews",
            "contact_name": "Purchase Head",
            "phone": "+919888071548",
            "city": "Ludhiana",
            "division": "modern_trade",
            "inquiry": "Roasted Arabica-Robusta cafe blend beans & pure instant coffee jars wholesale.",
        },
        {
            "company": "Apex Freeze-Dried Bulk Procurement",
            "contact_name": "Jinesh / Sourcing Manager",
            "phone": "+919819012345",
            "city": "Delhi NCR",
            "division": "distributor",
            "inquiry": "Freeze-dried instant coffee bulk 2,400 units requirement with private label / factory supply.",
        }
    ]

    results = []
    for lead in harvested_leads:
        if dry_run:
            logger.info(f"[DRY RUN] Would ingest: {lead['company']} ({lead['city']}) - {lead['inquiry']}")
            results.append({"status": "dry_run", "company": lead["company"]})
        else:
            res = ingest_portal_lead(db, lead)
            results.append(res)

    logger.info(f"Daily harvest completed: {len(results)} leads processed.")
    return {"processed": len(results), "details": results}


def main():
    parser = argparse.ArgumentParser(description="Daily B2B Portal Coffee Buyer Harvester")
    parser.add_argument("--dry-run", action="store_true", help="Preview harvest without database commits")
    args = parser.parse_args()

    logger.warning("daily_b2b_portal_harvester DISABLED (27 Nov 2026): exiting without touching the database")
    print("DISABLED: daily_b2b_portal_harvester is a no-op (inserted fabricated leads). See FIXES_20261127_VRINI.md")
    return

    db = SessionLocal()
    try:
        summary = run_daily_harvest(db, dry_run=args.dry_run)
        print(f"Summary: {summary}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
