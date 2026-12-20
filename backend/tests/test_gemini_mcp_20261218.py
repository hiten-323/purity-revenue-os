"""Tests for Gemini Web StreamableHTTP MCP server, OAuth 2.1 PKCE, and write controls."""
from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient


def _parse_mcp_payload(resp) -> dict:
    ct = (resp.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        return resp.json()
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            if raw:
                return json.loads(raw)
    raise AssertionError(f"Unparseable MCP response ({ct}): {resp.text[:400]}")


def test_mcp_auth_and_oauth_pkce_and_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_MCP_TOKEN", "gmcp_test_secret_123456")
    monkeypatch.setenv("GEMINI_MCP_OAUTH_STATE_FILE", str(tmp_path / "oauth_state.json"))
    monkeypatch.setenv("GEMINI_MCP_PUBLIC_URL", "https://api.p3online.in/mcp")
    monkeypatch.setenv("GEMINI_MCP_ISSUER_URL", "https://api.p3online.in")

    from app.services import gemini_mcp_server
    monkeypatch.setattr(gemini_mcp_server._STATE.provider.store, "path", tmp_path / "oauth_state.json")

    from app.services.gemini_mcp_server import create_standalone_mcp_app
    mcp_app = create_standalone_mcp_app()

    with TestClient(mcp_app) as client:
        # 1. Unauthenticated /mcp must fail closed with 401 + WWW-Authenticate
        unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert unauth.status_code == 401
        assert "Bearer" in unauth.headers.get("www-authenticate", "")

        # 2. CORS preflight OPTIONS returns 204
        opt = client.options("/mcp")
        assert opt.status_code == 204

        # 3. Metadata discovery endpoints return 200
        prm = client.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        assert prm.json()["resource"] == "https://api.p3online.in/mcp"

        asm = client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        assert asm.json()["authorization_endpoint"].endswith("/authorize")

        # 4. Full OAuth 2.1 dynamic client registration + PKCE flow
        reg = client.post("/register", json={
            "client_name": "Gemini Test",
            "redirect_uris": ["https://vertexaisearch.cloud.google.com/oauth-redirect"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        })
        assert reg.status_code == 201
        cid = reg.json()["client_id"]

        verifier = "test_pkce_verifier_string_with_sufficient_entropy_1234567890"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

        auth_resp = client.get("/authorize", params={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://vertexaisearch.cloud.google.com/oauth-redirect",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz123",
        }, follow_redirects=False)
        assert auth_resp.status_code == 302
        consent_url = auth_resp.headers["location"]
        chal_id = parse_qs(urlparse(consent_url).query)["challenge"][0]

        # Wrong passphrase must return 403
        bad = client.post("/mcp-oauth/consent", data={"challenge": chal_id, "passphrase": "wrong"}, follow_redirects=False)
        assert bad.status_code == 403

        # Valid passphrase redirects with authorization code
        good = client.post("/mcp-oauth/consent", data={"challenge": chal_id, "passphrase": "gmcp_test_secret_123456"}, follow_redirects=False)
        assert good.status_code == 302
        cb = urlparse(good.headers["location"])
        code = parse_qs(cb.query)["code"][0]
        assert parse_qs(cb.query)["state"][0] == "xyz123"

        tok = client.post("/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": cid,
            "redirect_uri": "https://vertexaisearch.cloud.google.com/oauth-redirect",
            "code_verifier": verifier,
        })
        assert tok.status_code == 200
        oauth_access = tok.json()["access_token"]

        # 5. Initialize & invoke MCP tools using OAuth token
        hdrs = {
            "Authorization": f"Bearer {oauth_access}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        init_r = client.post("/mcp", headers=hdrs, json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        })
        assert init_r.status_code == 200, init_r.text
        sid = init_r.headers.get("mcp-session-id")
        assert sid
        hdrs["Mcp-Session-Id"] = sid

        inited = client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert inited.status_code in (200, 202, 204)

        tools_r = client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools_r.status_code == 200
        tools = {t["name"] for t in _parse_mcp_payload(tools_r)["result"]["tools"]}
        assert {"run_terminal", "read_file", "write_file", "edit_file", "sql_query", "first_100_scoreboard"} <= tools

        # 6. Tool execution via OAuth session (write_file, edit_file, run_terminal, security refusal)
        target = tmp_path / "mcp_scratch.txt"
        direct_hdrs = hdrs
        w_res = client.post("/mcp", headers=direct_hdrs, json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "write_file", "arguments": {"path": str(target), "content": "hello v1\n"}},
        })
        assert w_res.status_code == 200
        assert target.read_text() == "hello v1\n"

        e_res = client.post("/mcp", headers=direct_hdrs, json={
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "edit_file", "arguments": {"path": str(target), "old_text": "v1", "new_text": "v2"}},
        })
        assert e_res.status_code == 200
        assert target.read_text() == "hello v2\n"
        assert list(tmp_path.glob("mcp_scratch.txt.bak_mcp_*"))

        term_res = client.post("/mcp", headers=direct_hdrs, json={
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "run_terminal", "arguments": {"command": "echo MCP_OK"}},
        })
        assert "MCP_OK" in json.dumps(_parse_mcp_payload(term_res))

        bad_term = client.post("/mcp", headers=direct_hdrs, json={
            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
            "params": {"name": "run_terminal", "arguments": {"command": "rm -rf /"}},
        })
        assert "Refused" in json.dumps(_parse_mcp_payload(bad_term))

        # 7. Separate direct X-Mcp-Token / Bearer session works independently
        d_hdrs = {
            "X-Mcp-Token": "gmcp_test_secret_123456",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        d_init = client.post("/mcp", headers=d_hdrs, json={
            "jsonrpc": "2.0", "id": 10, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "direct", "version": "1.0"}},
        })
        assert d_init.status_code == 200
        d_hdrs["Mcp-Session-Id"] = d_init.headers["mcp-session-id"]
        assert client.post("/mcp", headers=d_hdrs, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code in (200, 202, 204)
        rf = client.post("/mcp", headers=d_hdrs, json={
            "jsonrpc": "2.0", "id": 11, "method": "tools/call",
            "params": {"name": "read_file", "arguments": {"path": str(target), "start_line": 1, "end_line": 10}},
        })
        assert rf.status_code == 200
        assert "hello v2" in json.dumps(_parse_mcp_payload(rf))
