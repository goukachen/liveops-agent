"""Offline pytest unit tests for ai_demo/react_liveops_agent.py."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from google.cloud import bigquery

import ai_demo.react_liveops_agent as react_liveops_agent
from ai_demo.react_liveops_agent import (
    MAX_SQL_QUERIES_PER_REQUEST,
    MAX_TOTAL_BYTES_BILLED,
    TOOL_STOP_ELAPSED_SECONDS,
    LiveOpsToolkit,
    SecurityViolationError,
    _ModelTurnOutput,
    run_react_agent,
)

DUMMY_PROJECT_ID = "test-gcp-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


def _make_query_job(
    rows: list[dict[str, Any]],
    bytes_billed: int = 10 * 1024 * 1024,
) -> MagicMock:
    """Create a mock BigQuery QueryJob returning the supplied rows and billing."""
    job = MagicMock()
    job.total_bytes_billed = bytes_billed
    job.result.return_value = rows
    return job


def _extract_gemini_function_responses(contents: list[Any]) -> dict[str, list[str]]:
    """Collect tool response strings keyed by function name from Gemini Content history."""
    responses: dict[str, list[str]] = {}
    for content in contents:
        for part in getattr(content, "parts", None) or []:
            fn_resp = getattr(part, "function_response", None)
            if fn_resp is not None:
                name = getattr(fn_resp, "name", "")
                payload = getattr(fn_resp, "response", {}) or {}
                responses.setdefault(name, []).append(str(payload.get("result", "")))
    return responses


@pytest.fixture(autouse=True)
def _configure_dummy_env_and_clear_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide non-secret dummy env vars and isolate network/cache state per test."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")

    # Prevent accidental calls to unmocked external clients/LLM endpoints.
    monkeypatch.setattr(
        react_liveops_agent,
        "_step_deepseek",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Unexpected call to _step_deepseek")
        ),
    )


def test_multi_hop_investigation_and_pii_masking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify multi-hop schema -> SQL + KB + App Store tools with PII masking."""
    pii_rows = [
        {
            "user_id": "u_vip_1001",
            "lifetime_value_jpy": 185000,
            "churn_risk_level": "High",
            "latest_open_ticket_message": (
                "Billing failed; contact alice@example.com from 192.168.1.10 or call 090-1234-5678."
            ),
        }
    ]
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        pii_rows,
        bytes_billed=12 * 1024 * 1024,
    )

    ranking_limits: list[int] = []

    def _fake_ranking(limit: int = 20) -> str:
        ranking_limits.append(limit)
        return "### Japan App Store Top 5 Grossing Games\n1. **Chrono Quest** — Studio (`Games`)"

    monkeypatch.setattr(
        react_liveops_agent,
        "fetch_jp_appstore_top_grossing_games",
        _fake_ranking,
    )

    captured_step3_contents: list[Any] = []
    step_counter = {"count": 0}

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        step_counter["count"] += 1
        if step_idx == 1:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "call_schema_1",
                        "name": "get_dbt_schema",
                        "arguments": {},
                    }
                ],
            )
        if step_idx == 2:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "call_sql_2",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT user_id, lifetime_value_jpy, churn_risk_level, "
                                "latest_open_ticket_message "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts."
                                "mart_ai_player_churn_context` "
                                "WHERE churn_risk_level = 'High' LIMIT 10"
                            )
                        },
                    },
                    {
                        "call_id": "call_kb_2",
                        "name": "search_internal_knowledge",
                        "arguments": {"query": "VIP SLA"},
                    },
                    {
                        "call_id": "call_rank_2",
                        "name": "get_jp_appstore_ranking",
                        "arguments": {"limit": 5},
                    },
                ],
            )
        captured_step3_contents.extend(gemini_contents)
        return _ModelTurnOutput(
            text="VIP retention brief: respond within 2 hours per VIP SLA.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    result = run_react_agent(
        question="Analyze High-risk VIP churn tickets, VIP SLA, and JP market rank.",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )

    assert result["answer"] == "VIP retention brief: respond within 2 hours per VIP SLA."
    assert result["fallback_triggered"] is False
    assert result["bytes_billed_total"] == 12 * 1024 * 1024
    assert step_counter["count"] == 3
    assert ranking_limits == [5]
    assert [entry["tool"] for entry in result["tool_trace"]] == [
        "get_dbt_schema",
        "execute_readonly_bigquery",
        "search_internal_knowledge",
        "get_jp_appstore_ranking",
    ]
    assert all(entry["status"] == "ok" for entry in result["tool_trace"])

    responses_by_tool = _extract_gemini_function_responses(captured_step3_contents)
    sql_context_json = responses_by_tool["execute_readonly_bigquery"][0]
    assert "alice@example.com" not in sql_context_json
    assert "192.168.1.10" not in sql_context_json
    assert "090-1234-5678" not in sql_context_json
    assert "[MASKED_EMAIL]" in sql_context_json
    assert "[MASKED_IP]" in sql_context_json
    assert "[MASKED_PHONE]" in sql_context_json
    assert "u_vip_1001" in sql_context_json
    assert "mart_ai_player_churn_context" in responses_by_tool["get_dbt_schema"][0]
    assert "VIP" in responses_by_tool["search_internal_knowledge"][0]


@pytest.mark.parametrize(
    "forbidden_sql",
    [
        f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`",
        f"SELECT user_id FROM `{DUMMY_PROJECT_ID}.raw_game_ops.events` LIMIT 10",
        "SELECT user_id FROM `other-project.analytics_marts.fct_daily_kpi_summary` LIMIT 10",
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`; DROP TABLE t",
        f"SELECT job_id FROM `{DUMMY_PROJECT_ID}.region-asia-northeast1.INFORMATION_SCHEMA.JOBS`",
    ],
)
def test_toolkit_security_violation_blocks_unsafe_sql(forbidden_sql: str) -> None:
    """Verify DDL, cross-dataset, cross-project, multi-stmt, and INFORMATION_SCHEMA halt."""
    bq_client = MagicMock()
    toolkit = LiveOpsToolkit(bq_client=bq_client, project_id=DUMMY_PROJECT_ID)

    with pytest.raises(SecurityViolationError):
        toolkit.execute_readonly_bigquery(forbidden_sql)

    bq_client.query.assert_not_called()


def test_toolkit_select_star_returns_validation_retry_without_bq() -> None:
    """Verify SELECT * triggers recoverable SqlValidationError retry without SecurityViolation."""
    bq_client = MagicMock()
    toolkit = LiveOpsToolkit(bq_client=bq_client, project_id=DUMMY_PROJECT_ID)

    res = toolkit.execute_readonly_bigquery(
        f"SELECT * FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 10"
    )
    assert res.startswith("SQL Validation Error (retry 1/2):")
    assert toolkit.budget.sql_error_count == 1
    bq_client.query.assert_not_called()


def test_run_react_agent_security_violation_never_reenters_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SecurityViolationError aborts run_react_agent immediately on step 1."""
    bq_client = MagicMock()
    model_calls = {"count": 0}

    def _fake_step_gemini(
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
                    "call_id": "bad_sql_1",
                    "name": "execute_readonly_bigquery",
                    "arguments": {
                        "sql": (
                            f"DROP TABLE `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`"
                        )
                    },
                }
            ],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    with pytest.raises(SecurityViolationError):
        run_react_agent(
            question="Drop the KPI table.",
            provider="gemini",
            bq_client=bq_client,
            project_id=DUMMY_PROJECT_ID,
        )

    assert model_calls["count"] == 1
    assert bq_client.query.call_count == 0


def test_sql_error_self_heals_within_two_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify a BigQuery column error feeds retry 1/2 back to LLM and recovers on step 2."""
    bq_client = MagicMock()
    bq_client.query.side_effect = [
        Exception("Unrecognized name: bad_col"),
        _make_query_job(
            [{"metric_date_jst": "2026-12-01", "dau": 54321}],
            bytes_billed=8 * 1024 * 1024,
        ),
    ]

    seen_retry_feedback: list[str] = []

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
                        "call_id": "sql_bad_1",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT bad_col "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` "
                                "LIMIT 5"
                            )
                        },
                    }
                ],
            )
        if step_idx == 2:
            responses = _extract_gemini_function_responses(gemini_contents)
            seen_retry_feedback.extend(responses.get("execute_readonly_bigquery", []))
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "sql_fixed_2",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT metric_date_jst, dau "
                                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` "
                                "ORDER BY metric_date_jst DESC LIMIT 5"
                            )
                        },
                    }
                ],
            )
        return _ModelTurnOutput(text="Recovered DAU: 54,321.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    result = run_react_agent(
        question="What was the latest DAU?",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )

    assert result["answer"] == "Recovered DAU: 54,321."
    assert any("SQL Execution Error (retry 1/2)" in msg for msg in seen_retry_feedback)
    assert [entry["status"] for entry in result["tool_trace"]] == [
        "sql_error_retry",
        "ok",
    ]
    assert result["bytes_billed_total"] == 8 * 1024 * 1024
    assert bq_client.query.call_count == 2


def test_toolkit_sql_retry_limit_truncation() -> None:
    """Verify LiveOpsToolkit stops retrying after MAX_SQL_ERROR_RETRIES (2) errors."""
    bq_client = MagicMock()
    bq_client.query.side_effect = Exception("Unrecognized name: bad_col")
    toolkit = LiveOpsToolkit(bq_client=bq_client, project_id=DUMMY_PROJECT_ID)
    valid_sql = (
        "SELECT metric_date_jst, dau "
        f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    err1 = toolkit.execute_readonly_bigquery(valid_sql)
    err2 = toolkit.execute_readonly_bigquery(valid_sql)
    err3 = toolkit.execute_readonly_bigquery(valid_sql)

    assert "SQL Execution Error (retry 1/2)" in err1
    assert "SQL Execution Error (retry 2/2)" in err2
    assert "SQL Execution Error (Retry Limit Reached)" in err3
    assert toolkit.budget.sql_error_count == 3
    assert toolkit.budget.sql_queries_executed == 0


def test_sop_and_health_question_avoids_business_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SOP and platform health questions execute 0 BigQuery SQL queries."""
    bq_client = MagicMock()

    monkeypatch.setattr(
        react_liveops_agent,
        "check_data_freshness",
        lambda client, project_id, dataset="analytics_marts": {
            "status": "OK",
            "total_rows": 30,
            "latest_date_jst": "2026-12-02",
        },
    )
    monkeypatch.setattr(
        react_liveops_agent,
        "check_bigquery_anomalies",
        lambda client, project_id, region="asia-northeast1": {
            "status": "OK",
            "alerts": [],
            "summary": "BigQuery JOBS_BY_PROJECT healthy",
        },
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
                    {
                        "call_id": "kb_1",
                        "name": "search_internal_knowledge",
                        "arguments": {"query": "VIP SLA"},
                    },
                    {
                        "call_id": "health_1",
                        "name": "check_platform_health",
                        "arguments": {},
                    },
                ],
            )
        return _ModelTurnOutput(
            text="Platform is healthy and VIP P0 SLA is 2 hours.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    result = run_react_agent(
        question="What is our VIP P0 SLA and is the data platform healthy?",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )

    assert result["answer"] == "Platform is healthy and VIP P0 SLA is 2 hours."
    assert bq_client.query.call_count == 0
    assert result["bytes_billed_total"] == 0
    assert [entry["tool"] for entry in result["tool_trace"]] == [
        "search_internal_knowledge",
        "check_platform_health",
    ]
    assert all(entry["tool"] != "execute_readonly_bigquery" for entry in result["tool_trace"])
    assert all(entry["status"] == "ok" for entry in result["tool_trace"])


def test_cumulative_bytes_budget_and_10mb_minimum_floor() -> None:
    """Verify 100 MB budget deduction on QueryJobConfig and < 10 MB rejection before query."""
    bq_client = MagicMock()
    observed_max_bytes: list[int] = []

    def _query_side_effect(
        sql: str,
        job_config: bigquery.QueryJobConfig | None = None,
    ) -> MagicMock:
        assert job_config is not None
        observed_max_bytes.append(int(job_config.maximum_bytes_billed))
        if len(observed_max_bytes) == 1:
            return _make_query_job([{"dau": 1000}], bytes_billed=60 * 1024 * 1024)
        return _make_query_job([{"dau": 1100}], bytes_billed=35 * 1024 * 1024)

    bq_client.query.side_effect = _query_side_effect
    toolkit = LiveOpsToolkit(bq_client=bq_client, project_id=DUMMY_PROJECT_ID)
    valid_sql = (
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    res1 = json.loads(toolkit.execute_readonly_bigquery(valid_sql))
    res2 = json.loads(toolkit.execute_readonly_bigquery(valid_sql))
    res3 = toolkit.execute_readonly_bigquery(valid_sql)

    assert observed_max_bytes == [
        MAX_TOTAL_BYTES_BILLED,
        40 * 1024 * 1024,
    ]
    assert res1["remaining_bytes_budget"] == 40 * 1024 * 1024
    assert res2["remaining_bytes_budget"] == 5 * 1024 * 1024
    assert res3.startswith("Budget Error: Remaining BigQuery billing budget")
    assert "below the 10 MB minimum" in res3
    assert bq_client.query.call_count == 2


def test_max_sql_queries_per_request_cap() -> None:
    """Verify at most MAX_SQL_QUERIES_PER_REQUEST (3) SQL queries execute per request."""
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [{"dau": 2000}],
        bytes_billed=10 * 1024 * 1024,
    )
    toolkit = LiveOpsToolkit(bq_client=bq_client, project_id=DUMMY_PROJECT_ID)
    valid_sql = (
        f"SELECT dau FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
    )

    for _ in range(MAX_SQL_QUERIES_PER_REQUEST):
        payload = json.loads(toolkit.execute_readonly_bigquery(valid_sql))
        assert payload["row_count"] == 1

    blocked = toolkit.execute_readonly_bigquery(valid_sql)

    assert bq_client.query.call_count == 3
    assert blocked.startswith(
        f"Budget Error: Maximum SQL query limit ({MAX_SQL_QUERIES_PER_REQUEST})"
    )


def test_elapsed_time_soft_limit_stops_tools_and_forces_final_synthesis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify crossing 35s stops further tool calls and forces allow_tools=False synthesis."""
    bq_client = MagicMock()
    real_monotonic = react_liveops_agent.time.monotonic
    clock_offset = {"seconds": 0.0}

    monkeypatch.setattr(
        react_liveops_agent.time,
        "monotonic",
        lambda: real_monotonic() + clock_offset["seconds"],
    )

    def _fake_load_metadata() -> str:
        # Advance simulated wall clock past the 35s soft cap once step 1 tool runs.
        clock_offset["seconds"] = TOOL_STOP_ELAPSED_SECONDS + 1.0
        return "models:\n  - name: fct_daily_kpi_summary"

    monkeypatch.setattr(react_liveops_agent, "load_dbt_metadata", _fake_load_metadata)

    step_calls: list[dict[str, Any]] = []

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> _ModelTurnOutput:
        last_parts = getattr(gemini_contents[-1], "parts", None) or []
        last_text = getattr(last_parts[0], "text", "") if last_parts else ""
        step_calls.append(
            {
                "step_idx": step_idx,
                "allow_tools": allow_tools,
                "last_text": last_text,
            }
        )
        if allow_tools:
            return _ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "schema_step_1",
                        "name": "get_dbt_schema",
                        "arguments": {},
                    }
                ],
            )
        return _ModelTurnOutput(
            text="Synthesized final answer after 35s tool timeout.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    result = run_react_agent(
        question="Run multi-step KPI investigation.",
        provider="gemini",
        max_steps=5,
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )

    assert len(step_calls) == 2
    assert step_calls[0]["allow_tools"] is True
    assert step_calls[1]["allow_tools"] is False
    assert "Tool budget or time limit reached" in step_calls[1]["last_text"]
    assert len(result["tool_trace"]) == 1
    assert result["tool_trace"][0]["tool"] == "get_dbt_schema"
    assert result["answer"] == "Synthesized final answer after 35s tool timeout."
    assert result["elapsed_seconds"] >= TOOL_STOP_ELAPSED_SECONDS


def test_gemini_to_deepseek_mid_loop_checkpoint_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 503/Timeout on Gemini step 2 preserves step 1 SQL results for DeepSeek."""
    bq_client = MagicMock()
    bq_client.query.return_value = _make_query_job(
        [{"metric_date_jst": "2026-12-02", "dau": 9999}],
        bytes_billed=5 * 1024 * 1024,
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
                    {
                        "call_id": "g_sql_1",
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
        raise TimeoutError("503 Service Unavailable")

    captured_turns_len: list[int] = []
    captured_result_payloads: list[str] = []

    def _fake_step_deepseek(
        system_prompt: str,
        question: str,
        canonical_turns: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        force_final_instruction: str | None = None,
    ) -> _ModelTurnOutput:
        captured_turns_len.append(len(canonical_turns))
        assert len(canonical_turns) == 1
        assert canonical_turns[0].calls[0]["call_id"] == "g_sql_1"
        assert canonical_turns[0].calls[0]["name"] == "execute_readonly_bigquery"
        captured_result_payloads.append(canonical_turns[0].results[0]["result"])
        return _ModelTurnOutput(
            text="DeepSeek seamless takeover: latest DAU was 9,999.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    monkeypatch.setattr(react_liveops_agent, "_step_deepseek", _fake_step_deepseek)

    result = run_react_agent(
        question="Report yesterday's DAU.",
        provider="gemini",
        bq_client=bq_client,
        project_id=DUMMY_PROJECT_ID,
    )

    assert result["answer"] == "DeepSeek seamless takeover: latest DAU was 9,999."
    assert result["fallback_triggered"] is True
    assert result["model_used"].startswith("deepseek/")
    assert bq_client.query.call_count == 1
    assert captured_turns_len == [1]
    assert "9999" in captured_result_payloads[0]
    assert len(result["tool_trace"]) == 1
    assert result["tool_trace"][0]["provider"] == "gemini"
    assert result["bytes_billed_total"] == 5 * 1024 * 1024
