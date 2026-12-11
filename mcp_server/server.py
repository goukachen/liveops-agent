"""Controlled read-only MCP Server runtime and FastMCP factory for LiveOps Agent."""

from __future__ import annotations

import hmac
import inspect
import itertools
import json
import os
import re
import sys
import threading
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google.cloud import bigquery
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from ai_demo import security_guardrails as _security_guardrails  # noqa: E402
from ai_demo import semantic_layer as _semantic_layer  # noqa: E402
from ai_demo import tenant_config as _tenant_config  # noqa: E402
from ai_demo import text_to_sql_demo as _text_to_sql_demo  # noqa: E402
from ai_demo.memory_store import DEFAULT_ACTOR_ID  # noqa: E402
from ai_demo.react_liveops_agent import (  # noqa: E402
    MAX_SQL_ERROR_RETRIES,
    MAX_SQL_QUERIES_PER_REQUEST,
    MAX_TOTAL_BYTES_BILLED,
    MIN_REMAINING_BYTES_BUDGET,
    AgentBudget,
    LiveOpsToolkit,
    SecurityViolationError,
)
from ai_demo.security_guardrails import mask_pii_data  # noqa: E402
from ai_demo.text_to_sql_demo import (  # noqa: E402
    ALLOWED_DATASET,
    DEFAULT_BQ_LOCATION,
    MAX_PREVIEW_ROWS,
    SqlSecurityError,
    SqlValidationError,
    _parse_positive_finite_float,
    _to_json_safe,
    validate_read_only_sql,
)
from mcp_server.audit import StderrAuditLogger  # noqa: E402

DEFAULT_MCP_HOST = "127.0.0.1"
DEFAULT_MCP_PORT = 8090
SECURITY_VIOLATION_PREFIX = "[SECURITY_VIOLATION]"
DEFAULT_SESSION_ID = "default"
MCP_SERVER_NAME = "liveops-agent-mcp"
DEFAULT_MCP_BQ_TIMEOUT_SECONDS = 30.0
DEFAULT_MCP_MAX_SESSIONS = 256
DEFAULT_MCP_SESSION_TTL_SECONDS = 1800.0
DEFAULT_MCP_GLOBAL_HOURLY_BYTES_CAP = 2 * 1024 * 1024 * 1024  # 2 GiB
_GLOBAL_WINDOW_SECONDS = 3600.0

_GLOBAL_BYTES_LOCK = threading.Lock()
_GLOBAL_HOURLY_BYTES_EVENTS: deque[tuple[float, int]] = deque()


def _parse_positive_int_env(var_name: str, default: int) -> int:
    """Parse a positive integer env var (>= 1), returning default on missing/invalid values."""
    raw = os.environ.get(var_name, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return parsed if parsed >= 1 else default


def _parse_positive_float_env(var_name: str, default: float) -> float:
    """Parse a finite positive float env var, returning default on missing/invalid values."""
    raw = os.environ.get(var_name, "").strip()
    if not raw:
        return default
    parsed = _parse_positive_finite_float(raw)
    return parsed if parsed is not None else default


def _resolve_mcp_bq_timeout_seconds() -> float:
    """Resolve BigQuery timeout in seconds from MCP_BQ_TIMEOUT_SECONDS or default 30s."""
    return _parse_positive_float_env("MCP_BQ_TIMEOUT_SECONDS", DEFAULT_MCP_BQ_TIMEOUT_SECONDS)


def _resolve_mcp_max_sessions() -> int:
    """Resolve max LRU session count from MCP_MAX_SESSIONS or default 256."""
    return _parse_positive_int_env("MCP_MAX_SESSIONS", DEFAULT_MCP_MAX_SESSIONS)


def _resolve_mcp_session_ttl_seconds() -> float:
    """Resolve session TTL in seconds from MCP_SESSION_TTL_SECONDS or default 1800s."""
    return _parse_positive_float_env("MCP_SESSION_TTL_SECONDS", DEFAULT_MCP_SESSION_TTL_SECONDS)


def _resolve_global_hourly_bytes_cap() -> int:
    """Resolve process-wide 1h bytes cap from MCP_GLOBAL_HOURLY_BYTES_CAP or default 2 GiB."""
    return _parse_positive_int_env(
        "MCP_GLOBAL_HOURLY_BYTES_CAP", DEFAULT_MCP_GLOBAL_HOURLY_BYTES_CAP
    )


def _prune_global_hourly_bytes_locked(now: float) -> None:
    while _GLOBAL_HOURLY_BYTES_EVENTS and (
        now - _GLOBAL_HOURLY_BYTES_EVENTS[0][0] >= _GLOBAL_WINDOW_SECONDS
    ):
        _GLOBAL_HOURLY_BYTES_EVENTS.popleft()


def get_global_hourly_bytes_remaining(now: float | None = None) -> tuple[int, int, int]:
    """Return (remaining_bytes, used_bytes, cap_bytes) for the 1h global sliding window."""
    cap = _resolve_global_hourly_bytes_cap()
    current = time.monotonic() if now is None else now
    with _GLOBAL_BYTES_LOCK:
        _prune_global_hourly_bytes_locked(current)
        used = sum(entry_bytes for _, entry_bytes in _GLOBAL_HOURLY_BYTES_EVENTS)
    return max(0, cap - used), used, cap


def record_global_hourly_bytes(bytes_billed: int, now: float | None = None) -> None:
    """Record billed bytes into the process-wide 1h sliding window."""
    if bytes_billed <= 0:
        return
    current = time.monotonic() if now is None else now
    with _GLOBAL_BYTES_LOCK:
        _prune_global_hourly_bytes_locked(current)
        _GLOBAL_HOURLY_BYTES_EVENTS.append((current, int(bytes_billed)))


def reset_global_hourly_bytes_tracker() -> None:
    """Clear the process-wide 1h sliding window (used for test isolation)."""
    with _GLOBAL_BYTES_LOCK:
        _GLOBAL_HOURLY_BYTES_EVENTS.clear()


class BearerTokenAuthMiddleware:
    """ASGI middleware enforcing optional MCP_AUTH_TOKEN Bearer auth on HTTP transport."""

    def __init__(self, app: Any, expected_token: str | None = None) -> None:
        self.app = app
        self._explicit_token = expected_token

    def _resolve_expected_token(self) -> str:
        if self._explicit_token is not None:
            return self._explicit_token.strip()
        return os.environ.get("MCP_AUTH_TOKEN", "").strip()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        expected = self._resolve_expected_token()
        if not expected:
            await self.app(scope, receive, send)
            return

        auth_header = ""
        for raw_key, raw_val in scope.get("headers") or ():
            if raw_key.lower() == b"authorization":
                auth_header = raw_val.decode("latin-1").strip()
                break

        provided_token = ""
        if len(auth_header) >= 7 and auth_header[:7].lower() == "bearer ":
            provided_token = auth_header[7:].strip()

        if not provided_token or not hmac.compare_digest(provided_token, expected):
            body = json.dumps(
                {
                    "error": "unauthorized",
                    "message": "Missing or invalid Bearer token.",
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


class _LiveOpsFastMCP(FastMCP):
    """FastMCP subclass wrapping streamable_http_app with BearerTokenAuthMiddleware."""

    def streamable_http_app(self) -> Any:
        app = super().streamable_http_app()
        app.add_middleware(BearerTokenAuthMiddleware)
        return app


_READONLY_LOCAL_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_READONLY_MARKET_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)
_KB_SECTION_SPLIT_RE = re.compile(r"(?=^--- \[(?:Benchmark|Internal) Doc: )", re.MULTILINE)
_SESSION_ID_LOCK = threading.Lock()
_SESSION_COUNTER = itertools.count(1)
_SESSION_ID_MAP: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


class _LazyBigQueryClient:
    """Defer google.cloud.bigquery.Client instantiation until a query actually runs."""

    def __init__(self, factory: Callable[[], bigquery.Client]) -> None:
        self._factory = factory
        self._client: bigquery.Client | None = None
        self._lock = threading.Lock()

    def query(self, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._factory()
        return self._client.query(*args, **kwargs)


def extract_session_id(ctx: Context | None) -> str:
    """Extract a stable session identifier from FastMCP Context, defaulting to 'default'."""
    if ctx is None:
        return DEFAULT_SESSION_ID
    try:
        req_ctx = ctx.request_context
    except (ValueError, LookupError, AttributeError):
        return DEFAULT_SESSION_ID

    meta = getattr(req_ctx, "meta", None)
    if meta is not None:
        for attr in ("session_id", "client_id"):
            val = getattr(meta, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        extra = getattr(meta, "model_extra", None)
        if isinstance(extra, dict):
            for key in ("session_id", "client_id"):
                val = extra.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

    request = getattr(req_ctx, "request", None)
    headers = getattr(request, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        for header_name in ("mcp-session-id", "x-session-id"):
            header_val = headers.get(header_name)
            if isinstance(header_val, str) and header_val.strip():
                return header_val.strip()

    session = getattr(req_ctx, "session", None)
    if session is not None:
        try:
            with _SESSION_ID_LOCK:
                sid = _SESSION_ID_MAP.get(session)
                if sid is None:
                    sid = f"mcp-session-{next(_SESSION_COUNTER)}"
                    _SESSION_ID_MAP[session] = sid
                return sid
        except TypeError:
            with _SESSION_ID_LOCK:
                existing = getattr(session, "_liveops_session_id", None)
                if isinstance(existing, str) and existing:
                    return existing
                sid = f"mcp-session-{next(_SESSION_COUNTER)}"
                try:
                    session._liveops_session_id = sid
                except Exception:
                    return f"mcp-session-{id(session)}"
                return sid

    return DEFAULT_SESSION_ID


class LiveOpsMcpRuntime:
    """Single-tenant, session-budgeted runtime backing all read-only MCP tools and resources."""

    def __init__(
        self,
        *,
        game_id: str | None = None,
        project_id: str | None = None,
        bq_location: str | None = None,
        bq_client: bigquery.Client | None = None,
        project_root: Path | None = None,
        memory_store: Any | None = None,
        actor_id: str = DEFAULT_ACTOR_ID,
        audit_logger: StderrAuditLogger | None = None,
    ) -> None:
        self.project_root = project_root.resolve() if project_root is not None else None
        self.tenant_config = _tenant_config.load_tenant_config(
            game_id=game_id,
            project_root=self.project_root,
        )
        self.game_id = self.tenant_config.game_id

        raw_project = project_id if project_id is not None else os.environ.get("GCP_PROJECT_ID", "")
        self.project_id = str(raw_project or "").strip()

        raw_location = (
            bq_location
            if bq_location is not None
            else os.environ.get("BQ_LOCATION", DEFAULT_BQ_LOCATION)
        )
        self.bq_location = str(raw_location or "").strip() or DEFAULT_BQ_LOCATION

        self._injected_bq_client = bq_client
        self._lazy_bq_client: _LazyBigQueryClient | None = None
        self.memory_store = memory_store
        self.actor_id = (actor_id or DEFAULT_ACTOR_ID).strip() or DEFAULT_ACTOR_ID
        self.audit_logger = audit_logger or StderrAuditLogger()

        self._max_sessions = _resolve_mcp_max_sessions()
        self._session_ttl_seconds = _resolve_mcp_session_ttl_seconds()
        self._lock = threading.RLock()
        self._session_budgets: OrderedDict[str, AgentBudget] = OrderedDict()
        self._session_toolkits: OrderedDict[str, LiveOpsToolkit] = OrderedDict()
        self._session_last_access: dict[str, float] = {}

    def _create_bq_client(self) -> bigquery.Client:
        if not self.project_id:
            raise RuntimeError(
                "GCP_PROJECT_ID environment variable is required for BigQuery tools."
            )
        return bigquery.Client(project=self.project_id, location=self.bq_location)

    def _get_bq_client(self) -> Any:
        if self._injected_bq_client is not None:
            return self._injected_bq_client
        with self._lock:
            if self._lazy_bq_client is None:
                self._lazy_bq_client = _LazyBigQueryClient(self._create_bq_client)
            return self._lazy_bq_client

    def _normalize_session_id(self, session_id: str | None) -> str:
        cleaned = (session_id or "").strip()
        return cleaned or DEFAULT_SESSION_ID

    def _prune_expired_sessions_locked(self, now: float) -> None:
        expired = [
            sid
            for sid, last_ts in self._session_last_access.items()
            if (now - last_ts) >= self._session_ttl_seconds
        ]
        for sid in expired:
            self._session_last_access.pop(sid, None)
            self._session_budgets.pop(sid, None)
            self._session_toolkits.pop(sid, None)

    def _evict_lru_if_needed_locked(self, incoming_sid: str) -> None:
        while (
            incoming_sid not in self._session_budgets
            and len(self._session_budgets) >= self._max_sessions
        ):
            evicted_sid, _ = self._session_budgets.popitem(last=False)
            self._session_toolkits.pop(evicted_sid, None)
            self._session_last_access.pop(evicted_sid, None)
        while (
            incoming_sid not in self._session_toolkits
            and len(self._session_toolkits) >= self._max_sessions
        ):
            evicted_sid, _ = self._session_toolkits.popitem(last=False)
            self._session_budgets.pop(evicted_sid, None)
            self._session_last_access.pop(evicted_sid, None)

    def get_budget(self, session_id: str = DEFAULT_SESSION_ID) -> AgentBudget:
        """Return or initialize the isolated AgentBudget for a given session_id."""
        resolved = self._normalize_session_id(session_id)
        now = time.monotonic()
        with self._lock:
            self._prune_expired_sessions_locked(now)
            budget = self._session_budgets.get(resolved)
            if budget is None:
                self._evict_lru_if_needed_locked(resolved)
                budget = AgentBudget()
                self._session_budgets[resolved] = budget
            else:
                self._session_budgets.move_to_end(resolved)
                if resolved in self._session_toolkits:
                    self._session_toolkits.move_to_end(resolved)
            self._session_last_access[resolved] = now
            return budget

    def _get_toolkit(self, session_id: str = DEFAULT_SESSION_ID) -> LiveOpsToolkit:
        """Return or initialize a LiveOpsToolkit bound to the session's AgentBudget."""
        resolved = self._normalize_session_id(session_id)
        with self._lock:
            budget = self.get_budget(resolved)
            toolkit = self._session_toolkits.get(resolved)
            if toolkit is not None:
                self._session_toolkits.move_to_end(resolved)
                self._session_last_access[resolved] = time.monotonic()
                return toolkit

            bq_proxy = self._get_bq_client()
            if self.project_root is None:
                toolkit = LiveOpsToolkit(
                    bq_client=bq_proxy,
                    project_id=self.project_id,
                    bq_location=self.bq_location,
                    budget=budget,
                    memory_store=self.memory_store,
                    actor_id=self.actor_id,
                    game_id=self.game_id,
                )
            else:
                toolkit = LiveOpsToolkit(
                    bq_client=bq_proxy,
                    project_id=self.project_id,
                    bq_location=self.bq_location,
                    budget=budget,
                    memory_store=self.memory_store,
                    actor_id=self.actor_id,
                    game_id=_tenant_config.DEFAULT_GAME_ID,
                )
                toolkit.tenant_config = self.tenant_config
                toolkit.game_id = self.game_id
                toolkit._requested_game_id = self.game_id

            self._evict_lru_if_needed_locked(resolved)
            self._session_toolkits[resolved] = toolkit
            self._session_last_access[resolved] = time.monotonic()
            return toolkit

    def _finalize_result(
        self,
        *,
        tool_name: str,
        session_id: str,
        raw_text: str,
        started_at: float,
        status: str = "ok",
        bytes_billed: int = 0,
        detail: str | None = None,
        extra_masked_count: int = 0,
    ) -> str:
        masked_text, masked_count = mask_pii_data(raw_text)
        total_masked = masked_count + max(0, int(extra_masked_count))
        elapsed_ms = (time.monotonic() - started_at) * 1000.0
        self.audit_logger.log(
            game_id=self.game_id,
            session_id=self._normalize_session_id(session_id),
            tool_name=tool_name,
            status=status,
            bytes_billed=bytes_billed,
            masked_pii_count=total_masked,
            elapsed_ms=elapsed_ms,
            detail=detail,
        )
        return masked_text

    def _handle_security_violation(
        self,
        *,
        tool_name: str,
        session_id: str,
        exc: SecurityViolationError,
        started_at: float,
    ) -> str:
        masked_reason, masked_count = mask_pii_data(str(exc))
        payload = {
            "error": "security_violation",
            "tool": tool_name,
            "message": masked_reason,
        }
        error_text = f"{SECURITY_VIOLATION_PREFIX} {json.dumps(payload, ensure_ascii=False)}"
        elapsed_ms = (time.monotonic() - started_at) * 1000.0
        self.audit_logger.log(
            game_id=self.game_id,
            session_id=self._normalize_session_id(session_id),
            tool_name=tool_name,
            status="security_violation",
            bytes_billed=0,
            masked_pii_count=masked_count,
            elapsed_ms=elapsed_ms,
            detail=masked_reason,
        )
        return error_text

    def _handle_unexpected_error(
        self,
        *,
        tool_name: str,
        session_id: str,
        exc: Exception,
        started_at: float,
    ) -> str:
        masked_msg, masked_count = mask_pii_data(str(exc))
        payload = {
            "error": "tool_execution_error",
            "tool": tool_name,
            "message": masked_msg,
        }
        elapsed_ms = (time.monotonic() - started_at) * 1000.0
        self.audit_logger.log(
            game_id=self.game_id,
            session_id=self._normalize_session_id(session_id),
            tool_name=tool_name,
            status="error",
            bytes_billed=0,
            masked_pii_count=masked_count,
            elapsed_ms=elapsed_ms,
            detail=masked_msg,
        )
        return json.dumps(payload, ensure_ascii=False)

    def _load_schema_text(self) -> str:
        if self.project_root is not None:
            candidate = self.project_root / "dbt_project" / "models" / "marts" / "schema.yml"
            if candidate.is_file():
                content = candidate.read_text(encoding="utf-8").strip()
                if content:
                    return content
        return _text_to_sql_demo.load_dbt_metadata()

    def _resolve_marts_dir(self) -> Path | None:
        if self.project_root is not None:
            candidate = self.project_root / "dbt_project" / "models" / "marts"
            if (candidate / "semantic_models.yml").is_file() and (
                candidate / "metrics.yml"
            ).is_file():
                return candidate
        return None

    # ------------------------------------------------------------------
    # Controlled Read-Only Tool Implementations
    # ------------------------------------------------------------------

    def get_dbt_schema(self, *, session_id: str = DEFAULT_SESSION_ID) -> str:
        """Return governed analytics_marts schema.yml metadata with PII masking."""
        started = time.monotonic()
        tool_name = "get_dbt_schema"
        try:
            if self.project_root is not None:
                raw_schema = self._load_schema_text()
            else:
                raw_schema = self._get_toolkit(session_id).get_dbt_schema()
            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=raw_schema,
                started_at=started,
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    def get_semantic_metrics(
        self,
        query: str = "",
        *,
        session_id: str = DEFAULT_SESSION_ID,
    ) -> str:
        """Search governed dbt Semantic Layer metrics and canonical BigQuery SQL formulas."""
        started = time.monotonic()
        tool_name = "get_semantic_metrics"
        try:
            clean_query = str(query or "").strip()
            marts_dir = self._resolve_marts_dir()
            if marts_dir is not None:
                catalog = _semantic_layer.load_semantic_catalog(marts_dir=marts_dir)
                matches = _semantic_layer.lookup_metric(clean_query, catalog=catalog)
                markdown_table = _semantic_layer.format_semantic_metrics_for_prompt(
                    catalog,
                    metric_names=[metric.name for metric in matches],
                )
                payload = {
                    "query": clean_query,
                    "match_count": len(matches),
                    "metrics": [
                        {
                            "name": metric.name,
                            "label": metric.label,
                            "metric_type": metric.metric_type,
                            "source_model": metric.source_model,
                            "canonical_sql": metric.canonical_sql,
                            "unit": metric.unit,
                            "dimensions": list(metric.dimensions),
                            "aliases": list(metric.aliases),
                            "description": metric.description,
                        }
                        for metric in matches
                    ],
                    "markdown_table": markdown_table,
                }
            else:
                payload = self._get_toolkit(session_id).get_semantic_metrics(clean_query)

            raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=raw_json,
                started_at=started,
                detail=f"match_count={payload.get('match_count', 0)}",
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    def execute_readonly_bigquery(
        self,
        sql: str,
        *,
        session_id: str = DEFAULT_SESSION_ID,
    ) -> str:
        """Validate and execute read-only BigQuery SQL within session budget caps."""
        started = time.monotonic()
        tool_name = "execute_readonly_bigquery"
        budget = self.get_budget(session_id)

        try:
            validation_project = self.project_id or "__unconfigured_project__"
            try:
                safe_sql = validate_read_only_sql(sql, validation_project)
            except SqlSecurityError as exc:
                raise SecurityViolationError(str(exc)) from exc
            except SqlValidationError as exc:
                budget.sql_error_count += 1
                masked_exc, exc_masked_count = mask_pii_data(str(exc))
                if budget.sql_error_count <= MAX_SQL_ERROR_RETRIES:
                    msg = (
                        f"SQL Validation Error (retry {budget.sql_error_count}/"
                        f"{MAX_SQL_ERROR_RETRIES}): {masked_exc} "
                        "Rewrite the query using explicit column names and fully-qualified "
                        f"`{validation_project}.{ALLOWED_DATASET}.<table>` references."
                    )
                    err_status = "sql_validation_retry"
                else:
                    msg = (
                        f"SQL Validation Error (Retry Limit Reached): {masked_exc}. "
                        "Do not execute additional SQL queries; summarize what is known or "
                        "explain the failure clearly."
                    )
                    err_status = "sql_error_limit"
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=msg,
                    started_at=started,
                    status=err_status,
                    detail=masked_exc,
                    extra_masked_count=exc_masked_count,
                )

            if budget.sql_queries_executed >= MAX_SQL_QUERIES_PER_REQUEST:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=(
                        f"Budget Error: Maximum SQL query limit ({MAX_SQL_QUERIES_PER_REQUEST}) "
                        "for this request has been reached. Synthesize your final answer from "
                        "already collected data."
                    ),
                    started_at=started,
                    status="budget_capped",
                    detail="max_sql_queries_reached",
                )

            remaining_bytes = budget.remaining_bytes
            if remaining_bytes < MIN_REMAINING_BYTES_BUDGET:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=(
                        f"Budget Error: Remaining BigQuery billing budget "
                        f"({remaining_bytes / (1024 * 1024):.2f} MB) is below the 10 MB minimum "
                        "increment. Synthesize your final answer from already collected data."
                    ),
                    started_at=started,
                    status="budget_capped",
                    detail="min_remaining_bytes_budget_reached",
                )

            if budget.sql_error_count > MAX_SQL_ERROR_RETRIES:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=(
                        "SQL Execution Error (Retry Limit Reached): Maximum SQL execution "
                        "retries exceeded for this session. Do not execute additional SQL "
                        "queries; summarize what is known or explain the failure clearly."
                    ),
                    started_at=started,
                    status="sql_error_limit",
                    detail="retry_limit_already_reached",
                )

            global_remaining, global_used, global_cap = get_global_hourly_bytes_remaining()
            if global_remaining <= 0:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=(
                        f"Budget Error: Global hourly BigQuery billing cap "
                        f"({global_cap / (1024 * 1024):.2f} MB) reached "
                        f"({global_used / (1024 * 1024):.2f} MB used in the last hour). "
                        "Please try again later."
                    ),
                    started_at=started,
                    status="budget_capped",
                    detail="global_hourly_bytes_cap_reached",
                )

            if self._injected_bq_client is None and not self.project_id:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=json.dumps(
                        {
                            "error": "configuration_error",
                            "tool": tool_name,
                            "message": (
                                "GCP_PROJECT_ID environment variable is required for "
                                "BigQuery execution."
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    started_at=started,
                    status="error",
                    detail="missing_gcp_project_id",
                )

            bq_client = self._get_bq_client()
            effective_max_bytes = min(remaining_bytes, global_remaining)
            bq_timeout = _resolve_mcp_bq_timeout_seconds()
            job_config = bigquery.QueryJobConfig(
                maximum_bytes_billed=effective_max_bytes,
                job_timeout_ms=max(1000, int(round(bq_timeout * 1000))),
            )
            try:
                query_job = bq_client.query(safe_sql, job_config=job_config)
                rows = [
                    {key: _to_json_safe(val) for key, val in row.items()}
                    for row in query_job.result(timeout=bq_timeout)
                ]
            except Exception as exc:
                budget.sql_error_count += 1
                masked_exc, exc_masked_count = mask_pii_data(str(exc))
                if budget.sql_error_count <= MAX_SQL_ERROR_RETRIES:
                    msg = (
                        f"SQL Execution Error (retry {budget.sql_error_count}/"
                        f"{MAX_SQL_ERROR_RETRIES}): {masked_exc}"
                    )
                    err_status = "sql_error_retry"
                else:
                    msg = (
                        f"SQL Execution Error (Retry Limit Reached): {masked_exc}. "
                        "Do not execute additional SQL queries; summarize what is known or "
                        "explain the failure clearly."
                    )
                    err_status = "sql_error_limit"
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=msg,
                    started_at=started,
                    status=err_status,
                    detail=masked_exc,
                    extra_masked_count=exc_masked_count,
                )

            bytes_billed = int(getattr(query_job, "total_bytes_billed", 0) or 0)
            budget.sql_queries_executed += 1
            budget.bytes_billed_used += bytes_billed
            record_global_hourly_bytes(bytes_billed)

            preview_rows = rows[:MAX_PREVIEW_ROWS]
            payload = {
                "row_count": len(rows),
                "preview_count": len(preview_rows),
                "bytes_billed": bytes_billed,
                "cumulative_bytes_billed": budget.bytes_billed_used,
                "remaining_bytes_budget": budget.remaining_bytes,
                "rows": preview_rows,
            }
            raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=raw_json,
                started_at=started,
                status="ok",
                bytes_billed=bytes_billed,
                detail=f"rows={len(rows)}",
            )
        except SecurityViolationError as exc:
            return self._handle_security_violation(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    def search_internal_knowledge(
        self,
        query: str = "",
        *,
        session_id: str = DEFAULT_SESSION_ID,
    ) -> str:
        """Search only the bound game_id tenant's knowledge base documents and memories."""
        started = time.monotonic()
        tool_name = "search_internal_knowledge"
        try:
            kb_text = _text_to_sql_demo.load_knowledge_base(
                game_id=self.game_id,
                project_root=self.project_root,
            )
            clean_query = str(query or "").strip()

            kb_section = ""
            if kb_text:
                if not clean_query:
                    kb_section = kb_text
                else:
                    sections = [
                        sec.strip() for sec in _KB_SECTION_SPLIT_RE.split(kb_text) if sec.strip()
                    ]
                    terms = [t.lower() for t in re.split(r"[\s,、。/]+", clean_query) if t.strip()]
                    scored: list[tuple[int, str]] = []
                    for sec in sections:
                        sec_lower = sec.lower()
                        score = sum(sec_lower.count(term) for term in terms)
                        if clean_query.lower() in sec_lower:
                            score += 5
                        if score > 0:
                            scored.append((score, sec))
                    if scored:
                        scored.sort(key=lambda item: item[0], reverse=True)
                        kb_section = "\n\n".join(sec for _, sec in scored)
                    else:
                        kb_section = kb_text

            memory_section = ""
            if self.memory_store is not None:
                memory_section = (
                    self.memory_store.search_memories(self.actor_id, query=clean_query) or ""
                ).strip()

            if kb_section and memory_section:
                combined = f"{kb_section}\n\n### Durable Workspace Memories\n{memory_section}"
            elif memory_section:
                combined = f"### Durable Workspace Memories\n{memory_section}"
            elif kb_section:
                combined = kb_section
            else:
                combined = "Internal knowledge base is empty."

            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=combined,
                started_at=started,
                detail=f"tenant={self.game_id}",
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    def get_jp_appstore_ranking(
        self,
        limit: int = 20,
        *,
        session_id: str = DEFAULT_SESSION_ID,
    ) -> str:
        """Fetch today's Japan App Store Top Grossing Games ranking (limit clamped to [1, 50])."""
        started = time.monotonic()
        tool_name = "get_jp_appstore_ranking"
        try:
            if isinstance(limit, bool):
                resolved_limit = 20
            else:
                try:
                    resolved_limit = max(1, min(50, int(limit)))
                except (TypeError, ValueError):
                    resolved_limit = 20

            # Reuse LiveOpsToolkit (which delegates to fetch_jp_appstore_top_grossing_games).
            ranking_text = self._get_toolkit(session_id).get_jp_appstore_ranking(
                limit=resolved_limit
            )

            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=ranking_text,
                started_at=started,
                detail=f"limit={resolved_limit}",
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    def check_platform_health(self, *, session_id: str = DEFAULT_SESSION_ID) -> str:
        """Check data freshness (with tenant dau_drop_pct) and 24h BigQuery anomalies."""
        started = time.monotonic()
        tool_name = "check_platform_health"
        try:
            if self._injected_bq_client is None and not self.project_id:
                return self._finalize_result(
                    tool_name=tool_name,
                    session_id=session_id,
                    raw_text=json.dumps(
                        {
                            "error": "configuration_error",
                            "tool": tool_name,
                            "message": (
                                "GCP_PROJECT_ID environment variable is required for "
                                "platform health checks."
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    started_at=started,
                    status="error",
                    detail="missing_gcp_project_id",
                )

            bq_client = self._get_bq_client()
            freshness_fn = _security_guardrails.check_data_freshness
            freshness_params = inspect.signature(freshness_fn).parameters
            freshness_kwargs: dict[str, Any] = {"dataset": ALLOWED_DATASET}
            if "dau_drop_pct" in freshness_params:
                freshness_kwargs["dau_drop_pct"] = self.tenant_config.alert_thresholds.get(
                    "dau_drop_pct"
                )
            if "game_id" in freshness_params:
                freshness_kwargs["game_id"] = self.game_id

            freshness = freshness_fn(
                bq_client,
                self.project_id,
                **freshness_kwargs,
            )
            anomalies = _security_guardrails.check_bigquery_anomalies(
                bq_client,
                self.project_id,
                region=self.bq_location,
            )
            raw_json = json.dumps(
                {"data_freshness": freshness, "bigquery_anomalies": anomalies},
                ensure_ascii=False,
                indent=2,
            )
            return self._finalize_result(
                tool_name=tool_name,
                session_id=session_id,
                raw_text=raw_json,
                started_at=started,
                detail=(
                    f"freshness={freshness.get('status', 'UNKNOWN')},"
                    f"anomalies={anomalies.get('status', 'UNKNOWN')}"
                ),
            )
        except Exception as exc:
            return self._handle_unexpected_error(
                tool_name=tool_name,
                session_id=session_id,
                exc=exc,
                started_at=started,
            )

    # ------------------------------------------------------------------
    # Read-Only Resource Readers
    # ------------------------------------------------------------------

    def read_tenant_config_resource(self) -> str:
        """Return non-sensitive TenantConfig JSON summary (never includes project_id/secrets)."""
        cfg = self.tenant_config
        summary = {
            "game_id": cfg.game_id,
            "display_name": cfg.display_name,
            "region": cfg.region,
            "enabled": cfg.enabled,
            "github_environment": cfg.github_environment,
            "base_currency": cfg.base_currency,
            "timezone": cfg.timezone,
            "focus_stages": list(cfg.focus_stages),
            "alert_thresholds": dict(cfg.alert_thresholds),
            "appstore_watchlist_keywords": list(cfg.appstore_watchlist_keywords),
            "auto_insights_log_relpath": cfg.auto_insights_log_relpath,
        }
        raw_json = json.dumps(summary, ensure_ascii=False, indent=2)
        masked_json, _ = mask_pii_data(raw_json)
        return masked_json

    def read_semantic_metrics_resource(self) -> str:
        """Return format_semantic_metrics_for_prompt() Markdown catalog with PII masking."""
        marts_dir = self._resolve_marts_dir()
        if marts_dir is not None:
            catalog = _semantic_layer.load_semantic_catalog(marts_dir=marts_dir)
            markdown = _semantic_layer.format_semantic_metrics_for_prompt(catalog)
        else:
            markdown = _semantic_layer.format_semantic_metrics_for_prompt()
        masked_md, _ = mask_pii_data(markdown)
        return masked_md

    def read_dbt_schema_resource(self) -> str:
        """Return PII-masked analytics_marts schema.yml text."""
        raw_schema = self._load_schema_text()
        masked_schema, _ = mask_pii_data(raw_schema)
        return masked_schema


def create_mcp_server(
    *,
    runtime: LiveOpsMcpRuntime | None = None,
    game_id: str | None = None,
    project_id: str | None = None,
    bq_location: str | None = None,
    bq_client: bigquery.Client | None = None,
    project_root: Path | None = None,
    memory_store: Any | None = None,
    actor_id: str = DEFAULT_ACTOR_ID,
    audit_logger: StderrAuditLogger | None = None,
    host: str = DEFAULT_MCP_HOST,
    port: int = DEFAULT_MCP_PORT,
    streamable_http_path: str = "/mcp",
) -> FastMCP:
    """Create and configure a FastMCP server exposing 6 controlled tools and 3 resources."""
    active_runtime = runtime or LiveOpsMcpRuntime(
        game_id=game_id,
        project_id=project_id,
        bq_location=bq_location,
        bq_client=bq_client,
        project_root=project_root,
        memory_store=memory_store,
        actor_id=actor_id,
        audit_logger=audit_logger,
    )

    instructions = (
        f"Controlled read-only LiveOps MCP server for {active_runtime.tenant_config.display_name} "
        f"(game_id={active_runtime.game_id}, "
        f"base_currency={active_runtime.tenant_config.base_currency}, "
        f"timezone={active_runtime.tenant_config.timezone}). "
        f"Only read-only BigQuery queries against `{ALLOWED_DATASET}` without SELECT * "
        f"are allowed, subject to {MAX_SQL_QUERIES_PER_REQUEST} queries and "
        f"{MAX_TOTAL_BYTES_BILLED // (1024 * 1024)} MB cumulative billing budget per session."
    )

    mcp = _LiveOpsFastMCP(
        MCP_SERVER_NAME,
        instructions=instructions,
        host=host,
        port=port,
        streamable_http_path=streamable_http_path,
    )
    mcp._liveops_runtime = active_runtime  # type: ignore[attr-defined]

    @mcp.tool(
        name="get_dbt_schema",
        description=(
            "Return the governed dbt analytics_marts schema.yml metadata (tables, "
            "columns, JST definitions, and business rules). Call this before writing "
            "any BigQuery SQL unless you already retrieved it."
        ),
        annotations=_READONLY_LOCAL_ANNOTATIONS,
        structured_output=False,
    )
    def get_dbt_schema(ctx: Context | None = None) -> str:
        return active_runtime.get_dbt_schema(session_id=extract_session_id(ctx))

    @mcp.tool(
        name="get_semantic_metrics",
        description=(
            "Search or list governed dbt Semantic Layer metric definitions and canonical "
            "BigQuery SQL formulas (such as ARPPU, payer_conversion_rate, stage_fail_rate, "
            "DAU, paying_users, total_revenue_jpy, high_risk_churn_players, avg_ltv_jpy)."
        ),
        annotations=_READONLY_LOCAL_ANNOTATIONS,
        structured_output=False,
    )
    def get_semantic_metrics(query: str = "", ctx: Context | None = None) -> str:
        return active_runtime.get_semantic_metrics(
            query=query,
            session_id=extract_session_id(ctx),
        )

    @mcp.tool(
        name="execute_readonly_bigquery",
        description=(
            "Validate and execute a single read-only BigQuery Standard SQL query "
            f"against `{ALLOWED_DATASET}`. Never use SELECT *; specify explicit columns. "
            f"Enforces a {MAX_TOTAL_BYTES_BILLED // (1024 * 1024)} MB cumulative session budget, "
            f"{MIN_REMAINING_BYTES_BUDGET // (1024 * 1024)} MB minimum remaining floor, and "
            f"max {MAX_SQL_QUERIES_PER_REQUEST} SQL queries per session."
        ),
        annotations=_READONLY_LOCAL_ANNOTATIONS,
        structured_output=False,
    )
    def execute_readonly_bigquery(sql: str, ctx: Context | None = None) -> str:
        return active_runtime.execute_readonly_bigquery(
            sql=sql,
            session_id=extract_session_id(ctx),
        )

    @mcp.tool(
        name="search_internal_knowledge",
        description=(
            "Search the active game tenant's internal LiveOps knowledge base documents "
            "and durable workspace memories for SLAs, compensation caps, historical "
            "postmortems, and upcoming schedules."
        ),
        annotations=_READONLY_LOCAL_ANNOTATIONS,
        structured_output=False,
    )
    def search_internal_knowledge(query: str = "", ctx: Context | None = None) -> str:
        return active_runtime.search_internal_knowledge(
            query=query,
            session_id=extract_session_id(ctx),
        )

    @mcp.tool(
        name="get_jp_appstore_ranking",
        description=(
            "Fetch today's real-time Japan App Store Top Grossing Games ranking "
            "(genre=6014) for market/competitor comparison. Limit is clamped to [1, 50]."
        ),
        annotations=_READONLY_MARKET_ANNOTATIONS,
        structured_output=False,
    )
    def get_jp_appstore_ranking(limit: int = 20, ctx: Context | None = None) -> str:
        return active_runtime.get_jp_appstore_ranking(
            limit=limit,
            session_id=extract_session_id(ctx),
        )

    @mcp.tool(
        name="check_platform_health",
        description=(
            "Run data freshness check on fct_daily_kpi_summary using tenant DAU drop "
            "thresholds and 24-hour BigQuery security/cost anomaly monitoring."
        ),
        annotations=_READONLY_LOCAL_ANNOTATIONS,
        structured_output=False,
    )
    def check_platform_health(ctx: Context | None = None) -> str:
        return active_runtime.check_platform_health(session_id=extract_session_id(ctx))

    @mcp.resource(
        "liveops://tenant/config",
        name="tenant_config",
        description=(
            "Non-sensitive configuration summary for the active game tenant "
            "(excludes GCP project IDs and credentials)."
        ),
        mime_type="application/json",
    )
    def tenant_config_resource() -> str:
        return active_runtime.read_tenant_config_resource()

    @mcp.resource(
        "liveops://semantic/metrics",
        name="semantic_metrics",
        description="Governed dbt Semantic Layer metrics catalog in Markdown.",
        mime_type="text/markdown",
    )
    def semantic_metrics_resource() -> str:
        return active_runtime.read_semantic_metrics_resource()

    @mcp.resource(
        "liveops://dbt/schema",
        name="dbt_schema",
        description="PII-masked dbt analytics_marts schema.yml metadata.",
        mime_type="text/yaml",
    )
    def dbt_schema_resource() -> str:
        return active_runtime.read_dbt_schema_resource()

    return mcp


__all__ = [
    "DEFAULT_MCP_BQ_TIMEOUT_SECONDS",
    "DEFAULT_MCP_GLOBAL_HOURLY_BYTES_CAP",
    "DEFAULT_MCP_HOST",
    "DEFAULT_MCP_MAX_SESSIONS",
    "DEFAULT_MCP_PORT",
    "DEFAULT_MCP_SESSION_TTL_SECONDS",
    "DEFAULT_SESSION_ID",
    "MCP_SERVER_NAME",
    "SECURITY_VIOLATION_PREFIX",
    "BearerTokenAuthMiddleware",
    "LiveOpsMcpRuntime",
    "create_mcp_server",
    "extract_session_id",
    "get_global_hourly_bytes_remaining",
    "record_global_hourly_bytes",
    "reset_global_hourly_bytes_tracker",
]
