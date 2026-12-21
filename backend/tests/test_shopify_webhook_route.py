from starlette.routing import Match

from app.api.endpoints import router


def test_shopify_webhook_route_captures_slash_delimited_topics():
    route = next(
        route for route in router.routes
        if getattr(route, "path", "") == "/webhooks/shopify/{topic:path}"
    )
    scope = {
        "type": "http",
        "path": "/webhooks/shopify/orders/create",
        "root_path": "",
        "method": "POST",
        "headers": [],
        "query_string": b"",
        "server": ("testserver", 80),
        "scheme": "http",
    }
    match, child_scope = route.matches(scope)
    assert match is Match.FULL
    assert child_scope["path_params"]["topic"] == "orders/create"
