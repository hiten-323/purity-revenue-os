"""StreamableHTTP MCP server for gemini.google.com with full VPS access & write controls."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.routes import build_resource_metadata_url, create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import Response
from starlette.routing import Route

from app.services.gemini_mcp_auth import (
    PurityMcpTokenVerifier,
    PurityOAuthProvider,
    SCOPES,
    create_consent_routes,
    public_issuer_url,
    public_mcp_url,
)

REPO_ROOT = "/opt/purity-revenue-os/purity-revenue-os"
DB_PATH = "/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db"
AUDIT_LOG_PATH = Path("/opt/purity-revenue-os/logs/gemini_mcp_audit.jsonl")
SQL_WRITE_BACKUP_DIR = Path("/opt/purity-revenue-os/backups/gemini_mcp_sql")
MAX_OUTPUT_CHARS = 32000

_CATASTROPHIC_PATTERNS = [
    re.compile(r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/+(?:\s|$|\*)"),
    re.compile(r"rm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/+(?:\s|$|\*)"),
    re.compile(r"\bmkfs(?:\.[a-z0-9]+)?\b"),
    re.compile(r":\(\)\s*\{\s*:\|:\s*&\s*\};:"),
    re.compile(r"\bdd\s+if=.*\bof=/dev/(?:sd|vd|nvme)"),
]


def _audit(tool: str, args_summary: dict[str, Any], ok: bool, duration_ms: int, detail: str = "") -> None:
    try:
        AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "tool": tool,
            "args": args_summary,
            "ok": ok,
            "duration_ms": duration_ms,
            "detail": detail[:300],
        }
        with AUDIT_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def _backup_file(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bak = path.with_name(f"{path.name}.bak_mcp_{stamp}")
    shutil.copy2(path, bak)
    return str(bak)


def _build_mcp_instance() -> MCPServer:
    mcp = MCPServer(
        name="Purity Revenue OS VPS",
        instructions=(
            "Full-access VPS and Purity Revenue OS operator MCP server. "
            "Use run_terminal, read_file, write_file, edit_file, sql_query, and service controls carefully; "
            "file edits and DB writes automatically create backups and audit entries. "
            "Never publish secrets or customer data to public repositories."
        ),
    )

    @mcp.tool()
    async def run_terminal(
        command: str,
        cwd: str = REPO_ROOT,
        timeout_seconds: int = 60,
    ) -> dict[str, Any]:
        """Run a shell command on the Ubuntu VPS and return exit_code, stdout, and stderr."""
        t0 = time.monotonic()
        cmd = (command or "").strip()
        if not cmd:
            return {"ok": False, "error": "command is required"}
        for rx in _CATASTROPHIC_PATTERNS:
            if rx.search(cmd):
                _audit("run_terminal", {"command": cmd[:120]}, False, 0, "blocked catastrophic pattern")
                return {"ok": False, "error": "Refused potentially catastrophic root/disk command"}
        timeout = max(1, min(int(timeout_seconds or 60), 180))
        work_dir = cwd if os.path.isdir(cwd) else REPO_ROOT
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=work_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        timed_out = False
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            out_b, err_b = await proc.communicate()
        dt = int((time.monotonic() - t0) * 1000)
        stdout = _clip(out_b.decode("utf-8", errors="replace"))
        stderr = _clip(err_b.decode("utf-8", errors="replace"))
        ok = (proc.returncode == 0) and not timed_out
        _audit("run_terminal", {"command": cmd[:200], "cwd": work_dir}, ok, dt, f"rc={proc.returncode}")
        return {
            "ok": ok,
            "exit_code": proc.returncode,
            "timed_out": timed_out,
            "cwd": work_dir,
            "stdout": stdout,
            "stderr": stderr,
        }

    @mcp.tool()
    def read_file(path: str, start_line: int = 1, end_line: int = 300) -> dict[str, Any]:
        """Read a file on the VPS by line range (1-indexed, inclusive)."""
        t0 = time.monotonic()
        p = Path(path)
        if not p.exists() or not p.is_file():
            _audit("read_file", {"path": path}, False, 0, "not found")
            return {"ok": False, "error": f"File not found: {path}"}
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(lines), max(s, int(end_line or s + 299)))
        numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(s, e + 1))
        dt = int((time.monotonic() - t0) * 1000)
        _audit("read_file", {"path": path, "start_line": s, "end_line": e}, True, dt)
        return {
            "ok": True,
            "path": str(p),
            "total_lines": len(lines),
            "start_line": s,
            "end_line": e,
            "content": _clip(numbered),
        }

    @mcp.tool()
    def write_file(
        path: str,
        content: str,
        create_dirs: bool = True,
        backup: bool = True,
    ) -> dict[str, Any]:
        """Create or overwrite a file on the VPS (creates a .bak_mcp_* backup if overwriting)."""
        t0 = time.monotonic()
        p = Path(path)
        if create_dirs:
            p.parent.mkdir(parents=True, exist_ok=True)
        bak = _backup_file(p) if backup else None
        p.write_text(content, encoding="utf-8")
        dt = int((time.monotonic() - t0) * 1000)
        _audit("write_file", {"path": path, "bytes": len(content), "backup": bak}, True, dt)
        return {"ok": True, "path": str(p), "bytes_written": len(content.encode("utf-8")), "backup_path": bak}

    @mcp.tool()
    def edit_file(
        path: str,
        old_text: str,
        new_text: str,
        replace_all: bool = False,
        backup: bool = True,
    ) -> dict[str, Any]:
        """Replace exact text inside an existing VPS file (creates .bak_mcp_* backup first)."""
        t0 = time.monotonic()
        p = Path(path)
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": f"File not found: {path}"}
        src = p.read_text(encoding="utf-8", errors="replace")
        count = src.count(old_text)
        if count == 0:
            _audit("edit_file", {"path": path}, False, 0, "old_text not found")
            return {"ok": False, "error": "old_text not found in file"}
        if count > 1 and not replace_all:
            return {"ok": False, "error": f"old_text matched {count} times; pass replace_all=True or widen context"}
        bak = _backup_file(p) if backup else None
        updated = src.replace(old_text, new_text) if replace_all else src.replace(old_text, new_text, 1)
        p.write_text(updated, encoding="utf-8")
        dt = int((time.monotonic() - t0) * 1000)
        _audit("edit_file", {"path": path, "replacements": count if replace_all else 1, "backup": bak}, True, dt)
        return {"ok": True, "path": str(p), "replacements": count if replace_all else 1, "backup_path": bak}

    @mcp.tool()
    def list_directory(path: str = REPO_ROOT, max_depth: int = 2) -> dict[str, Any]:
        """List files and folders under a VPS path."""
        root = Path(path)
        if not root.exists():
            return {"ok": False, "error": f"Path not found: {path}"}
        depth_cap = max(1, min(int(max_depth or 2), 4))
        items: list[dict[str, Any]] = []
        base_parts = len(root.resolve().parts)
        for cur, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in (".git", ".venv", "__pycache__", "node_modules"))
            cur_path = Path(cur)
            rel_depth = len(cur_path.resolve().parts) - base_parts
            if rel_depth >= depth_cap:
                dirs[:] = []
            for d in dirs:
                items.append({"path": str(cur_path / d), "type": "dir"})
            for fn in sorted(files):
                fp = cur_path / fn
                try:
                    sz = fp.stat().st_size
                except OSError:
                    sz = 0
                items.append({"path": str(fp), "type": "file", "size": sz})
            if len(items) >= 400:
                break
        _audit("list_directory", {"path": path, "count": len(items)}, True, 0)
        return {"ok": True, "root": str(root), "count": len(items), "items": items[:400]}

    @mcp.tool()
    def search_code(
        pattern: str,
        path: str = f"{REPO_ROOT}/backend",
        max_results: int = 80,
    ) -> dict[str, Any]:
        """Search files/code on the VPS with grep -rn."""
        t0 = time.monotonic()
        cap = max(1, min(int(max_results or 80), 200))
        res = subprocess.run(
            [
                "grep", "-rn",
                "--exclude-dir=.venv", "--exclude-dir=__pycache__", "--exclude-dir=.git",
                "--exclude-dir=node_modules", "--exclude-dir=.pytest_cache",
                "--exclude-dir=logs", "--exclude-dir=data", "--exclude-dir=data_export",
                "--exclude-dir=reports", "--exclude-dir=recordings", "--exclude-dir=backups",
                "--exclude=*.bak*", "--exclude=*.log",
                pattern, path,
            ],
            capture_output=True,
            text=True,
        )
        lines = res.stdout.splitlines()[:cap]
        dt = int((time.monotonic() - t0) * 1000)
        _audit("search_code", {"pattern": pattern[:80], "path": path, "hits": len(lines)}, True, dt)
        return {"ok": True, "hits": len(lines), "matches": lines}

    @mcp.tool()
    def sql_query(
        query: str,
        read_only: bool = True,
        backup_before_write: bool = True,
    ) -> dict[str, Any]:
        """Execute SQL against purity_beans.db. Set read_only=False for INSERT/UPDATE/DELETE."""
        t0 = time.monotonic()
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "query is required"}
        if read_only:
            con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                rows = [dict(r) for r in con.execute(q).fetchmany(500)]
            except Exception as exc:
                dt = int((time.monotonic() - t0) * 1000)
                _audit("sql_query", {"read_only": True, "query": q[:160]}, False, dt, f"{exc.__class__.__name__}: {exc}")
                return {"ok": False, "read_only": True, "error": f"{exc.__class__.__name__}: {exc}"}
            finally:
                con.close()
            dt = int((time.monotonic() - t0) * 1000)
            _audit("sql_query", {"read_only": True, "query": q[:160]}, True, dt)
            return {"ok": True, "read_only": True, "row_count": len(rows), "rows": rows}

        bak_path = None
        if backup_before_write:
            SQL_WRITE_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            bak_path = str(SQL_WRITE_BACKUP_DIR / f"purity_beans_{stamp}.db.bak")
            src = sqlite3.connect(DB_PATH)
            dst = sqlite3.connect(bak_path)
            src.backup(dst)
            dst.close()
            src.close()

        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            cur = con.execute(q)
            rows = [dict(r) for r in cur.fetchmany(200)] if cur.description else []
            affected = cur.rowcount
            con.commit()
        except Exception as exc:
            con.rollback()
            dt = int((time.monotonic() - t0) * 1000)
            _audit("sql_query", {"read_only": False, "query": q[:160], "backup": bak_path}, False, dt, f"{exc.__class__.__name__}: {exc}")
            return {"ok": False, "read_only": False, "error": f"{exc.__class__.__name__}: {exc}", "backup_path": bak_path}
        finally:
            con.close()
        dt = int((time.monotonic() - t0) * 1000)
        _audit("sql_query", {"read_only": False, "query": q[:160], "affected": affected, "backup": bak_path}, True, dt)
        return {"ok": True, "read_only": False, "affected_rows": affected, "rows": rows, "backup_path": bak_path}

    @mcp.tool()
    def service_status_and_logs(service: str = "all", log_lines: int = 60) -> dict[str, Any]:
        """Inspect PM2 processes and recent worker/API logs."""
        j = subprocess.run(["pm2", "jlist"], capture_output=True, text=True)
        procs = []
        if j.returncode == 0 and j.stdout.strip():
            for p in json.loads(j.stdout):
                env = p.get("pm2_env") or {}
                if service != "all" and p.get("name") != service:
                    continue
                procs.append({
                    "name": p.get("name"),
                    "pid": p.get("pid"),
                    "status": env.get("status"),
                    "restarts": env.get("restart_time"),
                })
        n = max(10, min(int(log_lines or 60), 200))
        target_logs = ["purity-worker", "purity-api"] if service == "all" else [service]
        logs: dict[str, str] = {}
        for name in target_logs:
            for kind in ("out", "error"):
                lp = Path(f"/root/.pm2/logs/{name}-{kind}.log")
                if lp.exists():
                    tail_lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
                    logs[f"{name}-{kind}"] = "\n".join(tail_lines)
        _audit("service_status_and_logs", {"service": service}, True, 0)
        return {"ok": True, "processes": procs, "logs": logs}

    @mcp.tool()
    async def restart_service(target: str = "api") -> dict[str, Any]:
        """Safely restart a PM2 service using safe_restart.sh (checks live calls first)."""
        allowed = {"api", "worker", "beans", "all"}
        if target not in allowed:
            return {"ok": False, "error": f"target must be one of {sorted(allowed)}"}
        return await run_terminal(f"{REPO_ROOT}/safe_restart.sh {target}", cwd=REPO_ROOT, timeout_seconds=60)

    @mcp.tool()
    def first_100_scoreboard() -> dict[str, Any]:
        """Return live First 100 B2B Customers scoreboard, concentric circles, and email pipeline."""
        from app.database.database import SessionLocal
        from app.services import first_100_customers as f100
        db = SessionLocal()
        try:
            res = f100.scoreboard(db)
            _audit("first_100_scoreboard", {}, True, 0)
            return res
        finally:
            db.close()

    @mcp.tool()
    def first_100_daily_sprint(limit_calls: int = 20, limit_emails: int = 20) -> dict[str, Any]:
        """Return today's ranked Circle 1-3 warm close list and Circle 4 email sprint."""
        from app.database.database import SessionLocal
        from app.services import first_100_customers as f100
        db = SessionLocal()
        try:
            res = f100.daily_sprint(db, limit_calls=limit_calls, limit_emails=limit_emails)
            _audit("first_100_daily_sprint", {"limit_calls": limit_calls, "limit_emails": limit_emails}, True, 0)
            return res
        finally:
            db.close()

    @mcp.tool()
    def first_100_objections() -> dict[str, Any]:
        """Return real call objection breakdown and wording_gate-verified Hinglish/English rebuttals."""
        from app.database.database import SessionLocal
        from app.services import first_100_customers as f100
        db = SessionLocal()
        try:
            res = f100.objection_playbook(db)
            _audit("first_100_objections", {}, True, 0)
            return res
        finally:
            db.close()

    @mcp.tool()
    def first_100_stage_drafts(limit: int = 15, dry_run: bool = True) -> dict[str, Any]:
        """Stage compliant unapproved DRAFT emails for Circle 1/4 leads (dry_run=True by default)."""
        from app.database.database import SessionLocal
        from app.services import first_100_customers as f100
        db = SessionLocal()
        try:
            res = f100.stage_compliant_drafts(db, limit=limit, dry_run=dry_run)
            _audit("first_100_stage_drafts", {"limit": limit, "dry_run": dry_run}, True, 0)
            return res
        finally:
            db.close()

    @mcp.tool()
    def search_recordings(
        company: str = "",
        city: str = "",
        outcome: str = "",
        query: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search call recordings & transcripts privately on the VPS without exposing public audio."""
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        clauses = ["1=1"]
        params: list[Any] = []
        if company:
            clauses.append("LOWER(l.company) LIKE ?")
            params.append(f"%{company.lower()}%")
        if city:
            clauses.append("LOWER(l.city) LIKE ?")
            params.append(f"%{city.lower()}%")
        if outcome:
            clauses.append("UPPER(COALESCE(c.outcome,'')) = ?")
            params.append(outcome.upper())
        if query:
            clauses.append("(LOWER(COALESCE(c.summary,'')) LIKE ? OR LOWER(COALESCE(c.transcript,'')) LIKE ?)")
            q = f"%{query.lower()}%"
            params.extend([q, q])
        cap = max(1, min(int(limit or 20), 100))
        params.append(cap)
        sql = f"""
            SELECT c.id call_id, c.lead_id, l.company, l.city, c.outcome, c.duration_seconds,
                   c.summary, substr(COALESCE(c.transcript,''), 1, 500) transcript_excerpt,
                   c.recording_url, c.created_at
            FROM call_results c
            LEFT JOIN b2b_leads l ON l.id = c.lead_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.id DESC
            LIMIT ?
        """
        try:
            rows = [dict(r) for r in con.execute(sql, params).fetchall()]
        finally:
            con.close()
        _audit("search_recordings", {"company": company, "outcome": outcome, "hits": len(rows)}, True, 0)
        return {"ok": True, "count": len(rows), "recordings": rows}

    return mcp


class _McpCorsAndHeaderMiddleware:
    """Handles CORS preflight for gemini.google.com and maps X-Mcp-Token -> Bearer if needed."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        headers = list(scope.get("headers") or [])
        hmap = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in headers}

        cors_headers = [
            (b"access-control-allow-origin", b"*"),
            (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
            (b"access-control-allow-headers", b"Authorization, Content-Type, Accept, X-Mcp-Token, X-Api-Key, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID"),
            (b"access-control-expose-headers", b"Mcp-Session-Id, WWW-Authenticate"),
        ]

        if method == "OPTIONS":
            resp = Response(status_code=204, headers={k.decode(): v.decode() for k, v in cors_headers})
            await resp(scope, receive, send)
            return

        if "authorization" not in hmap:
            alt = hmap.get("x-mcp-token") or hmap.get("x-api-key")
            if alt:
                headers.append((b"authorization", f"Bearer {alt.strip()}".encode("latin-1")))
                scope = dict(scope, headers=headers)

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                existing = list(message.get("headers") or [])
                seen = {k.lower() for k, _ in existing}
                for ck, cv in cors_headers:
                    if ck not in seen:
                        existing.append((ck, cv))
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, send_with_cors)


class _McpRuntimeState:
    def __init__(self) -> None:
        self.mcp_server: MCPServer = _build_mcp_instance()
        self.provider: PurityOAuthProvider = PurityOAuthProvider()
        self.verifier: PurityMcpTokenVerifier = PurityMcpTokenVerifier(self.provider.store)
        self.endpoint_asgi: Any = None
        self.session_ctx: Any = None

    def rebuild_streamable_endpoint(self) -> Any:
        auth_settings = AuthSettings(
            issuer_url=AnyHttpUrl(public_issuer_url()),
            resource_server_url=AnyHttpUrl(public_mcp_url()),
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=list(SCOPES),
                default_scopes=list(SCOPES),
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[],
        )
        starlette_mcp = self.mcp_server._lowlevel_server.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=False,
            json_response=False,
            session_idle_timeout=None,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            auth=auth_settings,
            token_verifier=self.verifier,
            auth_server_provider=self.provider,
        )
        # Extract the exact /mcp protected handler chain
        mcp_route = next(r for r in starlette_mcp.routes if getattr(r, "path", None) == "/mcp")
        protected = AuthenticationMiddleware(
            AuthContextMiddleware(mcp_route.endpoint),
            backend=BearerAuthBackend(self.verifier, resource_server_url=None),
        )
        self.endpoint_asgi = _McpCorsAndHeaderMiddleware(protected)
        return starlette_mcp


_STATE = _McpRuntimeState()


class _McpAsgiDispatcher:
    """ASGI class wrapper so Starlette Route dispatches raw (scope, receive, send)."""

    async def __call__(self, scope, receive, send):
        if _STATE.endpoint_asgi is None:
            _STATE.rebuild_streamable_endpoint()
        await _STATE.endpoint_asgi(scope, receive, send)


_mcp_asgi_dispatch = _McpAsgiDispatcher()


async def start_gemini_mcp() -> None:
    _STATE.rebuild_streamable_endpoint()
    sm = _STATE.mcp_server._lowlevel_server._session_manager
    _STATE.session_ctx = sm.run()
    await _STATE.session_ctx.__aenter__()


async def stop_gemini_mcp() -> None:
    if _STATE.session_ctx is not None:
        try:
            await _STATE.session_ctx.__aexit__(None, None, None)
        finally:
            _STATE.session_ctx = None


def mount_gemini_mcp(app) -> None:
    """Attach StreamableHTTP /mcp + OAuth 2.1 metadata/consent routes to FastAPI app."""
    if getattr(app.state, "gemini_mcp_mounted", False):
        return
    starlette_mcp = _STATE.rebuild_streamable_endpoint()
    existing_paths = {getattr(r, "path", None) for r in app.router.routes}

    for r in starlette_mcp.routes:
        rpath = getattr(r, "path", None)
        if rpath == "/mcp":
            continue
        if rpath not in existing_paths:
            app.router.routes.append(r)
            existing_paths.add(rpath)

    for cr in create_consent_routes(_STATE.provider):
        if cr.path not in existing_paths:
            app.router.routes.append(cr)
            existing_paths.add(cr.path)

    # Register /mcp directly on router (avoids FastAPI 307 trailing-slash redirect)
    app.router.routes.append(
        Route("/mcp", endpoint=_mcp_asgi_dispatch, methods=["GET", "POST", "DELETE", "OPTIONS"], include_in_schema=False)
    )
    app.state.gemini_mcp_mounted = True



def create_standalone_mcp_app():
    """Build an isolated Starlette ASGI app for purity-mcp (:8004) with lifespan."""
    from contextlib import asynccontextmanager
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route as SRoute

    starlette_mcp = _STATE.rebuild_streamable_endpoint()

    @asynccontextmanager
    async def lifespan(_app):
        await start_gemini_mcp()
        try:
            yield
        finally:
            await stop_gemini_mcp()

    async def mcp_health(_request):
        return JSONResponse({"status": "healthy", "service": "purity-mcp"})

    routes = [
        SRoute("/mcp-health", endpoint=mcp_health, methods=["GET"]),
        SRoute("/mcp", endpoint=_mcp_asgi_dispatch, methods=["GET", "POST", "DELETE", "OPTIONS"]),
        *create_consent_routes(_STATE.provider),
    ]
    seen = {getattr(r, "path", None) for r in routes}
    for r in starlette_mcp.routes:
        rp = getattr(r, "path", None)
        if rp and rp not in seen:
            routes.append(r)
            seen.add(rp)

    return Starlette(routes=routes, lifespan=lifespan)
