"""shopify-hmac-20261207: _verify_shopify_hmac must accept Shopify's base64 HMAC-SHA256.

Loads only the function's source from app/api/endpoints.py (no app import, no DB,
no network), so it is safe to run on the production box.
"""
import ast, hashlib, hmac, os, pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "endpoints.py"
# Independent vector (computed with: printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$SECRET" -binary | base64)
BODY = b'{"id":820982911946154508,"email":"jon@example.com","financial_status":"paid"}'
SECRET = "hush-test-secret-not-real"
EXPECTED_B64 = "xzdjmuls6xnYGsUJ3TdTNzgQaw4pFlrcrmOd0SSBiGs="


def _load():
    tree = ast.parse(SRC.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_verify_shopify_hmac")
    ns = {"hmac": hmac, "hashlib": hashlib, "os": os}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SRC), "exec"), ns)
    return ns["_verify_shopify_hmac"]


def test_accepts_known_base64_vector(monkeypatch):
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    assert _load()(BODY, EXPECTED_B64) is True


def test_rejects_hex_digest(monkeypatch):
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    hexd = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
    assert _load()(BODY, hexd) is False


def test_rejects_tampered_body_and_wrong_secret(monkeypatch):
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    f = _load()
    assert f(BODY + b" ", EXPECTED_B64) is False
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", "other-secret")
    assert f(BODY, EXPECTED_B64) is False


def test_fails_closed_without_secret_or_signature(monkeypatch):
    monkeypatch.delenv("SHOPIFY_WEBHOOK_SECRET", raising=False)
    assert _load()(BODY, EXPECTED_B64) is False
    monkeypatch.setenv("SHOPIFY_WEBHOOK_SECRET", SECRET)
    assert _load()(BODY, "") is False
