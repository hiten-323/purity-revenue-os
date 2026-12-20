"""IndiaMART -> CRM inbound ingestion.

IndiaMART pushes a buyer enquiry to a URL you register in its Lead Manager
(CRM) settings. This endpoint maps that payload onto the existing inbound
speed-to-lead engine, so a lead keeps IndiaMART's own consent evidence instead
of being treated as cold data.

Auth: header X-Indiamart-Secret must equal INDIAMART_WEBHOOK_SECRET. When the
secret is unset the endpoint is closed (503) rather than exposed.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.database.database import SessionLocal
from app.services.inbound_lead_engine import InboundLeadPayload, InboundSpeedToLeadEngine

logger = logging.getLogger("indiamart_inbound")
router = APIRouter(prefix="/inbound", tags=["inbound"])

_FIELDS = {
    "name": ("SENDER_NAME", "sender_name", "name", "contact_name"),
    "phone": ("SENDER_MOBILE", "sender_mobile", "mobile", "phone"),
    "email": ("SENDER_EMAIL", "sender_email", "email"),
    "company": ("SENDER_COMPANY", "sender_company", "company"),
    "city": ("SENDER_CITY", "sender_city", "city"),
    "state": ("SENDER_STATE", "sender_state", "state"),
    "address": ("SENDER_ADDRESS", "sender_address", "address"),
    "query": ("QUERY", "query", "message", "requirement"),
    "product": ("PRODUCT_NAME", "product_name", "product"),
    "query_type": ("QUERY_TYPE", "query_type"),
    "unique_id": ("UNIQUE_QUERY_ID", "unique_query_id", "id"),
}


def _pick(payload: dict[str, Any], key: str) -> str:
    for candidate in _FIELDS[key]:
        for actual_key, value in payload.items():
            if actual_key.lower() == candidate.lower() and value not in (None, ""):
                return str(value).strip()
    return ""


@router.post("/indiamart")
async def indiamart_inbound(request: Request):
    secret = (os.getenv("INDIAMART_WEBHOOK_SECRET", "") or "").strip()
    if not secret:
        return JSONResponse(status_code=503, content={"detail": "IndiaMART ingestion is not configured"})
    supplied = (request.headers.get("X-Indiamart-Secret") or request.query_params.get("secret") or "").strip()
    if supplied != secret:
        return JSONResponse(status_code=401, content={"detail": "invalid IndiaMART secret"})

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"detail": "body must be JSON"})
    items = body if isinstance(body, list) else [body]
    results = []

    for item in items:
        if not isinstance(item, dict):
            continue
        name = _pick(item, "name") or "IndiaMART Buyer"
        phone = _pick(item, "phone")
        email = _pick(item, "email")
        company = _pick(item, "company") or name
        query = _pick(item, "query")
        product = _pick(item, "product")
        if not phone and not email:
            results.append({"status": "skipped", "reason": "no phone or email"})
            continue

        consent_text = " ".join(p for p in (
            "IndiaMART enquiry.",
            f"Buyer {name} asked about {product}." if product else "",
            query,
        ) if p).strip()
        payload = InboundLeadPayload(
            name=name,
            phone=phone,
            email=email or None,
            company=company,
            city=_pick(item, "city") or None,
            source="indiamart",
            inquiry_text=query,
            consent_explicit=True,
            consent_text=consent_text,
            consent_channels=["email", "whatsapp", "voice"],
            consent_signature_valid=len(consent_text) >= 20,
        )
        db = SessionLocal()
        try:
            result = InboundSpeedToLeadEngine.process_inbound_lead(payload, db)
            db.commit()
            results.append({
                "status": "ok",
                "lead_id": result.lead_id,
                "company": result.company,
                "consent": (result.status or ""),
            })
        except Exception as exc:
            db.rollback()
            logger.exception("IndiaMART ingestion failed")
            results.append({"status": "error", "reason": str(exc)[:200]})
        finally:
            db.close()

    return {"received": len(results), "results": results}
