"""CLI entry point for launching the LiveOps Agent MCP Server."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from mcp_server.server import (  # noqa: E402
    DEFAULT_MCP_HOST,
    DEFAULT_MCP_PORT,
    create_mcp_server,
)

SUPPORTED_TRANSPORTS: tuple[str, ...] = ("stdio", "streamable-http")


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for the LiveOps MCP server."""
    parser = argparse.ArgumentParser(
        prog="python -m mcp_server",
        description="Run the controlled read-only LiveOps Agent MCP server.",
    )
    parser.add_argument(
        "--transport",
        choices=SUPPORTED_TRANSPORTS,
        default="stdio",
        help="MCP transport mode ('stdio' or 'streamable-http'; default: stdio).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_MCP_HOST,
        help=f"Bind host for streamable-http transport (default: {DEFAULT_MCP_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_MCP_PORT,
        help=f"Bind port for streamable-http transport (default: {DEFAULT_MCP_PORT}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, initialize the MCP server from env vars, and serve."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    game_id = os.environ.get("GAME_ID", "").strip() or None
    project_id = os.environ.get("GCP_PROJECT_ID", "").strip() or None
    bq_location = os.environ.get("BQ_LOCATION", "").strip() or None

    try:
        server = create_mcp_server(
            game_id=game_id,
            project_id=project_id,
            bq_location=bq_location,
            host=args.host,
            port=args.port,
        )
        server.run(transport=args.transport)
    except Exception as exc:
        print(f"Error starting LiveOps MCP server: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
