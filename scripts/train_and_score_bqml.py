"""Train and score BigQuery ML models for Chrono Quest churn and KPI forecasting.

Implements Stage 2 (Plan A):
- ML model objects are materialized in the `staging` dataset:
  - `bqml_player_churn_classifier` (BOOSTED_TREE_CLASSIFIER)
  - `bqml_kpi_dau_arima` (ARIMA_PLUS)
  - `bqml_kpi_revenue_arima` (ARIMA_PLUS)
- Scored/forecast delivery tables are materialized in `analytics_marts`:
  - `mart_ml_player_churn_scores`
  - `mart_ml_kpi_forecast`
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from google.api_core.exceptions import NotFound
from google.cloud import bigquery

DEFAULT_MODEL_DATASET = "staging"
DEFAULT_STAGING_DATASET = "staging"
DEFAULT_MARTS_DATASET = "analytics_marts"
DEFAULT_LOCATION = "asia-northeast1"
DEFAULT_HORIZON_DAYS = 7
DEFAULT_LOOKBACK_DAYS = 14
DEFAULT_MODEL_VERSION = "v1"
DRY_RUN_FALLBACK_PROJECT_ID = "example-project"

CHURN_MODEL_NAME = "bqml_player_churn_classifier"
CHURN_SCORES_TABLE = "mart_ml_player_churn_scores"
KPI_FORECAST_TABLE = "mart_ml_kpi_forecast"
CHURN_TRAIN_STEP = "train_churn_classifier"

# Boosted-tree training dominates the pipeline's BigQuery cost, so scheduled runs
# reuse the existing model ("if-missing") and only retrain on request ("always").
CHURN_TRAINING_ALWAYS = "always"
CHURN_TRAINING_IF_MISSING = "if-missing"
CHURN_TRAINING_MODES: tuple[str, ...] = (CHURN_TRAINING_ALWAYS, CHURN_TRAINING_IF_MISSING)

ARIMA_METRIC_MODELS: dict[str, str] = {
    "dau": "bqml_kpi_dau_arima",
    "total_revenue_jpy": "bqml_kpi_revenue_arima",
}

CHURN_ROLLING_OFFSET_DAYS: tuple[int, ...] = (14, 21, 28, 35)
CHURN_OOT_OFFSET_DAYS = 7

CHURN_FEATURE_COLUMNS: tuple[str, ...] = (
    "platform",
    "country",
    "account_age_days",
    "days_since_last_active",
    "active_days_7d",
    "active_days_14d",
    "login_count_7d",
    "login_count_14d",
    "stage_clear_count_7d",
    "stage_fail_count_7d",
    "stage_fail_rate_7d",
    "stg12_fail_count_7d",
    "lifetime_value_jpy",
    "revenue_14d_jpy",
    "total_payment_count",
    "open_ticket_count",
    "open_bug_ticket_count",
    "open_billing_ticket_count",
    "total_ticket_count_14d",
)

_DISALLOWED_SQL_LITERAL_CHARS = ("'", '"', "`", ";", "\\", "\n", "\r")


@dataclass(frozen=True)
class BqmlPipelineConfig:
    """Validated runtime configuration for BigQuery ML training and scoring."""

    project_id: str
    model_dataset: str = DEFAULT_MODEL_DATASET
    marts_dataset: str = DEFAULT_MARTS_DATASET
    location: str = DEFAULT_LOCATION
    horizon_days: int = DEFAULT_HORIZON_DAYS
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    model_version: str = DEFAULT_MODEL_VERSION


def _validate_identifier(value: str, label: str, *, allow_hyphen: bool = False) -> str:
    """Validate BigQuery project/dataset identifiers against safe character sets."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty.")
    allowed_extra = "_-" if allow_hyphen else "_"
    if not all(ch.isascii() and (ch.isalnum() or ch in allowed_extra) for ch in cleaned):
        raise ValueError(f"Invalid {label}: '{value}'.")
    return cleaned


def _validate_model_version(model_version: str) -> str:
    """Validate model version tag embedded as a SQL string literal."""
    cleaned = model_version.strip()
    if not cleaned:
        raise ValueError("model_version must not be empty.")
    if any(ch in cleaned for ch in _DISALLOWED_SQL_LITERAL_CHARS):
        raise ValueError(f"Invalid model_version: '{model_version}'.")
    if not all(ch.isascii() and (ch.isalnum() or ch in "._-") for ch in cleaned):
        raise ValueError(f"Invalid model_version: '{model_version}'.")
    return cleaned


def _validate_forecast_windows(horizon_days: int, lookback_days: int) -> None:
    """Validate ARIMA forecast horizon and anomaly lookback bounds."""
    if not (1 <= horizon_days <= 30):
        raise ValueError(f"horizon_days must be between 1 and 30, got {horizon_days}.")
    if not (7 <= lookback_days <= 60):
        raise ValueError(f"lookback_days must be between 7 and 60, got {lookback_days}.")


def _build_churn_feature_query(
    project_id: str,
    marts_dataset: str,
    snapshot_dates_sql: str,
    include_future_label: bool,
    include_scoring_keys: bool,
) -> str:
    """Build point-in-time churn feature SQL shared by train, evaluate, and score."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")

    future_cte_sql = ""
    future_join_sql = ""
    future_col_sql = ""
    if include_future_label:
        future_cte_sql = f""",

future_labels as (
    select
        c.as_of_date,
        c.user_id,
        count(*) as future_event_count_7d
    from cohort as c
    inner join `{proj}.{DEFAULT_STAGING_DATASET}.stg_events` as e
        on c.user_id = e.user_id
       and date(e.event_timestamp_jst) between date_add(c.as_of_date, interval 1 day)
                                           and date_add(c.as_of_date, interval 7 day)
    group by
        c.as_of_date,
        c.user_id
)"""
        future_join_sql = """
    left join future_labels as fl
        on c.as_of_date = fl.as_of_date
       and c.user_id = fl.user_id"""
        future_col_sql = """,
        case
            when coalesce(fl.future_event_count_7d, 0) = 0 then 1
            else 0
        end as is_churned_next_7d"""

    key_select_matrix = (
        "        c.user_id,\n        c.as_of_date as as_of_date_jst,\n"
        if include_scoring_keys
        else ""
    )

    outer_cols: list[str] = []
    if include_scoring_keys:
        outer_cols.extend(["user_id", "as_of_date_jst"])
    outer_cols.extend(CHURN_FEATURE_COLUMNS)
    if include_future_label:
        outer_cols.append("is_churned_next_7d")
    outer_select_list = ",\n    ".join(outer_cols)

    return f"""with max_date_ref as (
    select
        max(metric_date_jst) as max_date_jst
    from `{proj}.{marts_ds}.fct_daily_kpi_summary`
),

snapshot_dates as (
    {snapshot_dates_sql}
),

cohort as (
    select
        s.as_of_date,
        u.user_id,
        u.platform,
        u.country,
        u.created_at_jst
    from snapshot_dates as s
    cross join `{proj}.{DEFAULT_STAGING_DATASET}.stg_users` as u
    where coalesce(u.is_test_account, false) = false
      and date(u.created_at_jst) <= s.as_of_date
      and exists (
          select 1
          from `{proj}.{DEFAULT_STAGING_DATASET}.stg_events` as e
          where e.user_id = u.user_id
            and date(e.event_timestamp_jst) between date_sub(s.as_of_date, interval 14 day)
                                                and s.as_of_date
      )
),

event_features as (
    select
        c.as_of_date,
        c.user_id,
        max(date(e.event_timestamp_jst)) as last_active_date,
        count(
            distinct case
                when date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 6 day)
                                                     and c.as_of_date
                    then date(e.event_timestamp_jst)
            end
        ) as active_days_7d,
        count(
            distinct case
                when date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 13 day)
                                                     and c.as_of_date
                    then date(e.event_timestamp_jst)
            end
        ) as active_days_14d,
        countif(
            e.event_type = 'login'
            and date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 6 day)
                                                and c.as_of_date
        ) as login_count_7d,
        countif(
            e.event_type = 'login'
            and date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 13 day)
                                                and c.as_of_date
        ) as login_count_14d,
        countif(
            e.event_type = 'stage_clear'
            and date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 6 day)
                                                and c.as_of_date
        ) as stage_clear_count_7d,
        countif(
            e.event_type = 'stage_fail'
            and date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 6 day)
                                                and c.as_of_date
        ) as stage_fail_count_7d,
        countif(
            e.event_type = 'stage_fail'
            and e.stage_id = 'STG_12'
            and date(e.event_timestamp_jst) between date_sub(c.as_of_date, interval 6 day)
                                                and c.as_of_date
        ) as stg12_fail_count_7d
    from cohort as c
    inner join `{proj}.{DEFAULT_STAGING_DATASET}.stg_events` as e
        on c.user_id = e.user_id
       and date(e.event_timestamp_jst) <= c.as_of_date
    group by
        c.as_of_date,
        c.user_id
),

payment_features as (
    select
        c.as_of_date,
        c.user_id,
        cast(coalesce(sum(p.amount_jpy), cast(0 as numeric)) as float64) as lifetime_value_jpy,
        cast(
            coalesce(
                sum(
                    case
                        when date(p.paid_at_jst) between date_sub(c.as_of_date, interval 13 day)
                                                     and c.as_of_date
                            then p.amount_jpy
                        else cast(0 as numeric)
                    end
                ),
                cast(0 as numeric)
            ) as float64
        ) as revenue_14d_jpy,
        count(*) as total_payment_count
    from cohort as c
    inner join `{proj}.{DEFAULT_STAGING_DATASET}.stg_payments` as p
        on c.user_id = p.user_id
       and date(p.paid_at_jst) <= c.as_of_date
    group by
        c.as_of_date,
        c.user_id
),

ticket_features as (
    select
        c.as_of_date,
        c.user_id,
        countif(t.ticket_status in ('open', 'in_progress')) as open_ticket_count,
        countif(
            t.ticket_status in ('open', 'in_progress')
            and t.ticket_category = 'bug_report'
        ) as open_bug_ticket_count,
        countif(
            t.ticket_status in ('open', 'in_progress')
            and t.ticket_category = 'billing'
        ) as open_billing_ticket_count,
        countif(
            date(t.created_at_jst) between date_sub(c.as_of_date, interval 13 day)
                                       and c.as_of_date
        ) as total_ticket_count_14d
    from cohort as c
    inner join `{proj}.{DEFAULT_STAGING_DATASET}.stg_cs_tickets` as t
        on c.user_id = t.user_id
       and date(t.created_at_jst) <= c.as_of_date
    group by
        c.as_of_date,
        c.user_id
){future_cte_sql},

feature_matrix as (
    select
{key_select_matrix}        c.platform,
        c.country,
        date_diff(c.as_of_date, date(c.created_at_jst), day) as account_age_days,
        coalesce(date_diff(c.as_of_date, ef.last_active_date, day), 0) as days_since_last_active,
        coalesce(ef.active_days_7d, 0) as active_days_7d,
        coalesce(ef.active_days_14d, 0) as active_days_14d,
        coalesce(ef.login_count_7d, 0) as login_count_7d,
        coalesce(ef.login_count_14d, 0) as login_count_14d,
        coalesce(ef.stage_clear_count_7d, 0) as stage_clear_count_7d,
        coalesce(ef.stage_fail_count_7d, 0) as stage_fail_count_7d,
        coalesce(
            cast(
                safe_divide(
                    coalesce(ef.stage_fail_count_7d, 0),
                    nullif(
                        coalesce(ef.stage_clear_count_7d, 0) + coalesce(ef.stage_fail_count_7d, 0),
                        0
                    )
                ) as float64
            ),
            0.0
        ) as stage_fail_rate_7d,
        coalesce(ef.stg12_fail_count_7d, 0) as stg12_fail_count_7d,
        coalesce(pf.lifetime_value_jpy, 0.0) as lifetime_value_jpy,
        coalesce(pf.revenue_14d_jpy, 0.0) as revenue_14d_jpy,
        coalesce(pf.total_payment_count, 0) as total_payment_count,
        coalesce(tf.open_ticket_count, 0) as open_ticket_count,
        coalesce(tf.open_bug_ticket_count, 0) as open_bug_ticket_count,
        coalesce(tf.open_billing_ticket_count, 0) as open_billing_ticket_count,
        coalesce(tf.total_ticket_count_14d, 0) as total_ticket_count_14d{future_col_sql}
    from cohort as c
    left join event_features as ef
        on c.as_of_date = ef.as_of_date
       and c.user_id = ef.user_id
    left join payment_features as pf
        on c.as_of_date = pf.as_of_date
       and c.user_id = pf.user_id
    left join ticket_features as tf
        on c.as_of_date = tf.as_of_date
       and c.user_id = tf.user_id{future_join_sql}
)

select
    {outer_select_list}
from feature_matrix"""


def _indent_sql_block(sql: str, spaces: int = 8) -> str:
    """Indent every non-empty line of a SQL block for clean nested subqueries."""
    pad = " " * spaces
    return "\n".join(f"{pad}{line}" if line else "" for line in sql.splitlines())


def build_churn_training_sql(
    project_id: str,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Build leakage-free BigQuery ML BOOSTED_TREE_CLASSIFIER training SQL."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    model_ds = _validate_identifier(model_dataset, "model_dataset")
    offsets_literal = ", ".join(str(day) for day in CHURN_ROLLING_OFFSET_DAYS)
    snapshot_dates_sql = (
        "select\n"
        "        date_sub(m.max_date_jst, interval offset_days day) as as_of_date\n"
        "    from max_date_ref as m\n"
        f"    cross join unnest([{offsets_literal}]) as offset_days"
    )
    feature_query = _build_churn_feature_query(
        project_id=proj,
        marts_dataset=marts_dataset,
        snapshot_dates_sql=snapshot_dates_sql,
        include_future_label=True,
        include_scoring_keys=False,
    )
    return (
        f"create or replace model `{proj}.{model_ds}.{CHURN_MODEL_NAME}`\n"
        "options (\n"
        "    model_type = 'BOOSTED_TREE_CLASSIFIER',\n"
        "    input_label_cols = ['is_churned_next_7d'],\n"
        "    auto_class_weights = true,\n"
        "    data_split_method = 'AUTO_SPLIT',\n"
        "    enable_global_explain = true\n"
        ") as\n"
        f"{feature_query}"
    )


def build_churn_evaluate_sql(
    project_id: str,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Build out-of-time ML.EVALUATE SQL at max_date - 7 days."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    model_ds = _validate_identifier(model_dataset, "model_dataset")
    snapshot_dates_sql = (
        "select\n"
        f"        date_sub(m.max_date_jst, interval {CHURN_OOT_OFFSET_DAYS} day) as as_of_date\n"
        "    from max_date_ref as m"
    )
    feature_query = _build_churn_feature_query(
        project_id=proj,
        marts_dataset=marts_dataset,
        snapshot_dates_sql=snapshot_dates_sql,
        include_future_label=True,
        include_scoring_keys=False,
    )
    indented_subquery = _indent_sql_block(feature_query, spaces=8)
    return (
        "select\n"
        "    roc_auc,\n"
        "    precision,\n"
        "    recall,\n"
        "    accuracy,\n"
        "    f1_score,\n"
        "    log_loss\n"
        "from ml.evaluate(\n"
        f"    model `{proj}.{model_ds}.{CHURN_MODEL_NAME}`,\n"
        "    (\n"
        f"{indented_subquery}\n"
        "    )\n"
        ")"
    )


def build_churn_scoring_sql(
    project_id: str,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
    model_version: str = DEFAULT_MODEL_VERSION,
) -> str:
    """Build batch scoring + ML.EXPLAIN_PREDICT SQL for mart_ml_player_churn_scores."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    model_ds = _validate_identifier(model_dataset, "model_dataset")
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")
    version = _validate_model_version(model_version)

    snapshot_dates_sql = "select\n        m.max_date_jst as as_of_date\n    from max_date_ref as m"
    feature_query = _build_churn_feature_query(
        project_id=proj,
        marts_dataset=marts_ds,
        snapshot_dates_sql=snapshot_dates_sql,
        include_future_label=False,
        include_scoring_keys=True,
    )
    indented_subquery = _indent_sql_block(feature_query, spaces=12)

    return (
        f"create or replace table `{proj}.{marts_ds}.{CHURN_SCORES_TABLE}`\n"
        "cluster by ml_risk_tier, platform as\n"
        "with explained_predictions as (\n"
        "    select\n"
        "        user_id,\n"
        "        as_of_date_jst,\n"
        "        platform,\n"
        "        country,\n"
        "        lifetime_value_jpy,\n"
        "        round(\n"
        "            case\n"
        "                when predicted_is_churned_next_7d = 1 then probability\n"
        "                else 1.0 - probability\n"
        "            end,\n"
        "            4\n"
        "        ) as churn_probability,\n"
        "        top_feature_attributions[safe_offset(0)].feature as top_churn_driver_1,\n"
        "        round(top_feature_attributions[safe_offset(0)].attribution, 4) "
        "as driver_1_attribution,\n"
        "        top_feature_attributions[safe_offset(1)].feature as top_churn_driver_2,\n"
        "        round(top_feature_attributions[safe_offset(1)].attribution, 4) "
        "as driver_2_attribution\n"
        "    from ml.explain_predict(\n"
        f"        model `{proj}.{model_ds}.{CHURN_MODEL_NAME}`,\n"
        "        (\n"
        f"{indented_subquery}\n"
        "        ),\n"
        "        struct(3 as top_k_features)\n"
        "    )\n"
        ")\n\n"
        "select\n"
        "    user_id,\n"
        "    as_of_date_jst,\n"
        "    platform,\n"
        "    country,\n"
        "    cast(lifetime_value_jpy as numeric) as lifetime_value_jpy,\n"
        "    churn_probability,\n"
        "    case\n"
        "        when churn_probability >= 0.75 then 'Critical'\n"
        "        when churn_probability >= 0.50 then 'High'\n"
        "        when churn_probability >= 0.25 then 'Medium'\n"
        "        else 'Low'\n"
        "    end as ml_risk_tier,\n"
        "    top_churn_driver_1,\n"
        "    driver_1_attribution,\n"
        "    top_churn_driver_2,\n"
        "    driver_2_attribution,\n"
        f"    '{version}' as model_version,\n"
        "    current_datetime('Asia/Tokyo') as scored_at_jst\n"
        "from explained_predictions"
    )


def build_arima_training_sql(
    project_id: str,
    model_dataset: str,
    metric_name: str,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Build BigQuery ML ARIMA_PLUS training SQL for DAU or daily revenue."""
    if metric_name not in ARIMA_METRIC_MODELS:
        supported = ", ".join(sorted(ARIMA_METRIC_MODELS))
        raise ValueError(f"Unsupported metric_name '{metric_name}'. Expected one of: {supported}.")
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    model_ds = _validate_identifier(model_dataset, "model_dataset")
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")
    model_name = ARIMA_METRIC_MODELS[metric_name]

    return (
        f"create or replace model `{proj}.{model_ds}.{model_name}`\n"
        "options (\n"
        "    model_type = 'ARIMA_PLUS',\n"
        "    time_series_timestamp_col = 'metric_date_jst',\n"
        "    time_series_data_col = 'metric_value',\n"
        "    data_frequency = 'DAILY',\n"
        "    holiday_region = 'JP',\n"
        "    auto_arima = true\n"
        ") as\n"
        "with kpi_series as (\n"
        "    select\n"
        "        metric_date_jst,\n"
        f"        cast({metric_name} as float64) as metric_value\n"
        f"    from `{proj}.{marts_ds}.fct_daily_kpi_summary`\n"
        "    where metric_date_jst is not null\n"
        f"      and {metric_name} is not null\n"
        ")\n\n"
        "select\n"
        "    metric_date_jst,\n"
        "    metric_value\n"
        "from kpi_series"
    )


def _build_kpi_metric_forecast_ctes(
    project_id: str,
    model_dataset: str,
    metric_name: str,
    model_name: str,
    horizon_days: int,
    lookback_days: int,
) -> tuple[list[str], list[str]]:
    """Build anomaly-detection and forecast CTE blocks for a single ARIMA_PLUS model."""
    prefix = metric_name
    anomalies_cte = (
        f"{prefix}_anomalies as (\n"
        "    select\n"
        "        date(metric_date_jst) as metric_date_jst,\n"
        f"        '{metric_name}' as metric_name,\n"
        "        'actual' as record_type,\n"
        "        round(cast(metric_value as float64), 2) as actual_value,\n"
        "        coalesce(round(greatest(0.0, (lower_bound + upper_bound) / 2.0), 2), "
        "round(greatest(0.0, cast(metric_value as float64)), 2)) as forecast_value,\n"
        "        coalesce(round(greatest(0.0, lower_bound), 2), 0.0) as lower_bound_95,\n"
        "        coalesce(round(greatest(0.0, upper_bound), 2), 0.0) as upper_bound_95,\n"
        "        coalesce(is_anomaly, false) as is_anomaly,\n"
        "        (coalesce(is_anomaly, false) "
        "and coalesce(metric_value < lower_bound, false)) as is_anomaly_below_lower_bound,\n"
        "        cast(anomaly_probability as float64) as anomaly_probability,\n"
        "        max(date(metric_date_jst)) over () as max_observed_date_jst\n"
        "    from ml.detect_anomalies(\n"
        f"        model `{project_id}.{model_dataset}.{model_name}`,\n"
        "        struct(0.95 as anomaly_prob_threshold)\n"
        "    )\n"
        ")"
    )
    recent_actuals_cte = (
        f"{prefix}_recent_actuals as (\n"
        "    select\n"
        "        metric_date_jst,\n"
        "        metric_name,\n"
        "        record_type,\n"
        "        actual_value,\n"
        "        forecast_value,\n"
        "        lower_bound_95,\n"
        "        upper_bound_95,\n"
        "        is_anomaly,\n"
        "        is_anomaly_below_lower_bound,\n"
        "        anomaly_probability\n"
        f"    from {prefix}_anomalies\n"
        "    where metric_date_jst > "
        f"date_sub(max_observed_date_jst, interval {lookback_days} day)\n"
        ")"
    )
    forecasts_cte = (
        f"{prefix}_forecasts as (\n"
        "    select\n"
        "        date(forecast_timestamp) as metric_date_jst,\n"
        f"        '{metric_name}' as metric_name,\n"
        "        'forecast' as record_type,\n"
        "        cast(null as float64) as actual_value,\n"
        "        round(greatest(0.0, forecast_value), 2) as forecast_value,\n"
        "        round(greatest(0.0, prediction_interval_lower_bound), 2) as lower_bound_95,\n"
        "        round(greatest(0.0, prediction_interval_upper_bound), 2) as upper_bound_95,\n"
        "        false as is_anomaly,\n"
        "        false as is_anomaly_below_lower_bound,\n"
        "        cast(null as float64) as anomaly_probability\n"
        "    from ml.forecast(\n"
        f"        model `{project_id}.{model_dataset}.{model_name}`,\n"
        f"        struct({horizon_days} as horizon, 0.95 as confidence_level)\n"
        "    )\n"
        ")"
    )
    union_branches = [
        (
            "    select\n"
            "        metric_date_jst,\n"
            "        metric_name,\n"
            "        record_type,\n"
            "        actual_value,\n"
            "        forecast_value,\n"
            "        lower_bound_95,\n"
            "        upper_bound_95,\n"
            "        is_anomaly,\n"
            "        is_anomaly_below_lower_bound,\n"
            "        anomaly_probability\n"
            f"    from {prefix}_recent_actuals"
        ),
        (
            "    select\n"
            "        metric_date_jst,\n"
            "        metric_name,\n"
            "        record_type,\n"
            "        actual_value,\n"
            "        forecast_value,\n"
            "        lower_bound_95,\n"
            "        upper_bound_95,\n"
            "        is_anomaly,\n"
            "        is_anomaly_below_lower_bound,\n"
            "        anomaly_probability\n"
            f"    from {prefix}_forecasts"
        ),
    ]
    return [anomalies_cte, recent_actuals_cte, forecasts_cte], union_branches


def build_kpi_forecast_scoring_sql(
    project_id: str,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
    model_version: str = DEFAULT_MODEL_VERSION,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> str:
    """Build ML.DETECT_ANOMALIES + ML.FORECAST SQL for mart_ml_kpi_forecast."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    model_ds = _validate_identifier(model_dataset, "model_dataset")
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")
    version = _validate_model_version(model_version)
    _validate_forecast_windows(horizon_days=horizon_days, lookback_days=lookback_days)

    cte_blocks: list[str] = []
    union_blocks: list[str] = []
    for metric_name, model_name in ARIMA_METRIC_MODELS.items():
        metric_ctes, metric_unions = _build_kpi_metric_forecast_ctes(
            project_id=proj,
            model_dataset=model_ds,
            metric_name=metric_name,
            model_name=model_name,
            horizon_days=horizon_days,
            lookback_days=lookback_days,
        )
        cte_blocks.extend(metric_ctes)
        union_blocks.extend(metric_unions)

    cte_blocks.append("combined_rows as (\n" + "\n    union all\n".join(union_blocks) + "\n)")
    all_ctes = ",\n\n".join(cte_blocks)

    return (
        f"create or replace table `{proj}.{marts_ds}.{KPI_FORECAST_TABLE}`\n"
        "partition by metric_date_jst\n"
        "cluster by metric_name, record_type as\n"
        f"with {all_ctes}\n\n"
        "select\n"
        "    concat(cast(metric_date_jst as string), '_', metric_name, '_', record_type) "
        "as forecast_record_id,\n"
        "    metric_date_jst,\n"
        "    metric_name,\n"
        "    record_type,\n"
        "    actual_value,\n"
        "    forecast_value,\n"
        "    lower_bound_95,\n"
        "    upper_bound_95,\n"
        "    is_anomaly,\n"
        "    is_anomaly_below_lower_bound,\n"
        "    anomaly_probability,\n"
        f"    '{version}' as model_version,\n"
        "    current_datetime('Asia/Tokyo') as scored_at_jst\n"
        "from combined_rows"
    )


def build_churn_tier_summary_sql(
    project_id: str,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Build summary query counting players per ML churn risk tier."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")
    return (
        "select\n"
        "    ml_risk_tier,\n"
        "    count(*) as player_count,\n"
        "    round(avg(churn_probability), 4) as avg_churn_probability,\n"
        "    cast(sum(lifetime_value_jpy) as numeric) as total_ltv_jpy\n"
        f"from `{proj}.{marts_ds}.{CHURN_SCORES_TABLE}`\n"
        "group by ml_risk_tier\n"
        "order by\n"
        "    case ml_risk_tier\n"
        "        when 'Critical' then 1\n"
        "        when 'High' then 2\n"
        "        when 'Medium' then 3\n"
        "        else 4\n"
        "    end"
    )


def build_kpi_anomaly_summary_sql(
    project_id: str,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Build summary query returning recent ARIMA_PLUS KPI anomalies."""
    proj = _validate_identifier(project_id, "project_id", allow_hyphen=True)
    marts_ds = _validate_identifier(marts_dataset, "marts_dataset")
    return (
        "select\n"
        "    metric_date_jst,\n"
        "    metric_name,\n"
        "    actual_value,\n"
        "    forecast_value,\n"
        "    lower_bound_95,\n"
        "    upper_bound_95,\n"
        "    is_anomaly_below_lower_bound,\n"
        "    anomaly_probability\n"
        f"from `{proj}.{marts_ds}.{KPI_FORECAST_TABLE}`\n"
        "where record_type = 'actual'\n"
        "  and is_anomaly = true\n"
        "order by metric_date_jst desc, metric_name"
    )


def _row_to_dict(row: Any) -> dict[str, Any]:
    """Convert a BigQuery Row or mapping into a plain dict."""
    if isinstance(row, dict):
        return dict(row)
    if hasattr(row, "keys"):
        return {key: row[key] for key in row.keys()}
    return dict(row)


def _execute_query(
    client: bigquery.Client,
    sql: str,
    location: str,
) -> list[dict[str, Any]]:
    """Execute a BigQuery SQL job in the configured location and return rows."""
    job = client.query(sql, location=location)
    result = job.result()
    if result is None:
        return []
    return [_row_to_dict(row) for row in result]


def _should_train_churn_model(
    client: bigquery.Client,
    config: BqmlPipelineConfig,
    churn_training: str,
) -> bool:
    """Decide whether to train; only a confirmed NotFound counts as a missing model."""
    if churn_training == CHURN_TRAINING_ALWAYS:
        return True
    model_id = f"{config.project_id}.{config.model_dataset}.{CHURN_MODEL_NAME}"
    try:
        model = client.get_model(model_id)
    except NotFound:
        print("      Churn classifier not found; training it now.")
        return True
    print(f"[1/6] Reusing existing churn classifier (trained at {model.created}).")
    return False


def build_pipeline_sql_steps(config: BqmlPipelineConfig) -> list[tuple[str, str]]:
    """Construct all ordered SQL statements for the BQML pipeline."""
    return [
        (
            CHURN_TRAIN_STEP,
            build_churn_training_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                marts_dataset=config.marts_dataset,
            ),
        ),
        (
            "evaluate_churn_classifier",
            build_churn_evaluate_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                marts_dataset=config.marts_dataset,
            ),
        ),
        (
            "score_player_churn",
            build_churn_scoring_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                marts_dataset=config.marts_dataset,
                model_version=config.model_version,
            ),
        ),
        (
            "train_kpi_dau_arima",
            build_arima_training_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                metric_name="dau",
                marts_dataset=config.marts_dataset,
            ),
        ),
        (
            "train_kpi_revenue_arima",
            build_arima_training_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                metric_name="total_revenue_jpy",
                marts_dataset=config.marts_dataset,
            ),
        ),
        (
            "score_kpi_forecast_and_anomalies",
            build_kpi_forecast_scoring_sql(
                project_id=config.project_id,
                model_dataset=config.model_dataset,
                marts_dataset=config.marts_dataset,
                model_version=config.model_version,
                horizon_days=config.horizon_days,
                lookback_days=config.lookback_days,
            ),
        ),
        (
            "summarize_churn_risk_tiers",
            build_churn_tier_summary_sql(
                project_id=config.project_id,
                marts_dataset=config.marts_dataset,
            ),
        ),
        (
            "summarize_kpi_anomalies",
            build_kpi_anomaly_summary_sql(
                project_id=config.project_id,
                marts_dataset=config.marts_dataset,
            ),
        ),
    ]


def run_bqml_pipeline(
    project_id: str,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
    location: str = DEFAULT_LOCATION,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    model_version: str = DEFAULT_MODEL_VERSION,
    client: bigquery.Client | None = None,
    dry_run: bool = False,
    churn_training: str = CHURN_TRAINING_ALWAYS,
) -> dict[str, Any]:
    """Run (or dry-run) the full BQML churn and KPI forecasting pipeline.

    With ``churn_training="if-missing"`` an existing churn model is reused; scoring and
    KPI forecasting still run every time.
    """
    if churn_training not in CHURN_TRAINING_MODES:
        raise ValueError(
            f"churn_training must be one of {CHURN_TRAINING_MODES}, got '{churn_training}'."
        )
    _validate_forecast_windows(horizon_days=horizon_days, lookback_days=lookback_days)
    config = BqmlPipelineConfig(
        project_id=_validate_identifier(project_id, "project_id", allow_hyphen=True),
        model_dataset=_validate_identifier(model_dataset, "model_dataset"),
        marts_dataset=_validate_identifier(marts_dataset, "marts_dataset"),
        location=location.strip() or DEFAULT_LOCATION,
        horizon_days=horizon_days,
        lookback_days=lookback_days,
        model_version=_validate_model_version(model_version),
    )
    steps = build_pipeline_sql_steps(config)

    if dry_run:
        print(
            f"[DRY-RUN] Previewing {len(steps)} BigQuery ML SQL statements "
            f"(project_id={config.project_id}, model_dataset={config.model_dataset}, "
            f"marts_dataset={config.marts_dataset}, location={config.location}):"
        )
        if churn_training == CHURN_TRAINING_IF_MISSING:
            print(f"[DRY-RUN] {CHURN_TRAIN_STEP} runs only if the churn model does not exist.")
        for idx, (step_name, sql) in enumerate(steps, start=1):
            print(f"\n-- Step {idx}: {step_name} --\n{sql};")
        return {
            "dry_run": True,
            "project_id": config.project_id,
            "model_dataset": config.model_dataset,
            "marts_dataset": config.marts_dataset,
            "location": config.location,
            "model_version": config.model_version,
            "churn_model_trained": False,
            "executed_steps": [name for name, _ in steps],
            "sql_statements": dict(steps),
            "evaluation_metrics": {},
            "churn_tier_summary": [],
            "kpi_anomalies": [],
        }

    bq_client = client or bigquery.Client(
        project=config.project_id,
        location=config.location,
    )
    step_map = dict(steps)

    # 1. Train churn classifier (or reuse the existing one)
    train_churn = _should_train_churn_model(bq_client, config, churn_training)
    if train_churn:
        print("[1/6] Training churn classifier model...")
        _execute_query(bq_client, step_map[CHURN_TRAIN_STEP], config.location)

    # 2. Out-of-time evaluation
    print("[2/6] Evaluating churn classifier (out-of-time max_date - 7d)...")
    eval_rows = _execute_query(bq_client, step_map["evaluate_churn_classifier"], config.location)
    evaluation_metrics = eval_rows[0] if eval_rows else {}
    print(f"      Evaluation metrics: {evaluation_metrics}")

    # 3. Batch score churn probabilities + feature attributions
    print("[3/6] Scoring active players into mart_ml_player_churn_scores...")
    _execute_query(bq_client, step_map["score_player_churn"], config.location)

    # 4. Train ARIMA_PLUS models (DAU and Revenue)
    print("[4/6] Training ARIMA_PLUS models for DAU and total_revenue_jpy...")
    _execute_query(bq_client, step_map["train_kpi_dau_arima"], config.location)
    _execute_query(bq_client, step_map["train_kpi_revenue_arima"], config.location)

    # 5. Detect anomalies and generate KPI forecasts
    print("[5/6] Materializing mart_ml_kpi_forecast...")
    _execute_query(bq_client, step_map["score_kpi_forecast_and_anomalies"], config.location)

    # 6. Query and print operational summaries
    print("[6/6] Summarizing churn risk tiers and recent KPI anomalies...")
    churn_tier_summary = _execute_query(
        bq_client, step_map["summarize_churn_risk_tiers"], config.location
    )
    kpi_anomalies = _execute_query(bq_client, step_map["summarize_kpi_anomalies"], config.location)

    print("      Churn risk tier summary:")
    for row in churn_tier_summary:
        print(
            f"        - {row.get('ml_risk_tier')}: {row.get('player_count')} players "
            f"(avg_prob={row.get('avg_churn_probability')}, "
            f"total_ltv_jpy={row.get('total_ltv_jpy')})"
        )

    print(f"      Recent KPI anomalies detected: {len(kpi_anomalies)}")
    for row in kpi_anomalies:
        print(
            f"        - {row.get('metric_date_jst')} | {row.get('metric_name')}: "
            f"actual={row.get('actual_value')}, range=[{row.get('lower_bound_95')}, "
            f"{row.get('upper_bound_95')}], below_lower={row.get('is_anomaly_below_lower_bound')}"
        )

    return {
        "dry_run": False,
        "project_id": config.project_id,
        "model_dataset": config.model_dataset,
        "marts_dataset": config.marts_dataset,
        "location": config.location,
        "model_version": config.model_version,
        "churn_model_trained": train_churn,
        "executed_steps": [name for name, _ in steps if train_churn or name != CHURN_TRAIN_STEP],
        "evaluation_metrics": evaluation_metrics,
        "churn_tier_summary": churn_tier_summary,
        "kpi_anomalies": kpi_anomalies,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for BQML training and scoring."""
    parser = argparse.ArgumentParser(
        description=(
            "Train BigQuery ML churn & ARIMA_PLUS KPI models in staging and "
            "materialize prediction marts in analytics_marts."
        )
    )
    parser.add_argument(
        "--project-id",
        type=str,
        default=None,
        help=(
            "GCP project ID (defaults to GCP_PROJECT_ID env var; "
            "falls back to 'example-project' only in --dry-run mode)."
        ),
    )
    parser.add_argument(
        "--model-dataset",
        type=str,
        default=DEFAULT_MODEL_DATASET,
        help=f"BigQuery dataset for ML models (default: {DEFAULT_MODEL_DATASET}).",
    )
    parser.add_argument(
        "--marts-dataset",
        type=str,
        default=DEFAULT_MARTS_DATASET,
        help=f"BigQuery dataset for output marts (default: {DEFAULT_MARTS_DATASET}).",
    )
    parser.add_argument(
        "--location",
        type=str,
        default=DEFAULT_LOCATION,
        help=f"BigQuery job location (default: {DEFAULT_LOCATION}).",
    )
    parser.add_argument(
        "--horizon-days",
        type=int,
        default=DEFAULT_HORIZON_DAYS,
        help=f"ARIMA forecast horizon in days (1..30, default: {DEFAULT_HORIZON_DAYS}).",
    )
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=DEFAULT_LOOKBACK_DAYS,
        help=(
            f"Anomaly detection lookback window in days (7..60, default: {DEFAULT_LOOKBACK_DAYS})."
        ),
    )
    parser.add_argument(
        "--model-version",
        type=str,
        default=DEFAULT_MODEL_VERSION,
        help=f"Model version tag written to scoring marts (default: {DEFAULT_MODEL_VERSION}).",
    )
    parser.add_argument(
        "--churn-training",
        choices=CHURN_TRAINING_MODES,
        default=CHURN_TRAINING_ALWAYS,
        help=(
            "Retrain the churn model every run ('always') or reuse an existing one "
            f"('if-missing') (default: {CHURN_TRAINING_ALWAYS})."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print generated BigQuery ML SQL statements without calling BigQuery.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint for BigQuery ML training, evaluation, and batch scoring."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        _validate_forecast_windows(
            horizon_days=args.horizon_days,
            lookback_days=args.lookback_days,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    raw_project_id = (
        args.project_id if args.project_id is not None else os.environ.get("GCP_PROJECT_ID", "")
    )
    project_id = raw_project_id.strip()
    if not project_id:
        if args.dry_run:
            project_id = DRY_RUN_FALLBACK_PROJECT_ID
        else:
            print(
                "Error: --project-id or GCP_PROJECT_ID environment variable is required "
                "unless --dry-run is specified.",
                file=sys.stderr,
            )
            sys.exit(1)

    try:
        run_bqml_pipeline(
            project_id=project_id,
            model_dataset=args.model_dataset,
            marts_dataset=args.marts_dataset,
            location=args.location,
            horizon_days=args.horizon_days,
            lookback_days=args.lookback_days,
            model_version=args.model_version,
            dry_run=args.dry_run,
            churn_training=args.churn_training,
        )
    except Exception as exc:
        print(f"Error running BigQuery ML pipeline: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
