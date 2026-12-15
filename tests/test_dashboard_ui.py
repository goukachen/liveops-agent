"""Unit and AppTest UI tests for the flat SaaS UI and LiveOps dashboard."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import ai_demo.app as app
import ai_demo.dashboard_data as dashboard_data
import ai_demo.dashboard_view as dashboard_view
from ai_demo.text_to_sql_demo import ALLOWED_DATASET, MAX_BYTES_BILLED, validate_read_only_sql

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DUMMY_PROJECT_ID = "ci-dummy-project"

# Simplified Chinese characters and common Chinese UI tokens strictly banned in Japanese UI.
_SIMPLIFIED_ONLY_CHARS = set(
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝与个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)
_FORBIDDEN_CN_UI_PHRASES = (
    "提炼本对话",
    "欢迎使用",
    "新建对话",
    "导出 Markdown",
    "FinOps 与可观测性",
    "语义指标字典",
    "历史对话",
    "长期记忆",
    "已沉淀知识库",
    "技术细节",
    "确认写入知识库",
    "待确认知识候选",
    "重点关卡失败率",
    "多币种汇率波动",
    "长草期",
    "長草期",
    "查看详情",
    "暂无数据",
    "加载失败",
    "切换视图",
)


def _sample_bundle(
    *,
    has_market_baseline: bool = True,
    with_ml: bool = True,
    days: int = 7,
) -> dashboard_data.DashboardBundle:
    """Create a realistic, PII-free DashboardBundle for offline UI tests."""
    kpi_df = pd.DataFrame(
        [
            {
                "metric_date_jst": "2026-12-07",
                "game_id": "chrono_quest",
                "dau": 12000,
                "paying_users": 600,
                "total_revenue_jpy": 2_400_000,
                "arppu_jpy": 4000,
                "total_login_count": 20000,
                "total_stage_clear_count": 9000,
                "total_stage_fail_count": 3000,
                "total_cs_ticket_count": 18,
            },
            {
                "metric_date_jst": "2026-12-08",
                "game_id": "chrono_quest",
                "dau": 12600,
                "paying_users": 630,
                "total_revenue_jpy": 2_646_000,
                "arppu_jpy": 4200,
                "total_login_count": 21200,
                "total_stage_clear_count": 9400,
                "total_stage_fail_count": 3200,
                "total_cs_ticket_count": 22,
            },
        ]
    )
    forecast_df = (
        pd.DataFrame(
            [
                {
                    "metric_date_jst": "2026-12-09",
                    "metric_name": "dau",
                    "record_type": "forecast",
                    "actual_value": None,
                    "forecast_value": 12800.0,
                    "lower_bound_95": 11800.0,
                    "upper_bound_95": 13800.0,
                    "is_anomaly": False,
                    "is_anomaly_below_lower_bound": False,
                },
                {
                    "metric_date_jst": "2026-12-09",
                    "metric_name": "total_revenue_jpy",
                    "record_type": "forecast",
                    "actual_value": None,
                    "forecast_value": 2_700_000.0,
                    "lower_bound_95": 2_300_000.0,
                    "upper_bound_95": 3_100_000.0,
                    "is_anomaly": False,
                    "is_anomaly_below_lower_bound": False,
                },
            ]
        )
        if with_ml
        else pd.DataFrame(columns=list(dashboard_data.KPI_FORECAST_COLUMNS))
    )
    churn_df = pd.DataFrame(
        [
            {"churn_risk_level": "High", "player_count": 45, "total_ltv_jpy": 1_800_000},
            {"churn_risk_level": "Medium", "player_count": 120, "total_ltv_jpy": 2_400_000},
            {"churn_risk_level": "Low", "player_count": 835, "total_ltv_jpy": 5_000_000},
        ]
    )
    vip_df = pd.DataFrame(
        [
            {
                "user_id": "u_vip_001",
                "platform": "iOS",
                "lifetime_value_jpy": 185000,
                "churn_risk_level": "High",
                "open_ticket_count": 2,
                "last_failed_stage_id": "STG_12",
                "churn_probability": 0.87 if with_ml else None,
                "ml_risk_tier": "Critical" if with_ml else None,
                "top_churn_driver_1": "stg12_fail_count_7d" if with_ml else None,
            },
            {
                "user_id": "u_vip_002",
                "platform": "Android",
                "lifetime_value_jpy": 92000,
                "churn_risk_level": "High",
                "open_ticket_count": 1,
                "last_failed_stage_id": "STG_10",
                "churn_probability": 0.68 if with_ml else None,
                "ml_risk_tier": "High" if with_ml else None,
                "top_churn_driver_1": "open_bug_ticket_count" if with_ml else None,
            },
        ]
    )
    stage_df = pd.DataFrame(
        [
            {
                "stage_id": "STG_12",
                "clear_count": 320,
                "fail_count": 480,
                "attempt_count": 800,
                "stage_fail_rate": 0.60,
            },
            {
                "stage_id": "STG_10",
                "clear_count": 550,
                "fail_count": 350,
                "attempt_count": 900,
                "stage_fail_rate": 0.3889,
            },
            {
                "stage_id": "STG_05",
                "clear_count": 880,
                "fail_count": 120,
                "attempt_count": 1000,
                "stage_fail_rate": 0.12,
            },
        ]
    )
    market_df = pd.DataFrame(
        [
            {
                "ranking_date_jst": "2026-12-08",
                "has_prev_day_baseline": has_market_baseline,
                "rank": 1,
                "app_name": "Monster Strike",
                "publisher": "MIXI",
                "category": "Games",
                "prev_day_rank": 3 if has_market_baseline else None,
                "rank_delta": 2 if has_market_baseline else None,
                "is_new_entry": False,
                "is_top5_mover": False,
            },
            {
                "ranking_date_jst": "2026-12-08",
                "has_prev_day_baseline": has_market_baseline,
                "rank": 2,
                "app_name": "Chrono Quest",
                "publisher": "CQ Studio",
                "category": "RPG",
                "prev_day_rank": None,
                "rank_delta": None,
                "is_new_entry": has_market_baseline,
                "is_top5_mover": has_market_baseline,
            },
        ]
    )
    return dashboard_data.DashboardBundle(
        status="ready",
        status_message="",
        game_id="chrono_quest",
        days=days,
        latest_metric_date="2026-12-08",
        kpi_daily_df=kpi_df,
        kpi_forecast_df=forecast_df,
        churn_distribution_df=churn_df,
        high_risk_players_df=vip_df,
        stage_metrics_df=stage_df,
        appstore_ranking_df=market_df,
        total_bytes_billed=4_194_304,
        section_errors={},
    )


# ---------------------------------------------------------------------------
# 1. SQL Governance, Partition Pruning & PII Guardrails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("days", [7, 14, 30])
def test_dashboard_sql_governance_strict_rules(days: int) -> None:
    """Verify every dashboard SQL query obeys read-only, marts-only, game_id, and zero-PII rules."""
    queries = dashboard_data.build_dashboard_queries(
        project_id=DUMMY_PROJECT_ID,
        game_id="star_blade",
        days=days,
    )
    assert set(queries.keys()) == {
        "kpi_daily",
        "kpi_forecast",
        "churn_distribution",
        "high_risk_players",
        "ml_churn_scores",
        "stage_metrics",
        "appstore_ranking",
    }

    table_ref_re = re.compile(
        rf"`{re.escape(DUMMY_PROJECT_ID)}\.{re.escape(ALLOWED_DATASET)}\.([a-z0-9_]+)`"
    )
    referenced_tables: set[str] = set()

    for name, sql in queries.items():
        # Must pass centralized read-only guardrail without error
        validated = validate_read_only_sql(sql, DUMMY_PROJECT_ID)
        assert validated == sql

        # Zero SELECT * or CURRENT_DATE/CURRENT_TIMESTAMP
        assert not re.search(r"(?i)\bSELECT\s+\*", sql), f"SELECT * found in {name}"
        assert "CURRENT_DATE" not in sql.upper(), f"CURRENT_DATE found in {name}"
        assert "CURRENT_TIMESTAMP" not in sql.upper(), f"CURRENT_TIMESTAMP found in {name}"

        # Must filter explicitly by tenant game_id
        assert "game_id = 'star_blade'" in sql, f"Missing game_id filter in {name}"

        # Must NEVER select PII or raw ticket messages
        for forbidden_col in (
            "username",
            "email",
            "phone",
            "latest_open_ticket_message",
            "ai_context_summary",
        ):
            assert forbidden_col not in sql.lower(), f"Forbidden column {forbidden_col} in {name}"

        tables_in_query = set(table_ref_re.findall(sql))
        assert tables_in_query, f"No qualified analytics_marts table found in {name}"
        assert tables_in_query.issubset(dashboard_data.ALLOWED_DASHBOARD_TABLES), (
            f"Unexpected table(s) in {name}: {tables_in_query}"
        )
        referenced_tables.update(tables_in_query)

    # All 6 approved tables are covered
    assert referenced_tables == dashboard_data.ALLOWED_DASHBOARD_TABLES

    # Partition window pruning matches days - 1 interval on time-series/event/ML/market queries
    expected_interval = f"INTERVAL {days - 1} DAY"
    for partitioned_query in (
        "kpi_daily",
        "kpi_forecast",
        "ml_churn_scores",
        "stage_metrics",
        "appstore_ranking",
    ):
        assert expected_interval in queries[partitioned_query], (
            f"Missing {expected_interval} partition pruning in {partitioned_query}"
        )


def test_dashboard_query_builder_rejects_injection_and_invalid_days() -> None:
    """Reject malformed project_id, game_id, or unsupported lookback days."""
    with pytest.raises(ValueError):
        dashboard_data.build_dashboard_queries("bad; DROP TABLE x", "chrono_quest", 7)
    with pytest.raises(ValueError):
        dashboard_data.build_dashboard_queries(DUMMY_PROJECT_ID, "chrono-quest", 7)
    with pytest.raises(ValueError):
        dashboard_data.build_dashboard_queries(DUMMY_PROJECT_ID, "chrono_quest", 99)
    with pytest.raises(ValueError):
        dashboard_data.build_dashboard_queries(DUMMY_PROJECT_ID, "chrono_quest", True)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Graceful Degradation, Cost Guardrail & PII Masking in dashboard_data
# ---------------------------------------------------------------------------


def test_load_dashboard_bundle_graceful_degradation_and_cost_cap() -> None:
    """Verify missing project_id, ADC failure, partial ML outage, and empty tables degrade."""
    # 1. Missing GCP_PROJECT_ID -> unavailable without touching BigQuery client
    called = False

    def _never_called(proj: str, loc: str) -> Any:
        nonlocal called
        called = True
        return MagicMock()

    no_env = dashboard_data.load_dashboard_bundle(
        project_id="",
        game_id="chrono_quest",
        days=7,
        client_factory=_never_called,
    )
    assert called is False
    assert no_env.status == "unavailable"
    assert "GCP_PROJECT_ID" in no_env.status_message
    assert no_env.kpi_daily_df.empty

    # 2. ADC / BigQuery Client init failure -> unavailable
    adc_fail = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        client_factory=lambda proj, loc: (_ for _ in ()).throw(RuntimeError("ADC missing")),
    )
    assert adc_fail.status == "unavailable"
    assert "ADC" in adc_fail.status_message

    # 3. Core tables fail -> unavailable
    all_fail = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        client_factory=lambda proj, loc: MagicMock(),
        query_runner=lambda client, sql: (_ for _ in ()).throw(RuntimeError("Not found")),
    )
    assert all_fail.status == "unavailable"
    assert "analytics_marts" in all_fail.status_message

    # 3b. Fatal project/auth error on kpi_daily fails fast in 1 roundtrip
    fatal_calls: list[str] = []

    def _fatal_runner(client: Any, sql: str) -> tuple[list[dict[str, Any]], int, int]:
        fatal_calls.append(sql)
        raise RuntimeError(f"404 Not found: Project {DUMMY_PROJECT_ID}")

    fatal_fail = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        client_factory=lambda proj, loc: MagicMock(),
        query_runner=_fatal_runner,
    )
    assert fatal_fail.status == "unavailable"
    assert len(fatal_calls) == 1

    # 4. Optional BQML tables missing while core KPI succeeds -> partial + PII masked
    def _partial_runner(client: Any, sql: str) -> tuple[list[dict[str, Any]], int, int]:
        if "mart_ml_" in sql:
            raise RuntimeError("Table mart_ml_* not found")
        if "fct_jp_appstore_daily_ranking" in sql:
            return [], 0, 0
        if "fct_daily_kpi_summary" in sql:
            return (
                [
                    {
                        "metric_date_jst": "2026-12-08",
                        "game_id": "chrono_quest",
                        "dau": 1000,
                        "paying_users": 50,
                        "total_revenue_jpy": 150000,
                        "arppu_jpy": 3000,
                        "total_login_count": 2000,
                        "total_stage_clear_count": 800,
                        "total_stage_fail_count": 200,
                        "total_cs_ticket_count": 5,
                    }
                ],
                1024,
                2048,
            )
        if "churn_risk_level = 'High'" in sql:
            return (
                [
                    {
                        "user_id": "u_lead@example.com",
                        "platform": "iOS",
                        "lifetime_value_jpy": 50000,
                        "churn_risk_level": "High",
                        "open_ticket_count": 1,
                        "last_failed_stage_id": "STG_12",
                    }
                ],
                512,
                1024,
            )
        return [], 0, 0

    partial = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=14,
        client_factory=lambda proj, loc: MagicMock(),
        query_runner=_partial_runner,
    )
    assert partial.status == "partial"
    assert "kpi_forecast" in partial.section_errors
    assert "ml_churn_scores" in partial.section_errors
    assert len(partial.kpi_daily_df) == 1
    assert partial.total_bytes_billed == 3072
    vip_user_val = str(partial.high_risk_players_df.iloc[0]["user_id"])
    assert "lead@example.com" not in vip_user_val
    assert "[MASKED_EMAIL]" in vip_user_val

    # 5. Default run_safe_query enforces MAX_BYTES_BILLED = 100 MB on QueryJobConfig
    fake_client = MagicMock()
    fake_job = MagicMock()
    fake_job.result.return_value = []
    fake_job.total_bytes_processed = 0
    fake_job.total_bytes_billed = 0
    fake_client.query.return_value = fake_job

    empty_bundle = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        client_factory=lambda proj, loc: fake_client,
    )
    assert empty_bundle.status == "empty"
    assert fake_client.query.call_count == 7
    for call in fake_client.query.call_args_list:
        job_config = call.kwargs["job_config"]
        assert job_config.maximum_bytes_billed == MAX_BYTES_BILLED


# ---------------------------------------------------------------------------
# 3. Theme Config, Dockerfile, ECharts Dataset & Pure Japanese Checks
# ---------------------------------------------------------------------------


def test_theme_config_dockerfile_and_pure_japanese_ui_compliance() -> None:
    """Verify .streamlit/config.toml, Dockerfile COPY, zero Chinese chars, and accessibility."""
    config_path = PROJECT_ROOT / ".streamlit" / "config.toml"
    assert config_path.is_file()
    config_raw = config_path.read_text(encoding="utf-8")
    parsed_cfg = tomllib.loads(config_raw)

    theme = parsed_cfg["theme"]
    assert theme["base"] == "light"
    assert theme["backgroundColor"] == "#F8FAFC"
    assert theme["secondaryBackgroundColor"] == "#FFFFFF"
    assert theme["showWidgetBorder"] is True
    assert theme["showSidebarBorder"] is True
    assert "sidebar" in theme
    assert theme["sidebar"]["backgroundColor"] == "#FFFFFF"

    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY .streamlit/ ./.streamlit/" in dockerfile_text

    # Check config.toml and all UI Python files for zero Chinese / zero deprecated APIs
    for phrase in _FORBIDDEN_CN_UI_PHRASES:
        assert phrase not in config_raw

    for rel_path in (
        "ai_demo/app.py",
        "ai_demo/dashboard_data.py",
        "ai_demo/dashboard_view.py",
    ):
        file_path = PROJECT_ROOT / rel_path
        src = file_path.read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"Deprecated use_container_width in {rel_path}"
        assert "Chrono Quest" not in src, f"Hardcoded Chrono Quest found in {rel_path}"
        assert "unsafe_allow_html" not in src, f"CSS/HTML hack found in {rel_path}"

        tree = ast.parse(src)
        literals = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for lit in literals:
            bad_chars = _SIMPLIFIED_ONLY_CHARS.intersection(lit)
            assert not bad_chars, f"Simplified Chinese {sorted(bad_chars)} in {rel_path}: {lit!r}"
            for phrase in _FORBIDDEN_CN_UI_PHRASES:
                assert phrase not in lit, f"Forbidden Chinese phrase {phrase!r} in {rel_path}"

        # Also check comments in the file have no simplified Chinese characters
        bad_comment_chars = _SIMPLIFIED_ONLY_CHARS.intersection(src)
        assert not bad_comment_chars, (
            f"Simplified Chinese in {rel_path}: {sorted(bad_comment_chars)}"
        )

    # Verify ECharts option builders use dataset.source DataFrames with no JS functions
    bundle = _sample_bundle(with_ml=True)
    kpi_opt, kpi_alt = dashboard_view.build_kpi_trend_echarts_option(
        bundle.kpi_daily_df,
        bundle.kpi_forecast_df,
        base_currency="JPY",
    )
    assert isinstance(kpi_opt["dataset"]["source"], pd.DataFrame)
    assert "DAU 予測" in kpi_opt["dataset"]["source"].columns
    assert kpi_alt.strip()

    stage_opt, stage_alt = dashboard_view.build_stage_fail_echarts_option(
        bundle.stage_metrics_df,
        focus_stages=("STG_10", "STG_12"),
    )
    assert isinstance(stage_opt["dataset"]["source"], pd.DataFrame)
    assert any("★ STG_12" == lbl for lbl in stage_opt["dataset"]["source"]["stage_label"])
    assert stage_alt.strip()

    churn_opt, churn_alt = dashboard_view.build_churn_mix_echarts_option(
        bundle.churn_distribution_df
    )
    assert isinstance(churn_opt["dataset"]["source"], pd.DataFrame)
    assert churn_alt.strip()


# ---------------------------------------------------------------------------
# 4. AppTest End-to-End UI Navigation, Dashboard, Cache & AI Drilldown
# ---------------------------------------------------------------------------


def test_apptest_dashboard_rendering_cache_refresh_and_view_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify 3-view switching, Dashboard charts/tables, cache clear, and zero hidden BQ calls."""
    import google.cloud.bigquery as bigquery_mod
    import memory_store
    import react_liveops_agent as plain_react_liveops_agent

    import ai_demo.memory_store as pkg_memory_store
    import ai_demo.react_liveops_agent as pkg_react_liveops_agent

    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "test-dummy-gemini-key")
    monkeypatch.delenv("BQ_LOCATION", raising=False)
    # Force ADC failure if any unmocked BigQuery/GCS client is ever constructed offline.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "nonexistent-adc.json"))
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)

    bq_client_calls: list[dict[str, Any]] = []

    def _fake_bq_client(*args: Any, **kwargs: Any) -> MagicMock:
        bq_client_calls.append({"args": args, "kwargs": kwargs})
        return MagicMock()

    monkeypatch.setattr(bigquery_mod, "Client", _fake_bq_client)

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
        return _sample_bundle(has_market_baseline=True, with_ml=True, days=days)

    monkeypatch.setattr(dashboard_data, "load_dashboard_bundle", _fake_load_bundle)

    def _fake_react(**kwargs: Any) -> dict[str, Any]:
        return {
            "trace_id": "drilltrace01",
            "answer": "結論：STG_12 の失敗率 60% が DAU 低下の主因です。",
            "model_used": "gemini/gemini-3.8-flash",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 1024,
            "elapsed_seconds": 0.2,
            "input_tokens": 200,
            "output_tokens": 50,
            "llm_steps": 1,
        }

    monkeypatch.setattr(pkg_react_liveops_agent, "run_react_agent", _fake_react)
    monkeypatch.setattr(plain_react_liveops_agent, "run_react_agent", _fake_react)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        # 1. Default view is Dashboard -> renders 4 KPI metrics, 2 ECharts charts, 2 DataFrames
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at.exception
        assert not at.error
        assert len(load_calls) == 1
        assert load_calls[0] == (DUMMY_PROJECT_ID, "chrono_quest", 7)

        metric_map = {m.label: m.value for m in at.metric}
        assert metric_map["DAU"] == "12,600"
        assert metric_map["日次売上 (JPY)"] == "¥2,646,000"
        assert metric_map["ARPPU (JPY)"] == "¥4,200"
        assert metric_map["高リスク離脱プレイヤー"] == "45"

        assert len(at.echarts_chart) == 2
        assert len(at.dataframe) == 2
        market_df = at.dataframe[0].value
        assert list(market_df["delta_label"]) == ["▲ +2", "NEW"]
        vip_df = at.dataframe[1].value
        assert list(vip_df["user_id"]) == ["u_vip_001", "u_vip_002"]

        # 2. Switch right chart to Churn Mix donut -> uses cached bundle (no new BQ call)
        at.segmented_control(key="dashboard_risk_chart_mode").set_value("離脱リスク構成").run()
        assert not at.exception
        assert len(load_calls) == 1
        assert len(at.echarts_chart) == 2
        assert at.echarts_chart[1].spec["series"][0]["type"] == "pie"

        # 3. Click refresh button -> clears cache and re-fetches
        at.button(key="dashboard_refresh_btn").click().run()
        assert not at.exception
        assert len(load_calls) == 2

        # 4. Change period to 14日間 -> queries days=14
        at.segmented_control(key="dashboard_days").set_value(14).run()
        assert not at.exception
        assert load_calls[-1] == (DUMMY_PROJECT_ID, "chrono_quest", 14)

        # 5. Switch to Ops view -> ZERO dashboard queries executed
        calls_before_ops = len(load_calls)
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert not at.error
        assert len(load_calls) == calls_before_ops
        assert bq_client_calls == []

        # 6. Switch back to Dashboard and click 'AI で深掘り' -> switches to Copilot
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        assert not at.exception
        at.button(key="dashboard_drill_kpi_btn").click().run()
        assert not at.exception
        assert not at.error
        assert len(bq_client_calls) == 1
        assert bq_client_calls[0] == {
            "args": (),
            "kwargs": {"project": DUMMY_PROJECT_ID, "location": "asia-northeast1"},
        }
        assert at.session_state["active_view"] == app.VIEW_COPILOT
        assert len(at.chat_message) == 2
        assert any("STG_12" in md.value for md in at.chat_message[1].markdown)

        # 7. Verify empty Copilot view renders 4 st.pills and NO blue st.info banner
        at.button(key="new_session_btn").click().run()
        assert not at.exception
        assert not at.info
        assert len(at.pills) == 1
        assert len(at.pills[0].options) == 4
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_dashboard_graceful_fallback_without_gcp_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify Dashboard renders cleanly without errors when GCP_PROJECT_ID is unset."""
    import memory_store

    import ai_demo.memory_store as pkg_memory_store

    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(pkg_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=10).run()
        assert not at.exception
        assert not at.error
        assert len(at.info) == 1
        assert "GCP_PROJECT_ID" in at.info[0].value
        assert any(b.key == "dashboard_unavailable_copilot_btn" for b in at.button)
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
