"""Unified tool executor protocol and MCP client adapter for the LiveOps ReAct agent."""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime
import inspect
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

import anyio
import anyio.from_thread
import httpx
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client

try:
    from ai_demo.security_guardrails import mask_pii_data
except ImportError:
    from security_guardrails import mask_pii_data

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOOL_BACKEND = "local"
SUPPORTED_TOOL_BACKENDS: tuple[str, ...] = ("local", "mcp")
DEFAULT_MCP_TRANSPORT = "stdio"
SUPPORTED_MCP_TRANSPORTS: tuple[str, ...] = ("stdio", "streamable-http")
SECURITY_VIOLATION_PREFIX = "[SECURITY_VIOLATION]"
MAX_TOTAL_BYTES_BILLED = 100 * 1024 * 1024  # 100 MB cumulative cap per request
DEFAULT_REQUEST_DEADLINE_SECONDS = 45.0
DEFAULT_READ_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_INPUT_TOKENS = 80_000
_PORTAL_SHUTDOWN_TIMEOUT_SECONDS = 5.0


def resolve_max_input_tokens() -> int:
    """Resolve max cumulative input token budget from AGENT_MAX_INPUT_TOKENS or 80,000."""
    raw = os.environ.get("AGENT_MAX_INPUT_TOKENS", "").strip()
    if not raw:
        return DEFAULT_MAX_INPUT_TOKENS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_MAX_INPUT_TOKENS
    return parsed if parsed >= 1 else DEFAULT_MAX_INPUT_TOKENS


class SecurityViolationError(Exception):
    """Raised immediately when SQL or MCP tool execution violates security guardrails."""


@dataclass
class AgentBudget:
    """Per-request cumulative time, query count, error retry, and billing tracker."""

    started_at: float = field(default_factory=time.monotonic)
    bytes_billed_used: int = 0
    sql_queries_executed: int = 0
    sql_error_count: int = 0
    deadline_seconds: float = DEFAULT_REQUEST_DEADLINE_SECONDS
    input_tokens_used: int = 0
    output_tokens_used: int = 0
    max_input_tokens: int = field(default_factory=resolve_max_input_tokens)

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started_at

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, float(self.deadline_seconds) - self.elapsed_seconds)

    @property
    def remaining_bytes(self) -> int:
        return max(0, MAX_TOTAL_BYTES_BILLED - self.bytes_billed_used)


@runtime_checkable
class ToolExecutorProtocol(Protocol):
    """Protocol implemented by local and MCP tool dispatchers."""

    def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        """Execute a single named LiveOps tool and return a PII-masked string."""
        ...


def resolve_tool_backend(tool_backend: str | None = None) -> str:
    """Resolve and validate tool execution backend (arg -> TOOL_BACKEND env -> 'local')."""
    if tool_backend is not None and not isinstance(tool_backend, str):
        raise ValueError(
            f"Unsupported TOOL_BACKEND type: expected str or None, "
            f"got {type(tool_backend).__name__}."
        )
    raw_arg = (tool_backend or "").strip()
    raw_env = os.environ.get("TOOL_BACKEND", "").strip()
    candidate = (raw_arg or raw_env or DEFAULT_TOOL_BACKEND).lower()
    if candidate not in SUPPORTED_TOOL_BACKENDS:
        supported = ", ".join(SUPPORTED_TOOL_BACKENDS)
        raise ValueError(f"Unsupported TOOL_BACKEND '{candidate}'. Expected one of: {supported}.")
    return candidate


def _extract_tool_result(raw_result: Any) -> tuple[str, bool]:
    """Normalize a CallToolResult, dict, or string into (joined_text, is_error)."""
    if raw_result is None:
        return "", False
    if isinstance(raw_result, str):
        return raw_result, False

    if isinstance(raw_result, dict):
        is_error = bool(raw_result.get("isError", False))
        content = raw_result.get("content")
        if isinstance(content, list):
            parts = _collect_text_parts(content)
            if parts:
                return "\n".join(parts), is_error
        structured = raw_result.get("structuredContent")
        if structured is not None:
            return json.dumps(structured, ensure_ascii=False), is_error
        return json.dumps(raw_result, ensure_ascii=False), is_error

    is_error = bool(getattr(raw_result, "isError", False))
    content_items = getattr(raw_result, "content", None)
    parts = _collect_text_parts(content_items) if content_items else []
    if parts:
        return "\n".join(parts), is_error

    structured = getattr(raw_result, "structuredContent", None)
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False), is_error

    if is_error:
        return "Tool Error: MCP tool returned an empty error response.", True
    return "", False


def _collect_text_parts(items: Sequence[Any]) -> list[str]:
    """Extract text strings from MCP content blocks."""
    parts: list[str] = []
    for item in items:
        if isinstance(item, str):
            parts.append(item)
            continue
        text_attr = getattr(item, "text", None)
        if text_attr is not None:
            parts.append(str(text_attr))
            continue
        if isinstance(item, dict) and item.get("text") is not None:
            parts.append(str(item["text"]))
            continue
        if item is not None:
            parts.append(str(item))
    return parts


def _parse_json_dict(text: str) -> dict[str, Any] | None:
    """Parse JSON object text if valid; otherwise return None."""
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_security_violation_reason(raw_text: str, *, is_error: bool) -> str | None:
    """Detect security violation signals from MCP tool responses and extract reason."""
    stripped = raw_text.strip()
    if not stripped:
        return None

    if stripped.startswith(SECURITY_VIOLATION_PREFIX):
        suffix = stripped[len(SECURITY_VIOLATION_PREFIX) :].strip()
        payload = _parse_json_dict(suffix)
        if payload is not None and payload.get("message"):
            return str(payload["message"])
        return suffix or stripped

    payload = _parse_json_dict(stripped)
    if payload is not None:
        error_code = str(payload.get("error_code") or "").strip().upper()
        error_type = str(payload.get("error") or "").strip().lower()
        if error_code == "SECURITY_VIOLATION" or error_type == "security_violation":
            return str(payload.get("message") or stripped)

    if is_error and SECURITY_VIOLATION_PREFIX in stripped:
        return stripped

    return None


def _build_http_auth_headers(server_url: str) -> dict[str, str]:
    """Build Bearer or Cloud Run OIDC Authorization headers for streamable-http MCP."""
    auth_token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if auth_token:
        return {"Authorization": f"Bearer {auth_token}"}

    parsed = urlparse(server_url or "")
    scheme = (parsed.scheme or "").strip().lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme == "https" and host.endswith(".run.app") and parsed.netloc:
        audience = f"{scheme}://{parsed.netloc}"
        try:
            import google.auth.transport.requests as google_auth_requests
            import google.oauth2.id_token as google_id_token

            token = google_id_token.fetch_id_token(
                google_auth_requests.Request(),
                audience=audience,
            )
            if isinstance(token, str) and token.strip():
                return {"Authorization": f"Bearer {token.strip()}"}
            print(
                f"[MCP Auth Warning] Empty Cloud Run ID token for {audience}; "
                "continuing without Authorization header.",
                file=sys.stderr,
            )
        except Exception as exc:
            print(
                f"[MCP Auth Warning] Failed to fetch Cloud Run ID token for {audience}: {exc}; "
                "continuing without Authorization header.",
                file=sys.stderr,
            )

    return {}


def _collect_leaf_exceptions(exc: BaseException) -> list[BaseException]:
    """Recursively flatten nested BaseExceptionGroup instances into leaf exceptions."""
    if isinstance(exc, BaseExceptionGroup):
        leaves: list[BaseException] = []
        for sub_exc in exc.exceptions:
            leaves.extend(_collect_leaf_exceptions(sub_exc))
        return leaves
    return [exc]


def _format_masked_exception_leaf(leaf: BaseException) -> str:
    """Format a leaf exception as '<Type>: <PII-masked message>' for safe error surfacing."""
    raw_msg = str(leaf).strip()
    masked_msg, _ = mask_pii_data(raw_msg) if raw_msg else ("", 0)
    exc_name = type(leaf).__name__
    return f"{exc_name}: {masked_msg}" if masked_msg else exc_name


def _unwrap_exception_group(exc: BaseException) -> BaseException:
    """Unwrap nested BaseExceptionGroup into a SecurityViolationError or clear RuntimeError."""
    if not isinstance(exc, BaseExceptionGroup):
        return exc

    leaves = _collect_leaf_exceptions(exc)
    for leaf in leaves:
        if isinstance(leaf, SecurityViolationError):
            return leaf

    for leaf in leaves:
        if isinstance(leaf, (KeyboardInterrupt, SystemExit)):
            return leaf

    if not leaves:
        raw_msg = str(exc).strip()
        masked_msg, _ = mask_pii_data(raw_msg) if raw_msg else ("", 0)
        exc_name = type(exc).__name__
        detail = f"{exc_name}: {masked_msg}" if masked_msg else exc_name
        return RuntimeError(f"MCP transport error: {detail}")

    if len(leaves) == 1:
        return RuntimeError(f"MCP transport error: {_format_masked_exception_leaf(leaves[0])}")

    summaries = "; ".join(_format_masked_exception_leaf(leaf) for leaf in leaves)
    return RuntimeError(f"MCP transport errors ({len(leaves)}): {summaries}")


def _run_awaitable_sync(awaitable: Any) -> Any:
    """Execute an awaitable synchronously even if the caller thread already has a loop."""

    async def _await_value() -> Any:
        return await awaitable

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await_value())

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, _await_value()).result()


class McpToolAdapter:
    """Session-reusing MCP tool adapter implementing ToolExecutorProtocol."""

    def __init__(
        self,
        server_url: str | None = None,
        transport: str | None = None,
        *,
        game_id: str | None = None,
        project_id: str | None = None,
        bq_location: str | None = None,
        budget: AgentBudget | None = None,
        session: Any | None = None,
        session_context_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
        call_tool_fn: Callable[[str, dict[str, Any]], Any] | None = None,
        command: str | None = None,
        args: Sequence[str] | None = None,
        cwd: str | Path | None = None,
        read_timeout_seconds: float | None = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if transport is not None and not isinstance(transport, str):
            raise ValueError(
                f"Unsupported MCP_TRANSPORT type: expected str or None, "
                f"got {type(transport).__name__}."
            )
        if server_url is not None and not isinstance(server_url, str):
            raise ValueError(
                f"Unsupported MCP_SERVER_URL type: expected str or None, "
                f"got {type(server_url).__name__}."
            )

        resolved_url = (server_url or "").strip() or os.environ.get("MCP_SERVER_URL", "").strip()
        raw_transport = (transport or "").strip().lower() or (
            os.environ.get("MCP_TRANSPORT", "").strip().lower()
        )
        if raw_transport:
            if raw_transport not in SUPPORTED_MCP_TRANSPORTS:
                supported = ", ".join(SUPPORTED_MCP_TRANSPORTS)
                raise ValueError(
                    f"Unsupported MCP_TRANSPORT '{raw_transport}'. Expected one of: {supported}."
                )
            active_transport = raw_transport
        else:
            active_transport = "streamable-http" if resolved_url else DEFAULT_MCP_TRANSPORT

        uses_injected_transport = (
            session is not None or session_context_factory is not None or call_tool_fn is not None
        )
        if active_transport == "streamable-http" and not uses_injected_transport:
            if not resolved_url:
                raise ValueError(
                    "MCP_SERVER_URL (or server_url) is required when transport='streamable-http'."
                )
            parsed_url = urlparse(resolved_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise ValueError(
                    f"Invalid MCP_SERVER_URL {resolved_url!r}: expected http:// or https:// URL."
                )

        self.server_url = resolved_url
        self.transport = active_transport
        self.game_id = (game_id or "").strip() or None
        self.project_id = (project_id or "").strip() or None
        self.bq_location = (bq_location or "").strip() or None
        self.budget = budget if budget is not None else AgentBudget()
        self.command = command or sys.executable
        self.args: tuple[str, ...] = (
            tuple(args) if args is not None else ("-m", "mcp_server", "--transport", "stdio")
        )
        self.cwd: Path | None = Path(cwd) if cwd is not None else PROJECT_ROOT
        self.read_timeout_seconds = read_timeout_seconds

        self._injected_session = session
        self._session_context_factory = session_context_factory
        self._call_tool_fn = call_tool_fn
        try:
            self._injected_session_loop: asyncio.AbstractEventLoop | None = (
                asyncio.get_running_loop() if session is not None else None
            )
        except RuntimeError:
            self._injected_session_loop = None

        self._lock = threading.RLock()
        self._closed = False
        self._portal_cm: Any | None = None
        self._portal: anyio.from_thread.BlockingPortal | None = None
        self._stop_event: anyio.Event | None = None
        self._task_future: concurrent.futures.Future[Any] | None = None
        self._managed_session: Any | None = None

    def __enter__(self) -> McpToolAdapter:
        if self._closed:
            raise RuntimeError("McpToolAdapter has already been closed.")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _build_stdio_env(self) -> dict[str, str]:
        """Construct a minimal stdio environment forwarding only tenant/BigQuery context."""
        env = get_default_environment()
        resolved_game_id = self.game_id or os.environ.get("GAME_ID", "").strip()
        resolved_project_id = self.project_id or os.environ.get("GCP_PROJECT_ID", "").strip()
        resolved_location = self.bq_location or os.environ.get("BQ_LOCATION", "").strip()

        if resolved_game_id:
            env["GAME_ID"] = resolved_game_id
        if resolved_project_id:
            env["GCP_PROJECT_ID"] = resolved_project_id
        if resolved_location:
            env["BQ_LOCATION"] = resolved_location
        return env

    def _build_stdio_server_params(self) -> StdioServerParameters:
        """Build StdioServerParameters for launching `python -m mcp_server --transport stdio`."""
        return StdioServerParameters(
            command=self.command,
            args=list(self.args),
            cwd=str(self.cwd) if self.cwd is not None else None,
            env=self._build_stdio_env(),
        )

    def _ensure_portal_session(self) -> Any:
        """Lazily establish and cache a session inside a dedicated anyio BlockingPortal."""
        with self._lock:
            if self._closed:
                raise RuntimeError("McpToolAdapter has already been closed.")
            if self._managed_session is not None:
                return self._managed_session

            portal_cm = anyio.from_thread.start_blocking_portal()
            portal = portal_cm.__enter__()
            stop_event: anyio.Event | None = None
            task_future: concurrent.futures.Future[Any] | None = None
            state: dict[str, Any] = {}

            async def _init_events() -> tuple[anyio.Event, anyio.Event]:
                return anyio.Event(), anyio.Event()

            async def _session_runner(
                ready: anyio.Event,
                stop: anyio.Event,
                holder: dict[str, Any],
            ) -> None:
                try:
                    async with AsyncExitStack() as stack:
                        if self._session_context_factory is not None:
                            session = await stack.enter_async_context(
                                self._session_context_factory()
                            )
                        elif self.transport == "streamable-http":
                            auth_headers = _build_http_auth_headers(self.server_url)
                            if auth_headers:
                                http_timeout = httpx.Timeout(
                                    max(
                                        1.0,
                                        float(
                                            self.read_timeout_seconds
                                            or DEFAULT_READ_TIMEOUT_SECONDS
                                        ),
                                    ),
                                    read=300.0,
                                )
                                http_client = await stack.enter_async_context(
                                    httpx.AsyncClient(headers=auth_headers, timeout=http_timeout)
                                )
                                read_stream, write_stream, _ = await stack.enter_async_context(
                                    streamable_http_client(
                                        self.server_url,
                                        http_client=http_client,
                                    )
                                )
                            else:
                                read_stream, write_stream, _ = await stack.enter_async_context(
                                    streamable_http_client(self.server_url)
                                )
                            session = await stack.enter_async_context(
                                ClientSession(read_stream, write_stream)
                            )
                            await session.initialize()
                        else:
                            params = self._build_stdio_server_params()
                            read_stream, write_stream = await stack.enter_async_context(
                                stdio_client(params)
                            )
                            session = await stack.enter_async_context(
                                ClientSession(read_stream, write_stream)
                            )
                            await session.initialize()

                        holder["session"] = session
                        ready.set()
                        await stop.wait()
                except BaseException as exc:
                    holder["error"] = exc
                    ready.set()

            try:
                ready_event, stop_event = portal.call(_init_events)
                task_future = portal.start_task_soon(
                    _session_runner, ready_event, stop_event, state
                )
                portal.call(ready_event.wait)
                if "error" in state:
                    raise state["error"]
                session = state["session"]
            except BaseException as exc:
                if stop_event is not None:
                    try:
                        portal.call(stop_event.set)
                    except Exception:
                        pass
                if task_future is not None:
                    try:
                        task_future.result(timeout=_PORTAL_SHUTDOWN_TIMEOUT_SECONDS)
                    except Exception:
                        pass
                portal_cm.__exit__(None, None, None)
                if isinstance(exc, BaseExceptionGroup):
                    unwrapped = _unwrap_exception_group(exc)
                    raise unwrapped from exc
                raise

            self._portal_cm = portal_cm
            self._portal = portal
            self._stop_event = stop_event
            self._task_future = task_future
            self._managed_session = session
            return session

    def close(self) -> None:
        """Cleanly close any managed MCP session and stop the background portal."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            portal_cm = self._portal_cm
            portal = self._portal
            stop_event = self._stop_event
            task_future = self._task_future
            self._portal_cm = None
            self._portal = None
            self._stop_event = None
            self._task_future = None
            self._managed_session = None

        if portal is not None and stop_event is not None:
            try:
                portal.call(stop_event.set)
            except Exception:
                pass
        if task_future is not None:
            try:
                task_future.result(timeout=_PORTAL_SHUTDOWN_TIMEOUT_SECONDS)
            except Exception:
                pass
        if portal_cm is not None:
            portal_cm.__exit__(None, None, None)

    def _resolve_call_read_timeout(self) -> float | None:
        """Cap per-call MCP read timeout by budget.remaining_seconds (floor 1s)."""
        budget_remaining = getattr(self.budget, "remaining_seconds", None)
        if self.read_timeout_seconds is None and budget_remaining is None:
            return None
        if budget_remaining is None:
            return max(1.0, float(self.read_timeout_seconds))
        capped_remaining = max(1.0, float(budget_remaining))
        if self.read_timeout_seconds is None:
            return capped_remaining
        return max(1.0, min(float(self.read_timeout_seconds), capped_remaining))

    def _call_session(self, session: Any, name: str, arguments: dict[str, Any]) -> Any:
        """Invoke `session.call_tool` on the session's owning event loop or portal."""
        effective_timeout = self._resolve_call_read_timeout()
        call_kwargs: dict[str, Any] = {"arguments": arguments}
        if effective_timeout is not None:
            try:
                params = inspect.signature(session.call_tool).parameters
                if "read_timeout_seconds" in params:
                    call_kwargs["read_timeout_seconds"] = datetime.timedelta(
                        seconds=float(effective_timeout)
                    )
            except (TypeError, ValueError):
                pass

        async def _invoke_async() -> Any:
            res = session.call_tool(name, **call_kwargs)
            if inspect.isawaitable(res):
                return await res
            return res

        if self._portal is not None and session is self._managed_session:
            return self._portal.call(_invoke_async)

        # External injected session path.
        if getattr(anyio.from_thread.threadlocals, "current_async_backend", None) is not None:
            return anyio.from_thread.run(_invoke_async)

        if self._injected_session_loop is not None:
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is self._injected_session_loop:
                raise RuntimeError(
                    "Cannot call synchronous McpToolAdapter.dispatch() from the same event "
                    "loop thread owning the injected ClientSession; run in a worker thread "
                    "(anyio.to_thread.run_sync / asyncio.to_thread) or pass "
                    "session_context_factory."
                )
            timeout = float(effective_timeout) + 5.0 if effective_timeout is not None else None
            future = asyncio.run_coroutine_threadsafe(_invoke_async(), self._injected_session_loop)
            return future.result(timeout=timeout)

        raw = session.call_tool(name, **call_kwargs)
        if inspect.isawaitable(raw):
            return _run_awaitable_sync(raw)
        return raw

    def _invoke_raw(self, name: str, arguments: dict[str, Any]) -> Any:
        """Route tool execution to injected call_tool_fn, injected session, or managed portal."""
        if self._call_tool_fn is not None:
            raw = self._call_tool_fn(name, arguments)
            if inspect.isawaitable(raw):
                return _run_awaitable_sync(raw)
            return raw

        if self._injected_session is not None:
            return self._call_session(self._injected_session, name, arguments)

        session = self._ensure_portal_session()
        return self._call_session(session, name, arguments)

    def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        """Execute one named MCP tool, preserving security, PII, and billing semantics."""
        if self._closed:
            raise RuntimeError("McpToolAdapter has already been closed.")
        clean_name = str(name or "").strip()
        if not clean_name:
            return "Tool Error: Tool name cannot be empty."
        clean_args = dict(arguments or {})

        try:
            raw_result = self._invoke_raw(clean_name, clean_args)
        except BaseExceptionGroup as exc:
            unwrapped = _unwrap_exception_group(exc)
            raise unwrapped from exc
        raw_text, is_error = _extract_tool_result(raw_result)

        violation_reason = _extract_security_violation_reason(raw_text, is_error=is_error)
        if violation_reason is not None:
            masked_reason, _ = mask_pii_data(violation_reason)
            raise SecurityViolationError(masked_reason)

        masked_text, _ = mask_pii_data(raw_text)
        if is_error:
            if not masked_text.startswith(
                ("SQL Execution Error", "SQL Validation Error", "Budget Error", "Tool Error")
            ):
                return f"Tool Error: {masked_text}".strip()
            return masked_text

        if clean_name == "execute_readonly_bigquery":
            payload = _parse_json_dict(masked_text)
            if payload is not None:
                raw_billed = payload.get("bytes_billed")
                if (
                    isinstance(raw_billed, int)
                    and not isinstance(raw_billed, bool)
                    and raw_billed > 0
                ):
                    self.budget.bytes_billed_used += raw_billed
                    self.budget.sql_queries_executed += 1

        return masked_text


__all__ = [
    "DEFAULT_MCP_TRANSPORT",
    "DEFAULT_READ_TIMEOUT_SECONDS",
    "DEFAULT_REQUEST_DEADLINE_SECONDS",
    "DEFAULT_TOOL_BACKEND",
    "MAX_TOTAL_BYTES_BILLED",
    "SECURITY_VIOLATION_PREFIX",
    "SUPPORTED_MCP_TRANSPORTS",
    "SUPPORTED_TOOL_BACKENDS",
    "AgentBudget",
    "McpToolAdapter",
    "SecurityViolationError",
    "ToolExecutorProtocol",
    "_build_http_auth_headers",
    "_unwrap_exception_group",
    "resolve_tool_backend",
]
