"""Offline pytest suite for PR-3B MCP agent adapter, ReAct wiring, and Docker/MCP config."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import anyio
import httpx
import pytest
import yaml
from mcp.shared.memory import (
    create_client_server_memory_streams,
    create_connected_server_and_client_session,
)
from mcp.types import CallToolResult, TextContent

import ai_demo.mcp_client as mcp_client
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.text_to_sql_demo as text_to_sql_demo
from ai_demo.mcp_client import (
    SECURITY_VIOLATION_PREFIX,
    SUPPORTED_TOOL_BACKENDS,
    AgentBudget,
    McpToolAdapter,
    SecurityViolationError,
    ToolExecutorProtocol,
    _unwrap_exception_group,
    resolve_tool_backend,
)
from ai_demo.react_liveops_agent import (
    LiveOpsToolkit,
    _ModelTurnOutput,
    run_react_agent,
)
from mcp_server.server import create_mcp_server

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMMY_PROJECT_ID = "ci-dummy-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"

FORBIDDEN_CREDENTIAL_TOKENS = (
    "AIza",
    "sk-",
    "ghp_",
    "github_pat_",
    "-----BEGIN",
    ".iam.gserviceaccount.com",
)


def _make_query_job(
    rows: list[dict[str, Any]],
    bytes_billed: int = 10 * 1024 * 1024,
) -> MagicMock:
    """Create a deterministic mock BigQuery QueryJob."""
    job = MagicMock()
    job.total_bytes_billed = bytes_billed
    job.total_bytes_processed = bytes_billed
    job.result.return_value = rows
    return job


@pytest.fixture(autouse=True)
def _isolate_env_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests offline with deterministic env vars and empty App Store cache."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("TOOL_BACKEND", raising=False)
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("MCP_SERVER_URL", raising=False)
    monkeypatch.delenv("GAME_ID", raising=False)
    monkeypatch.delenv("BQ_LOCATION", raising=False)
    text_to_sql_demo._APPSTORE_RANKING_CACHE.clear()

    monkeypatch.setattr(
        react_liveops_agent,
        "_step_deepseek",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Unexpected call to _step_deepseek")
        ),
    )


def test_resolve_tool_backend_precedence_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify arg -> TOOL_BACKEND env -> 'local' default and invalid value rejection."""
    assert SUPPORTED_TOOL_BACKENDS == ("local", "mcp")
    assert resolve_tool_backend() == "local"

    monkeypatch.setenv("TOOL_BACKEND", "  ")
    assert resolve_tool_backend() == "local"

    monkeypatch.setenv("TOOL_BACKEND", "MCP")
    assert resolve_tool_backend() == "mcp"
    assert resolve_tool_backend("LOCAL") == "local"

    monkeypatch.setenv("TOOL_BACKEND", "local")
    assert resolve_tool_backend("mcp") == "mcp"

    with pytest.raises(ValueError, match="Unsupported TOOL_BACKEND"):
        resolve_tool_backend("grpc")

    monkeypatch.setenv("TOOL_BACKEND", "unknown-backend")
    with pytest.raises(ValueError, match="Unsupported TOOL_BACKEND"):
        resolve_tool_backend()

    with pytest.raises(ValueError, match="Unsupported TOOL_BACKEND type"):
        resolve_tool_backend(123)  # type: ignore[arg-type]


def test_mcp_adapter_transport_resolution_stdio_env_filter_and_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify stdio/streamable-http selection, safe env passthrough, and close semantics."""
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-should-not-leak")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-deepseek-should-not-leak")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/secret-sa.json")
    monkeypatch.setenv("UNRELATED_SECRET_TOKEN", "top-secret-value")
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("BQ_LOCATION", "asia-northeast1")

    adapter_stdio = McpToolAdapter()
    assert adapter_stdio.transport == "stdio"
    params = adapter_stdio._build_stdio_server_params()
    assert params.command == sys.executable
    assert params.args == ["-m", "mcp_server", "--transport", "stdio"]
    assert params.env is not None
    assert params.env["GAME_ID"] == "chrono_quest"
    assert params.env["GCP_PROJECT_ID"] == DUMMY_PROJECT_ID
    assert params.env["BQ_LOCATION"] == "asia-northeast1"
    for leaked_key in (
        "GEMINI_API_KEY",
        "DEEPSEEK_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "UNRELATED_SECRET_TOKEN",
    ):
        assert leaked_key not in params.env

    # server_url or MCP_SERVER_URL switches default transport to streamable-http.
    adapter_url = McpToolAdapter(server_url="http://127.0.0.1:8090/mcp")
    assert adapter_url.transport == "streamable-http"
    assert adapter_url.server_url == "http://127.0.0.1:8090/mcp"

    monkeypatch.setenv("MCP_SERVER_URL", "http://mcp-server:8090/mcp")
    adapter_env_url = McpToolAdapter()
    assert adapter_env_url.transport == "streamable-http"
    assert adapter_env_url.server_url == "http://mcp-server:8090/mcp"

    # Explicit MCP_TRANSPORT=stdio overrides MCP_SERVER_URL.
    monkeypatch.setenv("MCP_TRANSPORT", "stdio")
    adapter_forced_stdio = McpToolAdapter()
    assert adapter_forced_stdio.transport == "stdio"

    monkeypatch.delenv("MCP_SERVER_URL", raising=False)
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    with pytest.raises(ValueError, match="MCP_SERVER_URL"):
        McpToolAdapter()

    with pytest.raises(ValueError, match="Invalid MCP_SERVER_URL"):
        McpToolAdapter(server_url="ftp://invalid-host/mcp", transport="streamable-http")

    with pytest.raises(ValueError, match="Unsupported MCP_TRANSPORT"):
        McpToolAdapter(transport="websocket")

    # Context manager & idempotent close() block post-close dispatch.
    with McpToolAdapter(call_tool_fn=lambda name, args: "ok") as managed:
        assert isinstance(managed, ToolExecutorProtocol)
        assert managed.dispatch("get_dbt_schema", {}) == "ok"
    managed.close()  # Idempotent second close
    with pytest.raises(RuntimeError, match="closed"):
        managed.dispatch("get_dbt_schema", {})


def test_mcp_adapter_in_memory_session_all_six_tools_parity_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all 6 tools via in-memory ClientSession match LiveOpsToolkit & track billing."""

    def _bq_side_effect(sql: str, job_config: Any = None) -> MagicMock:
        if "JOBS_BY_PROJECT" in sql:
            return _make_query_job(
                [{"job_id": "job_ok", "statement_type": "SELECT", "total_bytes_billed": 1024}],
                bytes_billed=0,
            )
        if "prev_7d_avg_dau" in sql:
            return _make_query_job(
                [
                    {
                        "total_rows": 30,
                        "latest_date_jst": "2026-12-06",
                        "latest_dau": 50000,
                        "prev_7d_avg_dau": 50000.0,
                    }
                ],
                bytes_billed=0,
            )
        return _make_query_job(
            [
                {
                    "user_id": "u_vip_1001",
                    "dau": 54321,
                    "note": "Contact player@example.com or 090-1111-2222 from 203.0.113.5",
                }
            ],
            bytes_billed=12 * 1024 * 1024,
        )

    bq_local = MagicMock()
    bq_local.query.side_effect = _bq_side_effect
    bq_mcp = MagicMock()
    bq_mcp.query.side_effect = _bq_side_effect

    monkeypatch.setattr(
        react_liveops_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: f"### Japan App Store Top {limit} Grossing Games\n1. **Chrono Quest**",
    )

    local_budget = AgentBudget()
    local_toolkit = LiveOpsToolkit(
        bq_client=bq_local,
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
        budget=local_budget,
        game_id="chrono_quest",
    )
    assert isinstance(local_toolkit, ToolExecutorProtocol)

    mcp_server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
        bq_client=bq_mcp,
    )
    mcp_budget = AgentBudget()
    valid_sql = (
        "SELECT user_id, dau, note "
        f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )
    tool_calls = [
        ("get_dbt_schema", {}),
        ("get_semantic_metrics", {"query": "ARPPU"}),
        ("execute_readonly_bigquery", {"sql": valid_sql}),
        ("search_internal_knowledge", {"query": "VIP SLA"}),
        ("get_jp_appstore_ranking", {"limit": 5}),
        ("check_platform_health", {}),
    ]

    local_outputs = {name: local_toolkit.dispatch(name, args) for name, args in tool_calls}
    with McpToolAdapter(
        budget=mcp_budget,
        session_context_factory=lambda: create_connected_server_and_client_session(mcp_server),
    ) as adapter:
        mcp_outputs = {name: adapter.dispatch(name, args) for name, args in tool_calls}

    assert mcp_outputs["get_dbt_schema"] == local_outputs["get_dbt_schema"]
    assert json.loads(mcp_outputs["get_semantic_metrics"]) == json.loads(
        local_outputs["get_semantic_metrics"]
    )
    assert mcp_outputs["search_internal_knowledge"] == local_outputs["search_internal_knowledge"]
    assert mcp_outputs["get_jp_appstore_ranking"] == local_outputs["get_jp_appstore_ranking"]
    assert json.loads(mcp_outputs["check_platform_health"]) == json.loads(
        local_outputs["check_platform_health"]
    )

    local_sql_payload = json.loads(local_outputs["execute_readonly_bigquery"])
    mcp_sql_payload = json.loads(mcp_outputs["execute_readonly_bigquery"])
    assert mcp_sql_payload["rows"] == local_sql_payload["rows"]
    assert mcp_sql_payload["bytes_billed"] == 12 * 1024 * 1024
    assert "player@example.com" not in mcp_outputs["execute_readonly_bigquery"]
    assert "[MASKED_EMAIL]" in mcp_outputs["execute_readonly_bigquery"]
    assert "[MASKED_PHONE]" in mcp_outputs["execute_readonly_bigquery"]
    assert "[MASKED_IP]" in mcp_outputs["execute_readonly_bigquery"]

    assert mcp_budget.bytes_billed_used == local_budget.bytes_billed_used == 12 * 1024 * 1024
    assert mcp_budget.sql_queries_executed == local_budget.sql_queries_executed == 1


def test_mcp_adapter_parsing_pii_defense_in_depth_and_security_violations() -> None:
    """Verify CallToolResult parsing, isError, PII masking, and SecurityViolationError."""

    async def _async_call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name == "get_dbt_schema":
            return CallToolResult(
                content=[
                    TextContent(type="text", text="line1 contact admin@example.com"),
                    TextContent(type="text", text="line2 ip 10.20.30.40"),
                ],
                isError=False,
            )
        if name == "execute_readonly_bigquery":
            sql = str(arguments.get("sql", ""))
            if "DROP" in sql:
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=(
                                f"{SECURITY_VIOLATION_PREFIX} "
                                '{"error": "security_violation", '
                                '"message": "DROP blocked for user@example.com"}'
                            ),
                        )
                    ],
                    isError=False,
                )
            if "JSON_CODE" in sql:
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=json.dumps(
                                {
                                    "error_code": "SECURITY_VIOLATION",
                                    "message": "Dataset raw_game_ops is forbidden.",
                                }
                            ),
                        )
                    ],
                    isError=True,
                )
            if "ZERO_BILLED" in sql:
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps({"bytes_billed": 0}))],
                    isError=False,
                )
            return CallToolResult(
                content=[TextContent(type="text", text="Query failed for 090-1234-5678")],
                isError=True,
            )
        return CallToolResult(content=[TextContent(type="text", text="ok")], isError=False)

    budget = AgentBudget()
    adapter = McpToolAdapter(call_tool_fn=_async_call_tool, budget=budget)

    # Multi-block concatenation + defensive PII masking
    schema_text = adapter.dispatch("get_dbt_schema", {})
    assert "admin@example.com" not in schema_text
    assert "10.20.30.40" not in schema_text
    assert "[MASKED_EMAIL]" in schema_text
    assert "[MASKED_IP]" in schema_text

    # Non-security isError returns Tool Error with PII masked and 0 billing increment
    err_text = adapter.dispatch("execute_readonly_bigquery", {"sql": "SELECT 1"})
    assert err_text.startswith("Tool Error:")
    assert "090-1234-5678" not in err_text
    assert "[MASKED_PHONE]" in err_text
    assert budget.bytes_billed_used == 0
    assert budget.sql_queries_executed == 0

    # Zero / non-positive bytes_billed does not increment counters
    zero_text = adapter.dispatch("execute_readonly_bigquery", {"sql": "ZERO_BILLED"})
    assert json.loads(zero_text)["bytes_billed"] == 0
    assert budget.bytes_billed_used == 0
    assert budget.sql_queries_executed == 0

    # [SECURITY_VIOLATION] prefix immediately raises SecurityViolationError with masked reason
    with pytest.raises(SecurityViolationError) as exc_info:
        adapter.dispatch("execute_readonly_bigquery", {"sql": "DROP TABLE t"})
    assert "user@example.com" not in str(exc_info.value)
    assert "[MASKED_EMAIL]" in str(exc_info.value)

    # JSON error_code == SECURITY_VIOLATION immediately raises SecurityViolationError
    with pytest.raises(SecurityViolationError, match="raw_game_ops"):
        adapter.dispatch("execute_readonly_bigquery", {"sql": "JSON_CODE"})


def test_react_agent_local_and_mcp_backends_trace_and_security_halt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify local vs mcp tool_backend traces, billing, cleanup, and immediate halt."""

    def _bq_side_effect(sql: str, job_config: Any = None) -> MagicMock:
        return _make_query_job(
            [{"metric_date_jst": "2026-12-06", "dau": 42000}],
            bytes_billed=15 * 1024 * 1024,
        )

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        if step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {"call_id": "s1", "name": "get_dbt_schema", "arguments": {}},
                    {
                        "call_id": "s2",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT metric_date_jst, dau "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` "
                                "ORDER BY metric_date_jst DESC LIMIT 1"
                            )
                        },
                    },
                ],
            )
        return _ModelTurnOutput(text="Latest DAU was 42,000.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    # 1. Default local mode preserves existing behavior and stamps backend="local".
    bq_local = MagicMock()
    bq_local.query.side_effect = _bq_side_effect
    local_res = run_react_agent(
        question="Report latest DAU.",
        provider="gemini",
        bq_client=bq_local,
        project_id=DUMMY_PROJECT_ID,
    )
    assert local_res["tool_backend"] == "local"
    assert local_res["bytes_billed_total"] == 15 * 1024 * 1024
    assert [entry["backend"] for entry in local_res["tool_trace"]] == ["local", "local"]

    # 2. MCP mode via injected in-memory ClientSession (using anyio worker thread) must NOT
    # instantiate bigquery.Client inside the agent process.
    monkeypatch.setattr(
        react_liveops_agent.bigquery,
        "Client",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("Agent process must not instantiate local bigquery.Client in MCP mode")
        ),
    )

    bq_mcp = MagicMock()
    bq_mcp.query.side_effect = _bq_side_effect
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_mcp,
    )

    async def _run_with_in_memory_session() -> tuple[dict[str, Any], bool]:
        async with create_connected_server_and_client_session(server) as session:
            adapter = McpToolAdapter(session=session)
            result = await anyio.to_thread.run_sync(
                lambda: run_react_agent(
                    question="Report latest DAU.",
                    provider="gemini",
                    project_id=DUMMY_PROJECT_ID,
                    tool_backend="mcp",
                    tool_executor=adapter,
                )
            )
            return result, adapter._closed

    mcp_res, closed_after_caller_owned = asyncio.run(_run_with_in_memory_session())
    assert closed_after_caller_owned is False
    assert mcp_res["answer"] == "Latest DAU was 42,000."
    assert mcp_res["tool_backend"] == "mcp"
    assert mcp_res["bytes_billed_total"] == 15 * 1024 * 1024
    assert [entry["tool"] for entry in mcp_res["tool_trace"]] == [
        "get_dbt_schema",
        "execute_readonly_bigquery",
    ]
    assert [entry["backend"] for entry in mcp_res["tool_trace"]] == ["mcp", "mcp"]
    assert all(entry["status"] == "ok" for entry in mcp_res["tool_trace"])

    # 3. Security violation via MCP halts ReAct loop immediately on step 1 and closes owned adapter.
    model_calls = {"count": 0}
    closed_events: list[bool] = []

    def _malicious_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        model_calls["count"] += 1
        return _ModelTurnOutput(
            text="",
            tool_calls=[
                {
                    "call_id": "bad_1",
                    "name": "execute_readonly_bigquery",
                    "arguments": {
                        "sql": (
                            f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"
                        )
                    },
                }
            ],
        )

    class _TrackingMcpAdapter(McpToolAdapter):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(
                session_context_factory=lambda: create_connected_server_and_client_session(server),
                **kwargs,
            )

        def close(self) -> None:
            super().close()
            closed_events.append(self._closed)

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _malicious_step_gemini)
    monkeypatch.setattr(react_liveops_agent, "McpToolAdapter", _TrackingMcpAdapter)

    bq_mcp.query.reset_mock()
    with pytest.raises(SecurityViolationError):
        run_react_agent(
            question="Drop the KPI table.",
            provider="gemini",
            project_id=DUMMY_PROJECT_ID,
            tool_backend="mcp",
        )

    assert model_calls["count"] == 1
    assert bq_mcp.query.call_count == 0
    assert closed_events == [True]

    # 4. Invalid tool_backend / invalid tool_executor fail fast before calling LLM.
    with pytest.raises(ValueError, match="Unsupported TOOL_BACKEND"):
        run_react_agent(
            question="Check DAU.",
            provider="gemini",
            project_id=DUMMY_PROJECT_ID,
            tool_backend="invalid-backend",
        )

    with pytest.raises(TypeError, match="dispatch"):
        run_react_agent(
            question="Check DAU.",
            provider="gemini",
            project_id=DUMMY_PROJECT_ID,
            tool_backend="mcp",
            tool_executor=object(),
        )


def test_mcp_adapter_streamable_http_transport_and_react_forwarding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify streamable-http client wiring and run_react_agent parameter forwarding."""
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [{"metric_date_jst": "2026-12-06", "dau": 31000}],
        bytes_billed=10 * 1024 * 1024,
    )
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )
    observed_urls: list[str] = []

    @asynccontextmanager
    async def _fake_streamable_http_client(url: str) -> Any:
        observed_urls.append(url)
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            client_read, client_write = client_streams
            server_read, server_write = server_streams
            raw_server = server._mcp_server
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    lambda: raw_server.run(
                        server_read,
                        server_write,
                        raw_server.create_initialization_options(),
                    )
                )
                try:
                    yield client_read, client_write, (lambda: "http-session-1")
                finally:
                    tg.cancel_scope.cancel()

    monkeypatch.setattr(mcp_client, "streamable_http_client", _fake_streamable_http_client)

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        if step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "http_sql_1",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT metric_date_jst, dau "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` "
                                "ORDER BY metric_date_jst DESC LIMIT 1"
                            )
                        },
                    }
                ],
            )
        return _ModelTurnOutput(text="Streamable HTTP DAU: 31,000.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    result = run_react_agent(
        question="Report latest DAU via streamable-http.",
        provider="gemini",
        project_id=DUMMY_PROJECT_ID,
        tool_backend="mcp",
        mcp_server_url="http://mcp-server:8090/mcp",
        mcp_transport="streamable-http",
    )

    assert observed_urls == ["http://mcp-server:8090/mcp"]
    assert result["answer"] == "Streamable HTTP DAU: 31,000."
    assert result["tool_backend"] == "mcp"
    assert result["bytes_billed_total"] == 10 * 1024 * 1024
    assert result["tool_trace"][0]["backend"] == "mcp"


def test_mcp_adapter_real_stdio_roundtrip_offline() -> None:
    """Verify real `python -m mcp_server --transport stdio` subprocess roundtrip offline."""
    with McpToolAdapter(
        transport="stdio",
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_location="asia-northeast1",
    ) as adapter:
        metrics_json = adapter.dispatch("get_semantic_metrics", {"query": "ARPPU"})
        metrics_payload = json.loads(metrics_json)
        assert metrics_payload["match_count"] >= 1
        assert metrics_payload["metrics"][0]["name"] == "arppu_jpy"

        with pytest.raises(SecurityViolationError):
            adapter.dispatch(
                "execute_readonly_bigquery",
                {"sql": f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"},
            )


def test_dockerfile_compose_and_mcp_example_structure_and_security() -> None:
    """Validate Dockerfile, docker-compose.yml, and .mcp.json.example structure & redlines."""
    # 1. Dockerfile
    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY mcp_server/ ./mcp_server/" in dockerfile_text
    assert (
        'CMD ["streamlit", "run", "ai_demo/app.py", '
        '"--server.port=8080", "--server.address=0.0.0.0", "--server.headless=true"]'
    ) in dockerfile_text

    # 2. docker-compose.yml
    compose_raw = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for token in FORBIDDEN_CREDENTIAL_TOKENS:
        assert token not in compose_raw
    compose = yaml.safe_load(compose_raw)
    services = compose["services"]

    agent_env = services["agent-ui"]["environment"]
    assert agent_env["TOOL_BACKEND"] == "${TOOL_BACKEND:-local}"
    assert agent_env["MCP_SERVER_URL"] == "${MCP_SERVER_URL:-}"

    assert "mcp-server" in services
    mcp_svc = services["mcp-server"]
    assert mcp_svc["build"] == "."
    assert mcp_svc["profiles"] == ["mcp"]
    assert mcp_svc["command"] == [
        "python",
        "-m",
        "mcp_server",
        "--transport",
        "streamable-http",
        "--host",
        "0.0.0.0",
        "--port",
        "8090",
    ]
    assert mcp_svc["ports"] == ["127.0.0.1:8090:8090"]
    mcp_env = mcp_svc["environment"]
    assert mcp_env["GAME_ID"] == "${GAME_ID:-chrono_quest}"
    assert mcp_env["GCP_PROJECT_ID"] == "${GCP_PROJECT_ID:-}"
    assert mcp_env["BQ_LOCATION"] == "${BQ_LOCATION:-asia-northeast1}"
    assert mcp_env["GOOGLE_APPLICATION_CREDENTIALS"] == (
        "/root/.config/gcloud/application_default_credentials.json"
    )
    assert "${GCLOUD_ADC_DIR:-~/.config/gcloud}:/root/.config/gcloud:ro" in mcp_svc["volumes"]

    # 3. .mcp.json.example
    mcp_example_path = PROJECT_ROOT / ".mcp.json.example"
    assert mcp_example_path.is_file()
    mcp_example_raw = mcp_example_path.read_text(encoding="utf-8")
    for token in FORBIDDEN_CREDENTIAL_TOKENS:
        assert token not in mcp_example_raw
    mcp_example = json.loads(mcp_example_raw)
    server_cfg = mcp_example["mcpServers"]["liveops-agent"]
    assert server_cfg["command"] == "uv"
    assert server_cfg["args"] == ["run", "python", "-m", "mcp_server", "--transport", "stdio"]
    assert server_cfg["env"]["GAME_ID"] == "chrono_quest"
    assert server_cfg["env"]["GCP_PROJECT_ID"] == "your-gcp-project-id"
    assert mcp_client.DEFAULT_TOOL_BACKEND == "local"


def test_mcp_adapter_unwrap_single_leaf_http_404_exception_group_with_pii_masking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-leaf TaskGroup ExceptionGroup surfaces real HTTP 404 error type with PII masked."""
    req = httpx.Request("POST", "https://mcp.example.run.app/mcp?operator=alice@example.com")
    resp = httpx.Response(status_code=404, request=req)
    http_err = httpx.HTTPStatusError(
        "Client error '404 Not Found' for url "
        "'https://mcp.example.run.app/mcp?operator=alice@example.com'",
        request=req,
        response=resp,
    )

    @asynccontextmanager
    async def _failing_streamable_http_client(url: str, **kwargs: Any) -> Any:
        del url, kwargs
        async with anyio.create_task_group() as tg:

            async def _raise_404() -> None:
                raise http_err

            tg.start_soon(_raise_404)
        yield None, None, None  # pragma: no cover

    monkeypatch.setattr(mcp_client, "streamable_http_client", _failing_streamable_http_client)
    monkeypatch.setattr(mcp_client, "_build_http_auth_headers", lambda url: {})

    with McpToolAdapter(
        server_url="https://mcp.example.run.app/mcp",
        transport="streamable-http",
    ) as adapter:
        with pytest.raises(RuntimeError) as exc_info:
            adapter.dispatch("get_dbt_schema", {})

    err_msg = str(exc_info.value)
    assert "unhandled errors in a TaskGroup" not in err_msg
    assert "HTTPStatusError" in err_msg
    assert "404 Not Found" in err_msg
    assert "alice@example.com" not in err_msg
    assert "[MASKED_EMAIL]" in err_msg

    # Non-group exceptions pass through _unwrap_exception_group unchanged.
    plain_err = ValueError("plain transport error")
    assert _unwrap_exception_group(plain_err) is plain_err


def test_mcp_adapter_unwrap_nested_multi_leaf_exception_group_and_pii_masking() -> None:
    """Nested multi-leaf BaseExceptionGroup combines masked leaf summaries into RuntimeError."""
    nested_group = BaseExceptionGroup(
        "unhandled errors in a TaskGroup (2 sub-exceptions)",
        [
            ExceptionGroup(
                "inner",
                [
                    ValueError("Upstream host 10.20.30.40 rejected handshake"),
                    ConnectionError("403 Forbidden for 090-1234-5678"),
                ],
            ),
            TimeoutError("Read timeout for vip@example.com"),
        ],
    )

    direct_unwrapped = _unwrap_exception_group(nested_group)
    assert isinstance(direct_unwrapped, RuntimeError)
    direct_msg = str(direct_unwrapped)
    assert "unhandled errors in a TaskGroup" not in direct_msg
    assert "ValueError" in direct_msg
    assert "ConnectionError" in direct_msg
    assert "TimeoutError" in direct_msg
    assert "403 Forbidden" in direct_msg
    for raw_pii in ("10.20.30.40", "090-1234-5678", "vip@example.com"):
        assert raw_pii not in direct_msg
    assert "[MASKED_IP]" in direct_msg
    assert "[MASKED_PHONE]" in direct_msg
    assert "[MASKED_EMAIL]" in direct_msg

    # Also verify dispatch() unwraps BaseExceptionGroup raised during tool invocation.
    def _raise_nested(name: str, args: dict[str, Any]) -> Any:
        del name, args
        raise nested_group

    with McpToolAdapter(call_tool_fn=_raise_nested) as adapter:
        with pytest.raises(RuntimeError) as exc_info:
            adapter.dispatch("get_dbt_schema", {})

    dispatched_msg = str(exc_info.value)
    assert "unhandled errors in a TaskGroup" not in dispatched_msg
    assert "ValueError" in dispatched_msg
    assert "ConnectionError" in dispatched_msg
    assert "TimeoutError" in dispatched_msg
    assert "[MASKED_IP]" in dispatched_msg
    assert "[MASKED_PHONE]" in dispatched_msg
    assert "[MASKED_EMAIL]" in dispatched_msg


def test_mcp_adapter_unwrap_preserves_security_violation_error_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SecurityViolationError inside nested ExceptionGroup must pass through untouched."""
    sec_err = SecurityViolationError("DROP blocked by read-only guardrail")
    nested_sec_group = BaseExceptionGroup(
        "unhandled errors in a TaskGroup (2 sub-exceptions)",
        [
            ExceptionGroup(
                "inner",
                [RuntimeError("noise error"), sec_err],
            ),
            TimeoutError("secondary noise"),
        ],
    )

    # 1. Direct helper returns exact SecurityViolationError instance.
    assert _unwrap_exception_group(nested_sec_group) is sec_err

    # 2. _ensure_portal_session() path unwraps and preserves SecurityViolationError identity.
    @asynccontextmanager
    async def _session_enter_raises_sec() -> Any:
        raise nested_sec_group
        yield None  # pragma: no cover

    with McpToolAdapter(session_context_factory=_session_enter_raises_sec) as enter_adapter:
        with pytest.raises(SecurityViolationError) as enter_exc:
            enter_adapter.dispatch("get_dbt_schema", {})
    assert enter_exc.value is sec_err

    # 3. dispatch() + run_react_agent() path preserves SecurityViolationError & halts loop.
    class _FailingCallSession:
        async def call_tool(self, name: str, **kwargs: Any) -> Any:
            del name, kwargs
            raise nested_sec_group

    @asynccontextmanager
    async def _session_call_raises_sec() -> Any:
        yield _FailingCallSession()

    def _step_calls_tool(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del system_prompt, gemini_contents, timeout_seconds, allow_tools, step_idx
        return _ModelTurnOutput(
            text="",
            tool_calls=[
                {
                    "call_id": "sec_tg_1",
                    "name": "execute_readonly_bigquery",
                    "arguments": {
                        "sql": (
                            f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts."
                            "fct_daily_kpi_summary` LIMIT 1"
                        )
                    },
                }
            ],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _step_calls_tool)
    with McpToolAdapter(session_context_factory=_session_call_raises_sec) as call_adapter:
        with pytest.raises(SecurityViolationError) as react_exc:
            run_react_agent(
                question="Check DAU.",
                provider="gemini",
                project_id=DUMMY_PROJECT_ID,
                tool_backend="mcp",
                tool_executor=call_adapter,
            )
    assert react_exc.value is sec_err
