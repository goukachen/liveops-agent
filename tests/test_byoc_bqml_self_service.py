"""Tests for PR V2-2: BYOC optional BQML toggle and self-service training."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
import streamlit as st
from google.api_core.exceptions import Forbidden, NotFound
from streamlit.testing.v1 import AppTest

from ai_demo import (
    app,
    background_jobs,
    bqml_self_service,
    dashboard_data,
    memory_store,
    react_liveops_agent,
    tenant_config,
    tenant_registry_store,
    text_to_sql_demo,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DUMMY_PROJECT_ID = "ci-dummy-project"
DUMMY_BYOC_PROJECT_ID = "eval-dummy-project"

# Simplified-Chinese-only codepoints that must not appear in Japanese UI/code files.
_SIMPLIFIED_ONLY_CHARS: frozenset[str] = frozenset(
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
    "说问时统户风险预测异训练权开闭击确认载败转编辑换询复链隐无给让从并还应须过吗呢吧啊呀哦账务级库连结项标览签页钮栏选误"
)


def _sample_kpi_rows() -> list[dict[str, Any]]:
    return [
        {
            "metric_date_jst": "2026-12-07",
            "game_id": "chrono_quest",
            "dau": 1000,
            "paying_users": 50,
            "total_revenue_jpy": 200000,
            "arppu_jpy": 4000,
            "total_login_count": 2100,
            "total_stage_clear_count": 850,
            "total_stage_fail_count": 150,
            "total_cs_ticket_count": 4,
        },
        {
            "metric_date_jst": "2026-12-08",
            "game_id": "chrono_quest",
            "dau": 1100,
            "paying_users": 55,
            "total_revenue_jpy": 231000,
            "arppu_jpy": 4200,
            "total_login_count": 2250,
            "total_stage_clear_count": 900,
            "total_stage_fail_count": 200,
            "total_cs_ticket_count": 5,
        },
    ]


def _sample_bundle(
    *,
    game_id: str = "chrono_quest",
    bqml_enabled: bool = True,
    missing_bqml_tables: tuple[str, ...] = (),
    with_ml_data: bool = True,
) -> dashboard_data.DashboardBundle:
    kpi_df = pd.DataFrame(_sample_kpi_rows())
    kpi_df["game_id"] = game_id
    if with_ml_data and bqml_enabled and not missing_bqml_tables:
        fc_df = pd.DataFrame(
            [
                {
                    "metric_date_jst": "2026-12-09",
                    "metric_name": "dau",
                    "record_type": "forecast",
                    "actual_value": None,
                    "forecast_value": 1180.0,
                    "lower_bound_95": 1100.0,
                    "upper_bound_95": 1260.0,
                    "is_anomaly": False,
                    "is_anomaly_below_lower_bound": False,
                },
                {
                    "metric_date_jst": "2026-12-09",
                    "metric_name": "total_revenue_jpy",
                    "record_type": "forecast",
                    "actual_value": None,
                    "forecast_value": 245000.0,
                    "lower_bound_95": 210000.0,
                    "upper_bound_95": 280000.0,
                    "is_anomaly": False,
                    "is_anomaly_below_lower_bound": False,
                },
            ]
        )
    else:
        fc_df = pd.DataFrame(columns=list(dashboard_data.KPI_FORECAST_COLUMNS))

    churn_dist_df = pd.DataFrame(
        [
            {"churn_risk_level": "High", "player_count": 12, "total_ltv_jpy": 360000},
            {"churn_risk_level": "Medium", "player_count": 28, "total_ltv_jpy": 210000},
            {"churn_risk_level": "Low", "player_count": 60, "total_ltv_jpy": 90000},
        ]
    )
    high_risk_df = pd.DataFrame(
        [
            {
                "user_id": "u_001",
                "platform": "iOS",
                "lifetime_value_jpy": 85000,
                "churn_risk_level": "High",
                "open_ticket_count": 2,
                "last_failed_stage_id": "STG_12",
                "churn_probability": (
                    0.82 if (with_ml_data and bqml_enabled and not missing_bqml_tables) else None
                ),
                "ml_risk_tier": (
                    "Critical"
                    if (with_ml_data and bqml_enabled and not missing_bqml_tables)
                    else None
                ),
                "top_churn_driver_1": (
                    "stage_fail_count_7d"
                    if (with_ml_data and bqml_enabled and not missing_bqml_tables)
                    else None
                ),
            }
        ]
    )
    stage_df = pd.DataFrame(
        [
            {
                "stage_id": "STG_12",
                "clear_count": 100,
                "fail_count": 150,
                "attempt_count": 250,
                "stage_fail_rate": 0.6,
            }
        ]
    )
    market_df = pd.DataFrame(
        [
            {
                "ranking_date_jst": "2026-12-08",
                "has_prev_day_baseline": True,
                "rank": 1,
                "app_name": "Sample Quest",
                "publisher": "Sample Studio",
                "category": "RPG",
                "prev_day_rank": 2,
                "rank_delta": 1,
                "is_new_entry": False,
                "is_top5_mover": True,
            }
        ]
    )
    section_errors: dict[str, str] = {}
    if "mart_ml_kpi_forecast" in missing_bqml_tables:
        section_errors["kpi_forecast"] = "データ未構築または取得スキップ"
    if "mart_ml_player_churn_scores" in missing_bqml_tables:
        section_errors["ml_churn_scores"] = "データ未構築または取得スキップ"
    status = "partial" if section_errors else "ready"
    status_message = (
        "一部の補助データ（BQML / イベント）が未構築のため、取得可能な指標のみ表示しています。"
        if section_errors
        else ""
    )
    return dashboard_data.DashboardBundle(
        status=status,
        status_message=status_message,
        game_id=game_id,
        days=7,
        latest_metric_date="2026-12-08",
        kpi_daily_df=kpi_df,
        kpi_forecast_df=fc_df,
        churn_distribution_df=churn_dist_df,
        high_risk_players_df=high_risk_df,
        stage_metrics_df=stage_df,
        appstore_ranking_df=market_df,
        total_bytes_billed=1024,
        section_errors=section_errors,
        bqml_enabled=bqml_enabled,
        missing_bqml_tables=missing_bqml_tables,
    )


# ---------------------------------------------------------------------------
# 1. DynamicTenantRecord / TenantConfig / BQ Pre-check
# ---------------------------------------------------------------------------


def test_dynamic_tenant_record_enable_bqml_persistence_and_legacy_compat(tmp_path: Path) -> None:
    """enable_bqml defaults to True for legacy configs, validates bools, and persists."""
    legacy_payload = {
        "game_id": "legacy_quest",
        "display_name": "Legacy Quest",
        "gcp_project_id": DUMMY_BYOC_PROJECT_ID,
    }
    legacy_rec = tenant_registry_store.DynamicTenantRecord.from_dict(legacy_payload)
    assert legacy_rec.enable_bqml is True
    assert legacy_rec.to_dict()["enable_bqml"] is True

    null_payload = {**legacy_payload, "enable_bqml": None}
    assert tenant_registry_store.DynamicTenantRecord.from_dict(null_payload).enable_bqml is True

    with pytest.raises(ValueError, match="enable_bqml"):
        tenant_registry_store.DynamicTenantRecord.from_dict(
            {**legacy_payload, "enable_bqml": "false"}
        )
    with pytest.raises(ValueError, match="enable_bqml"):
        tenant_registry_store.DynamicTenantRecord(
            game_id="bad_bool",
            display_name="Bad Bool",
            enable_bqml="no",  # type: ignore[arg-type]
        )

    store = tenant_registry_store.TenantRegistryStore(local_dir=tmp_path / "ws")
    saved = store.upsert_tenant(
        game_id="lite_game",
        display_name="Lite Game",
        gcp_project_id=DUMMY_BYOC_PROJECT_ID,
        enable_bqml=False,
    )
    assert saved.enable_bqml is False
    cfg_path = tmp_path / "ws" / "tenants" / "lite_game" / "config.json"
    disk_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert disk_data["enable_bqml"] is False

    reloaded = store.get_tenant("lite_game")
    assert reloaded is not None
    assert reloaded.enable_bqml is False

    dyn_cfg = tenant_config.load_unified_tenant_config("lite_game", registry_store=store)
    assert dyn_cfg.enable_bqml is False
    assert tenant_config.is_bqml_enabled_tenant(dyn_cfg) is False
    assert tenant_config.is_bqml_enabled_tenant(dyn_cfg, dynamic_record=reloaded) is False


def test_is_bqml_enabled_tenant_respects_kb_only_and_static_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Static built-ins default True; KB-only tenants always return False."""
    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    static_cfg = tenant_config.load_tenant_config("chrono_quest")
    assert static_cfg.enable_bqml is True
    assert tenant_config.is_bqml_enabled_tenant(static_cfg) is True

    kb_only_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="kb_only_game",
        display_name="KB Only Game",
        gcp_project_id="",
        enable_bqml=True,
    )
    kb_cfg = tenant_config.build_dynamic_tenant_config(kb_only_rec)
    assert (
        tenant_config.is_bqml_enabled_tenant(
            kb_cfg,
            is_admin=False,
            enforce_ownership=True,
        )
        is False
    )

    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    assert tenant_config.is_bqml_enabled_tenant(kb_cfg, dynamic_record=kb_only_rec) is False


def test_bq_connection_precheck_skips_ml_tables_when_bqml_disabled() -> None:
    """test_bigquery_connection requires only 4 core tables when enable_bqml=False."""
    non_ml_tables = [
        tbl
        for tbl in tenant_registry_store.CORE_ANALYTICS_TABLES
        if tbl not in tenant_registry_store.BQML_ANALYTICS_TABLES
    ]
    fake_client = MagicMock()
    fake_client.list_tables.return_value = [
        type("_Tbl", (), {"table_id": tbl})() for tbl in non_ml_tables
    ]

    res_disabled = tenant_registry_store.test_bigquery_connection(
        DUMMY_BYOC_PROJECT_ID,
        bq_client=fake_client,
        enable_bqml=False,
    )
    assert res_disabled["ok"] is True
    assert res_disabled["status"] == "ready"
    assert res_disabled["ready_count"] == 4
    assert res_disabled["total_count"] == 4
    assert res_disabled["missing_tables"] == []

    res_enabled = tenant_registry_store.test_bigquery_connection(
        DUMMY_BYOC_PROJECT_ID,
        bq_client=fake_client,
        enable_bqml=True,
    )
    assert res_enabled["ok"] is False
    assert res_enabled["status"] == "partial"
    assert set(res_enabled["missing_tables"]) == set(tenant_registry_store.BQML_ANALYTICS_TABLES)


# ---------------------------------------------------------------------------
# 2. Dashboard Data Loader: Skip Queries & Distinguish NotFound vs Forbidden
# ---------------------------------------------------------------------------


def test_load_dashboard_bundle_skips_ml_queries_when_disabled() -> None:
    """When enable_bqml=False, zero mart_ml_* SQL queries are built or executed."""
    executed_sqls: list[str] = []

    def _runner(_client: Any, sql: str) -> tuple[list[dict[str, Any]], int, int]:
        executed_sqls.append(sql)
        if "fct_daily_kpi_summary" in sql and "GROUP BY" not in sql:
            return _sample_kpi_rows(), 512, 1024
        return [], 0, 0

    bundle = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        enable_bqml=False,
        client_factory=lambda _p, _l: MagicMock(),
        query_runner=_runner,
    )
    assert bundle.status == "ready"
    assert bundle.bqml_enabled is False
    assert bundle.missing_bqml_tables == ()
    assert len(executed_sqls) == 5
    assert all("mart_ml_" not in sql for sql in executed_sqls)
    assert bundle.kpi_forecast_df.empty


def test_load_dashboard_bundle_records_only_not_found_missing_ml_tables() -> None:
    """Missing ML tables record NotFound accurately while 403 Forbidden does not."""

    def _not_found_runner(_client: Any, sql: str) -> tuple[list[dict[str, Any]], int, int]:
        if "mart_ml_kpi_forecast" in sql:
            raise NotFound("Not found: Table ci-dummy-project:analytics_marts.mart_ml_kpi_forecast")
        if "mart_ml_player_churn_scores" in sql:
            raise NotFound(
                "Not found: Table ci-dummy-project:analytics_marts.mart_ml_player_churn_scores"
            )
        if "fct_daily_kpi_summary" in sql:
            return _sample_kpi_rows(), 100, 200
        return [], 0, 0

    partial = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        enable_bqml=True,
        client_factory=lambda _p, _l: MagicMock(),
        query_runner=_not_found_runner,
    )
    assert partial.status == "partial"
    assert partial.bqml_enabled is True
    assert partial.missing_bqml_tables == (
        "mart_ml_kpi_forecast",
        "mart_ml_player_churn_scores",
    )

    def _forbidden_runner(_client: Any, sql: str) -> tuple[list[dict[str, Any]], int, int]:
        if "mart_ml_kpi_forecast" in sql:
            raise Forbidden("403 Access Denied: table mart_ml_kpi_forecast")
        if "mart_ml_player_churn_scores" in sql:
            raise NotFound("Not found: Table mart_ml_player_churn_scores")
        if "fct_daily_kpi_summary" in sql:
            return _sample_kpi_rows(), 100, 200
        return [], 0, 0

    mixed = dashboard_data.load_dashboard_bundle(
        project_id=DUMMY_PROJECT_ID,
        game_id="chrono_quest",
        days=7,
        enable_bqml=True,
        client_factory=lambda _p, _l: MagicMock(),
        query_runner=_forbidden_runner,
    )
    assert mixed.missing_bqml_tables == ("mart_ml_player_churn_scores",)
    assert "kpi_forecast" in mixed.section_errors


# ---------------------------------------------------------------------------
# 3. Agent & Text-to-SQL Guardrails When BQML Is Disabled
# ---------------------------------------------------------------------------


def test_agent_and_text_to_sql_block_mart_ml_when_bqml_disabled() -> None:
    """Prompts, schema catalog, SQL validator, and toolkit block mart_ml_* if disabled."""
    dyn_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="no_ml_game",
        display_name="No ML Game",
        gcp_project_id=DUMMY_BYOC_PROJECT_ID,
        enable_bqml=False,
    )
    cfg = tenant_config.build_dynamic_tenant_config(dyn_rec)

    ctx = text_to_sql_demo.format_tenant_context_for_prompt(cfg)
    assert "Disabled" in ctx
    assert "mart_ml_*" in ctx

    sql_prompt = text_to_sql_demo.build_text_to_sql_prompt(
        project_id=DUMMY_BYOC_PROJECT_ID,
        schema_yml="models: []",
        question="今後7日間の売上予測を教えて",
        tenant_config=cfg,
    )
    assert "enable_bqml=false" in sql_prompt
    assert f"`{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`" not in sql_prompt

    sys_prompt = react_liveops_agent._build_system_prompt(
        DUMMY_BYOC_PROJECT_ID,
        tenant_config=cfg,
    )
    assert "enable_bqml=false" in sys_prompt
    assert "NEVER query `mart_ml_player_churn_scores`" in sys_prompt

    # Read-only validator blocks mart_ml_* when allow_bqml=False, keeps DROP as SqlSecurityError
    with pytest.raises(text_to_sql_demo.SqlValidationError, match="BigQuery ML 予測機能"):
        text_to_sql_demo.validate_read_only_sql(
            f"SELECT metric_date_jst FROM "
            f"`{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`",
            DUMMY_BYOC_PROJECT_ID,
            allow_bqml=False,
        )
    with pytest.raises(text_to_sql_demo.SqlSecurityError):
        text_to_sql_demo.validate_read_only_sql(
            f"DROP TABLE `{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`",
            DUMMY_BYOC_PROJECT_ID,
            allow_bqml=False,
        )

    # Toolkit hides mart_ml_* from schema catalog and refuses mart_ml_* queries without calling BQ
    fake_bq = MagicMock()
    toolkit = react_liveops_agent.LiveOpsToolkit(
        bq_client=fake_bq,
        project_id=DUMMY_BYOC_PROJECT_ID,
        tenant_config=cfg,
    )
    catalog = toolkit.get_dbt_schema()
    assert "mart_ml_kpi_forecast" not in catalog
    assert "mart_ml_player_churn_scores" not in catalog

    blocked_schema = toolkit.get_dbt_schema(table_names=["mart_ml_kpi_forecast"])
    assert "無効化" in blocked_schema

    refusal = toolkit.execute_readonly_bigquery(
        f"SELECT user_id FROM "
        f"`{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_player_churn_scores` LIMIT 5"
    )
    assert "無効化" in refusal
    fake_bq.query.assert_not_called()

    # Default enable_bqml=True remains unaffected
    default_cfg = tenant_config.load_tenant_config("chrono_quest")
    default_prompt = react_liveops_agent._build_system_prompt(
        DUMMY_PROJECT_ID,
        tenant_config=default_cfg,
    )
    assert "Prediction vs. Analysis Separation" in default_prompt


# ---------------------------------------------------------------------------
# 4. bqml_self_service.py + Dockerfile
# ---------------------------------------------------------------------------


def test_bqml_self_service_sql_url_grant_and_error_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate SQL substitution, injection rejection, Console URL, grant cmd, and errors."""
    sql = bqml_self_service.build_bqml_self_service_sql(
        DUMMY_BYOC_PROJECT_ID,
        location="asia-northeast1",
    )
    assert f"`{DUMMY_BYOC_PROJECT_ID}.staging.bqml_player_churn_classifier`" in sql
    assert f"`{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_player_churn_scores`" in sql
    assert f"`{DUMMY_BYOC_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`" in sql
    assert "example-project" not in sql

    for bad_id in ("", "Bad_Project", "proj; DROP TABLE x", "a", "proj/../other"):
        with pytest.raises(ValueError):
            bqml_self_service.build_bqml_self_service_sql(bad_id)
        with pytest.raises(ValueError):
            bqml_self_service.build_bigquery_console_url(bad_id)
        with pytest.raises(ValueError):
            bqml_self_service.build_bqml_grant_command(bad_id)

    url = bqml_self_service.build_bigquery_console_url(DUMMY_BYOC_PROJECT_ID)
    assert url == f"https://console.cloud.google.com/bigquery?project={DUMMY_BYOC_PROJECT_ID}"

    monkeypatch.delenv("CLOUD_RUN_SERVICE_ACCOUNT", raising=False)
    monkeypatch.delenv("PLATFORM_RUNTIME_SA", raising=False)
    grant_default = bqml_self_service.build_bqml_grant_command(DUMMY_BYOC_PROJECT_ID)
    assert "\n" not in grant_default
    assert "bq add-iam-policy-binding -d " in grant_default
    assert "<SERVICE_ACCOUNT_EMAIL>" in grant_default
    assert "roles/bigquery.dataEditor" in grant_default
    assert f"{DUMMY_BYOC_PROJECT_ID}:staging" in grant_default
    assert f"{DUMMY_BYOC_PROJECT_ID}:analytics_marts" in grant_default
    assert grant_default.count("bq add-iam-policy-binding -d ") == 2

    monkeypatch.setenv(
        "CLOUD_RUN_SERVICE_ACCOUNT",
        "runner@eval-dummy-project.iam.gserviceaccount.com",
    )
    grant_env = bqml_self_service.build_bqml_grant_command(DUMMY_BYOC_PROJECT_ID)
    assert "runner@eval-dummy-project.iam.gserviceaccount.com" in grant_env

    with pytest.raises(ValueError):
        bqml_self_service.build_bqml_grant_command(
            DUMMY_BYOC_PROJECT_ID,
            service_account_email="bad;rm -rf /@example.com",
        )

    msg_403, cmd_403 = bqml_self_service.classify_bqml_training_error(
        Forbidden("Access Denied: bigquery.tables.create permission denied"),
        project_id=DUMMY_BYOC_PROJECT_ID,
    )
    assert "roles/bigquery.dataEditor" in msg_403
    assert "roles/bigquery.jobUser" in msg_403
    assert "bq add-iam-policy-binding -d " in cmd_403
    assert "roles/bigquery.dataEditor" in cmd_403
    assert "\n" not in cmd_403

    msg_404, cmd_404 = bqml_self_service.classify_bqml_training_error(
        NotFound("Not found: Table fct_daily_kpi_summary"),
        project_id=DUMMY_BYOC_PROJECT_ID,
    )
    assert "dbt" in msg_404
    assert cmd_404 == ""

    msg_generic, cmd_generic = bqml_self_service.classify_bqml_training_error(
        RuntimeError("unexpected failure for alice@example.com"),
        project_id=DUMMY_BYOC_PROJECT_ID,
    )
    assert "alice@example.com" not in msg_generic
    assert "[MASKED_EMAIL]" in msg_generic
    assert cmd_generic == ""

    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY scripts/train_and_score_bqml.py ./scripts/train_and_score_bqml.py" in (
        dockerfile_text
    )


def test_run_bqml_training_pipeline_delegates_with_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_bqml_training_pipeline validates inputs and delegates to scripts/train_and_score_bqml."""
    fake_mod = MagicMock()
    fake_mod.run_bqml_pipeline.return_value = {"dry_run": False, "executed_steps": ["s1"]}
    monkeypatch.setattr(bqml_self_service, "_load_bqml_module", lambda: fake_mod)

    steps: list[str] = []
    result = bqml_self_service.run_bqml_training_pipeline(
        project_id=DUMMY_BYOC_PROJECT_ID,
        location="asia-northeast1",
        on_progress=steps.append,
    )
    assert result["executed_steps"] == ["s1"]
    assert len(steps) == 2
    fake_mod.run_bqml_pipeline.assert_called_once()
    assert fake_mod.run_bqml_pipeline.call_args.kwargs["project_id"] == DUMMY_BYOC_PROJECT_ID


# ---------------------------------------------------------------------------
# 5. Background Jobs: BQML Submit, Duplicate Prevention, Isolation & States
# ---------------------------------------------------------------------------


def test_background_jobs_bqml_lifecycle_duplicate_guard_and_isolation() -> None:
    """BQML jobs prevent duplicate concurrent runs per (actor, game) and isolate actors."""
    manager = background_jobs.CopilotJobManager(max_workers=2, max_jobs=10)
    started = threading.Event()
    release = threading.Event()
    try:

        def _slow_worker(on_progress: Any) -> dict[str, Any]:
            on_progress("学習ジョブを実行中…")
            started.set()
            assert release.wait(timeout=5.0)
            return {"executed_steps": ["train", "score"]}

        job_a = manager.submit_bqml_job(
            actor_id="actor_a",
            game_id="game_1",
            project_id=DUMMY_BYOC_PROJECT_ID,
            location="asia-northeast1",
            worker_fn=_slow_worker,
        )
        assert started.wait(timeout=5.0)

        # Same (actor_id, game_id) concurrent submission must fail
        with pytest.raises(background_jobs.DuplicateBqmlJobError):
            manager.submit_bqml_job(
                actor_id="actor_a",
                game_id="game_1",
                project_id=DUMMY_BYOC_PROJECT_ID,
                worker_fn=lambda: {"ok": True},
            )

        # Cross-actor isolation: actor_b cannot read or ack actor_a's job
        assert manager.get_bqml_job(job_a.job_id, actor_id="actor_b") is None
        assert manager.list_bqml_jobs(actor_id="actor_b", game_id="game_1") == []

        # Failure path with 403 classifier
        def _fail_worker() -> dict[str, Any]:
            raise Forbidden("Access Denied: bigquery.models.create")

        job_fail = manager.submit_bqml_job(
            actor_id="actor_b",
            game_id="game_1",
            project_id=DUMMY_BYOC_PROJECT_ID,
            worker_fn=_fail_worker,
            error_classifier=lambda exc: bqml_self_service.classify_bqml_training_error(
                exc,
                project_id=DUMMY_BYOC_PROJECT_ID,
            ),
        )
        done_fail = manager.wait_for_bqml_job(job_fail.job_id, actor_id="actor_b", timeout=5.0)
        assert done_fail is not None
        assert done_fail.status == "failed"
        assert "roles/bigquery.dataEditor" in done_fail.error_message
        assert "roles/bigquery.dataEditor" in done_fail.grant_command

        release.set()
        done_a = manager.wait_for_bqml_job(job_a.job_id, actor_id="actor_a", timeout=5.0)
        assert done_a is not None
        assert done_a.status == "completed"
        assert done_a.result_summary == {"executed_steps": ["train", "score"]}

        # Actor B cannot acknowledge actor A's job
        assert manager.acknowledge_bqml_job(job_a.job_id, actor_id="actor_b") is None
        acked_a = manager.acknowledge_bqml_job(job_a.job_id, actor_id="actor_a", game_id="game_1")
        assert acked_a is not None
        assert acked_a.acknowledged is True
    finally:
        release.set()
        manager.shutdown(wait=True)


# ---------------------------------------------------------------------------
# 6. Streamlit AppTest: Dashboard Toggle, Missing Panel, Onboarding & Hygiene
# ---------------------------------------------------------------------------


def _setup_app_test_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import memory_store as plain_memory_store

    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("TOOL_BACKEND", "local")
    monkeypatch.delenv("ENABLE_OIDC_LOGIN", raising=False)
    monkeypatch.delenv("REQUIRE_AUTH_HEADER", raising=False)
    monkeypatch.delenv("APP_EDITION", raising=False)

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")


def test_apptest_dashboard_bqml_disabled_hides_ml_cards_and_skips_queries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When enable_bqml=False, Dashboard hides ML forecast/prob and executes 0 mart_ml_* SQL."""
    _setup_app_test_env(monkeypatch, tmp_path)
    background_jobs.reset_copilot_job_manager(wait=True)

    store = tenant_registry_store.TenantRegistryStore(local_dir=tmp_path / "ws")
    store.upsert_tenant(
        game_id="no_ml_rpg",
        display_name="No ML RPG",
        gcp_project_id=DUMMY_BYOC_PROJECT_ID,
        enable_bqml=False,
    )

    executed_sqls: list[str] = []

    def _fake_load_bundle(**kwargs: Any) -> dashboard_data.DashboardBundle:
        assert kwargs.get("enable_bqml") is False
        executed_sqls.extend(
            dashboard_data.build_dashboard_queries(
                kwargs["project_id"],
                kwargs["game_id"],
                kwargs["days"],
                enable_bqml=False,
            ).values()
        )
        return _sample_bundle(game_id="no_ml_rpg", bqml_enabled=False, with_ml_data=False)

    monkeypatch.setattr(dashboard_data, "load_dashboard_bundle", _fake_load_bundle)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.session_state["active_game_id"] = "no_ml_rpg"
        at.run()
        assert not at.exception
        assert not at.error
        assert executed_sqls
        assert all("mart_ml_" not in sql for sql in executed_sqls)

        info_text = "\n".join(i.value for i in at.info)
        assert "BQML 予測機能はオフです" in info_text
        assert len(at.warning) == 0

        vip_dfs = [df.value for df in at.dataframe if "user_id" in df.value.columns]
        assert len(vip_dfs) == 1
        vip_df = vip_dfs[0]
        assert "churn_probability" not in vip_df.columns
        assert "ML 離脱確率" not in vip_df.columns

        kpi_chart_caps = "\n".join(c.value for c in at.caption)
        assert "実績と ML 予測推移" not in kpi_chart_caps
    finally:
        background_jobs.reset_copilot_job_manager(wait=True)
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_missing_bqml_warning_dual_paths_and_onboarding_toggle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Missing ML tables show warning, Path A consent/training/403 cmd, Path B SQL/link."""
    _setup_app_test_env(monkeypatch, tmp_path)
    background_jobs.reset_copilot_job_manager(wait=True)

    import bqml_self_service as plain_bqml_self_service
    import dashboard_data as plain_dashboard_data

    def _missing_bundle(**kwargs: Any) -> dashboard_data.DashboardBundle:
        return _sample_bundle(
            game_id=kwargs["game_id"],
            bqml_enabled=True,
            missing_bqml_tables=("mart_ml_kpi_forecast", "mart_ml_player_churn_scores"),
            with_ml_data=False,
        )

    monkeypatch.setattr(dashboard_data, "load_dashboard_bundle", _missing_bundle)
    monkeypatch.setattr(plain_dashboard_data, "load_dashboard_bundle", _missing_bundle)

    fail_403_calls: list[str] = []

    def _fake_train_fail(**kwargs: Any) -> dict[str, Any]:
        fail_403_calls.append(kwargs["project_id"])
        raise Forbidden("Access Denied: bigquery.tables.create")

    monkeypatch.setattr(bqml_self_service, "run_bqml_training_pipeline", _fake_train_fail)
    monkeypatch.setattr(plain_bqml_self_service, "run_bqml_training_pipeline", _fake_train_fail)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert not at.error

        # Warning mentions missing tables and BigQuery ML cost/write permission
        warning_text = "\n".join(w.value for w in at.warning)
        assert "mart_ml_kpi_forecast" in warning_text
        assert "mart_ml_player_churn_scores" in warning_text
        assert "課金" in warning_text

        # Path A: button disabled until checkbox is checked
        consent_key = "bqml_train_consent_chrono_quest"
        start_key = "bqml_train_start_btn_chrono_quest"
        assert at.button(key=start_key).disabled is True
        at.checkbox(key=consent_key).check().run()
        assert not at.exception
        assert at.button(key=start_key).disabled is False

        # Path B: SQL expander contains substituted project_id and Console link
        all_code_blocks = [c.value for c in at.code]
        assert any(
            f"`{DUMMY_PROJECT_ID}.staging.bqml_player_churn_classifier`" in code
            for code in all_code_blocks
        )
        link_buttons = at.get("link_button")
        assert any(
            f"project={DUMMY_PROJECT_ID}" in getattr(lb.proto, "url", "") for lb in link_buttons
        )

        # Click Path A -> runs background worker and eventually shows exact 403 grant command
        at.button(key=start_key).click().run()
        assert not at.exception
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not fail_403_calls:
            time.sleep(0.05)
        assert fail_403_calls == [DUMMY_PROJECT_ID]

        # Wait for worker thread to record final failed state before rerunning AppTest
        manager = background_jobs.get_copilot_job_manager()
        jobs = manager.list_bqml_jobs(
            actor_id=memory_store.DEFAULT_ACTOR_ID,
            game_id="chrono_quest",
        )
        assert len(jobs) == 1
        manager.wait_for_bqml_job(
            jobs[0].job_id,
            actor_id=memory_store.DEFAULT_ACTOR_ID,
            timeout=5.0,
        )
        at.run()
        assert not at.exception
        assert any("roles/bigquery.dataEditor" in e.value for e in at.error)
        assert any("roles/bigquery.dataEditor" in c.value for c in at.code)

        # Acknowledge failed notice
        at.button(key="bqml_ack_failed_chrono_quest").click().run()
        assert not at.exception

        # Onboarding modal Step 2 toggle defaults True and persists enable_bqml=False
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.toggle(key="onb_enable_bqml").value is True
        at.text_input(key="onb_display_name").set_value("No ML Studio").run()
        at.text_input(key="onb_game_id").set_value("no_ml_studio").run()
        at.text_input(key="onb_gcp_project_id").set_value(DUMMY_BYOC_PROJECT_ID).run()
        at.toggle(key="onb_enable_bqml").set_value(False).run()
        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        saved_cfg = json.loads(
            (tmp_path / "ws" / "tenants" / "no_ml_studio" / "config.json").read_text(
                encoding="utf-8"
            )
        )
        assert saved_cfg["enable_bqml"] is False
    finally:
        background_jobs.reset_copilot_job_manager(wait=True)
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_non_admin_without_project_cannot_trigger_bqml_training() -> None:
    """Non-admin dynamic tenant without own gcp_project_id must stay in KB-only mode."""
    dyn_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="restricted_game",
        display_name="Restricted Game",
        gcp_project_id="",
        enable_bqml=True,
    )
    cfg = tenant_config.build_dynamic_tenant_config(dyn_rec)
    assert (
        tenant_config.is_bqml_enabled_tenant(cfg, is_admin=False, enforce_ownership=True) is False
    )

    def _script() -> None:
        from ai_demo import dashboard_view as dv
        from ai_demo import tenant_config as tc

        rec_cfg = tc.build_dynamic_tenant_config(
            {
                "game_id": "restricted_game",
                "display_name": "Restricted Game",
                "gcp_project_id": "",
                "enable_bqml": True,
            }
        )
        dv.render_dashboard(
            rec_cfg,
            allow_host_project_fallback=False,
            kb_only=False,
            actor_id="uid_0123456789abcdef",
        )

    at = AppTest.from_function(_script, default_timeout=10).run()
    assert not at.exception
    assert "bqml_train_start_btn_restricted_game" not in {b.key for b in at.button}
    assert any("ナレッジベース専用モード" in m.value for m in at.markdown)


def test_apptest_oidc_non_admin_static_readonly_cannot_trigger_bqml_training(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Non-admin OIDC user on static all_readonly tenant cannot trigger BQML training."""
    import dashboard_data as plain_dashboard_data

    _setup_app_test_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "all_readonly")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    background_jobs.reset_copilot_job_manager(wait=True)

    def _missing_bundle(**kwargs: Any) -> dashboard_data.DashboardBundle:
        return _sample_bundle(
            game_id=kwargs["game_id"],
            bqml_enabled=True,
            missing_bqml_tables=("mart_ml_kpi_forecast", "mart_ml_player_churn_scores"),
            with_ml_data=False,
        )

    monkeypatch.setattr(dashboard_data, "load_dashboard_bundle", _missing_bundle)
    monkeypatch.setattr(plain_dashboard_data, "load_dashboard_bundle", _missing_bundle)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "viewer@example.com",
            "name": "Readonly Viewer",
        }
        at.run()
        assert not at.exception
        assert not at.error

        consent_key = "bqml_train_consent_chrono_quest"
        start_key = "bqml_train_start_btn_chrono_quest"
        assert at.checkbox(key=consent_key).disabled is True
        assert at.button(key=start_key).disabled is True
        assert any("読み取り専用アカウント" in c.value for c in at.caption)
        # Path B SQL remains available for manual execution in BigQuery Console
        assert any(
            f"`{DUMMY_PROJECT_ID}.staging.bqml_player_churn_classifier`" in c.value for c in at.code
        )
    finally:
        background_jobs.reset_copilot_job_manager(wait=True)
        st.cache_data.clear()
        st.cache_resource.clear()


def test_render_bqml_missing_panel_masks_invalid_project_id() -> None:
    """Malformed project_id must not be interpolated verbatim into warning alerts."""

    def _script() -> None:
        from unittest.mock import patch

        from ai_demo import dashboard_data as dd
        from ai_demo import dashboard_view as dv
        from ai_demo import tenant_config as tc

        cfg = tc.load_tenant_config("chrono_quest")
        bad_proj = "bad; DROP TABLE x"
        missing_bundle = dd.DashboardBundle(
            status="partial",
            status_message="一部の補助データ（BQML / イベント）が未構築です。",
            game_id="chrono_quest",
            days=7,
            bqml_enabled=True,
            missing_bqml_tables=("mart_ml_kpi_forecast",),
        )
        with (
            patch.object(tc, "resolve_effective_project_id", return_value=bad_proj),
            patch.object(dv, "load_dashboard_bundle_with_cache", return_value=missing_bundle),
        ):
            dv.render_dashboard(cfg, actor_id="default_operator", enable_bqml=True)

    at = AppTest.from_function(_script, default_timeout=10).run()
    assert not at.exception
    warning_text = "\n".join(w.value for w in at.warning)
    assert "<INVALID_PROJECT_ID>" in warning_text
    assert "bad; DROP TABLE x" not in warning_text
    assert at.button(key="bqml_train_start_btn_chrono_quest").disabled is True


def test_react_agent_static_bqml_disabled_falls_back_from_mcp_to_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Static tenant with enable_bqml=False and TOOL_BACKEND=mcp must bypass McpToolAdapter."""
    from dataclasses import replace

    monkeypatch.setenv("GCP_PROJECT_ID", DUMMY_PROJECT_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.setenv("GAME_ID", "chrono_quest")

    static_disabled_cfg = replace(
        tenant_config.load_tenant_config("chrono_quest"),
        enable_bqml=False,
    )
    assert static_disabled_cfg.is_dynamic is False

    # UI helper also reflects safe fallback from mcp to local
    backend, fell_back = app._resolve_effective_tool_backend(
        static_disabled_cfg,
        startup_game_id="chrono_quest",
        startup_project_id=DUMMY_PROJECT_ID,
    )
    assert backend == "local"
    assert fell_back is True

    def _forbidden_mcp(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("McpToolAdapter must not be instantiated when enable_bqml=False")

    monkeypatch.setattr(react_liveops_agent, "McpToolAdapter", _forbidden_mcp)

    captured_tool_outputs: list[str] = []
    step_count = 0

    def _fake_step_gemini(**kwargs: Any) -> react_liveops_agent._ModelTurnOutput:
        nonlocal step_count
        step_count += 1
        if step_count == 1:
            return react_liveops_agent._ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "call_1",
                        "name": "execute_readonly_bigquery",
                        "arguments": {
                            "sql": (
                                "SELECT metric_date_jst FROM "
                                f"`{DUMMY_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`"
                            )
                        },
                    }
                ],
                input_tokens=10,
                output_tokens=10,
            )
        for content in kwargs.get("gemini_contents") or []:
            for part in getattr(content, "parts", None) or []:
                resp = getattr(part, "function_response", None)
                if resp is not None:
                    captured_tool_outputs.append(str(getattr(resp, "response", "")))
        return react_liveops_agent._ModelTurnOutput(
            text="このテナントでは BigQuery ML 予測機能が無効化されています。",
            tool_calls=[],
            input_tokens=10,
            output_tokens=10,
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)
    fake_bq = MagicMock()

    result = react_liveops_agent.run_react_agent(
        question="7日間KPI予測を教えて",
        provider="gemini",
        bq_client=fake_bq,
        project_id=DUMMY_PROJECT_ID,
        tool_backend="mcp",
        tenant_config=static_disabled_cfg,
    )
    assert result["tool_backend"] == "local"
    assert any("無効化" in out for out in captured_tool_outputs)
    fake_bq.query.assert_not_called()


def test_pure_japanese_no_deprecated_apis_and_bare_imports() -> None:
    """Enforce zero simplified Chinese, zero deprecated params, zero st.* in worker modules."""
    target_files = (
        "ai_demo/bqml_self_service.py",
        "ai_demo/background_jobs.py",
        "ai_demo/dashboard_data.py",
        "ai_demo/dashboard_view.py",
        "ai_demo/onboarding_view.py",
        "ai_demo/tenant_registry_store.py",
        "ai_demo/tenant_config.py",
    )
    for rel_path in target_files:
        src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"Deprecated API in {rel_path}"
        assert "unsafe_allow_html" not in src, f"Unsafe HTML in {rel_path}"
        bad_chars = _SIMPLIFIED_ONLY_CHARS.intersection(src)
        assert not bad_chars, f"Simplified Chinese {sorted(bad_chars)} in {rel_path}"
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                bad_lit = _SIMPLIFIED_ONLY_CHARS.intersection(node.value)
                assert not bad_lit, f"Simplified Chinese {sorted(bad_lit)} in {rel_path}"

    # Worker modules must have zero streamlit imports or st.* calls in executable code
    for worker_rel in ("ai_demo/bqml_self_service.py", "ai_demo/background_jobs.py"):
        worker_src = (PROJECT_ROOT / worker_rel).read_text(encoding="utf-8")
        worker_tree = ast.parse(worker_src)
        for node in ast.walk(worker_tree):
            if isinstance(node, ast.Import):
                assert all(alias.name != "streamlit" for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "streamlit"
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                assert node.value.id != "st", f"Unexpected st.* call in {worker_rel}"

    # Verify bare imports from ai_demo/ directory (simulating Cloud Run layout)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; sys.path[:] = [p for p in sys.path if p != '']; "
                f"sys.path.insert(0, {str(PROJECT_ROOT / 'ai_demo')!r}); "
                "import tenant_config, tenant_registry_store, bqml_self_service, "
                "background_jobs, dashboard_data, dashboard_view, onboarding_view; "
                "assert 'streamlit' not in tenant_config.__dict__; "
                "print('bare_import_ok')"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Bare import failed:\n{proc.stderr}\n{proc.stdout}"
    assert "bare_import_ok" in proc.stdout
