from types import SimpleNamespace

from app.services import daily_target_controller as controller


def test_daily_shopify_sales_uses_current_store_credentials_and_counts_only_paid_inr(monkeypatch):
    monkeypatch.setenv("SHOPIFY_STORE_URL", "55hd0v-ff.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("SHOPIFY_API_VERSION", "2026-10")
    captured = {}

    orders = [
        {"id": 1, "financial_status": "paid", "cancelled_at": None, "test": False,
         "currency": "INR", "total_price": "500.00"},
        {"id": 2, "financial_status": "pending", "cancelled_at": None, "test": False,
         "currency": "INR", "total_price": "800.00"},
        {"id": 3, "financial_status": "paid", "cancelled_at": "2026-12-06T00:00:00Z", "test": False,
         "currency": "INR", "total_price": "900.00"},
        {"id": 4, "financial_status": "paid", "cancelled_at": None, "test": True,
         "currency": "INR", "total_price": "1000.00"},
        {"id": 5, "financial_status": "paid", "cancelled_at": None, "test": False,
         "currency": "USD", "total_price": "25.00"},
    ]

    def fake_get(url, headers, params, timeout):
        captured.update({"url": url, "headers": headers, "params": params, "timeout": timeout})
        return SimpleNamespace(status_code=200, json=lambda: {"orders": orders})

    monkeypatch.setattr(controller.httpx, "get", fake_get)
    count, revenue, verified = controller.fetch_shopify_paid_orders_today()

    assert captured["url"].endswith("/admin/api/2026-10/orders.json")
    assert captured["headers"]["X-Shopify-Access-Token"] == "test-token"
    assert captured["params"]["limit"] == 250
    assert count == 1
    assert revenue == 500.0
    assert [row["id"] for row in verified] == [1]
