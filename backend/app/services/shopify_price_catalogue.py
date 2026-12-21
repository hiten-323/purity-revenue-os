"""Read live Shopify variant prices before generating commercial quotes.

MRP is compareAtPrice when Shopify provides it; otherwise the current variant
price is treated as MRP. If Shopify cannot be reached, quotation generation
fails closed rather than using stale cached prices.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import logging

import httpx

log = logging.getLogger("shopify_price_catalogue")


class ShopifyCatalogueError(RuntimeError):
    pass


def _credentials() -> tuple[str, str, str]:
    import os
    store = (os.getenv("SHOPIFY_STORE_URL") or os.getenv("SHOPIFY_STORE") or "").strip()
    token = (os.getenv("SHOPIFY_ACCESS_TOKEN") or os.getenv("SHOPIFY_TOKEN") or "").strip()
    version = (os.getenv("SHOPIFY_API_VERSION") or "2026-10").strip()
    if not store or not token:
        try:
            from dotenv import dotenv_values
            env = dotenv_values(Path(__file__).resolve().parents[2] / ".env")
            store = store or (env.get("SHOPIFY_STORE_URL") or env.get("SHOPIFY_STORE") or "").strip()
            token = token or (env.get("SHOPIFY_ACCESS_TOKEN") or env.get("SHOPIFY_TOKEN") or "").strip()
            version = (env.get("SHOPIFY_API_VERSION") or version).strip()
        except Exception:
            pass
    store = store.replace("https://", "").replace("http://", "").rstrip("/")
    if not store or not token:
        raise ShopifyCatalogueError("Shopify store credentials are not configured")
    return store, token, version


def fetch_shopify_variant_prices(timeout: float = 20.0) -> dict[str, dict[str, Any]]:
    store, token, version = _credentials()
    query = """
    query {
      products(first: 100) {
        edges {
          node {
            title
            handle
            variants(first: 50) {
              edges {
                node {
                  title
                  sku
                  price
                  compareAtPrice
                  inventoryQuantity
                }
              }
            }
          }
        }
      }
    }
    """
    url = f"https://{store}/admin/api/{version}/graphql.json"
    try:
        response = httpx.post(
            url,
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
            json={"query": query},
            timeout=timeout,
        )
    except Exception as exc:
        raise ShopifyCatalogueError(f"Shopify connection failed: {type(exc).__name__}") from exc
    if response.status_code != 200:
        raise ShopifyCatalogueError(f"Shopify returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except Exception as exc:
        raise ShopifyCatalogueError("Shopify returned invalid JSON") from exc
    if payload.get("errors"):
        raise ShopifyCatalogueError("Shopify GraphQL returned errors")
    products = (payload.get("data") or {}).get("products", {}).get("edges", [])
    if not products:
        raise ShopifyCatalogueError("Shopify returned no products")

    result: dict[str, dict[str, Any]] = {}
    for edge in products:
        product = edge.get("node") or {}
        for variant_edge in (product.get("variants") or {}).get("edges", []):
            variant = variant_edge.get("node") or {}
            sku = str(variant.get("sku") or "").strip()
            if not sku:
                continue
            try:
                selling_price = Decimal(str(variant.get("price")))
                compare_at = variant.get("compareAtPrice")
                mrp = Decimal(str(compare_at)) if compare_at not in (None, "") else selling_price
            except (InvalidOperation, TypeError, ValueError):
                continue
            if selling_price <= 0 or mrp <= 0:
                continue
            result[sku] = {
                "sku": sku,
                "product_title": product.get("title") or "",
                "handle": product.get("handle") or "",
                "variant_title": variant.get("title") or "",
                "price": selling_price,
                "mrp": mrp,
                "inventory_quantity": variant.get("inventoryQuantity"),
            }
    if not result:
        raise ShopifyCatalogueError("Shopify returned no usable SKU prices")
    return result


def get_live_variant_price(sku: str, prices: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    catalogue = prices if prices is not None else fetch_shopify_variant_prices()
    item = catalogue.get(str(sku or "").strip())
    if not item:
        raise ShopifyCatalogueError(f"SKU not found in live Shopify catalogue: {sku}")
    return item
