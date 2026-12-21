#!/usr/bin/env python3
"""Nightly read-only Shopify order sync into fp_orders (2026-12-20).

Uses existing env credentials (never printed). Upserts one row per
(order_id, sku_id) so the daily report can count paid orders from the
ledger. Aggregate logging only; no customer PII stored.
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
DB = Path(__file__).resolve().parents[1] / "purity_beans.db"


def main():
    import httpx
    from app.services.shopify_price_catalogue import _credentials
    store, token, version = _credentials()
    query = """
    query($cursor: String) {
      orders(first: 100, after: $cursor, sortKey: CREATED_AT, reverse: true) {
        pageInfo { hasNextPage endCursor }
        edges { node {
          id name createdAt displayFinancialStatus
          lineItems(first: 50) { edges { node {
            sku quantity
            discountedTotalSet { shopMoney { amount } }
          } } }
        } }
      }
    }"""
    url = f"https://{store}/admin/api/{version}/graphql.json"
    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    orders, cursor = [], None
    for _ in range(20):  # cap 2000 orders/run
        resp = httpx.post(url, headers=headers,
                          json={"query": query, "variables": {"cursor": cursor}},
                          timeout=30)
        if resp.status_code != 200:
            print("SHOPIFY_ORDER_SYNC_ERROR http", resp.status_code)
            return 1
        payload = resp.json()
        if payload.get("errors"):
            print("SHOPIFY_ORDER_SYNC_ERROR graphql")
            return 1
        block = (payload.get("data") or {}).get("orders") or {}
        for edge in block.get("edges", []):
            orders.append(edge["node"])
        page = block.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        cursor = page.get("endCursor")

    c = sqlite3.connect(DB, timeout=60)
    c.execute("PRAGMA busy_timeout=60000")
    upserted = paid = 0
    for order in orders:
        status = str(order.get("displayFinancialStatus") or "").upper()
        if status in ("PAID", "PARTIALLY_PAID"):
            paid += 1
        for li in (order.get("lineItems") or {}).get("edges", []):
            node = li["node"]
            sku = node.get("sku") or "UNKNOWN"
            amount = float((((node.get("discountedTotalSet") or {})
                             .get("shopMoney") or {}).get("amount") or 0))
            existing = c.execute(
                "SELECT id FROM fp_orders WHERE order_id=? AND sku_id=?",
                (order["name"], sku)).fetchone()
            if existing:
                c.execute(
                    "UPDATE fp_orders SET units=?, amount_inr=?, status=?, "
                    "ordered_at=? WHERE id=?",
                    (node.get("quantity") or 0, amount, status,
                     str(order.get("createdAt") or "")[:10], existing[0]))
            else:
                c.execute(
                    "INSERT INTO fp_orders (order_id, channel, sku_id, units, "
                    "amount_inr, status, ordered_at, source) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (order["name"], "shopify", sku, node.get("quantity") or 0,
                     amount, status, str(order.get("createdAt") or "")[:10],
                     "shopify_order_sync"))
            upserted += 1
    c.commit()
    total = c.execute("SELECT count(DISTINCT order_id) FROM fp_orders").fetchone()[0]
    print("SHOPIFY_ORDER_SYNC", {"orders_fetched": len(orders),
          "paid_orders_fetched": paid, "line_rows_upserted": upserted,
          "ledger_distinct_orders": total})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
