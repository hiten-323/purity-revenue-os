"""Dedicated Uvicorn entrypoint for Purity Gemini MCP server (port 8004)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pathlib import Path

_env_file = Path(__file__).parent / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8-sig").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _, _val = _line.partition("=")
            os.environ.setdefault(_key.strip(), _val.strip())

import uvicorn
from app.observability import setup_logging
from app.services.gemini_mcp_server import create_standalone_mcp_app

setup_logging("mcp")
app = create_standalone_mcp_app()

if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("MCP_PORT", "8004")),
        timeout_keep_alive=75,
        backlog=128,
        log_level="info",
    )
