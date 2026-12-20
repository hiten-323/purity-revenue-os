"""
Daily One-Paid-Conversion Controller for Purity Revenue OS.

Business Objective: At least ONE genuine, verified, paid customer conversion every day.

Integrates with Shopify API:
- Queries orders for the current business day (Asia/Kolkata timezone: 00:00 to 23:59 IST).
- Strictly counts only verified paid orders: financial_status == 'paid',
  cancelled_at is None, test is False.
- Never counts calls, opt-ins, quotations, sample requests, or unpaid COD as conversions.
- Automatically halts aggressive automated outbound push once the daily target is achieved.
- Analyzes bottlenecks when target is not yet met.
"""
from __future__ import annotations

import os
import logging
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

import httpx

log = logging.getLogger("daily_target_controller")
IST = ZoneInfo("Asia/Kolkata")


@dataclass
class DailyConversionStatus:
    target_date_ist: str
    target_units: int = 1
    paid_orders_count: int = 0
    target_met: bool = False
    verified_revenue_inr: float = 0.0
    verified_order_ids: List[str] = field(default_factory=list)
    top_bottleneck: str = ""
    bottleneck_details: Dict[str, Any] = field(default_factory=dict)
    high_intent_queue_count: int = 0
    checked_at: str = field(default_factory=lambda: datetime.now(IST).isoformat())


def get_today_ist_boundaries() -> tuple[datetime, datetime]:
    """Returns (start_of_day_utc, end_of_day_utc) for today in Asia/Kolkata timezone."""
    now_ist = datetime.now(IST)
    start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    end_ist = now_ist.replace(hour=23, minute=59, second=59, microsecond=999999)
    start_utc = start_ist.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    end_utc = end_ist.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return start_utc, end_utc


def fetch_shopify_paid_orders_today(timeout: float = 12.0) -> tuple[int, float, List[dict]]:
    """Query Shopify for all non-test, non-cancelled orders paid today (IST)."""
    store = (
        (os.getenv("SHOPIFY_STORE_URL") or "").strip()
        or (os.getenv("SHOPIFY_STORE") or "").strip()
    )
    token = (
        (os.getenv("SHOPIFY_ACCESS_TOKEN") or "").strip()
        or (os.getenv("SHOPIFY_TOKEN") or "").strip()
    )
    api_version = (os.getenv("SHOPIFY_API_VERSION") or "2026-10").strip()
    if not store or not token:
        try:
            from dotenv import dotenv_values
            from pathlib import Path
            env = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
            store = (
                (env.get("SHOPIFY_STORE_URL") or "").strip()
                or (env.get("SHOPIFY_STORE") or "").strip()
            )
            token = (
                (env.get("SHOPIFY_ACCESS_TOKEN") or "").strip()
                or (env.get("SHOPIFY_TOKEN") or "").strip()
            )
            api_version = (env.get("SHOPIFY_API_VERSION") or api_version).strip()
        except Exception:
            pass

    if not store or not token:
        log.warning("Shopify credentials not configured; cannot verify paid orders")
        return 0, 0.0, []

    now_ist = datetime.now(IST)
    start_of_day_ist_iso = now_ist.replace(
        hour=0, minute=0, second=0, microsecond=0
    ).isoformat()
    url = f"https://{store}/admin/api/{api_version}/orders.json"
    headers = {
        "X-Shopify-Access-Token": token,
        "Content-Type": "application/json",
    }
    params = {
        "status": "any",
        "created_at_min": start_of_day_ist_iso,
        "limit": 250,
    }

    try:
        response = httpx.get(url, headers=headers, params=params, timeout=timeout)
        if response.status_code != 200:
            log.warning("Shopify orders API returned HTTP %s", response.status_code)
            return 0, 0.0, []

        orders = response.json().get("orders", [])
        verified_orders = []
        total_revenue = 0.0
        for order in orders:
            if order.get("test") is True or order.get("cancelled_at") is not None:
                continue
            if str(order.get("financial_status") or "").lower() != "paid":
                continue
            currency = str(order.get("currency") or "INR").upper()
            if currency != "INR":
                continue
            total = float(order.get("total_price") or 0.0)
            if total <= 0:
                continue
            total_revenue += total
            verified_orders.append(order)
        return len(verified_orders), total_revenue, verified_orders
    except Exception as exc:
        log.warning("Shopify connection error during order fetch: %s", type(exc).__name__)
        return 0, 0.0, []


def diagnose_conversion_bottlenecks(db) -> tuple[str, dict]:
    """Diagnose actionable bottlenecks; closed/orphan records are not pipeline."""
    if db is None:
        return "Database unavailable for bottleneck diagnosis", {}

    from sqlalchemy import or_
    from app.models.models import B2BLead
    from app.services.high_intent_scorer import evaluate_intent

    excluded_statuses = (
        "DO_NOT_CONTACT", "CLOSED_UNRECOVERABLE", "WRONG_NUMBER",
        "QUARANTINED", "OPTED_OUT", "REVOKED", "CLOSED_LOST",
        "ORDER_WON", "PAID_CONVERSION",
    )
    active_filter = (
        or_(B2BLead.status.is_(None), ~B2BLead.status.in_(excluded_statuses)),
        or_(B2BLead.do_not_call.is_(None), B2BLead.do_not_call.is_(False)),
        or_(
            B2BLead.contact_status.is_(None),
            ~B2BLead.contact_status.in_(("DO_NOT_CONTACT", "OPTED_OUT", "SUPPRESSED", "QUARANTINED")),
        ),
    )

    callbacks = db.query(B2BLead).filter(
        B2BLead.status.in_(("MEETING_BOOKED", "CALLBACK")),
        *active_filter,
    ).count()

    sample_leads = db.query(B2BLead).filter(
        B2BLead.sample_requested.is_(True),
        *active_filter,
    ).order_by(B2BLead.final_score.desc(), B2BLead.estimated_annual_value.desc()).all()
    samples = len(sample_leads)

    # Evaluate the full active cohort, not an arbitrary first 100 database rows.
    active_leads = db.query(B2BLead).filter(*active_filter).order_by(
        B2BLead.final_score.desc(), B2BLead.estimated_annual_value.desc()
    ).all()
    evaluations = [(lead, evaluate_intent(lead)) for lead in active_leads]
    priority_a = sum(1 for _, ev in evaluations if not ev.is_suppressed and ev.tier == "Priority A")
    priority_b = sum(1 for _, ev in evaluations if not ev.is_suppressed and ev.tier == "Priority B")

    details = {
        "pending_callbacks": callbacks,
        "sample_requests_active": samples,
        "sample_request_lead_ids": [lead.id for lead in sample_leads[:20]],
        "priority_a_leads": priority_a,
        "priority_b_leads": priority_b,
        "active_cohort_evaluated": len(active_leads),
    }

    if samples > 0:
        bottleneck = f"{samples} active sample requests waiting for commercial follow-up"
    elif callbacks > 0:
        bottleneck = f"{callbacks} scheduled callbacks pending founder engagement"
    elif priority_a == 0 and priority_b == 0:
        bottleneck = "No high-intent Priority A/B leads available in the active, non-suppressed cohort"
    else:
        bottleneck = "High-intent leads queued; awaiting response / commercial negotiation"

    return bottleneck, details


def check_daily_conversion_target(db=None) -> DailyConversionStatus:
    """
    The master daily conversion target evaluator.
    Answers: Did we achieve at least one verified paid conversion today?
    """
    paid_count, total_revenue, orders = fetch_shopify_paid_orders_today()
    target_met = paid_count >= 1
    order_ids = [str(o.get("id")) for o in orders]

    bottleneck = ""
    details = {}
    if not target_met:
        bottleneck, details = diagnose_conversion_bottlenecks(db)

    return DailyConversionStatus(
        target_date_ist=datetime.now(IST).strftime("%Y-%m-%d"),
        target_units=1,
        paid_orders_count=paid_count,
        target_met=target_met,
        verified_revenue_inr=total_revenue,
        verified_order_ids=order_ids,
        top_bottleneck=bottleneck,
        bottleneck_details=details,
        high_intent_queue_count=details.get("priority_a_leads", 0) + details.get("priority_b_leads", 0),
    )


def check_daily_b2b_conversion_target(db=None) -> DailyConversionStatus:
    """Count unique B2B customers with founder-verified cash in the B2B ledger.

    Workflow events are useful audit evidence, but the B2BPayment ledger is the
    source of truth. It accepts founder-verified collections and HMAC-verified
    Shopify-paid orders matched to a B2B lead. Unpaid orders and unmatched D2C
    orders are excluded. Multiple payments for one account count once.
    """
    if db is None:
        return DailyConversionStatus(
            target_date_ist=datetime.now(IST).strftime('%Y-%m-%d'),
            top_bottleneck='B2B database unavailable',
        )
    from app.models.models import B2BPayment
    start_utc, end_utc = get_today_ist_boundaries()
    payments = db.query(B2BPayment).filter(
        (
            (B2BPayment.status == 'FOUNDER_VERIFIED') &
            (B2BPayment.recorded_by == 'FOUNDER')
        ) | (
            (B2BPayment.status == 'SHOPIFY_VERIFIED') &
            (B2BPayment.recorded_by == 'SHOPIFY_WEBHOOK')
        ),
        B2BPayment.currency == 'INR',
        B2BPayment.amount_inr > 0,
        B2BPayment.recorded_at >= start_utc,
        B2BPayment.recorded_at <= end_utc,
    ).all()
    valid = [
        payment for payment in payments
        if payment.lead_id and float(payment.amount_inr or 0) > 0
    ]
    lead_ids = sorted({payment.lead_id for payment in valid})
    met = bool(lead_ids)
    return DailyConversionStatus(
        target_date_ist=datetime.now(IST).strftime('%Y-%m-%d'),
        target_units=1,
        paid_orders_count=len(lead_ids),
        target_met=met,
        verified_revenue_inr=sum(float(payment.amount_inr) for payment in valid),
        verified_order_ids=[f'B2B-LEAD-{lead_id}' for lead_id in lead_ids],
        top_bottleneck='' if met else 'No founder-verified B2B collections today',
    )


def should_pause_outbound_sales_today(db=None) -> tuple[bool, str]:
    """Pause B2B outbound only after a verified B2B collection today."""
    status = check_daily_b2b_conversion_target(db=db)
    if status.target_met:
        return True, f"B2B daily collection target met ({status.paid_orders_count} verified account(s) today)"
    return False, f"B2B target in progress: {status.paid_orders_count}/1 verified collections"


def reconcile_shopify_paid_orders(db) -> dict:
    """Retired: Shopify D2C orders must never mutate B2B leads or revenue."""
    return {
        "status": "excluded_from_b2b",
        "reason": "Shopify D2C orders are not B2B conversions or B2B revenue",
        "paid_orders": 0,
        "matched_leads": 0,
        "new_customers": 0,
        "revenue_inr": 0.0,
    }
