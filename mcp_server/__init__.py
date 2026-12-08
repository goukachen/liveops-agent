"""Controlled read-only MCP Server package for the LiveOps Agent platform."""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from mcp_server.server import (  # noqa: E402
    DEFAULT_MCP_HOST,
    DEFAULT_MCP_PORT,
    SECURITY_VIOLATION_PREFIX,
    LiveOpsMcpRuntime,
    create_mcp_server,
)

__all__ = [
    "DEFAULT_MCP_HOST",
    "DEFAULT_MCP_PORT",
    "SECURITY_VIOLATION_PREFIX",
    "LiveOpsMcpRuntime",
    "create_mcp_server",
]
