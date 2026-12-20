"""Read-only BigQuery data loader and SQL governance layer for the LiveOps dashboard."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from google.cloud import bigquery

_MODULE_DIR = Path(__file__).resolve().parent
if str(_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_MODULE_DIR))

try:
    from ai_demo.security_guardrails import mask_pii_data
    from ai_demo.text_to_sql_demo import (
        ALLOWED_DATASET,
        DEFAULT_BQ_LOCATION,
        run_safe_query,
        validate_read_only_sql,
    )
except ImportError:
    from security_guardrails import mask_pii_data
    from text_to_sql_demo import (
        ALLOWED_DATASET,
        DEFAULT_BQ_LOCATION,
        run_safe_query,
        validate_read_only_sql,
    )

SUPPORTED_LOOKBACK_DAYS: tuple[int, ...] = (7, 14, 30)
DEFAULT_LOOKBACK_DAYS = 7

BQML_QUERY_TO_TABLE: dict[str, str] = {
    "kpi_forecast": "mart_ml_kpi_forecast",
    "ml_churn_scores": "mart_ml_player_churn_scores",
}

ALLOWED_DASHBOARD_TABLES: frozenset[str] = frozenset(
    {
        "fct_daily_kpi_summary",
        "mart_ml_kpi_forecast",
        "mart_ai_player_churn_context",
        "mart_ml_player_churn_scores",
        "fct_jp_appstore_daily_ranking",
        "fct_game_events",
    }
)

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_:-]{1,63}$")
_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_CORE_QUERY_KEYS: frozenset[str] = frozenset(
    {"kpi_daily", "churn_distribution", "high_risk_players"}
)

KPI_DAILY_COLUMNS: tuple[str, ...] = (
    "metric_date_jst",
    "game_id",
    "dau",
    "paying_users",
    "total_revenue_jpy",
    "arppu_jpy",
    "total_login_count",
    "total_stage_clear_count",
    "total_stage_fail_count",
    "total_cs_ticket_count",
)

KPI_FORECAST_COLUMNS: tuple[str, ...] = (
    "metric_date_jst",
    "metric_name",
    "record_type",
    "actual_value",
    "forecast_value",
    "lower_bound_95",
    "upper_bound_95",
    "is_anomaly",
    "is_anomaly_below_lower_bound",
)

CHURN_DIST_COLUMNS: tuple[str, ...] = (
    "churn_risk_level",
    "player_count",
    "total_ltv_jpy",
)

HIGH_RISK_PLAYER_COLUMNS: tuple[str, ...] = (
    "user_id",
    "platform",
    "lifetime_value_jpy",
    "churn_risk_level",
    "open_ticket_count",
    "last_failed_stage_id",
    "churn_probability",
    "ml_risk_tier",
    "top_churn_driver_1",
)

STAGE_METRICS_COLUMNS: tuple[str, ...] = (
    "stage_id",
    "clear_count",
    "fail_count",
    "attempt_count",
    "stage_fail_rate",
)

APPSTORE_RANKING_COLUMNS: tuple[str, ...] = (
    "ranking_date_jst",
    "has_prev_day_baseline",
    "rank",
    "app_name",
    "publisher",
    "category",
    "prev_day_rank",
    "rank_delta",
    "is_new_entry",
    "is_top5_mover",
)


@dataclass(frozen=True)
class DashboardBundle:
    """Normalized, PII-free dashboard dataset with graceful degradation metadata."""

    status: Literal["ready", "partial", "empty", "unavailable"]
    status_message: str
    game_id: str
    days: int
    latest_metric_date: str = ""
    kpi_daily_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(KPI_DAILY_COLUMNS))
    )
    kpi_forecast_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(KPI_FORECAST_COLUMNS))
    )
    churn_distribution_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(CHURN_DIST_COLUMNS))
    )
    high_risk_players_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(HIGH_RISK_PLAYER_COLUMNS))
    )
    stage_metrics_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(STAGE_METRICS_COLUMNS))
    )
    appstore_ranking_df: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=list(APPSTORE_RANKING_COLUMNS))
    )
    total_bytes_billed: int = 0
    section_errors: dict[str, str] = field(default_factory=dict)
    bqml_enabled: bool = True
    missing_bqml_tables: tuple[str, ...] = ()


def _validate_project_id(project_id: str) -> str:
    """Validate GCP project_id before embedding into BigQuery table references."""
    cleaned = str(project_id or "").strip()
    if not cleaned or not _PROJECT_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid GCP project_id: {project_id!r}")
    return cleaned


def _validate_game_id(game_id: str) -> str:
    """Validate lowercase snake_case tenant game_id."""
    cleaned = str(game_id or "").strip().lower()
    if not cleaned or not _GAME_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid game_id: {game_id!r}")
    return cleaned


def _validate_days(days: int) -> int:
    """Validate lookback window days against supported presets (7, 14, 30)."""
    if isinstance(days, bool):
        raise ValueError("days must be an integer in (7, 14, 30), got bool.")
    parsed = int(days)
    if parsed not in SUPPORTED_LOOKBACK_DAYS:
        raise ValueError(
            f"Unsupported lookback days {parsed}; expected one of {SUPPORTED_LOOKBACK_DAYS}."
        )
    return parsed


def build_dashboard_queries(
    project_id: str,
    game_id: str,
    days: int = DEFAULT_LOOKBACK_DAYS,
    *,
    enable_bqml: bool = True,
) -> dict[str, str]:
    """Build and validate read-only, partition-pruned, tenant-scoped dashboard SQL queries."""
    proj = _validate_project_id(project_id)
    gid = _validate_game_id(game_id)
    window_days = _validate_days(days)
    interval_days = window_days - 1

    raw_queries: dict[str, str] = {
        "kpi_daily": f"""
WITH kpi_bounds AS (
    SELECT
        MAX(metric_date_jst) AS max_date_jst
    FROM `{proj}.{ALLOWED_DATASET}.fct_daily_kpi_summary`
    WHERE game_id = '{gid}'
)
SELECT
    k.metric_date_jst,
    k.game_id,
    k.dau,
    k.paying_users,
    k.total_revenue_jpy,
    k.arppu_jpy,
    k.total_login_count,
    k.total_stage_clear_count,
    k.total_stage_fail_count,
    k.total_cs_ticket_count
FROM `{proj}.{ALLOWED_DATASET}.fct_daily_kpi_summary` AS k
CROSS JOIN kpi_bounds AS b
WHERE k.game_id = '{gid}'
  AND b.max_date_jst IS NOT NULL
  AND k.metric_date_jst BETWEEN DATE_SUB(b.max_date_jst, INTERVAL {interval_days} DAY)
                            AND b.max_date_jst
ORDER BY k.metric_date_jst ASC
LIMIT 60
""".strip(),
        "kpi_forecast": f"""
WITH forecast_bounds AS (
    SELECT
        MAX(CASE WHEN record_type = 'actual' THEN metric_date_jst END) AS max_actual_date_jst,
        MAX(metric_date_jst) AS max_horizon_date_jst
    FROM `{proj}.{ALLOWED_DATASET}.mart_ml_kpi_forecast`
)
SELECT
    f.metric_date_jst,
    f.metric_name,
    f.record_type,
    f.actual_value,
    f.forecast_value,
    f.lower_bound_95,
    f.upper_bound_95,
    f.is_anomaly,
    f.is_anomaly_below_lower_bound
FROM `{proj}.{ALLOWED_DATASET}.mart_ml_kpi_forecast` AS f
CROSS JOIN forecast_bounds AS b
WHERE b.max_horizon_date_jst IS NOT NULL
  AND f.metric_date_jst BETWEEN DATE_SUB(
      COALESCE(b.max_actual_date_jst, b.max_horizon_date_jst),
      INTERVAL {interval_days} DAY
  ) AND b.max_horizon_date_jst
  AND EXISTS (
      SELECT 1
      FROM `{proj}.{ALLOWED_DATASET}.fct_daily_kpi_summary` AS k
      WHERE k.game_id = '{gid}'
  )
ORDER BY f.metric_name ASC, f.metric_date_jst ASC
LIMIT 200
""".strip(),
        "churn_distribution": f"""
SELECT
    c.churn_risk_level,
    COUNT(*) AS player_count,
    ROUND(SUM(c.lifetime_value_jpy), 0) AS total_ltv_jpy
FROM `{proj}.{ALLOWED_DATASET}.mart_ai_player_churn_context` AS c
WHERE c.game_id = '{gid}'
GROUP BY c.churn_risk_level
ORDER BY
    CASE c.churn_risk_level
        WHEN 'High' THEN 1
        WHEN 'Medium' THEN 2
        ELSE 3
    END
LIMIT 10
""".strip(),
        "high_risk_players": f"""
SELECT
    c.user_id,
    c.platform,
    c.lifetime_value_jpy,
    c.churn_risk_level,
    c.open_ticket_count,
    c.last_failed_stage_id
FROM `{proj}.{ALLOWED_DATASET}.mart_ai_player_churn_context` AS c
WHERE c.game_id = '{gid}'
  AND c.churn_risk_level = 'High'
ORDER BY c.lifetime_value_jpy DESC, c.open_ticket_count DESC, c.user_id ASC
LIMIT 20
""".strip(),
        "ml_churn_scores": f"""
WITH ml_bounds AS (
    SELECT MAX(as_of_date_jst) AS max_as_of_date_jst
    FROM `{proj}.{ALLOWED_DATASET}.mart_ml_player_churn_scores`
)
SELECT
    s.user_id,
    s.as_of_date_jst,
    s.lifetime_value_jpy,
    s.churn_probability,
    s.ml_risk_tier,
    s.top_churn_driver_1
FROM `{proj}.{ALLOWED_DATASET}.mart_ml_player_churn_scores` AS s
INNER JOIN `{proj}.{ALLOWED_DATASET}.mart_ai_player_churn_context` AS c
    ON s.user_id = c.user_id
CROSS JOIN ml_bounds AS b
WHERE c.game_id = '{gid}'
  AND b.max_as_of_date_jst IS NOT NULL
  AND s.as_of_date_jst BETWEEN DATE_SUB(b.max_as_of_date_jst, INTERVAL {interval_days} DAY)
                            AND b.max_as_of_date_jst
ORDER BY s.churn_probability DESC, s.lifetime_value_jpy DESC
LIMIT 30
""".strip(),
        "stage_metrics": f"""
WITH event_bounds AS (
    SELECT MAX(event_date_jst) AS max_date_jst
    FROM `{proj}.{ALLOWED_DATASET}.fct_game_events`
    WHERE game_id = '{gid}'
)
SELECT
    e.stage_id,
    COUNTIF(e.event_type = 'stage_clear') AS clear_count,
    COUNTIF(e.event_type = 'stage_fail') AS fail_count,
    COUNTIF(e.event_type IN ('stage_clear', 'stage_fail')) AS attempt_count,
    ROUND(
        SAFE_DIVIDE(
            COUNTIF(e.event_type = 'stage_fail'),
            NULLIF(COUNTIF(e.event_type IN ('stage_clear', 'stage_fail')), 0)
        ),
        4
    ) AS stage_fail_rate
FROM `{proj}.{ALLOWED_DATASET}.fct_game_events` AS e
CROSS JOIN event_bounds AS b
WHERE e.game_id = '{gid}'
  AND b.max_date_jst IS NOT NULL
  AND e.event_date_jst BETWEEN DATE_SUB(b.max_date_jst, INTERVAL {interval_days} DAY)
                            AND b.max_date_jst
  AND e.event_type IN ('stage_clear', 'stage_fail')
  AND e.stage_id IS NOT NULL
GROUP BY e.stage_id
ORDER BY stage_fail_rate DESC, attempt_count DESC
LIMIT 20
""".strip(),
        "appstore_ranking": f"""
WITH ranking_bounds AS (
    SELECT MAX(ranking_date_jst) AS max_date_jst
    FROM `{proj}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking`
)
SELECT
    r.ranking_date_jst,
    r.has_prev_day_baseline,
    r.rank,
    r.app_name,
    r.publisher,
    r.category,
    r.prev_day_rank,
    r.rank_delta,
    r.is_new_entry,
    r.is_top5_mover
FROM `{proj}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking` AS r
CROSS JOIN ranking_bounds AS b
WHERE b.max_date_jst IS NOT NULL
  AND r.ranking_date_jst = b.max_date_jst
  AND r.ranking_date_jst >= DATE_SUB(b.max_date_jst, INTERVAL {interval_days} DAY)
  AND r.rank <= 10
  AND EXISTS (
      SELECT 1
      FROM `{proj}.{ALLOWED_DATASET}.fct_daily_kpi_summary` AS k
      WHERE k.game_id = '{gid}'
  )
ORDER BY r.rank ASC
LIMIT 10
""".strip(),
    }

    if not enable_bqml:
        for bqml_query_key in BQML_QUERY_TO_TABLE:
            raw_queries.pop(bqml_query_key, None)

    return {name: validate_read_only_sql(sql, proj) for name, sql in raw_queries.items()}


def _to_dataframe(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> pd.DataFrame:
    """Convert BigQuery dict rows into a DataFrame preserving expected column names."""
    if not rows:
        return pd.DataFrame(columns=list(columns))
    df = pd.DataFrame(rows)
    for col in columns:
        if col not in df.columns:
            df[col] = None
    return df[list(columns)]


def _mask_string_columns(df: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    """Mask accidental PII strings inside displayed DataFrame string columns."""
    if df.empty:
        return df
    cleaned = df.copy()
    for col in columns:
        if col not in cleaned.columns:
            continue
        cleaned[col] = cleaned[col].apply(
            lambda v: mask_pii_data(str(v))[0] if v is not None and pd.notna(v) else None
        )
    return cleaned


def _merge_high_risk_players(
    context_rows: list[dict[str, Any]],
    ml_rows: list[dict[str, Any]],
) -> pd.DataFrame:
    """Merge rule-based High-risk VIP context rows with optional BQML churn scores."""
    base_cols = (
        "user_id",
        "platform",
        "lifetime_value_jpy",
        "churn_risk_level",
        "open_ticket_count",
        "last_failed_stage_id",
    )
    base_df = _to_dataframe(context_rows, base_cols)
    if base_df.empty:
        return pd.DataFrame(columns=list(HIGH_RISK_PLAYER_COLUMNS))

    if ml_rows:
        ml_cols = (
            "user_id",
            "churn_probability",
            "ml_risk_tier",
            "top_churn_driver_1",
        )
        ml_df = _to_dataframe(ml_rows, ml_cols).drop_duplicates(subset=["user_id"])
        merged = base_df.merge(ml_df, on="user_id", how="left")
    else:
        merged = base_df.copy()
        merged["churn_probability"] = None
        merged["ml_risk_tier"] = None
        merged["top_churn_driver_1"] = None

    merged = merged[list(HIGH_RISK_PLAYER_COLUMNS)]
    return _mask_string_columns(
        merged,
        ("user_id", "platform", "churn_risk_level", "last_failed_stage_id", "top_churn_driver_1"),
    )


def _is_fatal_project_or_auth_error(exc: Exception) -> bool:
    """Return True if exception indicates project/dataset/auth unavailability."""
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "not found: project",
            "not found: dataset",
            "permission denied",
            "access denied",
            "unauthenticated",
            "could not automatically determine credentials",
            "reauthentication",
        )
    )


def _is_missing_table_error(exc: Exception) -> bool:
    """Return True only when an exception indicates a missing table (never 403/auth errors)."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (401, 403):
        return False
    msg = str(exc).lower()
    if any(
        token in msg
        for token in (
            "permission denied",
            "access denied",
            "forbidden",
            "unauthenticated",
            "reauthentication",
            "not found: project",
            "not found: dataset",
        )
    ):
        return False
    if code == 404:
        return True
    return any(
        token in msg
        for token in (
            "not found: table",
            "was not found",
            "not found",
            "no such table",
        )
    )


def _create_default_bq_client(project_id: str, bq_location: str) -> bigquery.Client:
    """Create a BigQuery client using ADC without hardcoded credentials."""
    return bigquery.Client(project=project_id, location=bq_location)


def load_dashboard_bundle(
    project_id: str,
    bq_location: str = DEFAULT_BQ_LOCATION,
    game_id: str = "chrono_quest",
    days: int = DEFAULT_LOOKBACK_DAYS,
    *,
    enable_bqml: bool = True,
    client_factory: Callable[[str, str], bigquery.Client] | None = None,
    query_runner: Callable[[bigquery.Client, str], tuple[list[dict[str, Any]], int, int]]
    | None = None,
) -> DashboardBundle:
    """Load read-only LiveOps dashboard metrics with graceful degradation on missing env/tables."""
    bqml_on = bool(enable_bqml)
    try:
        gid = _validate_game_id(game_id)
    except ValueError:
        gid = "chrono_quest"

    try:
        window_days = _validate_days(days)
    except ValueError:
        window_days = DEFAULT_LOOKBACK_DAYS

    raw_project = str(project_id or "").strip()
    if not raw_project:
        return DashboardBundle(
            status="unavailable",
            status_message=(
                "環境変数 GCP_PROJECT_ID が未設定のため、"
                "BigQuery ダッシュボードデータを取得できません。"
            ),
            game_id=gid,
            days=window_days,
            bqml_enabled=bqml_on,
        )

    try:
        proj = _validate_project_id(raw_project)
    except ValueError:
        return DashboardBundle(
            status="unavailable",
            status_message="GCP_PROJECT_ID の形式が不正なため、ダッシュボードを読み込めません。",
            game_id=gid,
            days=window_days,
            bqml_enabled=bqml_on,
        )

    location = str(bq_location or DEFAULT_BQ_LOCATION).strip() or DEFAULT_BQ_LOCATION

    try:
        queries = build_dashboard_queries(proj, gid, window_days, enable_bqml=bqml_on)
    except Exception as exc:
        print(f"[Dashboard Warning] Failed to build SQL queries: {exc}", file=sys.stderr)
        return DashboardBundle(
            status="unavailable",
            status_message="ダッシュボード用 SQL の検証に失敗しました。",
            game_id=gid,
            days=window_days,
            bqml_enabled=bqml_on,
        )

    factory = client_factory or _create_default_bq_client
    runner = query_runner or run_safe_query

    try:
        bq_client = factory(proj, location)
    except Exception as exc:
        print(f"[Dashboard Warning] BigQuery client initialization failed: {exc}", file=sys.stderr)
        return DashboardBundle(
            status="unavailable",
            status_message=(
                "BigQuery への接続または認証（ADC）に失敗しました。認証設定を確認してください。"
            ),
            game_id=gid,
            days=window_days,
            bqml_enabled=bqml_on,
        )

    results: dict[str, list[dict[str, Any]]] = {}
    section_errors: dict[str, str] = {}
    missing_bqml_set: set[str] = set()
    total_bytes_billed = 0

    def _run_one(item: tuple[str, str]) -> tuple[str, list[dict[str, Any]], int, Exception | None]:
        q_name, q_sql = item
        try:
            rows, _, bytes_billed = runner(bq_client, q_sql)
            return q_name, list(rows or []), max(0, int(bytes_billed or 0)), None
        except Exception as exc:
            return q_name, [], 0, exc

    # Probe core KPI query first so missing project/dataset/auth fails fast in 1 roundtrip.
    kpi_sql = queries["kpi_daily"]
    _, kpi_rows, kpi_billed, kpi_exc = _run_one(("kpi_daily", kpi_sql))
    if kpi_exc is not None:
        print(f"[Dashboard Warning] Query 'kpi_daily' failed safely: {kpi_exc}", file=sys.stderr)
        if _is_fatal_project_or_auth_error(kpi_exc):
            return DashboardBundle(
                status="unavailable",
                status_message=(
                    "BigQuery プロジェクトまたは analytics_marts にアクセスできません。"
                    "環境設定と権限を確認してください。"
                ),
                game_id=gid,
                days=window_days,
                section_errors={"kpi_daily": "データ未構築またはアクセス不可"},
                bqml_enabled=bqml_on,
            )
        results["kpi_daily"] = []
        section_errors["kpi_daily"] = "データ未構築または取得スキップ"
    else:
        results["kpi_daily"] = kpi_rows
        total_bytes_billed += kpi_billed

    remaining_items = [(name, sql) for name, sql in queries.items() if name != "kpi_daily"]
    if query_runner is None and len(remaining_items) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(remaining_items))) as pool:
            outcomes = list(pool.map(_run_one, remaining_items))
    else:
        outcomes = [_run_one(item) for item in remaining_items]

    for name, rows, billed, exc in outcomes:
        if exc is not None:
            print(f"[Dashboard Warning] Query '{name}' failed safely: {exc}", file=sys.stderr)
            results[name] = []
            section_errors[name] = "データ未構築または取得スキップ"
            if bqml_on and name in BQML_QUERY_TO_TABLE and _is_missing_table_error(exc):
                missing_bqml_set.add(BQML_QUERY_TO_TABLE[name])
        else:
            results[name] = rows
            total_bytes_billed += billed

    missing_bqml_tables = (
        tuple(tbl for tbl in BQML_QUERY_TO_TABLE.values() if tbl in missing_bqml_set)
        if bqml_on
        else ()
    )

    core_failed = all(key in section_errors for key in _CORE_QUERY_KEYS)
    if core_failed:
        return DashboardBundle(
            status="unavailable",
            status_message=(
                "analytics_marts のテーブルが未構築またはアクセス不可のため、"
                "ダッシュボードを表示できません。"
            ),
            game_id=gid,
            days=window_days,
            total_bytes_billed=total_bytes_billed,
            section_errors=section_errors,
            bqml_enabled=bqml_on,
            missing_bqml_tables=missing_bqml_tables,
        )

    kpi_daily_df = _to_dataframe(results.get("kpi_daily", []), KPI_DAILY_COLUMNS)
    kpi_forecast_df = (
        _to_dataframe(results.get("kpi_forecast", []), KPI_FORECAST_COLUMNS)
        if bqml_on
        else pd.DataFrame(columns=list(KPI_FORECAST_COLUMNS))
    )
    churn_dist_df = _to_dataframe(results.get("churn_distribution", []), CHURN_DIST_COLUMNS)
    high_risk_players_df = _merge_high_risk_players(
        results.get("high_risk_players", []),
        results.get("ml_churn_scores", []) if bqml_on else [],
    )
    stage_metrics_df = _to_dataframe(results.get("stage_metrics", []), STAGE_METRICS_COLUMNS)
    appstore_ranking_df = _mask_string_columns(
        _to_dataframe(results.get("appstore_ranking", []), APPSTORE_RANKING_COLUMNS),
        ("app_name", "publisher", "category"),
    )

    latest_metric_date = ""
    if not kpi_daily_df.empty and kpi_daily_df["metric_date_jst"].notna().any():
        latest_metric_date = str(kpi_daily_df["metric_date_jst"].dropna().iloc[-1])

    all_empty = all(
        df.empty
        for df in (
            kpi_daily_df,
            kpi_forecast_df,
            churn_dist_df,
            high_risk_players_df,
            stage_metrics_df,
            appstore_ranking_df,
        )
    )

    if all_empty:
        return DashboardBundle(
            status="empty",
            status_message="選択期間内の集計データが見つかりませんでした。",
            game_id=gid,
            days=window_days,
            latest_metric_date=latest_metric_date,
            kpi_daily_df=kpi_daily_df,
            kpi_forecast_df=kpi_forecast_df,
            churn_distribution_df=churn_dist_df,
            high_risk_players_df=high_risk_players_df,
            stage_metrics_df=stage_metrics_df,
            appstore_ranking_df=appstore_ranking_df,
            total_bytes_billed=total_bytes_billed,
            section_errors=section_errors,
            bqml_enabled=bqml_on,
            missing_bqml_tables=missing_bqml_tables,
        )

    status: Literal["ready", "partial"] = "partial" if section_errors else "ready"
    status_message = (
        "一部の補助データ（BQML / イベント）が未構築のため、取得可能な指標のみ表示しています。"
        if section_errors
        else ""
    )

    return DashboardBundle(
        status=status,
        status_message=status_message,
        game_id=gid,
        days=window_days,
        latest_metric_date=latest_metric_date,
        kpi_daily_df=kpi_daily_df,
        kpi_forecast_df=kpi_forecast_df,
        churn_distribution_df=churn_dist_df,
        high_risk_players_df=high_risk_players_df,
        stage_metrics_df=stage_metrics_df,
        appstore_ranking_df=appstore_ranking_df,
        total_bytes_billed=total_bytes_billed,
        section_errors=section_errors,
        bqml_enabled=bqml_on,
        missing_bqml_tables=missing_bqml_tables,
    )


__all__ = [
    "ALLOWED_DASHBOARD_TABLES",
    "APPSTORE_RANKING_COLUMNS",
    "BQML_QUERY_TO_TABLE",
    "CHURN_DIST_COLUMNS",
    "DEFAULT_LOOKBACK_DAYS",
    "HIGH_RISK_PLAYER_COLUMNS",
    "KPI_DAILY_COLUMNS",
    "KPI_FORECAST_COLUMNS",
    "STAGE_METRICS_COLUMNS",
    "SUPPORTED_LOOKBACK_DAYS",
    "DashboardBundle",
    "build_dashboard_queries",
    "load_dashboard_bundle",
]
