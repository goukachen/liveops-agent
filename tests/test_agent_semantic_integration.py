"""Offline pytest unit tests for PR-2B semantic layer, multi-tenant prompts, and UI integration."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

import ai_demo.app as app
import ai_demo.daily_report_agent as daily_report_agent
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.security_guardrails as security_guardrails
import ai_demo.semantic_layer as semantic_layer
import ai_demo.tenant_config as tenant_config
import ai_demo.text_to_sql_demo as text_to_sql_demo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMMY_PROJECT_ID = "ci-dummy-project"
DUMMY_GEMINI_KEY = "test-dummy-gemini-key"
DUMMY_DEEPSEEK_KEY = "test-dummy-deepseek-key"


def _setup_two_tenant_workspace(root: Path) -> None:
    """Create isolated chrono_quest + virtual star_blade tenant hierarchy under root."""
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
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    cq_kb = games_root / "chrono_quest" / "knowledge_base"
    (cq_kb / "internal_docs").mkdir(parents=True, exist_ok=True)
    (games_root / "chrono_quest" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "game_id": "chrono_quest",
                "display_name": "Chrono Quest",
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "focus_stages": ["STG_08", "STG_10", "STG_12"],
                "alert_thresholds": {
                    "dau_drop_pct": 15.0,
                    "revenue_drop_pct": 20.0,
                    "churn_critical_probability": 0.75,
                    "stage_fail_rate_warn": 0.50,
                },
                "appstore_watchlist_keywords": ["Chrono Quest", "RPG"],
                "knowledge_base_dir": "knowledge_base",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (cq_kb / "game_ops_benchmarks.md").write_text(
        "# Chrono Quest Benchmarks\nCQ_BENCHMARK_ONLY\n",
        encoding="utf-8",
    )
    (cq_kb / "internal_docs" / "cs_vip_retention_sop.md").write_text(
        "# Chrono Quest VIP SOP\nCQ_VIP_SOP_ONLY\n",
        encoding="utf-8",
    )
    (cq_kb / "internal_docs" / "auto_insights_log.md").write_text(
        "# Chrono Quest Auto Insights\n",
        encoding="utf-8",
    )

    sb_kb = games_root / "star_blade" / "knowledge_base"
    (sb_kb / "internal_docs").mkdir(parents=True, exist_ok=True)
    (games_root / "star_blade" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "game_id": "star_blade",
                "display_name": "Star Blade",
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "focus_stages": ["RAID_99", "BOSS_EX1"],
                "alert_thresholds": {
                    "dau_drop_pct": 12.0,
                    "revenue_drop_pct": 18.0,
                    "churn_critical_probability": 0.80,
                    "stage_fail_rate_warn": 0.45,
                },
                "appstore_watchlist_keywords": ["Star Blade", "Mecha RPG"],
                "knowledge_base_dir": "knowledge_base",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (sb_kb / "game_ops_benchmarks.md").write_text(
        "# Star Blade JP Benchmarks\nSB_BENCHMARK_MARKER\n",
        encoding="utf-8",
    )
    (sb_kb / "internal_docs" / "cs_vip_retention_sop.md").write_text(
        "# Star Blade VIP Retention SOP\nCompensate 500 Star Gems for VIP SLA breaches.\n",
        encoding="utf-8",
    )
    (sb_kb / "internal_docs" / "auto_insights_log.md").write_text(
        "# Star Blade Auto Insights\n",
        encoding="utf-8",
    )


def _make_freshness_bq_client(
    *,
    total_rows: int = 30,
    latest_date_jst: str | None = None,
    latest_dau: int = 860,
    prev_7d_avg_dau: float = 1000.0,
) -> MagicMock:
    """Create a mock BigQuery client returning a single freshness row (default: yesterday JST)."""
    if latest_date_jst is None:
        now_jst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
        latest_date_jst = (now_jst.date() - datetime.timedelta(days=1)).isoformat()
    client = MagicMock()
    job = MagicMock()
    job.result.return_value = [
        {
            "total_rows": total_rows,
            "latest_date_jst": latest_date_jst,
            "latest_dau": latest_dau,
            "prev_7d_avg_dau": prev_7d_avg_dau,
        }
    ]
    client.query.return_value = job
    return client


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide non-secret dummy env vars and reset GAME_ID between tests."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", DUMMY_GEMINI_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", DUMMY_DEEPSEEK_KEY)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GAME_ID", raising=False)


def test_react_tool_definitions_and_toolkit_get_semantic_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify get_semantic_metrics tool schema, keyword search, dispatch, and ReAct loop wiring."""
    tools_by_name = {tool["name"]: tool for tool in react_liveops_agent.TOOL_DEFINITIONS}
    assert "get_semantic_metrics" in tools_by_name

    sm_tool = tools_by_name["get_semantic_metrics"]
    assert "query" in sm_tool["parameters"]["properties"]
    assert sm_tool["parameters"]["properties"]["query"]["type"] == "string"
    assert sm_tool["parameters"]["additionalProperties"] is False

    toolkit = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )

    all_payload = toolkit.get_semantic_metrics("")
    assert all_payload["query"] == ""
    assert all_payload["match_count"] == 8
    assert len(all_payload["metrics"]) == 8
    assert (
        "### Governed Semantic Layer Metrics (`analytics_marts`)" in all_payload["markdown_table"]
    )
    assert "SAFE_DIVIDE" in all_payload["markdown_table"]

    arppu_payload = toolkit.get_semantic_metrics("ARPPU")
    assert arppu_payload["query"] == "ARPPU"
    assert arppu_payload["match_count"] >= 1
    assert arppu_payload["metrics"][0]["name"] == "arppu_jpy"
    assert arppu_payload["metrics"][0]["source_model"] == "fct_daily_kpi_summary"
    assert "SAFE_DIVIDE" in arppu_payload["metrics"][0]["canonical_sql"]
    assert "`arppu_jpy`" in arppu_payload["markdown_table"]

    stage_payload = toolkit.get_semantic_metrics("stage_fail")
    assert stage_payload["match_count"] >= 1
    assert stage_payload["metrics"][0]["name"] == "stage_fail_rate"
    assert stage_payload["metrics"][0]["source_model"] == "fct_game_events"

    ja_paying_payload = toolkit.get_semantic_metrics("課金")
    assert {m["name"] for m in ja_paying_payload["metrics"]}.issuperset(
        {"paying_users", "arppu_jpy", "payer_conversion_rate"}
    )

    dispatched = json.loads(toolkit.dispatch("get_semantic_metrics", {"query": "ARPPU"}))
    assert dispatched["metrics"][0]["name"] == "arppu_jpy"
    assert "SAFE_DIVIDE" in dispatched["markdown_table"]

    # Verify ReAct loop invokes get_semantic_metrics and captures trace
    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> react_liveops_agent._ModelTurnOutput:
        if step_idx == 1:
            return react_liveops_agent._ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "sm_1",
                        "name": "get_semantic_metrics",
                        "arguments": {"query": "stage_fail"},
                    }
                ],
            )
        return react_liveops_agent._ModelTurnOutput(
            text="Conclusion: stage_fail_rate uses SAFE_DIVIDE on fct_game_events.",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    res = react_liveops_agent.run_react_agent(
        question="How is stage_fail_rate calculated?",
        provider="gemini",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )
    assert [entry["tool"] for entry in res["tool_trace"]] == ["get_semantic_metrics"]
    assert res["tool_trace"][0]["status"] == "ok"


def test_react_and_text_to_sql_prompts_include_semantic_metrics_and_tenant_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify both ReAct system prompt and Text-to-SQL prompt inject metrics + TenantConfig."""
    react_prompt = react_liveops_agent._build_system_prompt(DUMMY_PROJECT_ID)
    assert "Chrono Quest" in react_prompt
    assert "STG_08" in react_prompt
    assert "STG_12" in react_prompt
    assert "dau_drop_pct" in react_prompt
    assert "15.0" in react_prompt
    assert "get_semantic_metrics" in react_prompt
    assert "### Governed Semantic Layer Metrics (`analytics_marts`)" in react_prompt
    assert "`arppu_jpy`" in react_prompt
    assert "`stage_fail_rate`" in react_prompt
    assert "fct_game_events" in react_prompt
    assert "dim_fx_rates" in react_prompt
    assert "SAFE_DIVIDE" in react_prompt

    captured_prompts: list[str] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
    ) -> text_to_sql_demo.LLMResult:
        captured_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text=(
                "SELECT metric_date_jst, arppu_jpy "
                f"FROM `{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary` LIMIT 7"
            ),
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_call_llm_with_meta)
    text_to_sql_demo.generate_sql_with_meta(
        project_id=DUMMY_PROJECT_ID,
        schema_yml="models:\n  - name: fct_daily_kpi_summary",
        question="Calculate ARPPU and stage_fail_rate for focus stages.",
    )
    assert len(captured_prompts) == 1
    sql_prompt = captured_prompts[0]
    assert "Chrono Quest" in sql_prompt
    assert "STG_08" in sql_prompt
    assert "dau_drop_pct" in sql_prompt
    assert "### Governed Semantic Layer Metrics (`analytics_marts`)" in sql_prompt
    assert "ROUND(SAFE_DIVIDE(SUM(total_revenue_jpy), NULLIF(SUM(paying_users), 0)), 2)" in (
        sql_prompt
    )
    assert "fct_game_events" in sql_prompt
    assert "dim_fx_rates" in sql_prompt


def test_multi_tenant_dynamic_switching_star_blade_no_chrono_quest_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch GAME_ID=star_blade and verify zero Chrono Quest leakage across agents/guardrails."""
    _setup_two_tenant_workspace(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GAME_ID", "star_blade")

    # 1. react_liveops_agent system prompt + run_react_agent
    sb_react_prompt = react_liveops_agent._build_system_prompt(DUMMY_PROJECT_ID)
    assert "Star Blade" in sb_react_prompt
    assert "star_blade" in sb_react_prompt
    assert "RAID_99" in sb_react_prompt
    assert "BOSS_EX1" in sb_react_prompt
    assert "12.0" in sb_react_prompt
    assert "### Governed Semantic Layer Metrics (`analytics_marts`)" in sb_react_prompt
    assert "Chrono Quest" not in sb_react_prompt
    assert "chrono_quest" not in sb_react_prompt

    captured_react_sys: list[str] = []

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> react_liveops_agent._ModelTurnOutput:
        captured_react_sys.append(system_prompt)
        return react_liveops_agent._ModelTurnOutput(text="Star Blade OK.", tool_calls=[])

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    react_liveops_agent.run_react_agent(
        question="Analyze Star Blade RAID_99 KPI.",
        provider="gemini",
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
    )
    assert len(captured_react_sys) == 1
    assert "Star Blade" in captured_react_sys[0]
    assert "RAID_99" in captured_react_sys[0]
    assert "Chrono Quest" not in captured_react_sys[0]

    # 2. text_to_sql_demo SQL + summary prompts
    captured_sql_prompts: list[str] = []
    monkeypatch.setattr(
        text_to_sql_demo,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0, provider=None: (
            captured_sql_prompts.append(prompt)
            or text_to_sql_demo.LLMResult(
                text="SELECT 1",
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        ),
    )
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Star Blade** — Studio",
    )
    text_to_sql_demo.generate_sql_with_meta(
        project_id=DUMMY_PROJECT_ID,
        schema_yml="models: []",
        question="Query RAID_99 fail rate.",
    )
    text_to_sql_demo.summarize_answer_with_meta(
        question="Summarize RAID_99 fail rate.",
        sql="SELECT 1",
        rows=[{"stage_id": "RAID_99", "stage_fail_rate": 0.48}],
    )
    assert len(captured_sql_prompts) == 2
    for prompt_text in captured_sql_prompts:
        assert "Star Blade" in prompt_text
        assert "RAID_99" in prompt_text
        assert "Chrono Quest" not in prompt_text

    # 3. daily_report_agent prompts and critical report
    captured_daily_prompts: list[str] = []
    monkeypatch.setattr(
        daily_report_agent,
        "call_llm",
        lambda prompt, temperature=0.0: (
            captured_daily_prompts.append(prompt) or '{"needs_drilldown": false, "reason": "ok"}'
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "call_llm_with_meta",
        lambda prompt, temperature=0.0: (
            captured_daily_prompts.append(prompt)
            or text_to_sql_demo.LLMResult(
                text="# Star Blade Daily Report",
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        ),
    )
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Star Blade** — Studio",
    )
    daily_report_agent.run_autonomous_drilldown(
        bq_client=MagicMock(),
        project_id=DUMMY_PROJECT_ID,
        schema_yml="models: []",
        kpi_rows=[{"metric_date_jst": "2026-12-06", "dau": 5000}],
        high_risk_rows=[],
    )
    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-06",
        generated_at_jst="2026-12-06 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-06", "dau": 5000}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="Normal",
            executed=False,
        ),
    )
    daily_report_agent.extract_kb_insight(
        kpi_data="[]",
        drilldown_data="{}",
        daily_report="Star Blade report",
    )
    critical_md = daily_report_agent.build_critical_freshness_report(
        report_date_jst="2026-12-06",
        generated_at_jst="2026-12-06 09:00 JST",
        freshness={"status": "CRITICAL", "summary": "Empty"},
        anomalies={"status": "OK", "scope": "JOBS_BY_PROJECT", "summary": "Healthy", "alerts": []},
    )
    assert len(captured_daily_prompts) == 3
    for prompt_text in captured_daily_prompts[:2]:
        assert "Star Blade" in prompt_text
        assert "RAID_99" in prompt_text
        assert "12.0" in prompt_text
        assert "### Governed Semantic Layer Metrics (`analytics_marts`)" in prompt_text
        assert "Chrono Quest" not in prompt_text
        assert "Free Chrono Stones" not in prompt_text
    assert "Mecha RPG" in captured_daily_prompts[1]
    assert "Star Blade" in captured_daily_prompts[2]
    assert "Chrono Quest" not in captured_daily_prompts[2]
    assert "# [CRITICAL ALERT] Star Blade" in critical_md
    assert "Chrono Quest" not in critical_md

    # 4. security_guardrails.check_data_freshness dynamic threshold + fallback
    # 14% drop (1000 -> 860): star_blade (12.0%) triggers WARNING, chrono_quest (15.0%) stays OK
    bq_14_drop = _make_freshness_bq_client(latest_dau=860, prev_7d_avg_dau=1000.0)
    sb_freshness = security_guardrails.check_data_freshness(bq_14_drop, DUMMY_PROJECT_ID)
    assert sb_freshness["status"] == "WARNING"
    assert "12.0%" in sb_freshness["summary"]

    monkeypatch.setenv("GAME_ID", "chrono_quest")
    cq_freshness = security_guardrails.check_data_freshness(bq_14_drop, DUMMY_PROJECT_ID)
    assert cq_freshness["status"] == "OK"

    # Explicit dau_drop_pct overrides env tenant config
    override_ok = security_guardrails.check_data_freshness(
        bq_14_drop,
        DUMMY_PROJECT_ID,
        dau_drop_pct=20.0,
    )
    assert override_ok["status"] == "OK"

    # Graceful fallback to DAU_DROP_WARNING_RATIO (0.80) when tenant config fails to load
    monkeypatch.setattr(
        tenant_config,
        "load_tenant_config",
        lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("missing")),
    )
    fallback_ok = security_guardrails.check_data_freshness(
        _make_freshness_bq_client(latest_dau=500, prev_7d_avg_dau=1000.0),
        DUMMY_PROJECT_ID,
    )
    assert fallback_ok["status"] == "OK"
    fallback_warn = security_guardrails.check_data_freshness(
        _make_freshness_bq_client(latest_dau=150, prev_7d_avg_dau=1000.0),
        DUMMY_PROJECT_ID,
    )
    assert fallback_warn["status"] == "WARNING"
    assert "80.0%" in fallback_warn["summary"]


def test_daily_report_main_forwards_tenant_dau_drop_pct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify daily_report_agent.main() passes tenant dau_drop_pct to check_data_freshness."""
    _setup_two_tenant_workspace(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GAME_ID", "star_blade")

    monkeypatch.setattr(daily_report_agent.bigquery, "Client", lambda **kwargs: MagicMock())
    seen_freshness_kwargs: list[dict[str, Any]] = []

    def _fake_check_freshness(
        client: Any,
        project_id: str,
        dataset: str = "analytics_marts",
        dau_drop_pct: float | None = None,
        game_id: str | None = None,
    ) -> dict[str, Any]:
        seen_freshness_kwargs.append(
            {
                "dataset": dataset,
                "dau_drop_pct": dau_drop_pct,
                "game_id": game_id,
            }
        )
        return {"status": "CRITICAL", "summary": "Simulated empty table"}

    monkeypatch.setattr(daily_report_agent, "check_data_freshness", _fake_check_freshness)
    monkeypatch.setattr(
        daily_report_agent,
        "check_bigquery_anomalies",
        lambda client, project_id, region="asia-northeast1": {
            "status": "OK",
            "alerts": [],
            "summary": "Healthy",
            "scope": "JOBS_BY_PROJECT",
        },
    )
    saved_reports: list[str] = []
    monkeypatch.setattr(
        daily_report_agent,
        "save_report",
        lambda **kwargs: (
            saved_reports.append(kwargs["report_result"].text) or (tmp_path / "daily.md")
        ),
    )

    daily_report_agent.main()

    assert seen_freshness_kwargs == [
        {"dataset": "analytics_marts", "dau_drop_pct": 12.0, "game_id": "star_blade"}
    ]
    assert len(saved_reports) == 1
    assert "# [CRITICAL ALERT] Star Blade" in saved_reports[0]
    assert "Chrono Quest" not in saved_reports[0]


def test_streamlit_app_semantic_panel_presets_tenant_switching_and_dockerfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify UI presets, zero Chrono Quest hardcoding, Dockerfile COPY, and AppTest rendering."""
    import google.cloud.bigquery as bigquery_mod
    import memory_store
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    import ai_demo.memory_store as pkg_memory_store

    # 1. Dockerfile copies all marts YAML files (schema.yml, semantic_models.yml, metrics.yml)
    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY dbt_project/models/marts/*.yml ./dbt_project/models/marts/" in dockerfile_text
    assert (
        "COPY dbt_project/models/marts/schema.yml ./dbt_project/models/marts/schema.yml"
        not in dockerfile_text
    )

    # 2. app.py removes hardcoded Chrono Quest and adds 2 P1-asset presets (total 7)
    app_source = Path(app.__file__).read_text(encoding="utf-8")
    assert "Chrono Quest" not in app_source
    assert "@st.cache_data" in app_source
    assert "セマンティック指標辞書 (Semantic Metrics)" in app_source

    assert len(app.PRESET_QUESTIONS) == 7
    preset_blob = "\n".join(f"{label} {q}" for label, q in app.PRESET_QUESTIONS[5:])
    assert "fct_game_events" in preset_blob
    assert "focus_stages" in preset_blob
    assert "dim_fx_rates" in preset_blob
    assert "fct_daily_kpi_summary" in preset_blob

    # 3. Offline AppTest under GAME_ID=star_blade renders dynamic tenant info + 8 semantic metrics
    _setup_two_tenant_workspace(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GAME_ID", "star_blade")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(bigquery_mod, "Client", lambda **kwargs: MagicMock())

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at.exception
        assert not at.error

        assert any("Star Blade" in t.value for t in at.title)
        assert any("Star Blade" in h.value for h in at.sidebar.header)

        sidebar_text = "\n".join(
            [*(el.value for el in at.sidebar.caption), *(el.value for el in at.sidebar.markdown)]
        )
        assert "star_blade" in sidebar_text
        assert "Star Blade" in sidebar_text
        assert "JPY" in sidebar_text
        assert "RAID_99" in sidebar_text
        assert "Chrono Quest" not in sidebar_text

        # All 8 governed semantic metrics appear in the 運用・FinOps -> セキュリティ・指標辞書 view
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert not at.error
        at.segmented_control(key="ops_subtab").set_value(app.OPS_SECTION_SECURITY).run()
        assert not at.exception
        assert not at.error

        catalog = semantic_layer.load_semantic_catalog()
        main_text = "\n".join(
            [*(el.value for el in at.main.caption), *(el.value for el in at.main.markdown)]
        )
        main_code = "\n".join(el.value for el in at.main.code)
        for metric in catalog.metrics:
            assert metric.name in main_text
            assert metric.source_model in main_text
            assert metric.canonical_sql in main_code
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
