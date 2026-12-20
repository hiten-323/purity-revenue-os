"""OAuth 2.1 + Bearer authentication for the Gemini Custom MCP Server."""
from __future__ import annotations

import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    TokenVerifier,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

DEFAULT_STATE_PATH = "/opt/purity-revenue-os/gemini_mcp_oauth.json"
SCOPES = ["mcp:admin", "mcp:read", "mcp:write"]
ACCESS_TTL_SECONDS = 30 * 24 * 3600
REFRESH_TTL_SECONDS = 90 * 24 * 3600
AUTH_CODE_TTL_SECONDS = 600
CHALLENGE_TTL_SECONDS = 600


def configured_mcp_token() -> str:
    return (os.getenv("GEMINI_MCP_TOKEN") or "").strip()


def public_mcp_url() -> str:
    return (os.getenv("GEMINI_MCP_PUBLIC_URL") or "https://api.p3online.in/mcp").strip().rstrip("/")


def public_issuer_url() -> str:
    return (os.getenv("GEMINI_MCP_ISSUER_URL") or "https://api.p3online.in").strip().rstrip("/")


def oauth_state_path() -> Path:
    return Path((os.getenv("GEMINI_MCP_OAUTH_STATE_FILE") or DEFAULT_STATE_PATH).strip())


class _OAuthStore:
    """Thread-safe JSON-backed OAuth 2.1 store persisted outside the git repo."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _empty(self) -> dict[str, Any]:
        return {
            "clients": {},
            "challenges": {},
            "codes": {},
            "access_tokens": {},
            "refresh_tokens": {},
        }

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                base = self._empty()
                base.update({k: v for k, v in data.items() if isinstance(v, dict)})
                return base
        except Exception:
            pass
        return self._empty()

    def _save(self, data: dict[str, Any]) -> None:
        now = time.time()
        for bucket in ("challenges", "codes", "access_tokens", "refresh_tokens"):
            data[bucket] = {
                k: v for k, v in data.get(bucket, {}).items()
                if v.get("expires_at") is None or float(v["expires_at"]) > now - 60
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    def with_state(self, fn):
        with self._lock:
            data = self._load()
            result, dirty = fn(data)
            if dirty:
                self._save(data)
            return result


class PurityMcpTokenVerifier(TokenVerifier):
    """Accepts the dedicated GEMINI_MCP_TOKEN or persisted OAuth access tokens."""

    def __init__(self, store: _OAuthStore) -> None:
        self.store = store

    async def verify_token(self, token: str) -> AccessToken | None:
        raw = (token or "").strip()
        if not raw:
            return None
        static = configured_mcp_token()
        if static and hmac.compare_digest(raw, static):
            return AccessToken(
                token=raw,
                client_id="founder-direct-bearer",
                scopes=list(SCOPES),
                expires_at=int(time.time()) + 3600,
                resource=public_mcp_url(),
                subject="founder:hiten",
            )

        def _lookup(data: dict[str, Any]):
            rec = data["access_tokens"].get(raw)
            if not rec:
                return None, False
            if rec.get("expires_at") is not None and float(rec["expires_at"]) < time.time():
                data["access_tokens"].pop(raw, None)
                return None, True
            return AccessToken(**rec), False

        return self.store.with_state(_lookup)


class PurityOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """OAuth 2.1 + PKCE provider gating token issuance on GEMINI_MCP_TOKEN approval."""

    def __init__(self, store: _OAuthStore | None = None) -> None:
        self.store = store or _OAuthStore(oauth_state_path())

    def _static_client(self, client_id: str) -> OAuthClientInformationFull | None:
        cid = (os.getenv("GEMINI_MCP_OAUTH_CLIENT_ID") or "").strip()
        csec = (os.getenv("GEMINI_MCP_OAUTH_CLIENT_SECRET") or "").strip()
        if not cid or not hmac.compare_digest(client_id, cid):
            return None
        return OAuthClientInformationFull(
            client_id=cid,
            client_secret=csec or None,
            client_name="Gemini Connected App (Pre-registered)",
            redirect_uris=[
                AnyUrl("https://vertexaisearch.cloud.google.com/oauth-redirect"),
                AnyUrl("https://gemini.google.com/oauth/callback"),
                AnyUrl("https://gemini.google.com/customize/connectors"),
                AnyUrl("http://127.0.0.1:8000/callback"),
            ],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=" ".join(SCOPES),
            token_endpoint_auth_method="client_secret_post" if csec else "none",
        )

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        static = self._static_client(client_id)
        if static is not None:
            return static

        def _get(data: dict[str, Any]):
            rec = data["clients"].get(client_id)
            return (OAuthClientInformationFull.model_validate(rec) if rec else None), False

        return self.store.with_state(_get)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        def _reg(data: dict[str, Any]):
            data["clients"][client_info.client_id] = client_info.model_dump(mode="json")
            return None, True

        self.store.with_state(_reg)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        challenge_id = secrets.token_urlsafe(24)
        scopes = [s for s in (params.scopes or SCOPES) if s in SCOPES] or list(SCOPES)

        def _save_challenge(data: dict[str, Any]):
            data["challenges"][challenge_id] = {
                "client_id": client.client_id,
                "client_name": client.client_name or client.client_id,
                "state": params.state,
                "scopes": scopes,
                "code_challenge": params.code_challenge,
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                "resource": params.resource or public_mcp_url(),
                "expires_at": time.time() + CHALLENGE_TTL_SECONDS,
            }
            return None, True

        self.store.with_state(_save_challenge)
        return f"{public_issuer_url()}/mcp-oauth/consent?challenge={challenge_id}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        def _load(data: dict[str, Any]):
            rec = data["codes"].get(authorization_code)
            if not rec or rec.get("client_id") != client.client_id:
                return None, False
            if float(rec.get("expires_at", 0)) < time.time():
                data["codes"].pop(authorization_code, None)
                return None, True
            return AuthorizationCode.model_validate(rec), False

        return self.store.with_state(_load)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        def _consume(data: dict[str, Any]):
            rec = data["codes"].pop(authorization_code.code, None)
            if not rec:
                raise TokenError(error="invalid_grant", error_description="Authorization code already used or expired")
            now = int(time.time())
            acc = "gmcp_tok_" + secrets.token_urlsafe(32)
            ref = "gmcp_ref_" + secrets.token_urlsafe(32)
            resource = authorization_code.resource or public_mcp_url()
            scopes = authorization_code.scopes or list(SCOPES)
            subject = authorization_code.subject or "founder:hiten"
            data["access_tokens"][acc] = {
                "token": acc,
                "client_id": client.client_id,
                "scopes": scopes,
                "expires_at": now + ACCESS_TTL_SECONDS,
                "resource": resource,
                "subject": subject,
            }
            data["refresh_tokens"][ref] = {
                "token": ref,
                "client_id": client.client_id,
                "scopes": scopes,
                "expires_at": now + REFRESH_TTL_SECONDS,
                "resource": resource,
                "subject": subject,
                "linked_access_token": acc,
            }
            return OAuthToken(
                access_token=acc,
                token_type="Bearer",
                expires_in=ACCESS_TTL_SECONDS,
                scope=" ".join(scopes),
                refresh_token=ref,
            ), True

        return self.store.with_state(_consume)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        def _load(data: dict[str, Any]):
            rec = data["refresh_tokens"].get(refresh_token)
            if not rec or rec.get("client_id") != client.client_id:
                return None, False
            if rec.get("expires_at") is not None and float(rec["expires_at"]) < time.time():
                data["refresh_tokens"].pop(refresh_token, None)
                return None, True
            return RefreshToken(**{k: v for k, v in rec.items() if k != "linked_access_token"}), False

        return self.store.with_state(_load)

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        def _rotate(data: dict[str, Any]):
            old = data["refresh_tokens"].pop(refresh_token.token, None)
            if not old:
                raise TokenError(error="invalid_grant", error_description="Refresh token invalid or already rotated")
            old_acc = old.get("linked_access_token")
            if old_acc:
                data["access_tokens"].pop(old_acc, None)
            now = int(time.time())
            acc = "gmcp_tok_" + secrets.token_urlsafe(32)
            ref = "gmcp_ref_" + secrets.token_urlsafe(32)
            granted_scopes = [s for s in scopes if s in refresh_token.scopes] if scopes else list(refresh_token.scopes)
            resource = refresh_token.resource or public_mcp_url()
            subject = refresh_token.subject or "founder:hiten"
            data["access_tokens"][acc] = {
                "token": acc,
                "client_id": client.client_id,
                "scopes": granted_scopes,
                "expires_at": now + ACCESS_TTL_SECONDS,
                "resource": resource,
                "subject": subject,
            }
            data["refresh_tokens"][ref] = {
                "token": ref,
                "client_id": client.client_id,
                "scopes": granted_scopes,
                "expires_at": now + REFRESH_TTL_SECONDS,
                "resource": resource,
                "subject": subject,
                "linked_access_token": acc,
            }
            return OAuthToken(
                access_token=acc,
                token_type="Bearer",
                expires_in=ACCESS_TTL_SECONDS,
                scope=" ".join(granted_scopes),
                refresh_token=ref,
            ), True

        return self.store.with_state(_rotate)

    async def load_access_token(self, token: str) -> AccessToken | None:
        return await PurityMcpTokenVerifier(self.store).verify_token(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        def _revoke(data: dict[str, Any]):
            tok_str = token.token
            removed = False
            if tok_str in data["access_tokens"]:
                data["access_tokens"].pop(tok_str, None)
                for rk in [k for k, v in data["refresh_tokens"].items() if v.get("linked_access_token") == tok_str]:
                    data["refresh_tokens"].pop(rk, None)
                removed = True
            if tok_str in data["refresh_tokens"]:
                rec = data["refresh_tokens"].pop(tok_str, {})
                if rec.get("linked_access_token"):
                    data["access_tokens"].pop(rec["linked_access_token"], None)
                removed = True
            return None, removed

        self.store.with_state(_revoke)


def _consent_page(challenge_id: str, rec: dict[str, Any], error: str = "") -> str:
    err_html = f'<p style="color:#b91c1c;font-weight:600;">{html.escape(error)}</p>' if error else ""
    client_label = html.escape(str(rec.get("client_name") or rec.get("client_id") or "Gemini"))
    redirect_label = html.escape(str(rec.get("redirect_uri") or ""))
    scopes_label = html.escape(", ".join(rec.get("scopes") or SCOPES))
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Authorize Purity VPS MCP</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;display:flex;justify-content:center;padding:40px 16px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;max-width:460px;width:100%;padding:24px;box-shadow:0 4px 14px rgba(0,0,0,.06)}}
label{{display:block;font-weight:600;margin:14px 0 6px}}
input[type=password]{{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #cbd5e1;border-radius:8px;font-size:15px}}
button{{margin-top:16px;width:100%;padding:11px;border:0;border-radius:8px;background:#0f172a;color:#fff;font-weight:600;font-size:15px;cursor:pointer}}
.meta{{background:#f1f5f9;padding:10px 12px;border-radius:8px;font-size:13px;word-break:break-all}}
</style></head>
<body><div class="card">
<h2>Connect Gemini to Purity Revenue OS VPS</h2>
<div class="meta"><b>Client:</b> {client_label}<br><b>Callback:</b> {redirect_label}<br><b>Permissions:</b> {scopes_label}</div>
{err_html}
<form method="post" action="/mcp-oauth/consent">
<input type="hidden" name="challenge" value="{html.escape(challenge_id)}">
<label for="passphrase">Enter Server GEMINI_MCP_TOKEN</label>
<input id="passphrase" name="passphrase" type="password" required autocomplete="off" placeholder="gmcp_...">
<button type="submit">Approve Full VPS Access & Write Controls</button>
</form>
</div></body></html>"""


def create_consent_routes(provider: PurityOAuthProvider) -> list[Route]:
    async def consent_get(request: Request):
        cid = (request.query_params.get("challenge") or "").strip()

        def _get(data: dict[str, Any]):
            rec = data["challenges"].get(cid)
            if not rec or float(rec.get("expires_at", 0)) < time.time():
                return None, False
            return dict(rec), False

        rec = provider.store.with_state(_get)
        if not rec:
            return HTMLResponse("<h3>Authorization challenge expired or invalid. Please retry from Gemini.</h3>", status_code=400)
        return HTMLResponse(_consent_page(cid, rec))

    async def consent_post(request: Request):
        form = await request.form()
        cid = str(form.get("challenge") or "").strip()
        passphrase = str(form.get("passphrase") or "").strip()

        def _peek(data: dict[str, Any]):
            rec = data["challenges"].get(cid)
            if not rec or float(rec.get("expires_at", 0)) < time.time():
                return None, False
            return dict(rec), False

        rec = provider.store.with_state(_peek)
        if not rec:
            return HTMLResponse("<h3>Authorization challenge expired or invalid. Please retry from Gemini.</h3>", status_code=400)

        expected = configured_mcp_token()
        if not expected or not hmac.compare_digest(passphrase, expected):
            return HTMLResponse(_consent_page(cid, rec, "Invalid GEMINI_MCP_TOKEN passphrase."), status_code=403)

        code_str = secrets.token_urlsafe(32)

        def _issue(data: dict[str, Any]):
            challenge = data["challenges"].pop(cid, None)
            if not challenge:
                return None, False
            data["codes"][code_str] = {
                "code": code_str,
                "scopes": challenge["scopes"],
                "expires_at": time.time() + AUTH_CODE_TTL_SECONDS,
                "client_id": challenge["client_id"],
                "code_challenge": challenge["code_challenge"],
                "redirect_uri": challenge["redirect_uri"],
                "redirect_uri_provided_explicitly": challenge["redirect_uri_provided_explicitly"],
                "resource": challenge["resource"],
                "subject": "founder:hiten",
            }
            return challenge, True

        issued = provider.store.with_state(_issue)
        if not issued:
            return HTMLResponse("<h3>Challenge already consumed.</h3>", status_code=400)
        target = construct_redirect_uri(
            issued["redirect_uri"],
            code=code_str,
            state=issued.get("state"),
        )
        return RedirectResponse(url=target, status_code=302)

    async def consent_handler(request: Request):
        if request.method == "POST":
            return await consent_post(request)
        return await consent_get(request)

    return [Route("/mcp-oauth/consent", endpoint=consent_handler, methods=["GET", "POST"])]
