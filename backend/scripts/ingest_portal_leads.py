"""Ingest portal / lead-hunt leads into b2b_leads, normalised (2 Dec 2026, Hiten t372u).

Used by the 9 AM / 2 PM / 6 PM IST "B2B portal lead hunt" routine instead of
ad-hoc inserts. Every lead is born dialable on its category day:
phone (+91-XXXXXXXXXX, from phone / whatsapp_number / notes), lat/long +
distance_from_origin (Abohar origin), canonical searched_category from
config/category_call_days.json. Dry run by default; --apply writes.

Input: JSON list on stdin (or --file). Per lead:
  company*, city*, state, phone, whatsapp_number, email, contact_name,
  searched_category* (free text ok), division, segment, latitude, longitude,
  source_url*, notes, lead_source (default lead_hunt_YYYYMMDD_AM|PM), intent
Output: JSON report {inserted:[{id,company,ring,category}], skipped:[...]}.

Never sends, never dials, never touches DNC/consent. A lead whose phone or
company already exists (any row) is skipped as a duplicate; a lead with no
Indian mobile, no source_url or no canonical category is skipped with reason.
Rollback for an --apply run: the report lists inserted ids; delete those rows.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _digits10(v) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    return d[-10:] if len(d) >= 10 else ""


def _norm_company(v) -> str:
    v = re.sub(r"\s+-\s+[A-Za-z .()]+$", "", str(v or ""))  # drop " - Abohar"
    return re.sub(r"[^a-z0-9]", "", v.lower())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--lead-source")
    a = ap.parse_args(argv)
    recs = json.load(open(a.file) if a.file else sys.stdin)
    from app.database.database import SessionLocal
    from app.models.models import B2BLead
    from app.services import portal_lead_normalize as pln
    from app.services.lead_ordering import radius_ring

    ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
    default_src = "lead_hunt_%s_%s" % (ist.strftime("%Y%m%d"), "AM" if ist.hour < 12 else "PM")
    db = SessionLocal()
    rep = {"apply": bool(a.apply), "inserted": [], "would_insert": [], "skipped": []}
    try:
        phones, names = {}, {}
        for lid, ph, wa, co in db.query(B2BLead.id, B2BLead.phone, B2BLead.whatsapp_number, B2BLead.company):
            for v in (ph, wa):
                if _digits10(v):
                    phones.setdefault(_digits10(v), lid)
            if co:
                names.setdefault(_norm_company(co), lid)
        for r in recs:
            co = (r.get("company") or "").strip()
            if not co or not (r.get("source_url") or "").strip():
                rep["skipped"].append({"company": co, "why": "missing company or source_url"}); continue
            try:
                n = pln.normalize_lead_fields({**r, "notes": r.get("notes")})
            except ValueError as e:
                rep["skipped"].append({"company": co, "why": str(e)}); continue
            if not n["phone"]:
                rep["skipped"].append({"company": co, "why": "no Indian mobile in phone/whatsapp/notes"}); continue
            dup = phones.get(_digits10(n["phone"])) or names.get(_norm_company(co))
            if dup:
                rep["skipped"].append({"company": co, "why": "duplicate of lead %s" % dup}); continue
            lead = B2BLead()
            vals = dict(
                company=co, city=r.get("city"), state=r.get("state"), email=(r.get("email") or None),
                contact_name=(r.get("contact_name") or None), phone=n["phone"], whatsapp_number=n["whatsapp_number"],
                searched_category=n["searched_category"], division=n["division"],
                segment=(r.get("segment") or None), latitude=n["latitude"], longitude=n["longitude"],
                distance_from_origin=n["distance_from_origin"], origin_city=n["origin_city"],
                lead_source=a.lead_source or r.get("lead_source") or default_src,
                acquisition_source=("Portal lead hunt %s: %s" % (ist.strftime("%d %b %Y"), r["source_url"]))[:500],
                qualification_notes=("[%s] intent=%s | geocode=%s | %s | evidence: %s" % (
                    default_src, r.get("intent") or "medium", n["geocode_precision"], r.get("notes") or "",
                    r["source_url"]))[:4000],
                website=r.get("website"), status="DISCOVERED", outreach_stage="ELIGIBLE",
                contact_status="CONTACTABLE", phone_trust="UNKNOWN", priority="HIGH", do_not_call=False,
            )
            for k, v in vals.items():
                if hasattr(B2BLead, k):
                    setattr(lead, k, v)
            row = {"company": co, "phone": "+91-%s***" % n["phone"][4:6], "category": n["searched_category"],
                   "distance_km": n["distance_from_origin"], "ring": radius_ring(lead), "geocode": n["geocode_precision"]}
            if not a.apply:
                rep["would_insert"].append(row); continue
            try:
                from app.services.crm_tracker import CRMTrackerService
                CRMTrackerService.recalculate_lead_score_and_action(lead)
            except Exception:  # noqa: BLE001 - scoring is best-effort
                pass
            # 16 Dec 2026 (Hiten 2:22 PM IST): a lead-hunt lead labelled intent=high is stored
            # as priority HIGH, whatever its distance (recalculate above sets LOW from score).
            # Stored label only; no gate or dial decision is changed here.
            if str(r.get("intent") or "").strip().lower() == "high":
                lead.priority = "HIGH"
            db.add(lead); db.flush()
            for pos, alt in enumerate(n["alt_phones"], start=1):
                from sqlalchemy import text
                db.execute(text("insert or ignore into lead_phone_numbers (lead_id, phone, position, label, source, status) "
                                "values (:l, :p, :pos, 'alt', 'PORTAL_LEAD_HUNT', 'STANDBY')"),
                           {"l": lead.id, "p": alt, "pos": pos})
            phones[_digits10(n["phone"])] = lead.id
            names[_norm_company(co)] = lead.id
            rep["inserted"].append({"id": lead.id, **row})
        if a.apply:
            db.commit()
    finally:
        db.close()
    print(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
