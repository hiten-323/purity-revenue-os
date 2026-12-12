"""
Daily Purity Beans B2B sales dashboard.
A conversion is a paid, verified B2B collection—not a call, quote, or unpaid order.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = "/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db"
IST = timezone(timedelta(hours=5, minutes=30))
VERIFIED_STATUSES = ("FOUNDER_VERIFIED", "SHOPIFY_VERIFIED")
VERIFIED_SOURCES = ("FOUNDER", "SHOPIFY_WEBHOOK")


def run_dashboard():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    now_ist = datetime.now(IST)
    start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    end_ist = start_ist + timedelta(days=1)
    start_utc = start_ist.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    end_utc = end_ist.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")

    print("=" * 78)
    print("                 PURITY BEANS — DAILY SALES CONVERSION")
    print(f"                 Report Generated: {now_ist.strftime('%Y-%m-%d %H:%M:%S IST')}")
    print(f"                 Conversion target: 1+ paid B2B customer per operating day")
    print("=" * 78)

    payment_filter = """
        p.status IN ('FOUNDER_VERIFIED','SHOPIFY_VERIFIED')
        AND p.recorded_by IN ('FOUNDER','SHOPIFY_WEBHOOK')
        AND p.currency = 'INR'
        AND p.recorded_at >= ? AND p.recorded_at < ?
    """

    cur.execute(f"""
        SELECT COUNT(DISTINCT p.lead_id) AS paid_customers,
               COALESCE(SUM(p.amount_inr), 0) AS paid_revenue
        FROM b2b_payments p
        WHERE {payment_filter}
    """, (start_utc, end_utc))
    daily = cur.fetchone()
    paid_customers = int(daily["paid_customers"] or 0)
    paid_revenue = float(daily["paid_revenue"] or 0)

    print("\n--- 1. DAILY PAID CONVERSION ---")
    print(f"Paid B2B customers: {paid_customers} / 1 target")
    print(f"Verified B2B revenue: ₹{paid_revenue:,.2f}")
    print("Target status:", "MET" if paid_customers >= 1 else "NOT YET MET")
    print("Only founder-verified and Shopify HMAC-verified INR payments count.")
    print("Pending/unpaid/cancelled orders, quotations and catalogue requests do not count.")

    category_sql = """
    CASE
        WHEN segment = 'grocery' AND industry IN ('Supermarket', 'Grocery Chain') THEN 'Retail Chains & Supermarkets'
        WHEN segment = 'grocery' AND industry = 'Retail Kirana' THEN 'Kirana'
        WHEN segment = 'corporate' AND industry = 'Modern Trade' THEN 'Retail Chains & Supermarkets'
        WHEN segment IN ('distributor', 'wholesaler') OR industry IN ('Distributor', 'Wholesaler') THEN 'Distributors & Wholesalers'
        WHEN segment IN ('horeca', 'cafe') OR industry IN ('Hotel', 'Restaurant', 'Cafe', 'Caterer') THEN 'HoReCa'
        WHEN segment IN ('corporate_office', 'facility_management') OR industry IN ('Corporate Office', 'Corporate', 'Facility Management', 'Manufacturing') THEN 'Offices & Corporate'
        WHEN segment = 'hospital' OR industry IN ('Hospital', 'School', 'Government') THEN 'Institutions'
        WHEN segment = 'corporate_gifting' OR industry = 'Corporate Gifting' THEN 'Gifting'
        ELSE 'Other / Unclassified'
    END
    """
    cur.execute(f"""
        SELECT {category_sql} AS category,
               COUNT(DISTINCT l.id) AS total_leads,
               SUM(CASE WHEN l.call_outcome_last LIKE '%CATALOGUE%'
                         OR l.call_outcome_last LIKE '%WHATSAPP_OPT_IN%'
                        THEN 1 ELSE 0 END) AS catalogue_or_optin_signals,
               COUNT(DISTINCT CASE WHEN p.id IS NOT NULL THEN l.id END) AS paid_customers_today,
               COALESCE(SUM(p.amount_inr), 0) AS paid_revenue_today,
               SUM(CASE WHEN l.status LIKE '%CONTRACT%'
                         OR l.status LIKE '%DISTRIBUTOR_SIGNED%'
                        THEN 1 ELSE 0 END) AS signed_contracts
        FROM b2b_leads l
        LEFT JOIN b2b_payments p
          ON p.lead_id = l.id
         AND p.status IN ('FOUNDER_VERIFIED','SHOPIFY_VERIFIED')
         AND p.recorded_by IN ('FOUNDER','SHOPIFY_WEBHOOK')
         AND p.currency = 'INR'
         AND p.recorded_at >= ? AND p.recorded_at < ?
        GROUP BY category
        ORDER BY paid_customers_today DESC, catalogue_or_optin_signals DESC, total_leads DESC
    """, (start_utc, end_utc))
    rows = cur.fetchall()

    print("\n--- 2. PAID CONVERSIONS BY CUSTOMER SEGMENT ---")
    print(f"{'Segment':<30} | {'Leads':>7} | {'Paid':>6} | {'Revenue Today':>16} | {'Contracts':>9}")
    print("-" * 82)
    for row in rows:
        print(f"{row['category']:<30} | {row['total_leads']:>7} | {row['paid_customers_today']:>6} | ₹{row['paid_revenue_today']:>14,.2f} | {row['signed_contracts']:>9}")

    cur.execute(f"""
        SELECT p.recorded_by, COUNT(DISTINCT p.lead_id) AS paid_customers,
               COALESCE(SUM(p.amount_inr),0) AS revenue
        FROM b2b_payments p
        WHERE {payment_filter}
        GROUP BY p.recorded_by
        ORDER BY revenue DESC
    """, (start_utc, end_utc))
    print("\n--- 3. VERIFIED PAYMENT SOURCE ---")
    for row in cur.fetchall():
        print(f"{row['recorded_by']:<20} | {row['paid_customers']} paid customers | ₹{row['revenue']:,.2f}")

    cur.execute("""
        SELECT COALESCE(channel,'unknown') AS channel, event_type, COUNT(*) AS event_count
        FROM workflow_events
        WHERE occurred_at >= ? AND occurred_at < ?
          AND NOT (
              event_type = 'EMAIL_FAILED'
              AND json_valid(payload)
              AND json_extract(payload, '$.smtp_error') LIKE 'HELD:%'
          )
        GROUP BY channel, event_type
        ORDER BY event_count DESC
        LIMIT 20
    """, (start_utc, end_utc))
    print("\n--- 4. TODAY'S SALES-FUNNEL ACTIVITY BY CHANNEL ---")
    print(f"{'Channel':<16} | {'Event':<36} | {'Count':>6}")
    print("-" * 66)
    for row in cur.fetchall():
        print(f"{row['channel']:<16} | {row['event_type']:<36} | {row['event_count']:>6}")

    cur.execute("""
        SELECT opener_variant, COUNT(*) AS dials,
               SUM(CASE WHEN connected = 1 OR duration_seconds > 0 THEN 1 ELSE 0 END) AS connects,
               SUM(CASE WHEN outcome LIKE '%CATALOGUE%' OR outcome LIKE '%WHATSAPP_OPT_IN%' THEN 1 ELSE 0 END) AS catalogue_signals
        FROM call_results
        WHERE opener_variant IS NOT NULL
        GROUP BY opener_variant
        ORDER BY catalogue_signals DESC
    """)
    print("\n--- 5. CALL OPENER PERFORMANCE (ALL TIME) ---")
    print(f"{'Call Opener':<25} | {'Dials':>8} | {'Connects':>9} | {'Signals':>8}")
    print("-" * 62)
    for row in cur.fetchall():
        print(f"{row['opener_variant']:<25} | {row['dials']:>8} | {row['connects']:>9} | {row['catalogue_signals']:>8}")

    cur.execute("""
        SELECT id, company, contact_name, phone, segment, call_outcome_last,
               status, recommended_action
        FROM b2b_leads
        WHERE call_outcome_last LIKE '%CATALOGUE%'
           OR call_outcome_last LIKE '%WHATSAPP_OPT_IN%'
           OR priority = 'HIGH'
        ORDER BY id DESC
        LIMIT 10
    """)
    print("\n--- 6. HIGH-INTENT SALES ACTIONS ---")
    for lead in cur.fetchall():
        phone = lead["phone"] or ""
        masked = phone[:4] + "****" + phone[-2:] if len(phone) >= 6 else "****"
        print(f"Lead {lead['id']} | {lead['company']} | {masked} | "
              f"{lead['call_outcome_last']} | {lead['recommended_action'] or 'Follow-up'}")

    conn.close()
    print("=" * 78)


if __name__ == "__main__":
    run_dashboard()
