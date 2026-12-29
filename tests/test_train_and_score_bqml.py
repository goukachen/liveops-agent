"""Offline pytest unit tests for scripts/train_and_score_bqml.py and ML dbt metadata."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from google.api_core.exceptions import Forbidden, NotFound

from scripts import train_and_score_bqml as bqml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MARTS_SCHEMA_PATH = PROJECT_ROOT / "dbt_project" / "models" / "marts" / "schema.yml"
CHURN_PROB_TEST_PATH = (
    PROJECT_ROOT / "dbt_project" / "tests" / "assert_valid_ml_churn_probability.sql"
)
DUMMY_PROJECT_ID = "test-gcp-project"


def _make_query_job(rows: list[dict[str, Any]] | None = None) -> MagicMock:
    """Create a mock BigQuery QueryJob whose .result() yields the given rows."""
    job = MagicMock()
    job.result.return_value = rows if rows is not None else []
    return job


def _extract_test_names(tests_cfg: list[Any] | None) -> set[str]:
    """Extract normalized dbt test names from a column's tests list."""
    names: set[str] = set()
    for item in tests_cfg or []:
        if isinstance(item, str):
            names.add(item)
        elif isinstance(item, dict):
            names.update(item.keys())
    return names


def _extract_accepted_values(tests_cfg: list[Any] | None) -> list[str]:
    """Extract accepted_values list from a dbt column's tests list."""
    for item in tests_cfg or []:
        if isinstance(item, dict) and "accepted_values" in item:
            cfg = item["accepted_values"]
            if isinstance(cfg, dict):
                if "arguments" in cfg and isinstance(cfg["arguments"], dict):
                    return list(cfg["arguments"].get("values", []))
                if "values" in cfg:
                    return list(cfg["values"])
    return []


def test_build_churn_training_sql_prevents_leakage_and_excludes_pii() -> None:
    """Verify rolling time cutoffs, features, no SELECT *, and no user_id/PII in output."""
    sql = bqml.build_churn_training_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
    )
    sql_lower = sql.lower()

    assert not re.search(r"\bselect\s+\*", sql_lower)
    assert (
        f"create or replace model `{DUMMY_PROJECT_ID}.staging.bqml_player_churn_classifier`"
        in sql_lower
    )
    assert "model_type = 'BOOSTED_TREE_CLASSIFIER'" in sql
    assert "input_label_cols = ['is_churned_next_7d']" in sql
    assert "auto_class_weights = true" in sql_lower
    assert "data_split_method = 'AUTO_SPLIT'" in sql
    assert "enable_global_explain = true" in sql_lower

    # Rolling cutoffs strictly <= max_date - 14
    assert "unnest([14, 21, 28, 35]) as offset_days" in sql_lower
    assert f"`{DUMMY_PROJECT_ID}.analytics_marts.fct_daily_kpi_summary`" in sql_lower
    assert "date(u.created_at_jst) <= s.as_of_date" in sql_lower
    assert "date(e.event_timestamp_jst) <= c.as_of_date" in sql_lower
    assert "date(p.paid_at_jst) <= c.as_of_date" in sql_lower
    assert "date(t.created_at_jst) <= c.as_of_date" in sql_lower
    assert "between date_add(c.as_of_date, interval 1 day)" in sql_lower
    assert "and date_add(c.as_of_date, interval 7 day)" in sql_lower

    # Final training SELECT from feature_matrix must exclude user_id and any PII
    assert "username" not in sql_lower
    assert "email" not in sql_lower
    final_select_segment = sql_lower.split("from feature_matrix")[-2].split("select")[-1]
    assert "user_id" not in final_select_segment
    assert "as_of_date" not in final_select_segment

    for feature_col in bqml.CHURN_FEATURE_COLUMNS:
        assert feature_col in final_select_segment
    assert "is_churned_next_7d" in final_select_segment
    assert "e.stage_id = 'STG_12'" in sql
    assert "safe_divide" in sql_lower


def test_build_churn_evaluate_and_scoring_sql() -> None:
    """Verify out-of-time evaluation and ML.EXPLAIN_PREDICT positive-class probability."""
    eval_sql = bqml.build_churn_evaluate_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
    )
    eval_lower = eval_sql.lower()
    assert not re.search(r"\bselect\s+\*", eval_lower)
    assert "ml.evaluate(" in eval_lower
    assert f"model `{DUMMY_PROJECT_ID}.staging.bqml_player_churn_classifier`" in eval_lower
    assert "interval 7 day" in eval_lower
    for metric_col in ("roc_auc", "precision", "recall", "accuracy", "f1_score", "log_loss"):
        assert metric_col in eval_lower

    score_sql = bqml.build_churn_scoring_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
        marts_dataset="analytics_marts",
        model_version="v2",
    )
    score_lower = score_sql.lower()
    assert not re.search(r"\bselect\s+\*", score_lower)
    assert "username" not in score_lower
    assert (
        f"create or replace table `{DUMMY_PROJECT_ID}.analytics_marts.mart_ml_player_churn_scores`"
        in score_lower
    )
    assert "cluster by ml_risk_tier, platform" in score_lower
    assert "ml.explain_predict(" in score_lower
    assert "struct(3 as top_k_features)" in score_lower
    assert "when predicted_is_churned_next_7d = 1 then probability" in score_lower
    assert "else 1.0 - probability" in score_lower
    assert "when churn_probability >= 0.75 then 'Critical'" in score_sql
    assert "when churn_probability >= 0.50 then 'High'" in score_sql
    assert "when churn_probability >= 0.25 then 'Medium'" in score_sql
    assert "else 'Low'" in score_sql
    assert "top_feature_attributions[safe_offset(0)].feature as top_churn_driver_1" in score_lower
    assert "top_feature_attributions[safe_offset(1)].feature as top_churn_driver_2" in score_lower
    assert "cast(lifetime_value_jpy as numeric) as lifetime_value_jpy" in score_lower
    assert "'v2' as model_version" in score_sql
    assert "current_datetime('Asia/Tokyo') as scored_at_jst" in score_sql


def test_build_arima_training_and_forecast_scoring_sql() -> None:
    """Verify ARIMA_PLUS training, validation, anomaly detection, and forecast SQL."""
    dau_sql = bqml.build_arima_training_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
        metric_name="dau",
    )
    rev_sql = bqml.build_arima_training_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
        metric_name="total_revenue_jpy",
    )

    for sql, expected_model, expected_col in (
        (dau_sql, "bqml_kpi_dau_arima", "cast(dau as float64) as metric_value"),
        (
            rev_sql,
            "bqml_kpi_revenue_arima",
            "cast(total_revenue_jpy as float64) as metric_value",
        ),
    ):
        sql_lower = sql.lower()
        assert not re.search(r"\bselect\s+\*", sql_lower)
        assert f"create or replace model `{DUMMY_PROJECT_ID}.staging.{expected_model}`" in sql_lower
        assert "model_type = 'ARIMA_PLUS'" in sql
        assert "holiday_region = 'JP'" in sql
        assert "data_frequency = 'DAILY'" in sql
        assert "auto_arima = true" in sql_lower
        assert expected_col in sql_lower

    with pytest.raises(ValueError, match="Unsupported metric_name"):
        bqml.build_arima_training_sql(
            project_id=DUMMY_PROJECT_ID,
            model_dataset="staging",
            metric_name="arppu_jpy",
        )

    forecast_sql = bqml.build_kpi_forecast_scoring_sql(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
        marts_dataset="analytics_marts",
        model_version="v1",
        horizon_days=7,
        lookback_days=14,
    )
    forecast_lower = forecast_sql.lower()
    assert not re.search(r"\bselect\s+\*", forecast_lower)
    assert (
        f"create or replace table `{DUMMY_PROJECT_ID}.analytics_marts.mart_ml_kpi_forecast`"
        in forecast_lower
    )
    assert "partition by metric_date_jst" in forecast_lower
    assert "cluster by metric_name, record_type" in forecast_lower
    assert "ml.detect_anomalies(" in forecast_lower
    assert "struct(0.95 as anomaly_prob_threshold)" in forecast_lower
    assert "ml.forecast(" in forecast_lower
    assert "struct(7 as horizon, 0.95 as confidence_level)" in forecast_lower
    assert "greatest(0.0," in forecast_lower
    assert "is_anomaly_below_lower_bound" in forecast_lower
    assert (
        "concat(cast(metric_date_jst as string), '_', metric_name, '_', record_type) "
        "as forecast_record_id" in forecast_lower
    )
    assert "current_datetime('Asia/Tokyo') as scored_at_jst" in forecast_sql

    with pytest.raises(ValueError, match="horizon_days"):
        bqml.build_kpi_forecast_scoring_sql(
            project_id=DUMMY_PROJECT_ID,
            horizon_days=31,
        )
    with pytest.raises(ValueError, match="lookback_days"):
        bqml.build_kpi_forecast_scoring_sql(
            project_id=DUMMY_PROJECT_ID,
            lookback_days=5,
        )


def test_run_bqml_pipeline_executes_all_jobs_in_order_and_collects_summaries(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify run_bqml_pipeline executes all 8 jobs sequentially with asia-northeast1 location."""
    eval_row = {
        "roc_auc": 0.8821,
        "precision": 0.7912,
        "recall": 0.7450,
        "accuracy": 0.8560,
        "f1_score": 0.7674,
        "log_loss": 0.3412,
    }
    tier_rows = [
        {
            "ml_risk_tier": "Critical",
            "player_count": 35,
            "avg_churn_probability": 0.8412,
            "total_ltv_jpy": 420000,
        },
        {
            "ml_risk_tier": "High",
            "player_count": 120,
            "avg_churn_probability": 0.6120,
            "total_ltv_jpy": 910000,
        },
    ]
    anomaly_rows = [
        {
            "metric_date_jst": "2026-12-01",
            "metric_name": "dau",
            "actual_value": 590.0,
            "forecast_value": 850.0,
            "lower_bound_95": 775.0,
            "upper_bound_95": 925.0,
            "is_anomaly_below_lower_bound": True,
            "anomaly_probability": 0.9912,
        }
    ]

    client = MagicMock()
    client.query.side_effect = [
        _make_query_job(),  # 1. train churn classifier
        _make_query_job([eval_row]),  # 2. evaluate churn classifier
        _make_query_job(),  # 3. score churn mart
        _make_query_job(),  # 4a. train DAU ARIMA_PLUS
        _make_query_job(),  # 4b. train revenue ARIMA_PLUS
        _make_query_job(),  # 5. score KPI forecast mart
        _make_query_job(tier_rows),  # 6a. churn tier summary
        _make_query_job(anomaly_rows),  # 6b. KPI anomaly summary
    ]

    result = bqml.run_bqml_pipeline(
        project_id=DUMMY_PROJECT_ID,
        model_dataset="staging",
        marts_dataset="analytics_marts",
        location="asia-northeast1",
        horizon_days=7,
        lookback_days=14,
        model_version="v1",
        client=client,
        dry_run=False,
    )

    assert client.query.call_count == 8
    executed_sqls: list[str] = []
    for call in client.query.call_args_list:
        executed_sqls.append(call.args[0])
        assert call.kwargs["location"] == "asia-northeast1"

    assert "bqml_player_churn_classifier" in executed_sqls[0]
    assert "ml.evaluate(" in executed_sqls[1].lower()
    assert "mart_ml_player_churn_scores" in executed_sqls[2]
    assert "bqml_kpi_dau_arima" in executed_sqls[3]
    assert "bqml_kpi_revenue_arima" in executed_sqls[4]
    assert "mart_ml_kpi_forecast" in executed_sqls[5]
    assert "group by ml_risk_tier" in executed_sqls[6].lower()
    assert "where record_type = 'actual'" in executed_sqls[7].lower()

    assert result["evaluation_metrics"] == eval_row
    assert result["churn_tier_summary"] == tier_rows
    assert result["kpi_anomalies"] == anomaly_rows

    stdout = capsys.readouterr().out
    assert "0.8821" in stdout
    assert "Critical: 35 players" in stdout
    assert "2026-12-01 | dau" in stdout


def _executed_sqls(client: MagicMock) -> list[str]:
    return [call.args[0] for call in client.query.call_args_list]


def _trains_churn_model(sql: str) -> bool:
    return "create or replace model" in sql.lower() and bqml.CHURN_MODEL_NAME in sql


def _mock_pipeline_client() -> MagicMock:
    client = MagicMock()
    client.query.side_effect = lambda *_args, **_kwargs: _make_query_job()
    return client


def test_if_missing_reuses_existing_churn_model_but_refreshes_scores_and_forecasts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An existing churn model is not retrained; every other step still runs."""
    client = _mock_pipeline_client()

    result = bqml.run_bqml_pipeline(
        project_id=DUMMY_PROJECT_ID, client=client, churn_training="if-missing"
    )

    client.get_model.assert_called_once_with(
        f"{DUMMY_PROJECT_ID}.staging.bqml_player_churn_classifier"
    )
    sqls = _executed_sqls(client)
    assert len(sqls) == 7
    assert not any(_trains_churn_model(sql) for sql in sqls)
    assert result["churn_model_trained"] is False
    assert result["executed_steps"] == [
        "evaluate_churn_classifier",
        "score_player_churn",
        "train_kpi_dau_arima",
        "train_kpi_revenue_arima",
        "score_kpi_forecast_and_anomalies",
        "summarize_churn_risk_tiers",
        "summarize_kpi_anomalies",
    ]
    assert "Reusing existing churn classifier" in capsys.readouterr().out


def test_if_missing_trains_churn_model_when_absent() -> None:
    """A new game without a churn model gets one trained on its first run."""
    client = _mock_pipeline_client()
    client.get_model.side_effect = NotFound("no such model")

    result = bqml.run_bqml_pipeline(
        project_id=DUMMY_PROJECT_ID, client=client, churn_training="if-missing"
    )

    sqls = _executed_sqls(client)
    assert len(sqls) == 8
    assert _trains_churn_model(sqls[0])
    assert result["churn_model_trained"] is True


def test_if_missing_does_not_train_when_model_lookup_fails() -> None:
    """Only a confirmed NotFound may trigger the expensive training."""
    client = _mock_pipeline_client()
    client.get_model.side_effect = Forbidden("denied")

    with pytest.raises(Forbidden):
        bqml.run_bqml_pipeline(
            project_id=DUMMY_PROJECT_ID, client=client, churn_training="if-missing"
        )
    client.query.assert_not_called()


def test_default_always_trains_churn_model_without_lookup() -> None:
    """Callers such as the self-service UI keep training on every explicit request."""
    client = _mock_pipeline_client()

    result = bqml.run_bqml_pipeline(project_id=DUMMY_PROJECT_ID, client=client)

    client.get_model.assert_not_called()
    assert _trains_churn_model(_executed_sqls(client)[0])
    assert result["churn_model_trained"] is True


def test_invalid_churn_training_mode_is_rejected() -> None:
    client = _mock_pipeline_client()
    with pytest.raises(ValueError, match="churn_training"):
        bqml.run_bqml_pipeline(
            project_id=DUMMY_PROJECT_ID, client=client, churn_training="sometimes"
        )
    client.query.assert_not_called()


@pytest.mark.parametrize(
    ("argv", "expected"),
    [([], "always"), (["--churn-training", "if-missing"], "if-missing")],
)
def test_cli_passes_churn_training_mode(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: str
) -> None:
    run = MagicMock()
    monkeypatch.setattr(bqml, "run_bqml_pipeline", run)
    bqml.main(["--project-id", DUMMY_PROJECT_ID, *argv])
    assert run.call_args.kwargs["churn_training"] == expected


def test_cli_dry_run_without_project_id_prints_sql_and_exits_0(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify --dry-run succeeds with exit code 0 and prints SQL even without GCP_PROJECT_ID."""
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    bqml.main(["--dry-run"])
    stdout = capsys.readouterr().out
    assert "[DRY-RUN]" in stdout
    assert "example-project.staging.bqml_player_churn_classifier" in stdout
    assert "example-project.analytics_marts.mart_ml_player_churn_scores" in stdout
    assert "example-project.analytics_marts.mart_ml_kpi_forecast" in stdout

    # Also verify CLI process exit code 0 when executed as a standalone script.
    env = {k: v for k, v in os.environ.items() if k != "GCP_PROJECT_ID"}
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "train_and_score_bqml.py"), "--dry-run"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "example-project.staging.bqml_kpi_dau_arima" in proc.stdout


def test_cli_without_dry_run_exits_1_when_project_id_missing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify non-dry-run execution exits with code 1 when GCP_PROJECT_ID is unset."""
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        bqml.main([])

    assert exc_info.value.code == 1
    stderr = capsys.readouterr().err
    assert "GCP_PROJECT_ID" in stderr


def test_marts_schema_ml_sources_metadata_and_singular_test_compliance() -> None:
    """Verify bilingual [JA]/[EN] descriptions, dbt tests, and singular test SQL compliance."""
    raw_yaml = yaml.safe_load(MARTS_SCHEMA_PATH.read_text(encoding="utf-8"))
    sources = raw_yaml.get("sources", [])
    ml_sources = [s for s in sources if s.get("name") == "analytics_marts_ml"]
    assert len(ml_sources) == 1
    ml_source = ml_sources[0]
    assert ml_source["schema"] == "analytics_marts"

    tables_by_name = {t["name"]: t for t in ml_source.get("tables", [])}
    assert set(tables_by_name.keys()) == {
        "mart_ml_player_churn_scores",
        "mart_ml_kpi_forecast",
    }

    expected_required_non_null = {
        "mart_ml_player_churn_scores": {
            "user_id",
            "as_of_date_jst",
            "platform",
            "country",
            "lifetime_value_jpy",
            "churn_probability",
            "ml_risk_tier",
            "model_version",
            "scored_at_jst",
        },
        "mart_ml_kpi_forecast": {
            "forecast_record_id",
            "metric_date_jst",
            "metric_name",
            "record_type",
            "forecast_value",
            "lower_bound_95",
            "upper_bound_95",
            "is_anomaly",
            "is_anomaly_below_lower_bound",
            "model_version",
            "scored_at_jst",
        },
    }
    expected_pks = {
        "mart_ml_player_churn_scores": "user_id",
        "mart_ml_kpi_forecast": "forecast_record_id",
    }
    expected_enums = {
        ("mart_ml_player_churn_scores", "ml_risk_tier"): [
            "Critical",
            "High",
            "Medium",
            "Low",
        ],
        ("mart_ml_player_churn_scores", "platform"): ["iOS", "Android", "PC"],
        ("mart_ml_kpi_forecast", "metric_name"): ["dau", "total_revenue_jpy"],
        ("mart_ml_kpi_forecast", "record_type"): ["actual", "forecast"],
    }

    for table_name, table_def in tables_by_name.items():
        table_desc = table_def.get("description", "")
        assert "[JA]" in table_desc and "[EN]" in table_desc, (
            f"Table {table_name} description must contain both [JA] and [EN]."
        )
        cols_by_name = {c["name"]: c for c in table_def.get("columns", [])}
        assert expected_required_non_null[table_name].issubset(cols_by_name.keys())

        for col_name, col_def in cols_by_name.items():
            col_desc = col_def.get("description", "")
            assert "[JA]" in col_desc and "[EN]" in col_desc, (
                f"Column {table_name}.{col_name} must contain both [JA] and [EN]."
            )
            test_names = _extract_test_names(col_def.get("tests"))
            if col_name in expected_required_non_null[table_name]:
                assert "not_null" in test_names, (
                    f"{table_name}.{col_name} must declare not_null test."
                )
            if col_name == expected_pks[table_name]:
                assert "unique" in test_names, (
                    f"Primary key {table_name}.{col_name} must declare unique test."
                )
            if (table_name, col_name) in expected_enums:
                assert "accepted_values" in test_names
                assert (
                    _extract_accepted_values(col_def.get("tests"))
                    == expected_enums[(table_name, col_name)]
                )

    singular_sql = CHURN_PROB_TEST_PATH.read_text(encoding="utf-8")
    singular_lower = singular_sql.lower()
    assert not re.search(r"\bselect\s+\*", singular_lower)
    assert "source('analytics_marts_ml', 'mart_ml_player_churn_scores')" in singular_sql
    assert "churn_probability is null" in singular_lower
    assert "churn_probability < 0.0" in singular_lower
    assert "churn_probability > 1.0" in singular_lower
