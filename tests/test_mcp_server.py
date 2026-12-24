"""Offline protocol and unit tests for the controlled LiveOps MCP server."""

from __future__ import annotations

import asyncio
import datetime
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from google.cloud import bigquery
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.semantic_layer as semantic_layer
import ai_demo.text_to_sql_demo as text_to_sql_demo
import mcp_server
import mcp_server.__main__ as mcp_cli
from mcp_server import (
    DEFAULT_MCP_HOST,
    DEFAULT_MCP_PORT,
    SECURITY_VIOLATION_PREFIX,
    LiveOpsMcpRuntime,
    create_mcp_server,
)
from mcp_server.audit import StderrAuditLogger
from mcp_server.server import MCP_SERVER_NAME, extract_session_id

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMMY_PROJECT_ID = "ci-dummy-project"

EXPECTED_TOOL_NAMES = {
    "get_dbt_schema",
    "get_semantic_metrics",
    "execute_readonly_bigquery",
    "search_internal_knowledge",
    "get_jp_appstore_ranking",
    "check_platform_health",
}
EXPECTED_RESOURCE_URIS = {
    "liveops://tenant/config",
    "liveops://semantic/metrics",
    "liveops://dbt/schema",
}
FORBIDDEN_TENANT_CONFIG_KEYS = (
    "project_id",
    "gcp_project",
    "api_key",
    "secret",
    "credentials",
    "service_account",
    "wif_provider",
    "private_key",
    "password",
    "access_token",
)


def _yesterday_jst() -> str:
    """Return yesterday's JST date so fixtures represent up-to-date KPI data."""
    now_jst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    return (now_jst.date() - datetime.timedelta(days=1)).isoformat()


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


def _parse_audit_lines(stderr_text: str) -> list[dict[str, Any]]:
    """Extract structured JSON audit records emitted to stderr."""
    records: list[dict[str, Any]] = []
    for raw_line in stderr_text.splitlines():
        stripped = raw_line.strip()
        if not stripped.startswith("{"):
            continue
        parsed = json.loads(stripped)
        if "tool_name" in parsed and "timestamp_utc" in parsed:
            records.append(parsed)
    return records


def _setup_two_tenant_workspace(root: Path) -> None:
    """Create isolated chrono_quest + star_blade tenant config and KB trees under root."""
    games_root = root / "games"
    games_root.mkdir(parents=True, exist_ok=True)
    (games_root / "registry.yaml").write_text(
        yaml.safe_dump(
            {
                "games": [
                    {
                        "game_id": "chrono_quest",
                        "display_name": "Chrono Quest",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "chrono_quest",
                    },
                    {
                        "game_id": "star_blade",
                        "display_name": "Star Blade",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "star_blade",
                    },
                ]
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    tenants = {
        "chrono_quest": {
            "display_name": "Chrono Quest",
            "focus_stages": ["STG_08", "STG_12"],
            "dau_drop_pct": 15.0,
            "bench": "# Chrono Quest Benchmarks\nUNIQUE_CHRONO_BENCH\n",
            "sop": "# Chrono Quest VIP SOP\nUNIQUE_CHRONO_VIP_SOP\n",
        },
        "star_blade": {
            "display_name": "Star Blade",
            "focus_stages": ["RAID_99"],
            "dau_drop_pct": 12.0,
            "bench": "# Star Blade Benchmarks\nUNIQUE_STAR_BLADE_BENCH\n",
            "sop": (
                "# Star Blade VIP SOP\n"
                "Compensate 500 Star Gems. Contact vip.ops@example.com or 090-9999-8888.\n"
            ),
        },
    }
    for game_id, spec in tenants.items():
        kb_dir = games_root / game_id / "knowledge_base"
        (kb_dir / "internal_docs").mkdir(parents=True, exist_ok=True)
        (games_root / game_id / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "game_id": game_id,
                    "display_name": spec["display_name"],
                    "base_currency": "JPY",
                    "timezone": "Asia/Tokyo",
                    "focus_stages": spec["focus_stages"],
                    "alert_thresholds": {
                        "dau_drop_pct": spec["dau_drop_pct"],
                        "revenue_drop_pct": 20.0,
                    },
                    "appstore_watchlist_keywords": [spec["display_name"]],
                    "knowledge_base_dir": "knowledge_base",
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        (kb_dir / "game_ops_benchmarks.md").write_text(spec["bench"], encoding="utf-8")
        (kb_dir / "internal_docs" / "cs_vip_retention_sop.md").write_text(
            spec["sop"], encoding="utf-8"
        )
        (kb_dir / "internal_docs" / "auto_insights_log.md").write_text(
            f"# {spec['display_name']} Auto Insights\n", encoding="utf-8"
        )


@pytest.fixture(autouse=True)
def _isolate_env_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure every test runs offline with clean env vars and empty App Store cache."""
    monkeypatch.delenv("GAME_ID", raising=False)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("BQ_LOCATION", raising=False)
    text_to_sql_demo._APPSTORE_RANKING_CACHE.clear()


def test_package_exports_and_server_defaults() -> None:
    """Verify public exports and default host/port/prefix constants."""
    assert DEFAULT_MCP_HOST == "127.0.0.1"
    assert DEFAULT_MCP_PORT == 8090
    assert SECURITY_VIOLATION_PREFIX == "[SECURITY_VIOLATION]"
    assert set(mcp_server.__all__) == {
        "DEFAULT_MCP_HOST",
        "DEFAULT_MCP_PORT",
        "SECURITY_VIOLATION_PREFIX",
        "LiveOpsMcpRuntime",
        "create_mcp_server",
    }


def test_mcp_protocol_tools_and_resources_registration_and_reads(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify 6 tools, 3 resources, schemas, annotations, and non-sensitive tenant resource."""
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
    )

    async def _run_protocol_checks() -> dict[str, Any]:
        async with create_connected_server_and_client_session(server) as session:
            tools_result = await session.list_tools()
            resources_result = await session.list_resources()

            tenant_res = await session.read_resource("liveops://tenant/config")
            semantic_res = await session.read_resource("liveops://semantic/metrics")
            schema_res = await session.read_resource("liveops://dbt/schema")
            metrics_call = await session.call_tool("get_semantic_metrics", {"query": "ARPPU"})
            schema_call = await session.call_tool("get_dbt_schema", {})

            return {
                "tools": tools_result.tools,
                "resources": resources_result.resources,
                "tenant_json": tenant_res.contents[0].text,
                "semantic_md": semantic_res.contents[0].text,
                "dbt_schema_yml": schema_res.contents[0].text,
                "metrics_call_text": metrics_call.content[0].text,
                "schema_call_text": schema_call.content[0].text,
            }

    out = asyncio.run(_run_protocol_checks())
    captured = capsys.readouterr()
    assert captured.out == ""

    assert server.name == MCP_SERVER_NAME
    tools_by_name = {tool.name: tool for tool in out["tools"]}
    assert set(tools_by_name.keys()) == EXPECTED_TOOL_NAMES

    for tool in out["tools"]:
        props = tool.inputSchema.get("properties", {})
        assert "ctx" not in props
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False

    assert "game_id" not in tools_by_name["search_internal_knowledge"].inputSchema.get(
        "properties", {}
    )
    assert tools_by_name["execute_readonly_bigquery"].inputSchema.get("required") == ["sql"]

    resources_by_uri = {str(res.uri): res for res in out["resources"]}
    assert set(resources_by_uri.keys()) == EXPECTED_RESOURCE_URIS

    tenant_payload = json.loads(out["tenant_json"])
    assert tenant_payload["game_id"] == "chrono_quest"
    assert tenant_payload["display_name"] == "Chrono Quest"
    assert tenant_payload["base_currency"] == "JPY"
    assert tenant_payload["timezone"] == "Asia/Tokyo"
    assert "STG_08" in tenant_payload["focus_stages"]
    lowered_tenant_blob = out["tenant_json"].lower()
    for forbidden in FORBIDDEN_TENANT_CONFIG_KEYS:
        assert forbidden not in lowered_tenant_blob
    assert DUMMY_PROJECT_ID not in out["tenant_json"]

    expected_md = semantic_layer.format_semantic_metrics_for_prompt()
    assert out["semantic_md"] == expected_md
    assert "SAFE_DIVIDE" in out["semantic_md"]

    assert "fct_daily_kpi_summary" in out["dbt_schema_yml"]
    assert "mart_ai_player_churn_context" in out["schema_call_text"]

    metrics_payload = json.loads(out["metrics_call_text"])
    assert metrics_payload["query"] == "ARPPU"
    assert metrics_payload["match_count"] >= 1
    assert metrics_payload["metrics"][0]["name"] == "arppu_jpy"

    audit_records = _parse_audit_lines(captured.err)
    assert [r["tool_name"] for r in audit_records] == ["get_semantic_metrics", "get_dbt_schema"]
    assert all(r["status"] == "ok" for r in audit_records)


@pytest.mark.parametrize(
    "unsafe_sql",
    [
        f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`",
        f"DELETE FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` WHERE 1=1",
        f"UPDATE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` SET dau = 0 WHERE 1=1",
        f"SELECT user_id FROM `{DUMMY_PROJECT_ID}.raw_game_ops.events` LIMIT 5",
        "SELECT user_id FROM `other-project-id.analytics_marts.fct_daily_kpi_summary` LIMIT 5",
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`; DROP TABLE t",
        f"SELECT job_id FROM `{DUMMY_PROJECT_ID}.region-asia-northeast1.INFORMATION_SCHEMA.JOBS`",
    ],
)
def test_readonly_sql_guardrail_blocks_unsafe_queries_via_mcp(
    unsafe_sql: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify destructive/illegal-dataset/cross-project SQL returns [SECURITY_VIOLATION] cleanly."""
    bq_client = MagicMock()
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )

    async def _call() -> str:
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("execute_readonly_bigquery", {"sql": unsafe_sql})
            return result.content[0].text

    response_text = asyncio.run(_call())
    captured = capsys.readouterr()

    assert captured.out == ""
    assert response_text.startswith(f"{SECURITY_VIOLATION_PREFIX} ")
    assert "Traceback" not in response_text
    payload = json.loads(response_text[len(SECURITY_VIOLATION_PREFIX) + 1 :])
    assert payload["error"] == "security_violation"
    assert payload["tool"] == "execute_readonly_bigquery"
    bq_client.query.assert_not_called()

    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 1
    assert audit_records[0]["status"] == "security_violation"
    assert audit_records[0]["bytes_billed"] == 0


def test_mcp_select_star_returns_validation_retry_and_limit_via_mcp(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify SELECT * via MCP returns recoverable SQL Validation Error retries then limit."""
    bq_client = MagicMock()
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )
    select_star_sql = (
        f"SELECT * FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    async def _call_thrice() -> list[str]:
        async with create_connected_server_and_client_session(server) as session:
            outs = []
            for _ in range(3):
                res = await session.call_tool("execute_readonly_bigquery", {"sql": select_star_sql})
                outs.append(res.content[0].text)
            return outs

    outputs = asyncio.run(_call_thrice())
    captured = capsys.readouterr()

    assert captured.out == ""
    assert outputs[0].startswith("SQL Validation Error (retry 1/2):")
    assert outputs[1].startswith("SQL Validation Error (retry 2/2):")
    assert outputs[2].startswith("SQL Validation Error (Retry Limit Reached):")
    bq_client.query.assert_not_called()

    audit_records = _parse_audit_lines(captured.err)
    assert [r["status"] for r in audit_records] == [
        "sql_validation_retry",
        "sql_validation_retry",
        "sql_error_limit",
    ]


def test_budget_caps_100mb_10mb_floor_3_queries_and_2_error_retries() -> None:
    """Verify 100 MB cap, 10 MB floor, 3-query max, and 2 SQL retry limits."""
    # 1. 100 MB cumulative cap & 10 MB minimum remaining floor
    bq_client_bytes = MagicMock()
    observed_max_bytes: list[int] = []

    def _bytes_side_effect(
        sql: str,
        job_config: bigquery.QueryJobConfig | None = None,
    ) -> MagicMock:
        assert job_config is not None
        observed_max_bytes.append(int(job_config.maximum_bytes_billed))
        if len(observed_max_bytes) == 1:
            return _make_query_job([{"dau": 1000}], bytes_billed=60 * 1024 * 1024)
        return _make_query_job([{"dau": 1100}], bytes_billed=35 * 1024 * 1024)

    bq_client_bytes.query.side_effect = _bytes_side_effect
    runtime_bytes = LiveOpsMcpRuntime(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client_bytes,
    )
    valid_sql = (
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    res1 = json.loads(runtime_bytes.execute_readonly_bigquery(valid_sql, session_id="bytes_sess"))
    res2 = json.loads(runtime_bytes.execute_readonly_bigquery(valid_sql, session_id="bytes_sess"))
    res3 = runtime_bytes.execute_readonly_bigquery(valid_sql, session_id="bytes_sess")

    assert observed_max_bytes == [100 * 1024 * 1024, 40 * 1024 * 1024]
    assert res1["remaining_bytes_budget"] == 40 * 1024 * 1024
    assert res2["remaining_bytes_budget"] == 5 * 1024 * 1024
    assert res3.startswith("Budget Error: Remaining BigQuery billing budget")
    assert "10 MB minimum" in res3
    assert bq_client_bytes.query.call_count == 2

    # 2. Max 3 SQL queries per session
    bq_client_count = MagicMock()
    bq_client_count.query.return_value = _make_query_job(
        [{"dau": 2000}],
        bytes_billed=10 * 1024 * 1024,
    )
    runtime_count = LiveOpsMcpRuntime(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client_count,
    )
    for _ in range(3):
        ok_payload = json.loads(
            runtime_count.execute_readonly_bigquery(valid_sql, session_id="count_sess")
        )
        assert ok_payload["row_count"] == 1
    blocked_count = runtime_count.execute_readonly_bigquery(valid_sql, session_id="count_sess")
    assert blocked_count.startswith("Budget Error: Maximum SQL query limit (3)")
    assert bq_client_count.query.call_count == 3

    # 3. Max 2 SQL execution retries
    bq_client_err = MagicMock()
    bq_client_err.query.side_effect = RuntimeError("Unrecognized name: bad_col")
    runtime_err = LiveOpsMcpRuntime(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client_err,
    )
    e1 = runtime_err.execute_readonly_bigquery(valid_sql, session_id="err_sess")
    e2 = runtime_err.execute_readonly_bigquery(valid_sql, session_id="err_sess")
    e3 = runtime_err.execute_readonly_bigquery(valid_sql, session_id="err_sess")
    e4 = runtime_err.execute_readonly_bigquery(valid_sql, session_id="err_sess")
    assert "SQL Execution Error (retry 1/2)" in e1
    assert "SQL Execution Error (retry 2/2)" in e2
    assert "SQL Execution Error (Retry Limit Reached)" in e3
    assert "SQL Execution Error (Retry Limit Reached)" in e4
    assert bq_client_err.query.call_count == 3


def test_multi_session_budget_isolation_across_mcp_client_sessions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exhausting budget in ClientSession A must not affect ClientSession B."""
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [{"dau": 3000}],
        bytes_billed=15 * 1024 * 1024,
    )
    server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )
    valid_sql = (
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    async def _run_two_sessions() -> tuple[list[str], str]:
        async with create_connected_server_and_client_session(server) as session_a:
            a_outputs = []
            for _ in range(4):
                res = await session_a.call_tool("execute_readonly_bigquery", {"sql": valid_sql})
                a_outputs.append(res.content[0].text)

        async with create_connected_server_and_client_session(server) as session_b:
            res_b = await session_b.call_tool("execute_readonly_bigquery", {"sql": valid_sql})
            b_output = res_b.content[0].text

        return a_outputs, b_output

    a_outputs, b_output = asyncio.run(_run_two_sessions())
    captured = capsys.readouterr()

    assert captured.out == ""
    assert json.loads(a_outputs[0])["cumulative_bytes_billed"] == 15 * 1024 * 1024
    assert json.loads(a_outputs[2])["cumulative_bytes_billed"] == 45 * 1024 * 1024
    assert a_outputs[3].startswith("Budget Error: Maximum SQL query limit (3)")

    b_payload = json.loads(b_output)
    assert b_payload["cumulative_bytes_billed"] == 15 * 1024 * 1024
    assert b_payload["remaining_bytes_budget"] == 85 * 1024 * 1024
    assert bq_client.query.call_count == 4

    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 5
    session_ids = {r["session_id"] for r in audit_records}
    assert len(session_ids) == 2


def test_pii_masking_in_tool_outputs_resources_and_stderr_audit_logs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify email, JP/international phone, and IPv4 masking in tools, resources, and stderr."""
    raw_email = "vip.taro@example.co.jp"
    raw_jp_phone = "090-1234-5678"
    raw_intl_phone = "+81-80-2222-3333"
    raw_ipv4 = "203.0.113.42"
    raw_tokens = (raw_email, raw_jp_phone, raw_intl_phone, raw_ipv4)

    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [
            {
                "user_id": "u_1001",
                "ticket_message": (
                    f"Player {raw_email} from {raw_ipv4} called "
                    f"{raw_jp_phone} and {raw_intl_phone}."
                ),
            }
        ],
        bytes_billed=10 * 1024 * 1024,
    )

    marts_dir = tmp_path / "dbt_project" / "models" / "marts"
    marts_dir.mkdir(parents=True)
    (marts_dir / "schema.yml").write_text(
        (
            f"version: 2\nmodels:\n  - name: fct_test\n"
            f"    description: Owner {raw_email} ({raw_ipv4})\n"
        ),
        encoding="utf-8",
    )
    _setup_two_tenant_workspace(tmp_path)

    runtime = LiveOpsMcpRuntime(
        game_id="star_blade",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
        project_root=tmp_path,
    )

    sql_result = runtime.execute_readonly_bigquery(
        (
            "SELECT user_id, ticket_message "
            f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.mart_ai_player_churn_context` LIMIT 5"
        ),
        session_id=f"sess_{raw_email}",
    )
    bad_sql_result = runtime.execute_readonly_bigquery(
        f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` -- {raw_ipv4}",
        session_id="sess_sec",
    )
    bad_ref_result = runtime.execute_readonly_bigquery(
        f"SELECT user_id FROM `bad-proj-{raw_ipv4}.analytics_marts.fct_daily_kpi_summary`",
        session_id="sess_sec2",
    )
    kb_result = runtime.search_internal_knowledge("VIP")
    schema_resource_text = runtime.read_dbt_schema_resource()

    captured = capsys.readouterr()
    assert captured.out == ""

    for output_blob in (
        sql_result,
        bad_sql_result,
        bad_ref_result,
        kb_result,
        schema_resource_text,
        captured.err,
    ):
        for token in raw_tokens:
            assert token not in output_blob

    assert "[MASKED_EMAIL]" in sql_result
    assert "[MASKED_IP]" in sql_result
    assert "[MASKED_PHONE]" in sql_result
    assert "u_1001" in sql_result
    assert "[MASKED_EMAIL]" in kb_result
    assert "[MASKED_PHONE]" in kb_result
    assert "[MASKED_EMAIL]" in schema_resource_text
    assert "[MASKED_IP]" in schema_resource_text

    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 4
    required_keys = {
        "timestamp_utc",
        "game_id",
        "session_id",
        "tool_name",
        "status",
        "bytes_billed",
        "masked_pii_count",
        "elapsed_ms",
    }
    for rec in audit_records:
        assert required_keys.issubset(rec.keys())
        assert rec["game_id"] == "star_blade"

    sql_audit = audit_records[0]
    assert sql_audit["tool_name"] == "execute_readonly_bigquery"
    assert sql_audit["status"] == "ok"
    assert sql_audit["bytes_billed"] == 10 * 1024 * 1024
    assert sql_audit["masked_pii_count"] >= 4
    assert "[MASKED_EMAIL]" in sql_audit["session_id"]


def test_audit_logger_rejects_stdout() -> None:
    """StderrAuditLogger must refuse writing to sys.stdout even if explicitly passed."""
    logger = StderrAuditLogger(stream=sys.stdout)
    with pytest.raises(RuntimeError, match="sys.stdout"):
        logger.log(
            game_id="chrono_quest",
            session_id="default",
            tool_name="get_dbt_schema",
            status="ok",
        )


def test_tenant_isolation_for_knowledge_ranking_and_health_thresholds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify KB tenant lock, ranking limit clamping, and health dau_drop_pct + 403 fallback."""
    _setup_two_tenant_workspace(tmp_path)

    observed_limits: list[int] = []

    def _fake_ranking(limit: int = 20) -> str:
        observed_limits.append(limit)
        return f"### Japan App Store Top {limit} Grossing Games\n1. **Star Blade** — Studio"

    monkeypatch.setattr(react_liveops_agent, "fetch_jp_appstore_top_grossing_games", _fake_ranking)

    def _health_bq_side_effect(
        sql: str,
        job_config: bigquery.QueryJobConfig | None = None,
    ) -> MagicMock:
        if "JOBS_BY_PROJECT" in sql:
            exc = RuntimeError("403 Access Denied: JOBS_BY_PROJECT requires project viewer")
            exc.code = 403  # type: ignore[attr-defined]
            raise exc
        if "JOBS_BY_USER" in sql:
            return _make_query_job(
                [{"job_id": "job_1", "statement_type": "SELECT", "total_bytes_billed": 1024}],
                bytes_billed=0,
            )
        # 14% DAU drop (1000 -> 860): triggers WARNING on star_blade (12%), OK on chrono_quest (15%)
        return _make_query_job(
            [
                {
                    "total_rows": 30,
                    "latest_date_jst": _yesterday_jst(),
                    "latest_dau": 860,
                    "prev_7d_avg_dau": 1000.0,
                }
            ],
            bytes_billed=0,
        )

    bq_client = MagicMock()
    bq_client.query.side_effect = _health_bq_side_effect

    server_sb = create_mcp_server(
        game_id="star_blade",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
        project_root=tmp_path,
    )

    async def _run_tools() -> dict[str, str]:
        async with create_connected_server_and_client_session(server_sb) as session:
            # Even if an adversarial caller attempts to pass game_id="chrono_quest", it is ignored.
            kb_res = await session.call_tool(
                "search_internal_knowledge",
                {"query": "Chrono", "game_id": "chrono_quest"},
            )
            rank_low = await session.call_tool("get_jp_appstore_ranking", {"limit": -5})
            rank_high = await session.call_tool("get_jp_appstore_ranking", {"limit": 999})
            health_res = await session.call_tool("check_platform_health", {})
            return {
                "kb": kb_res.content[0].text,
                "rank_low": rank_low.content[0].text,
                "rank_high": rank_high.content[0].text,
                "health": health_res.content[0].text,
            }

    outputs = asyncio.run(_run_tools())

    assert "Star Blade" in outputs["kb"]
    assert "game_ops_benchmarks.md" in outputs["kb"]
    assert "UNIQUE_STAR_BLADE_BENCH" not in outputs["kb"]
    assert "UNIQUE_CHRONO_BENCH" not in outputs["kb"]
    assert "UNIQUE_CHRONO_VIP_SOP" not in outputs["kb"]

    assert observed_limits == [1, 50]
    assert "Top 1 Grossing" in outputs["rank_low"]
    assert "Top 50 Grossing" in outputs["rank_high"]

    sb_health = json.loads(outputs["health"])
    assert sb_health["data_freshness"]["status"] == "WARNING"
    assert "12.0%" in sb_health["data_freshness"]["summary"]
    assert sb_health["bigquery_anomalies"]["status"] == "OK"
    assert sb_health["bigquery_anomalies"]["scope"] == "JOBS_BY_USER (403 fallback)"

    # Same 14% drop stays OK under chrono_quest (threshold 15.0%)
    runtime_cq = LiveOpsMcpRuntime(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
        project_root=tmp_path,
    )
    cq_health = json.loads(runtime_cq.check_platform_health())
    assert cq_health["data_freshness"]["status"] == "OK"


def test_lazy_bigquery_client_init_avoids_credentials_until_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server startup and non-BQ/blocked calls must never instantiate bigquery.Client."""

    def _fail_bq_init(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("bigquery.Client must not be constructed during offline/blocked calls")

    monkeypatch.setattr("mcp_server.server.bigquery.Client", _fail_bq_init)

    server = create_mcp_server(game_id="chrono_quest", project_id=DUMMY_PROJECT_ID)

    async def _exercise_non_bq() -> tuple[str, str, str]:
        async with create_connected_server_and_client_session(server) as session:
            metrics = await session.call_tool("get_semantic_metrics", {"query": "stage_fail"})
            blocked = await session.call_tool(
                "execute_readonly_bigquery",
                {"sql": f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"},
            )
            cfg_res = await session.read_resource("liveops://tenant/config")
            return (
                metrics.content[0].text,
                blocked.content[0].text,
                cfg_res.contents[0].text,
            )

    metrics_txt, blocked_txt, cfg_txt = asyncio.run(_exercise_non_bq())
    assert "stage_fail_rate" in metrics_txt
    assert blocked_txt.startswith(f"{SECURITY_VIOLATION_PREFIX} ")
    assert json.loads(cfg_txt)["game_id"] == "chrono_quest"


def test_cli_entrypoint_parser_env_wiring_and_stdio_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify CLI parser defaults, env var wiring, error handling, and real stdio MCP session."""
    parser = mcp_cli.build_parser()
    defaults = parser.parse_args([])
    assert defaults.transport == "stdio"
    assert defaults.host == DEFAULT_MCP_HOST
    assert defaults.port == DEFAULT_MCP_PORT

    http_args = parser.parse_args(
        ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9090"]
    )
    assert http_args.transport == "streamable-http"
    assert http_args.host == "0.0.0.0"
    assert http_args.port == 9090

    captured_calls: dict[str, Any] = {}

    class _DummyServer:
        def run(self, *, transport: str) -> None:
            captured_calls["transport"] = transport

    def _fake_create_server(**kwargs: Any) -> _DummyServer:
        captured_calls["create_kwargs"] = kwargs
        return _DummyServer()

    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("BQ_LOCATION", "asia-northeast1")
    monkeypatch.setattr(mcp_cli, "create_mcp_server", _fake_create_server)

    exit_code = mcp_cli.main(["--transport", "streamable-http", "--port", "8095"])
    assert exit_code == 0
    assert captured_calls["transport"] == "streamable-http"
    assert captured_calls["create_kwargs"]["game_id"] == "chrono_quest"
    assert captured_calls["create_kwargs"]["project_id"] == DUMMY_PROJECT_ID
    assert captured_calls["create_kwargs"]["bq_location"] == "asia-northeast1"
    assert captured_calls["create_kwargs"]["port"] == 8095

    # Invalid GAME_ID fails cleanly to stderr with empty stdout
    monkeypatch.undo()
    monkeypatch.setenv("GAME_ID", "invalid-game-id")
    bad_code = mcp_cli.main([])
    bad_out = capsys.readouterr()
    assert bad_code == 1
    assert bad_out.out == ""
    assert "Error starting LiveOps MCP server" in bad_out.err

    # Real stdio JSON-RPC subprocess handshake (100% offline)
    async def _run_stdio_handshake() -> tuple[set[str], set[str], str]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_server", "--transport", "stdio"],
            cwd=str(PROJECT_ROOT),
            env={
                **get_default_environment(),
                "GAME_ID": "chrono_quest",
                "GCP_PROJECT_ID": DUMMY_PROJECT_ID,
                "BQ_LOCATION": "asia-northeast1",
            },
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                resources_resp = await session.list_resources()
                cfg_resp = await session.read_resource("liveops://tenant/config")
                return (
                    {t.name for t in tools_resp.tools},
                    {str(r.uri) for r in resources_resp.resources},
                    cfg_resp.contents[0].text,
                )

    tool_names, resource_uris, cfg_json = asyncio.run(_run_stdio_handshake())
    assert tool_names == EXPECTED_TOOL_NAMES
    assert resource_uris == EXPECTED_RESOURCE_URIS
    assert json.loads(cfg_json)["game_id"] == "chrono_quest"


def test_game_id_resolution_session_extraction_and_missing_project_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify game_id precedence, session_id extraction, semantic search, and no-project guard."""
    _setup_two_tenant_workspace(tmp_path)

    # 1. Default -> chrono_quest
    rt_default = LiveOpsMcpRuntime(project_root=tmp_path)
    assert rt_default.game_id == "chrono_quest"

    # 2. Env GAME_ID -> star_blade; explicit arg overrides env
    monkeypatch.setenv("GAME_ID", "star_blade")
    rt_env = LiveOpsMcpRuntime(project_root=tmp_path)
    assert rt_env.game_id == "star_blade"
    rt_explicit = LiveOpsMcpRuntime(game_id="chrono_quest", project_root=tmp_path)
    assert rt_explicit.game_id == "chrono_quest"

    with pytest.raises(ValueError):
        LiveOpsMcpRuntime(game_id="../invalid", project_root=tmp_path)

    # 3. Missing GCP_PROJECT_ID without injected bq_client returns safe error JSON (no traceback)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    rt_no_proj = LiveOpsMcpRuntime(project_root=tmp_path)
    sql_err = json.loads(
        rt_no_proj.execute_readonly_bigquery(
            "SELECT metric_date_jst FROM analytics_marts.fct_daily_kpi_summary LIMIT 5"
        )
    )
    assert sql_err["error"] == "configuration_error"
    health_err = json.loads(rt_no_proj.check_platform_health())
    assert health_err["error"] == "configuration_error"

    # 4. Semantic metrics full list & Japanese keyword search
    all_metrics = json.loads(rt_no_proj.get_semantic_metrics(""))
    assert all_metrics["match_count"] == 8
    ja_metrics = json.loads(rt_no_proj.get_semantic_metrics("課金"))
    assert {"paying_users", "arppu_jpy", "payer_conversion_rate"}.issubset(
        {m["name"] for m in ja_metrics["metrics"]}
    )

    # 5. extract_session_id covers None, outside-request, meta, HTTP headers, and session obj
    assert extract_session_id(None) == "default"

    class _OutsideCtx:
        @property
        def request_context(self) -> Any:
            raise ValueError("outside request")

    assert extract_session_id(_OutsideCtx()) == "default"  # type: ignore[arg-type]

    meta_ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            meta=SimpleNamespace(session_id="meta-sess-42", client_id=None),
            request=None,
            session=None,
        )
    )
    assert extract_session_id(meta_ctx) == "meta-sess-42"  # type: ignore[arg-type]

    hdr_ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            meta=None,
            request=SimpleNamespace(headers={"mcp-session-id": "http-sess-99"}),
            session=None,
        )
    )
    assert extract_session_id(hdr_ctx) == "http-sess-99"  # type: ignore[arg-type]

    sess_obj_a = SimpleNamespace()
    obj_ctx_a = SimpleNamespace(
        request_context=SimpleNamespace(meta=None, request=None, session=sess_obj_a)
    )
    sid_a1 = extract_session_id(obj_ctx_a)  # type: ignore[arg-type]
    sid_a2 = extract_session_id(obj_ctx_a)  # type: ignore[arg-type]
    assert sid_a1.startswith("mcp-session-")
    assert sid_a1 == sid_a2

    del obj_ctx_a, sess_obj_a
    sess_obj_b = SimpleNamespace()
    obj_ctx_b = SimpleNamespace(
        request_context=SimpleNamespace(meta=None, request=None, session=sess_obj_b)
    )
    sid_b = extract_session_id(obj_ctx_b)  # type: ignore[arg-type]
    assert sid_b.startswith("mcp-session-")
    assert sid_b != sid_a1
