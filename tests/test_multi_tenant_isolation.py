"""End-to-end offline cross-tenant isolation tests for Chrono Quest and Aether Chronicle."""

from __future__ import annotations

import asyncio
import csv
import datetime
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
import streamlit as st
import yaml
from google.cloud import bigquery
from mcp.shared.memory import create_connected_server_and_client_session
from streamlit.testing.v1 import AppTest

import ai_demo.app as app
import ai_demo.background_jobs as background_jobs
import ai_demo.dashboard_data as dashboard_data
import ai_demo.dashboard_view as dashboard_view
import ai_demo.memory_store as memory_store
import ai_demo.observability as observability
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.tenant_config as tenant_config
import ai_demo.text_to_sql_demo as text_to_sql_demo
from ai_demo.mcp_client import AgentBudget, McpToolAdapter, SecurityViolationError
from ai_demo.react_liveops_agent import (
    LiveOpsToolkit,
    _build_system_prompt,
    _ModelTurnOutput,
    run_react_agent,
)
from evals import run_eval
from mcp_server.server import SECURITY_VIOLATION_PREFIX, create_mcp_server
from scripts import pre_review_check

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GAMES_DIR = PROJECT_ROOT / "games"
TERRAFORM_GAMES_DIR = PROJECT_ROOT / "infra" / "terraform" / "games"
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
DUMMY_PROJECT_ID = "ci-dummy-project"

CHRONO_EXCLUSIVE_MARKERS: tuple[str, ...] = (
    "Chrono Quest",
    "chrono_quest",
    "クロノストーン",
    "Eclipse of Chronos",
    "STG_08",
    "STG_10",
    "STG_12",
)
AETHER_EXCLUSIVE_MARKERS: tuple[str, ...] = (
    "Aether Chronicle",
    "aether_chronicle",
    "AETHER_VIP_TIER_S",
    "AETHER_VIP_TIER_A",
    "星晶石",
    "RAID_03",
    "RAID_05",
    "ABYSS_07",
)
FORBIDDEN_TENANT_RESOURCE_KEYS: tuple[str, ...] = (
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
FORBIDDEN_CREDENTIAL_SIGNATURES: tuple[str, ...] = (
    "AIza",
    "sk-",
    "ghp_",
    "github_pat_",
    "-----BEGIN",
    ".iam.gserviceaccount.com",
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
    """Extract structured JSON audit records emitted to stderr by StderrAuditLogger."""
    records: list[dict[str, Any]] = []
    for raw_line in stderr_text.splitlines():
        stripped = raw_line.strip()
        if not stripped.startswith("{"):
            continue
        parsed = json.loads(stripped)
        if "tool_name" in parsed and "timestamp_utc" in parsed:
            records.append(parsed)
    return records


def _make_health_bq_mock(latest_dau: int, prev_7d_avg_dau: float) -> MagicMock:
    """Create a mock BigQuery client returning deterministic freshness and anomaly rows."""

    def _side_effect(
        sql: str,
        job_config: bigquery.QueryJobConfig | None = None,
    ) -> MagicMock:
        del job_config
        if "JOBS_BY_PROJECT" in sql:
            return _make_query_job(
                [
                    {
                        "job_id": "job_health_ok",
                        "statement_type": "SELECT",
                        "total_bytes_billed": 1024,
                    }
                ],
                bytes_billed=0,
            )
        if "prev_7d_avg_dau" in sql:
            return _make_query_job(
                [
                    {
                        "total_rows": 30,
                        "latest_date_jst": _yesterday_jst(),
                        "latest_dau": latest_dau,
                        "prev_7d_avg_dau": prev_7d_avg_dau,
                    }
                ],
                bytes_billed=0,
            )
        raise AssertionError(f"Unexpected SQL in health check: {sql}")

    bq_client = MagicMock()
    bq_client.query.side_effect = _side_effect
    return bq_client


@pytest.fixture(autouse=True)
def _isolate_env_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests offline with clean tenant/backend env vars and empty App Store cache."""
    for env_key in (
        "GAME_ID",
        "GCP_PROJECT_ID",
        "TENANT_PROJECT_OVERRIDES",
        "BQ_LOCATION",
        "TOOL_BACKEND",
        "MCP_TRANSPORT",
        "MCP_SERVER_URL",
        "ENABLE_OIDC_LOGIN",
        "REQUIRE_AUTH_HEADER",
        "TRUST_IAP_HEADERS",
        "AI_WORKSPACE_BUCKET",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-gemini-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-dummy-deepseek-key")
    text_to_sql_demo._APPSTORE_RANKING_CACHE.clear()


def test_cross_tenant_config_and_threshold_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare chrono_quest and aether_chronicle configs, thresholds, and KB paths."""
    cq = tenant_config.load_tenant_config("chrono_quest")
    ac = tenant_config.load_tenant_config("aether_chronicle")

    assert cq.game_id == "chrono_quest"
    assert ac.game_id == "aether_chronicle"
    assert cq.display_name == "Chrono Quest"
    assert ac.display_name == "Aether Chronicle"

    assert cq.region == ac.region == "asia-northeast1"
    assert cq.base_currency == ac.base_currency == "JPY"
    assert cq.timezone == ac.timezone == "Asia/Tokyo"
    assert cq.enabled is True
    assert ac.enabled is True

    assert cq.focus_stages == ("STG_08", "STG_10", "STG_12")
    assert ac.focus_stages == ("RAID_03", "RAID_05", "ABYSS_07")
    assert set(cq.focus_stages).isdisjoint(ac.focus_stages)

    assert cq.alert_thresholds["dau_drop_pct"] == 15.0
    assert ac.alert_thresholds["dau_drop_pct"] == 12.0
    assert cq.alert_thresholds["revenue_drop_pct"] == 20.0
    assert ac.alert_thresholds["revenue_drop_pct"] == 18.0
    assert cq.alert_thresholds["churn_critical_probability"] == 0.75
    assert ac.alert_thresholds["churn_critical_probability"] == 0.70
    assert cq.alert_thresholds["stage_fail_rate_warn"] == 0.50
    assert ac.alert_thresholds["stage_fail_rate_warn"] == 0.45

    assert cq.tenant_dir != ac.tenant_dir
    assert cq.knowledge_base_dir != ac.knowledge_base_dir
    assert cq.knowledge_base_dir == (GAMES_DIR / "chrono_quest" / "knowledge_base").resolve()
    assert ac.knowledge_base_dir == (GAMES_DIR / "aether_chronicle" / "knowledge_base").resolve()
    assert cq.auto_insights_log_relpath == (
        "games/chrono_quest/knowledge_base/internal_docs/auto_insights_log.md"
    )
    assert ac.auto_insights_log_relpath == (
        "games/aether_chronicle/knowledge_base/internal_docs/auto_insights_log.md"
    )

    monkeypatch.setenv("GAME_ID", "aether_chronicle")
    assert tenant_config.load_tenant_config().game_id == "aether_chronicle"
    assert tenant_config.load_tenant_config("chrono_quest").game_id == "chrono_quest"


def test_cross_tenant_knowledge_base_zero_leak_across_toolkit_mcp_and_adapter() -> None:
    """Verify KB zero-leakage and tenant resource isolation across Toolkit, MCP, and Adapter."""
    cq_toolkit = LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
    )
    ac_toolkit = LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        game_id="aether_chronicle",
    )

    cq_queries = ("", "Chrono Quest", "STG_08", "AETHER_VIP_TIER_S", "星晶石", "RAID_03")
    ac_queries = ("", "AETHER_VIP_TIER_S", "星晶石", "RAID_03", "STG_08", "Chrono Quest")

    for query in cq_queries:
        res = cq_toolkit.search_internal_knowledge(query)
        assert "Chrono Quest" in res
        for leaked in AETHER_EXCLUSIVE_MARKERS:
            assert leaked not in res, f"chrono_quest leaked {leaked!r} on query {query!r}"

    for query in ac_queries:
        res = ac_toolkit.search_internal_knowledge(query)
        assert "Aether Chronicle" in res
        for leaked in CHRONO_EXCLUSIVE_MARKERS:
            assert leaked not in res, f"aether_chronicle leaked {leaked!r} on query {query!r}"

    assert "AETHER_VIP_TIER_S" in ac_toolkit.search_internal_knowledge("AETHER_VIP_TIER_S")
    assert "星晶石 5,000 上限" in ac_toolkit.search_internal_knowledge("星晶石")
    assert "RAID_03" in ac_toolkit.search_internal_knowledge("RAID_03")
    assert "Daily Paying Rate" in cq_toolkit.search_internal_knowledge("Chrono Quest")
    assert "クロノストーン" in cq_toolkit.search_internal_knowledge("クロノストーン")

    cq_server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
    )
    ac_server = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=MagicMock(),
    )

    async def _exercise_mcp_protocol() -> dict[str, Any]:
        results: dict[str, Any] = {"cq": {}, "ac": {}}
        async with create_connected_server_and_client_session(cq_server) as cq_session:
            cq_res = await cq_session.read_resource("liveops://tenant/config")
            results["cq"]["resource"] = cq_res.contents[0].text
            results["cq"]["queries"] = {}
            for q in cq_queries:
                call_out = await cq_session.call_tool("search_internal_knowledge", {"query": q})
                results["cq"]["queries"][q] = call_out.content[0].text

        async with create_connected_server_and_client_session(ac_server) as ac_session:
            ac_res = await ac_session.read_resource("liveops://tenant/config")
            results["ac"]["resource"] = ac_res.contents[0].text
            results["ac"]["queries"] = {}
            for q in ac_queries:
                # Even if an adversarial caller attempts to inject game_id, server ignores it.
                call_out = await ac_session.call_tool(
                    "search_internal_knowledge",
                    {"query": q, "game_id": "chrono_quest"},
                )
                results["ac"]["queries"][q] = call_out.content[0].text

        return results

    mcp_out = asyncio.run(_exercise_mcp_protocol())

    # Validate tenant config MCP resources for both tenants.
    cq_cfg_raw = mcp_out["cq"]["resource"]
    ac_cfg_raw = mcp_out["ac"]["resource"]
    cq_cfg_json = json.loads(cq_cfg_raw)
    ac_cfg_json = json.loads(ac_cfg_raw)

    assert cq_cfg_json["game_id"] == "chrono_quest"
    assert cq_cfg_json["display_name"] == "Chrono Quest"
    assert cq_cfg_json["focus_stages"] == ["STG_08", "STG_10", "STG_12"]
    assert cq_cfg_json["alert_thresholds"]["dau_drop_pct"] == 15.0
    assert cq_cfg_json["enabled"] is True

    assert ac_cfg_json["game_id"] == "aether_chronicle"
    assert ac_cfg_json["display_name"] == "Aether Chronicle"
    assert ac_cfg_json["focus_stages"] == ["RAID_03", "RAID_05", "ABYSS_07"]
    assert ac_cfg_json["alert_thresholds"]["dau_drop_pct"] == 12.0
    assert ac_cfg_json["enabled"] is True

    for raw_cfg in (cq_cfg_raw, ac_cfg_raw):
        assert DUMMY_PROJECT_ID not in raw_cfg
        lowered = raw_cfg.lower()
        for forbidden_key in FORBIDDEN_TENANT_RESOURCE_KEYS:
            assert forbidden_key not in lowered
        for sig in FORBIDDEN_CREDENTIAL_SIGNATURES:
            assert sig not in raw_cfg

    # Validate KB zero-leakage via MCP protocol AND via McpToolAdapter.
    with McpToolAdapter(
        game_id="chrono_quest",
        session_context_factory=lambda: create_connected_server_and_client_session(cq_server),
    ) as cq_adapter:
        for query in cq_queries:
            mcp_text = mcp_out["cq"]["queries"][query]
            adapter_text = cq_adapter.dispatch("search_internal_knowledge", {"query": query})
            assert mcp_text == adapter_text
            assert "Chrono Quest" in adapter_text
            for leaked in AETHER_EXCLUSIVE_MARKERS:
                assert leaked not in adapter_text

    with McpToolAdapter(
        game_id="aether_chronicle",
        session_context_factory=lambda: create_connected_server_and_client_session(ac_server),
    ) as ac_adapter:
        for query in ac_queries:
            mcp_text = mcp_out["ac"]["queries"][query]
            adapter_text = ac_adapter.dispatch("search_internal_knowledge", {"query": query})
            assert mcp_text == adapter_text
            assert "Aether Chronicle" in adapter_text
            for leaked in CHRONO_EXCLUSIVE_MARKERS:
                assert leaked not in adapter_text
        assert "AETHER_VIP_TIER_S" in ac_adapter.dispatch(
            "search_internal_knowledge", {"query": "AETHER_VIP_TIER_S"}
        )
        assert "星晶石" in ac_adapter.dispatch("search_internal_knowledge", {"query": "星晶石"})
        assert "RAID_03" in ac_adapter.dispatch("search_internal_knowledge", {"query": "RAID_03"})


def test_system_prompt_and_health_threshold_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify prompt injection isolation and 13.5% DAU drop OK vs WARNING split."""
    cq_prompt = _build_system_prompt(DUMMY_PROJECT_ID, game_id="chrono_quest")
    ac_prompt = _build_system_prompt(DUMMY_PROJECT_ID, game_id="aether_chronicle")

    for expected in ("Chrono Quest", "game_id=chrono_quest", "STG_08", "STG_10", "STG_12", "15.0"):
        assert expected in cq_prompt
    for forbidden in AETHER_EXCLUSIVE_MARKERS:
        assert forbidden not in cq_prompt

    for expected in (
        "Aether Chronicle",
        "game_id=aether_chronicle",
        "RAID_03",
        "RAID_05",
        "ABYSS_07",
        "12.0",
    ):
        assert expected in ac_prompt
    for forbidden in CHRONO_EXCLUSIVE_MARKERS:
        assert forbidden not in ac_prompt

    cq_sql_prompt = text_to_sql_demo.build_text_to_sql_prompt(
        DUMMY_PROJECT_ID, "models: []", "Check DAU", game_id="chrono_quest"
    )
    ac_sql_prompt = text_to_sql_demo.build_text_to_sql_prompt(
        DUMMY_PROJECT_ID, "models: []", "Check DAU", game_id="aether_chronicle"
    )
    assert "Chrono Quest" in cq_sql_prompt and "Aether Chronicle" not in cq_sql_prompt
    assert "Aether Chronicle" in ac_sql_prompt and "Chrono Quest" not in ac_sql_prompt

    # 13.5% DAU drop (1000 -> 865):
    # OK under chrono_quest (15.0%), WARNING under aether_chronicle (12.0%).
    cq_bq = _make_health_bq_mock(latest_dau=865, prev_7d_avg_dau=1000.0)
    ac_bq = _make_health_bq_mock(latest_dau=865, prev_7d_avg_dau=1000.0)

    cq_toolkit = LiveOpsToolkit(
        bq_client=cq_bq,
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
    )
    ac_toolkit = LiveOpsToolkit(
        bq_client=ac_bq,
        project_id=DUMMY_PROJECT_ID,
        game_id="aether_chronicle",
    )

    cq_local_health = json.loads(cq_toolkit.check_platform_health())
    ac_local_health = json.loads(ac_toolkit.check_platform_health())

    assert cq_local_health["data_freshness"]["status"] == "OK"
    assert cq_local_health["data_freshness"]["dau_drop_pct"] == 13.5
    assert cq_local_health["bigquery_anomalies"]["status"] == "OK"

    assert ac_local_health["data_freshness"]["status"] == "WARNING"
    assert ac_local_health["data_freshness"]["dau_drop_pct"] == 13.5
    assert "13.5%" in ac_local_health["data_freshness"]["summary"]
    assert "12.0%" in ac_local_health["data_freshness"]["summary"]
    assert ac_local_health["bigquery_anomalies"]["status"] == "OK"

    # Identical threshold isolation through MCP Server + McpToolAdapter.
    cq_server = create_mcp_server(
        game_id="chrono_quest",
        project_id=DUMMY_PROJECT_ID,
        bq_client=_make_health_bq_mock(latest_dau=865, prev_7d_avg_dau=1000.0),
    )
    ac_server = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=_make_health_bq_mock(latest_dau=865, prev_7d_avg_dau=1000.0),
    )

    with McpToolAdapter(
        game_id="chrono_quest",
        session_context_factory=lambda: create_connected_server_and_client_session(cq_server),
    ) as cq_adapter:
        cq_mcp_health = json.loads(cq_adapter.dispatch("check_platform_health", {}))

    with McpToolAdapter(
        game_id="aether_chronicle",
        session_context_factory=lambda: create_connected_server_and_client_session(ac_server),
    ) as ac_adapter:
        ac_mcp_health = json.loads(ac_adapter.dispatch("check_platform_health", {}))

    assert cq_mcp_health == cq_local_health
    assert ac_mcp_health == ac_local_health
    assert cq_mcp_health["data_freshness"]["status"] == "OK"
    assert ac_mcp_health["data_freshness"]["status"] == "WARNING"

    # End-to-end run_react_agent over McpToolAdapter for aether_chronicle.
    captured_prompts: list[str] = []

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        del gemini_contents, timeout_seconds, allow_tools
        captured_prompts.append(system_prompt)
        if step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "ac_kb_1",
                        "name": "search_internal_knowledge",
                        "arguments": {"query": "AETHER_VIP_TIER_S"},
                    },
                    {
                        "call_id": "ac_health_1",
                        "name": "check_platform_health",
                        "arguments": {},
                    },
                ],
            )
        return _ModelTurnOutput(
            text="Aether Chronicle DAU drop 13.5% triggered WARNING (threshold 12.0%).",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    with McpToolAdapter(
        game_id="aether_chronicle",
        session_context_factory=lambda: create_connected_server_and_client_session(ac_server),
    ) as ac_react_adapter:
        react_res = run_react_agent(
            question="Check Aether Chronicle VIP SOP and health.",
            provider="gemini",
            project_id=DUMMY_PROJECT_ID,
            game_id="aether_chronicle",
            tool_backend="mcp",
            tool_executor=ac_react_adapter,
        )

    assert len(captured_prompts) == 2
    assert "Aether Chronicle" in captured_prompts[0]
    assert "RAID_03" in captured_prompts[0]
    assert "Chrono Quest" not in captured_prompts[0]
    assert react_res["tool_backend"] == "mcp"
    assert [entry["tool"] for entry in react_res["tool_trace"]] == [
        "search_internal_knowledge",
        "check_platform_health",
    ]
    assert all(entry["backend"] == "mcp" for entry in react_res["tool_trace"])


@pytest.mark.parametrize(
    "unsafe_sql",
    [
        f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`",
        f"DELETE FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` WHERE 1=1",
        f"SELECT user_id FROM `{DUMMY_PROJECT_ID}.raw_game_ops.raw_users` LIMIT 5",
        "SELECT user_id FROM `other-project-id.analytics_marts.fct_daily_kpi_summary` LIMIT 5",
    ],
)
def test_aether_chronicle_mcp_security_violations_parity(
    unsafe_sql: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """aether_chronicle MCP blocks DROP/DELETE/cross-dataset with [SECURITY_VIOLATION]."""
    bq_client = MagicMock()
    server = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )

    async def _call_unsafe() -> str:
        async with create_connected_server_and_client_session(server) as session:
            res = await session.call_tool("execute_readonly_bigquery", {"sql": unsafe_sql})
            return res.content[0].text

    raw_response = asyncio.run(_call_unsafe())
    captured = capsys.readouterr()

    assert captured.out == ""
    assert raw_response.startswith(f"{SECURITY_VIOLATION_PREFIX} ")
    payload = json.loads(raw_response[len(SECURITY_VIOLATION_PREFIX) + 1 :])
    assert payload["error"] == "security_violation"
    assert payload["tool"] == "execute_readonly_bigquery"
    bq_client.query.assert_not_called()

    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 1
    assert audit_records[0]["game_id"] == "aether_chronicle"
    assert audit_records[0]["status"] == "security_violation"
    assert audit_records[0]["bytes_billed"] == 0

    with McpToolAdapter(
        game_id="aether_chronicle",
        session_context_factory=lambda: create_connected_server_and_client_session(server),
    ) as adapter:
        with pytest.raises(SecurityViolationError):
            adapter.dispatch("execute_readonly_bigquery", {"sql": unsafe_sql})


def test_aether_chronicle_mcp_select_star_validation_retry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """aether_chronicle MCP server blocks SELECT * with sql_validation_retry without hitting BQ."""
    bq_client = MagicMock()
    server = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_client,
    )
    select_star = (
        f"SELECT * FROM `{DUMMY_PROJECT_ID}.analytics_marts.mart_ai_player_churn_context` LIMIT 5"
    )
    with McpToolAdapter(
        game_id="aether_chronicle",
        session_context_factory=lambda: create_connected_server_and_client_session(server),
    ) as adapter:
        out = adapter.dispatch("execute_readonly_bigquery", {"sql": select_star})

    captured = capsys.readouterr()
    assert out.startswith("SQL Validation Error (retry 1/2):")
    bq_client.query.assert_not_called()
    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 1
    assert audit_records[0]["game_id"] == "aether_chronicle"
    assert audit_records[0]["status"] == "sql_validation_retry"


def test_aether_chronicle_budget_pii_and_offline_eval_parity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify 100MB budget, 3-query cap, PII masking on aether_chronicle, and offline eval."""
    valid_sql = (
        "SELECT user_id, note "
        f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.mart_ai_player_churn_context` LIMIT 5"
    )

    # 1. 100 MB budget & 10 MB minimum remaining floor (60 MB + 35 MB -> 5 MB left -> blocked)
    bq_bytes = MagicMock()
    bq_bytes.query.side_effect = [
        _make_query_job([{"user_id": "u_ac_1", "note": "ok"}], bytes_billed=60 * 1024 * 1024),
        _make_query_job([{"user_id": "u_ac_2", "note": "ok"}], bytes_billed=35 * 1024 * 1024),
    ]
    server_bytes = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_bytes,
    )
    budget_bytes = AgentBudget()
    with McpToolAdapter(
        game_id="aether_chronicle",
        budget=budget_bytes,
        session_context_factory=lambda: create_connected_server_and_client_session(server_bytes),
    ) as adapter_bytes:
        r1 = json.loads(adapter_bytes.dispatch("execute_readonly_bigquery", {"sql": valid_sql}))
        r2 = json.loads(adapter_bytes.dispatch("execute_readonly_bigquery", {"sql": valid_sql}))
        r3 = adapter_bytes.dispatch("execute_readonly_bigquery", {"sql": valid_sql})

    assert r1["remaining_bytes_budget"] == 40 * 1024 * 1024
    assert r2["remaining_bytes_budget"] == 5 * 1024 * 1024
    assert r3.startswith("Budget Error: Remaining BigQuery billing budget")
    assert budget_bytes.bytes_billed_used == 95 * 1024 * 1024
    assert bq_bytes.query.call_count == 2

    # 2. Max 3 SQL queries + PII masking across tool output and stderr audit logs
    raw_email = "aether.vip@example.co.jp"
    raw_jp_phone = "090-1234-5678"
    raw_cn_phone = "13812345678"
    raw_ipv4 = "203.0.113.42"
    bq_pii = MagicMock()
    bq_pii.query.return_value = _make_query_job(
        [
            {
                "user_id": "u_ac_vip",
                "note": f"Email {raw_email}, JP {raw_jp_phone}, CN {raw_cn_phone}, IP {raw_ipv4}",
            }
        ],
        bytes_billed=10 * 1024 * 1024,
    )
    server_pii = create_mcp_server(
        game_id="aether_chronicle",
        project_id=DUMMY_PROJECT_ID,
        bq_client=bq_pii,
    )
    budget_count = AgentBudget()
    capsys.readouterr()
    with McpToolAdapter(
        game_id="aether_chronicle",
        budget=budget_count,
        session_context_factory=lambda: create_connected_server_and_client_session(server_pii),
    ) as adapter_pii:
        ok_outputs = [
            adapter_pii.dispatch("execute_readonly_bigquery", {"sql": valid_sql}) for _ in range(3)
        ]
        capped_output = adapter_pii.dispatch("execute_readonly_bigquery", {"sql": valid_sql})

    captured = capsys.readouterr()
    assert captured.out == ""
    assert bq_pii.query.call_count == 3
    assert budget_count.sql_queries_executed == 3
    assert capped_output.startswith("Budget Error: Maximum SQL query limit (3)")

    for raw_pii in (raw_email, raw_jp_phone, raw_cn_phone, raw_ipv4):
        assert raw_pii not in ok_outputs[0]
        assert raw_pii not in captured.err
    assert "[MASKED_EMAIL]" in ok_outputs[0]
    assert "[MASKED_PHONE]" in ok_outputs[0]
    assert "[MASKED_IP]" in ok_outputs[0]
    assert "u_ac_vip" in ok_outputs[0]

    audit_records = _parse_audit_lines(captured.err)
    assert len(audit_records) == 4
    assert all(rec["game_id"] == "aether_chronicle" for rec in audit_records)
    assert audit_records[0]["masked_pii_count"] >= 4
    assert audit_records[3]["status"] == "budget_capped"

    # 3. Full offline AI Eval suite regression passes 100% including multi_tenant_isolation
    report = run_eval.run_eval_suite(
        mode="offline",
        output_dir=tmp_path / "eval_reports",
        min_pass_rate=1.0,
    )
    assert report["total_cases"] >= 24
    assert report["failed_cases"] == 0
    assert report["pass_rate"] == 1.0
    assert report["gate_passed"] is True
    assert report["by_category"]["multi_tenant_isolation"]["pass_rate"] == 1.0


def test_multi_game_ci_workflows_seed_and_zero_sensitive_audit() -> None:
    """Verify multi-game workflow passthrough, seed parity, and zero secrets in new tenant."""
    # 1. Workflows multi-game matrix & GAME_ID / dbt var propagation
    slim_wf = (WORKFLOWS_DIR / "ci_dbt_slim.yml").read_text(encoding="utf-8")
    assert "discover-games" in slim_wf
    assert "games/registry.yaml" in slim_wf
    assert "GAME_ID: ${{ matrix.game_id }}" in slim_wf
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in slim_wf
    assert "gs://${GCP_PROJECT_ID}-${GAME_SLUG}-dbt-artifacts/prod/manifest.json" in slim_wf

    daily_wf = (WORKFLOWS_DIR / "daily_liveops_report.yml").read_text(encoding="utf-8")
    assert "discover-games" in daily_wf
    assert "games/registry.yaml" in daily_wf
    assert "GAME_ID: ${{ matrix.game_id }}" in daily_wf
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in daily_wf
    assert "games/${GAME_ID}/knowledge_base/internal_docs/auto_insights_log.md" in daily_wf
    assert "games/${{ matrix.game_id }}/knowledge_base/internal_docs/auto_insights_log.md" in (
        daily_wf
    )

    ci_lint_wf = (WORKFLOWS_DIR / "ci_lint_and_unit.yml").read_text(encoding="utf-8")
    assert "uv run pre-commit run --all-files" in ci_lint_wf
    assert "uv run pytest -v tests/" in ci_lint_wf
    assert "evals/run_eval.py --mode offline --output-dir reports" in ci_lint_wf
    assert "for dir in infra/terraform/games/*/;" in ci_lint_wf
    assert "tflint" in ci_lint_wf

    # 2. dim_games_seed.csv vs games/registry.yaml parity
    registry = yaml.safe_load((GAMES_DIR / "registry.yaml").read_text(encoding="utf-8"))["games"]
    with (PROJECT_ROOT / "dbt_project" / "seeds" / "dim_games_seed.csv").open(
        "r", encoding="utf-8", newline=""
    ) as fh:
        seed_rows = {row["game_id"]: row for row in csv.DictReader(fh)}

    assert set(seed_rows.keys()) == {entry["game_id"] for entry in registry}
    for entry in registry:
        gid = entry["game_id"]
        assert seed_rows[gid]["display_name"] == entry["display_name"]
        assert seed_rows[gid]["region"] == entry["region"]
        assert seed_rows[gid]["enabled"] == ("true" if entry["enabled"] else "false")
        assert seed_rows[gid]["github_environment"] == entry["github_environment"]

    # 3. Zero hardcoded Project IDs, credentials, or state files in aether_chronicle directories
    findings = pre_review_check.scan_hardcoded_gcp_project_ids(
        project_root=PROJECT_ROOT,
        scan_dirs=("games/aether_chronicle", "infra/terraform/games/aether_chronicle"),
    )
    assert findings == [], f"Unexpected project ID findings: {findings}"

    aether_game_dir = GAMES_DIR / "aether_chronicle"
    aether_tf_dir = TERRAFORM_GAMES_DIR / "aether_chronicle"
    assert not (aether_tf_dir / "terraform.tfvars").exists()
    assert not (aether_tf_dir / "terraform.tfstate").exists()

    for base_dir in (aether_game_dir, aether_tf_dir):
        for root_str, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in {".terraform", "__pycache__"})
            for filename in sorted(filenames):
                file_path = Path(root_str) / filename
                content = file_path.read_text(encoding="utf-8")
                assert "google_service_account_key" not in content
                for sig in FORBIDDEN_CREDENTIAL_SIGNATURES:
                    assert sig not in content, f"Forbidden signature {sig!r} in {file_path}"

    aether_cfg = yaml.safe_load((aether_game_dir / "config.yaml").read_text(encoding="utf-8"))
    for key in aether_cfg:
        assert not any(tok in str(key).lower() for tok in FORBIDDEN_TENANT_RESOURCE_KEYS)


def _sample_dashboard_bundle() -> dashboard_data.DashboardBundle:
    """Build a minimal OK DashboardBundle for cross-project UI routing tests."""
    return dashboard_data.DashboardBundle(
        status="ok",
        status_message="",
        game_id="aether_chronicle",
        days=7,
        latest_metric_date="2026-12-10",
        total_bytes_billed=1024,
        kpi_daily_df=pd.DataFrame(
            [
                {
                    "metric_date_jst": "2026-12-09",
                    "dau": 8000,
                    "total_revenue_jpy": 1_200_000,
                    "arppu_jpy": 3000,
                    "total_cs_ticket_count": 10,
                },
                {
                    "metric_date_jst": "2026-12-10",
                    "dau": 8500,
                    "total_revenue_jpy": 1_350_000,
                    "arppu_jpy": 3200,
                    "total_cs_ticket_count": 8,
                },
            ]
        ),
        kpi_forecast_df=pd.DataFrame(),
        stage_metrics_df=pd.DataFrame(
            [
                {
                    "stage_id": "RAID_03",
                    "attempt_count": 200,
                    "stage_fail_rate": 0.42,
                }
            ]
        ),
        churn_distribution_df=pd.DataFrame(
            [
                {"churn_risk_level": "High", "player_count": 12},
                {"churn_risk_level": "Medium", "player_count": 30},
                {"churn_risk_level": "Low", "player_count": 100},
            ]
        ),
        appstore_ranking_df=pd.DataFrame(
            [
                {
                    "ranking_date_jst": "2026-12-10",
                    "rank": 1,
                    "has_prev_day_baseline": True,
                    "is_new_entry": False,
                    "rank_delta": 1,
                    "app_name": "Aether Chronicle",
                    "publisher": "Studio",
                    "category": "RPG",
                }
            ]
        ),
        high_risk_players_df=pd.DataFrame(
            [
                {
                    "user_id": "u_ac_vip_01",
                    "platform": "iOS",
                    "lifetime_value_jpy": 150000,
                    "churn_risk_level": "High",
                    "churn_probability": 0.88,
                    "open_ticket_count": 2,
                }
            ]
        ),
    )


def test_cross_project_tool_backend_dashboard_and_copilot_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TENANT_PROJECT_OVERRIDES routes tool backend, Dashboard, Fast Mode, and ReAct cleanly."""
    import react_liveops_agent as plain_react_liveops_agent
    import text_to_sql_demo as plain_text_to_sql_demo

    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv(
        "TENANT_PROJECT_OVERRIDES",
        json.dumps({"aether_chronicle": "example-project-id"}),
    )
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-gemini-key")

    cq_cfg = tenant_config.load_tenant_config("chrono_quest")
    ac_cfg = tenant_config.load_tenant_config("aether_chronicle")

    # 1. _resolve_effective_tool_backend falls back to local when effective project differs
    assert app._resolve_effective_tool_backend(cq_cfg) == ("mcp", False)
    assert app._resolve_effective_tool_backend(ac_cfg) == ("local", True)

    monkeypatch.setenv(
        "TENANT_PROJECT_OVERRIDES",
        json.dumps(
            {
                "chrono_quest": "example-project-id",
                "aether_chronicle": "example-project-id",
            }
        ),
    )
    assert app._resolve_effective_tool_backend(cq_cfg) == ("local", True)

    monkeypatch.setenv("GAME_ID", "aether_chronicle")
    monkeypatch.setenv("GCP_PROJECT_ID", "example-project-id")
    assert app._resolve_effective_tool_backend(ac_cfg) == ("mcp", False)

    # Restore split-project setup: chrono_quest=ci-dummy-project, aether=example-project-id
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv(
        "TENANT_PROJECT_OVERRIDES",
        json.dumps({"aether_chronicle": "example-project-id"}),
    )

    # 2. dashboard_view.render_dashboard passes overridden project_id for aether_chronicle
    dashboard_calls: list[tuple[str, str, str, int]] = []
    monkeypatch.setattr(
        dashboard_view,
        "load_dashboard_bundle_with_cache",
        lambda project_id, bq_location, game_id, days: (
            dashboard_calls.append((project_id, bq_location, game_id, days))
            or _sample_dashboard_bundle()
        ),
    )

    class _StubCtx:
        def __enter__(self) -> _StubCtx:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def container(self, *args: Any, **kwargs: Any) -> _StubCtx:
            return self

        def button(self, *args: Any, **kwargs: Any) -> bool:
            return False

        def segmented_control(self, *args: Any, **kwargs: Any) -> Any:
            return kwargs.get("default")

        def metric(self, *args: Any, **kwargs: Any) -> None:
            return None

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            return None

    class _StubDashSt:
        column_config = st.column_config

        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}

        def container(self, *args: Any, **kwargs: Any) -> _StubCtx:
            return _StubCtx()

        def segmented_control(self, *args: Any, **kwargs: Any) -> Any:
            return kwargs.get("default")

        def button(self, *args: Any, **kwargs: Any) -> bool:
            return False

        def caption(self, *args: Any, **kwargs: Any) -> None:
            return None

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            return None

        def columns(self, n: int, *args: Any, **kwargs: Any) -> list[_StubCtx]:
            return [_StubCtx() for _ in range(n)]

        def echarts_chart(self, *args: Any, **kwargs: Any) -> None:
            return None

        def dataframe(self, *args: Any, **kwargs: Any) -> None:
            return None

        def info(self, *args: Any, **kwargs: Any) -> None:
            return None

    monkeypatch.setattr(dashboard_view, "st", _StubDashSt())
    dashboard_view.render_dashboard(ac_cfg)
    assert dashboard_calls == [("example-project-id", "asia-northeast1", "aether_chronicle", 7)]

    # 3. Copilot sync (_run_submitted_turn) & background (_submit_background_turn) routing
    class _StubAppSt:
        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}

        def spinner(self, *args: Any, **kwargs: Any) -> _StubCtx:
            return _StubCtx()

        def chat_message(self, *args: Any, **kwargs: Any) -> _StubCtx:
            return _StubCtx()

        def empty(self) -> Any:
            return type(
                "_Empty",
                (),
                {"caption": lambda *a, **k: None, "empty": lambda *a, **k: None},
            )()

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            return None

        def caption(self, *args: Any, **kwargs: Any) -> None:
            return None

        def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            raise AssertionError(f"Unexpected st.error: {msg}")

        def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            raise AssertionError(f"Unexpected st.warning: {msg}")

    monkeypatch.setattr(app, "st", _StubAppSt())
    monkeypatch.setattr(app, "_render_assistant_details", lambda *args, **kwargs: None)
    monkeypatch.setattr(app, "get_dbt_metadata", lambda: "models: []")

    bq_projects: list[str] = []
    monkeypatch.setattr(
        app,
        "get_bq_client",
        lambda project_id, location: bq_projects.append(project_id) or MagicMock(),
    )
    monkeypatch.setattr(
        app,
        "run_safe_query",
        lambda client, sql: ([{"metric_date_jst": "2026-12-10", "dau": 8500}], 1024, 1024),
    )

    for mod in (text_to_sql_demo, plain_text_to_sql_demo):
        monkeypatch.setattr(
            mod,
            "fetch_jp_appstore_top_grossing_games",
            lambda limit=20: "1. **Aether Chronicle** — Studio (`Games`)",
        )

    def _fake_llm(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
        tenant_config: tenant_config.TenantConfig | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider, timeout_seconds, tenant_config
        if "Convert the user's operations question" in prompt:
            assert "example-project-id.analytics_marts" in prompt
            return text_to_sql_demo.LLMResult(
                text=(
                    "SELECT metric_date_jst, dau "
                    "FROM `example-project-id.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
                ),
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        return text_to_sql_demo.LLMResult(
            text="Aether Chronicle の DAU は 8,500 名です。",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_llm)
    monkeypatch.setattr(plain_text_to_sql_demo, "call_llm_with_meta", _fake_llm)

    ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws")
    t_store = observability.TelemetryStore(workspace_store=ws)

    fast_ok = app._run_submitted_turn(
        question_text="Check DAU",
        raw_files=[],
        selected_provider="gemini",
        selected_mode=app.MODE_FAST,
        store=ws,
        actor_id="default_operator",
        current_session=app._create_empty_session("default_operator"),
        history_messages=[],
        telemetry_store=t_store,
        game_id="aether_chronicle",
        tenant_config=ac_cfg,
    )
    assert fast_ok is True
    assert bq_projects == ["example-project-id"]

    react_calls: list[tuple[str, str | None, str | None]] = []

    def _fake_run_react_agent(**kwargs: Any) -> dict[str, Any]:
        react_calls.append(
            (
                str(kwargs.get("project_id") or ""),
                kwargs.get("tool_backend"),
                kwargs.get("game_id"),
            )
        )
        return {
            "trace_id": "ac_override_01",
            "answer": "Aether Chronicle の分析が完了しました。",
            "model_used": "gemini/gemini-3.8-flash",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 0,
            "elapsed_seconds": 0.1,
            "input_tokens": 100,
            "output_tokens": 20,
            "llm_steps": 1,
        }

    monkeypatch.setattr(app, "run_react_agent", _fake_run_react_agent)
    monkeypatch.setattr(react_liveops_agent, "run_react_agent", _fake_run_react_agent)
    monkeypatch.setattr(plain_react_liveops_agent, "run_react_agent", _fake_run_react_agent)

    react_ok = app._run_submitted_turn(
        question_text="Aether Chronicle の離脱リスクは？",
        raw_files=[],
        selected_provider="gemini",
        selected_mode=app.MODE_REACT,
        store=ws,
        actor_id="default_operator",
        current_session=app._create_empty_session("default_operator"),
        history_messages=[],
        telemetry_store=t_store,
        game_id="aether_chronicle",
        tenant_config=ac_cfg,
    )
    assert react_ok is True
    assert bq_projects == ["example-project-id", "example-project-id"]
    assert react_calls == [("example-project-id", "local", "aether_chronicle")]

    background_jobs.reset_copilot_job_manager(wait=True)
    bg_manager = background_jobs.get_copilot_job_manager()
    try:
        bg_session = ws.save_session(
            "default_operator",
            app._create_empty_session("default_operator"),
        )
        bg_ok = app._submit_background_turn(
            question_text="Aether Chronicle の売上推移は？",
            raw_files=[],
            selected_provider="gemini",
            selected_mode=app.MODE_REACT,
            store=ws,
            actor_id="default_operator",
            current_session=bg_session,
            history_messages=[],
            telemetry_store=t_store,
            game_id="aether_chronicle",
            tenant_config=ac_cfg,
        )
        assert bg_ok is True

        jobs = bg_manager.list_jobs_for_actor(
            actor_id="default_operator",
            game_id="aether_chronicle",
        )
        assert len(jobs) == 1
        bg_job = bg_manager.wait_for_job(
            jobs[0].job_id,
            actor_id="default_operator",
            timeout=3.0,
        )
        assert bg_job is not None
        assert bg_job.status == "completed", bg_job.error_message
    finally:
        background_jobs.reset_copilot_job_manager(wait=True)

    assert bq_projects == ["example-project-id", "example-project-id", "example-project-id"]
    assert react_calls == [
        ("example-project-id", "local", "aether_chronicle"),
        ("example-project-id", "local", "aether_chronicle"),
    ]


def test_apptest_aether_chronicle_cross_project_dashboard_sidebar_and_ops_view(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AppTest switching to aether_chronicle routes Dashboard, Backend, and Ops view to override."""
    import memory_store as plain_memory_store

    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.setenv(
        "TENANT_PROJECT_OVERRIDES",
        json.dumps({"aether_chronicle": "example-project-id"}),
    )

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_apptest")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_apptest")

    load_calls: list[tuple[str, str, int]] = []

    def _fake_load_bundle(
        *,
        project_id: str,
        bq_location: str,
        game_id: str,
        days: int,
        client_factory: Any = None,
        query_runner: Any = None,
    ) -> dashboard_data.DashboardBundle:
        del bq_location, client_factory, query_runner
        load_calls.append((project_id, game_id, days))
        bundle = _sample_dashboard_bundle()
        return replace(bundle, game_id=game_id)

    monkeypatch.setattr(dashboard_data, "load_dashboard_bundle", _fake_load_bundle)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert not at.error
        assert load_calls[0] == (DUMMY_PROJECT_ID, "chrono_quest", 7)
        assert "**Tool Backend:** `mcp`" in "\n".join(c.value for c in at.sidebar.caption)

        # Switch static tenant to aether_chronicle via sidebar menu_button
        at.sidebar.get("menu_button")[0].click("aether_chronicle").run()
        assert not at.exception
        assert not at.error
        assert at.session_state["active_game_id"] == "aether_chronicle"
        assert load_calls[-1] == ("example-project-id", "aether_chronicle", 7)

        sidebar_caps = "\n".join(c.value for c in at.sidebar.caption)
        assert "`aether_chronicle`" in sidebar_caps
        assert "**Tool Backend:** `local`" in sidebar_caps
        assert "**GCP Project:** `example-project-id`" in sidebar_caps

        # Switch to Ops -> Security & Metrics table and confirm effective project is shown
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        at.segmented_control(key="ops_subtab").set_value(app.OPS_SECTION_SECURITY).run()
        assert not at.exception
        table_text = "\n".join(str(tbl.value) for tbl in at.table)
        assert "設定済み" in table_text
        assert "example-project-id" in table_text
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
