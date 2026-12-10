"""Autonomous daily LiveOps inspection and report generation agent."""

from __future__ import annotations

import datetime
import inspect
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google.cloud import bigquery

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from security_guardrails import (  # noqa: E402
    check_bigquery_anomalies,
    check_data_freshness,
    mask_pii_data,
)

try:
    from ai_demo import notifier as _notifier  # noqa: E402
except ImportError:
    import notifier as _notifier  # noqa: E402

try:
    from ai_demo import semantic_layer as _semantic_layer  # noqa: E402
    from ai_demo import tenant_config as _tenant_config  # noqa: E402
except ImportError:
    import semantic_layer as _semantic_layer  # noqa: E402
    import tenant_config as _tenant_config  # noqa: E402
try:
    from ai_demo.text_to_sql_demo import (  # noqa: E402
        ALLOWED_DATASET,
        DEEPSEEK_MODEL,
        DEFAULT_BQ_LOCATION,
        JST,
        MAX_BYTES_BILLED,
        LLMResult,
        _get_gemini_model,
        _get_llm_provider,
        _parse_positive_finite_float,
        _require_env,
        call_llm,
        call_llm_with_meta,
        call_with_optional_timeout,
        fetch_jp_appstore_top_grossing_games,
        format_tenant_context_for_prompt,
        load_dbt_metadata,
        load_knowledge_base,
        run_safe_query,
        validate_read_only_sql,
    )
except ImportError:
    from text_to_sql_demo import (  # noqa: E402
        ALLOWED_DATASET,
        DEEPSEEK_MODEL,
        DEFAULT_BQ_LOCATION,
        JST,
        MAX_BYTES_BILLED,
        LLMResult,
        _get_gemini_model,
        _get_llm_provider,
        _parse_positive_finite_float,
        _require_env,
        call_llm,
        call_llm_with_meta,
        call_with_optional_timeout,
        fetch_jp_appstore_top_grossing_games,
        format_tenant_context_for_prompt,
        load_dbt_metadata,
        load_knowledge_base,
        run_safe_query,
        validate_read_only_sql,
    )

REPORTS_DIR = _APP_DIR.parent / "reports"
_DEFAULT_AUTO_INSIGHTS_LOG_PATH = _tenant_config.get_tenant_auto_insights_log_path(
    _tenant_config.DEFAULT_GAME_ID
)
AUTO_INSIGHTS_LOG_PATH = _DEFAULT_AUTO_INSIGHTS_LOG_PATH
KB_PR_BODY_PATH = REPORTS_DIR / "kb_pr_body.md"
KB_CONFIDENCE_THRESHOLD = 0.8
REPORT_LLM_TIMEOUT_SECONDS = 90.0
TRIAGE_LLM_TIMEOUT_SECONDS = 45.0
VALID_KB_CATEGORIES = (
    "anomaly_postmortem",
    "kpi_pattern",
    "vip_risk",
    "market_trend",
)


def resolve_report_llm_timeout_seconds() -> float:
    """Resolve daily report LLM timeout in seconds from env var or default 90s."""
    raw_env = os.environ.get("DAILY_REPORT_LLM_TIMEOUT_SECONDS", "").strip()
    if raw_env:
        parsed = _parse_positive_finite_float(raw_env)
        if parsed is not None:
            return parsed
    return REPORT_LLM_TIMEOUT_SECONDS


@dataclass(frozen=True)
class DrilldownResult:
    """Outcome of Step B autonomous anomaly triage and follow-up SQL execution."""

    needs_drilldown: bool
    reason: str
    executed: bool
    sql: str = ""
    rows: tuple[dict[str, Any], ...] = ()
    bytes_processed: int = 0
    bytes_billed: int = 0
    skip_note: str = ""


def build_baseline_queries(project_id: str) -> tuple[str, str]:
    """Build Step A read-only BigQuery SQL queries for recent KPIs and high-risk CS."""
    recent_kpi_sql = (
        "SELECT metric_date_jst, dau, paying_users, total_revenue_jpy, arppu_jpy, "
        "total_login_count, total_stage_clear_count, total_stage_fail_count, "
        "total_cs_ticket_count "
        f"FROM `{project_id}.{ALLOWED_DATASET}.fct_daily_kpi_summary` "
        "ORDER BY metric_date_jst DESC "
        "LIMIT 7"
    )
    high_risk_cs_sql = (
        "SELECT user_id, platform, country, lifetime_value_jpy, "
        "total_stage_fail_count, last_failed_stage_id, last_stage_fail_at_jst, "
        "last_active_at_jst, open_ticket_count, latest_open_ticket_category, "
        "latest_open_ticket_message, latest_open_ticket_at_jst, churn_risk_level "
        f"FROM `{project_id}.{ALLOWED_DATASET}.mart_ai_player_churn_context` "
        "WHERE churn_risk_level = 'High' AND open_ticket_count > 0 "
        "ORDER BY lifetime_value_jpy DESC, latest_open_ticket_at_jst DESC "
        "LIMIT 30"
    )
    return recent_kpi_sql, high_risk_cs_sql


def fetch_baseline_data(
    bq_client: bigquery.Client,
    project_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Execute Step A baseline queries under the read-only gate and 100MB cap."""
    kpi_sql_raw, cs_sql_raw = build_baseline_queries(project_id)
    kpi_sql = validate_read_only_sql(kpi_sql_raw, project_id)
    cs_sql = validate_read_only_sql(cs_sql_raw, project_id)

    kpi_rows, _, kpi_billed = run_safe_query(bq_client, kpi_sql)
    cs_rows, _, cs_billed = run_safe_query(bq_client, cs_sql)
    return kpi_rows, cs_rows, kpi_billed + cs_billed


def fetch_latest_market_ranking(
    bq_client: bigquery.Client,
    project_id: str,
    market_ingest_status: str = "",
) -> dict[str, Any]:
    """Pull latest BigQuery App Store market mart with cold-start & RSS fallback."""
    status_norm = market_ingest_status.strip().lower()
    if status_norm in {"failure", "timed_out"}:
        warning = (
            f"外部榜单入库异常（MARKET_INGEST_STATUS={status_norm}），"
            "已降级为实时 RSS 并跳过历史对比。"
        )
        print(f"[Step A Market Warning] {warning}", file=sys.stderr)
        return {
            "source": "rss_fallback",
            "ingest_status": status_norm,
            "ingest_warning": warning,
            "has_prev_day_baseline": False,
            "latest_ranking_date_jst": None,
            "total_rows": 0,
            "top10": [],
            "new_entries": [],
            "big_movers": [],
            "top5_movers": [],
            "cold_start_note": "",
            "fallback_rss_markdown": fetch_jp_appstore_top_grossing_games(),
            "bytes_billed": 0,
        }

    market_sql_raw = (
        "SELECT ranking_date_jst, prev_ranking_date_jst, has_prev_day_baseline, "
        "rank, app_id, app_name, publisher, category, prev_day_rank, rank_delta, "
        "is_new_entry, is_top5_mover "
        f"FROM `{project_id}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking` "
        "WHERE ranking_date_jst = ("
        f"  SELECT MAX(ranking_date_jst) "
        f"  FROM `{project_id}.{ALLOWED_DATASET}.fct_jp_appstore_daily_ranking`"
        ") "
        "ORDER BY rank ASC "
        "LIMIT 20"
    )
    try:
        market_sql = validate_read_only_sql(market_sql_raw, project_id)
        rows, _, bytes_billed = run_safe_query(bq_client, market_sql)
    except Exception as exc:
        warning = f"外部榜单 Mart 查询失败（{exc}），已降级为实时 RSS 并跳过历史对比。"
        print(f"[Step A Market Warning] {warning}", file=sys.stderr)
        return {
            "source": "rss_fallback",
            "ingest_status": status_norm or "query_error",
            "ingest_warning": warning,
            "has_prev_day_baseline": False,
            "latest_ranking_date_jst": None,
            "total_rows": 0,
            "top10": [],
            "new_entries": [],
            "big_movers": [],
            "top5_movers": [],
            "cold_start_note": "",
            "fallback_rss_markdown": fetch_jp_appstore_top_grossing_games(),
            "bytes_billed": 0,
        }

    if not rows:
        warning = "外部榜单 Mart 暂无历史数据，已降级为实时 RSS 并跳过历史对比。"
        print(f"[Step A Market Warning] {warning}", file=sys.stderr)
        return {
            "source": "rss_fallback",
            "ingest_status": status_norm or "empty_mart",
            "ingest_warning": warning,
            "has_prev_day_baseline": False,
            "latest_ranking_date_jst": None,
            "total_rows": 0,
            "top10": [],
            "new_entries": [],
            "big_movers": [],
            "top5_movers": [],
            "cold_start_note": "",
            "fallback_rss_markdown": fetch_jp_appstore_top_grossing_games(),
            "bytes_billed": bytes_billed,
        }

    has_baseline = bool(rows[0].get("has_prev_day_baseline"))
    latest_date = rows[0].get("ranking_date_jst")
    top10 = rows[:10]
    if has_baseline:
        new_entries = [r for r in rows if r.get("is_new_entry") is True]
        big_movers = [
            r for r in rows if r.get("rank_delta") is not None and int(r["rank_delta"]) >= 3
        ]
        top5_movers = [r for r in rows if r.get("is_top5_mover") is True]
        cold_start_note = ""
    else:
        new_entries = []
        big_movers = []
        top5_movers = []
        cold_start_note = (
            "Cold-start notice: fewer than 2 snapshot dates exist in fct_jp_appstore_daily_ranking "
            "(has_prev_day_baseline=false). Present today's Top 20 snapshot only and suppress "
            "new-entry / rank-surge anomaly alerts."
        )

    return {
        "source": "bigquery_mart",
        "ingest_status": status_norm or "success",
        "ingest_warning": "",
        "has_prev_day_baseline": has_baseline,
        "latest_ranking_date_jst": latest_date,
        "total_rows": len(rows),
        "top10": top10,
        "new_entries": new_entries,
        "big_movers": big_movers,
        "top5_movers": top5_movers,
        "cold_start_note": cold_start_note,
        "fallback_rss_markdown": "",
        "bytes_billed": bytes_billed,
    }


def fetch_ml_predictions(
    bq_client: bigquery.Client,
    project_id: str,
) -> dict[str, Any]:
    """Pull BigQuery ML forecast/anomaly and high-risk churn scores with graceful degradation."""
    forecast_sql_raw = (
        "SELECT forecast_record_id, metric_date_jst, metric_name, record_type, "
        "actual_value, forecast_value, lower_bound_95, upper_bound_95, "
        "is_anomaly, is_anomaly_below_lower_bound, anomaly_probability, model_version "
        f"FROM `{project_id}.{ALLOWED_DATASET}.mart_ml_kpi_forecast` "
        "WHERE record_type = 'forecast' OR (record_type = 'actual' AND is_anomaly = TRUE) "
        "ORDER BY metric_name ASC, metric_date_jst ASC "
        "LIMIT 50"
    )
    churn_sql_raw = (
        "SELECT user_id, as_of_date_jst, platform, country, lifetime_value_jpy, "
        "churn_probability, ml_risk_tier, top_churn_driver_1, driver_1_attribution, "
        "top_churn_driver_2, driver_2_attribution, model_version "
        f"FROM `{project_id}.{ALLOWED_DATASET}.mart_ml_player_churn_scores` "
        "WHERE ml_risk_tier IN ('Critical', 'High') "
        "ORDER BY churn_probability DESC, lifetime_value_jpy DESC "
        "LIMIT 15"
    )
    try:
        forecast_sql = validate_read_only_sql(forecast_sql_raw, project_id)
        churn_sql = validate_read_only_sql(churn_sql_raw, project_id)
        forecast_rows, _, forecast_billed = run_safe_query(bq_client, forecast_sql)
        churn_rows, _, churn_billed = run_safe_query(bq_client, churn_sql)
    except Exception as exc:
        warning = str(exc)
        print(
            "[Step A ML Warning] BigQuery ML predictions unavailable, "
            f"skipping gracefully: {warning}",
            file=sys.stderr,
        )
        return {
            "available": False,
            "warning": warning,
            "kpi_forecast": [],
            "kpi_anomalies": [],
            "high_risk_churn_players": [],
            "bytes_billed": 0,
        }

    kpi_forecast = [r for r in forecast_rows if r.get("record_type") == "forecast"]
    kpi_anomalies = [r for r in forecast_rows if r.get("record_type") == "actual"]
    return {
        "available": True,
        "warning": "",
        "kpi_forecast": kpi_forecast,
        "kpi_anomalies": kpi_anomalies,
        "high_risk_churn_players": churn_rows,
        "bytes_billed": forecast_billed + churn_billed,
    }


def parse_drilldown_decision(raw_text: str) -> dict[str, Any]:
    """Extract JSON triage decision from LLM output defensively."""
    cleaned = raw_text.strip()
    fence_match = re.match(
        r"^```(?:json)?\s*\n?([\s\S]*?)\n?```$",
        cleaned,
        re.IGNORECASE,
    )
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        obj_match = re.search(r"\{[\s\S]*\}", cleaned)
        if not obj_match:
            raise ValueError("LLM triage response did not contain a JSON object.") from exc
        parsed = json.loads(obj_match.group(0))

    if not isinstance(parsed, dict):
        raise ValueError("LLM triage JSON must be an object.")
    return parsed


def _mask_json_for_llm(payload: Any) -> str:
    """Serialize BigQuery rows to JSON and mask any PII before sending to an LLM."""
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
    masked_json, masked_count = mask_pii_data(raw_json)
    if masked_count > 0:
        print(f"[Security] Masked {masked_count} PII items before sending to LLM.")
    return masked_json


def run_autonomous_drilldown(
    bq_client: bigquery.Client,
    project_id: str,
    schema_yml: str,
    kpi_rows: list[dict[str, Any]],
    high_risk_rows: list[dict[str, Any]],
    game_id: str | None = None,
) -> DrilldownResult:
    """Step B: Ask LLM whether an anomaly warrants drill-down, then safely execute it."""
    tenant_cfg = _tenant_config.load_tenant_config(game_id=game_id)
    tenant_context = format_tenant_context_for_prompt(tenant_cfg)
    semantic_metrics_md = _semantic_layer.format_semantic_metrics_for_prompt()
    kpi_json = _mask_json_for_llm(kpi_rows)
    high_risk_json = _mask_json_for_llm(high_risk_rows)

    triage_prompt = f"""You are an autonomous LiveOps Data Analyst Agent for
{tenant_cfg.display_name}.
Inspect the baseline BigQuery metrics below and decide if a single follow-up BigQuery query
is needed to uncover root causes (e.g., which platform/country/stage_id/ticket_category
drives a DAU/revenue dip, focus-stage fail spike, or High-risk VIP ticket backlog).

{tenant_context}

### Rules
1. Output ONLY a single raw JSON object with keys:
   {{"needs_drilldown": true/false, "reason": "concise reason",
   "followup_sql": "BigQuery Standard SQL or empty string"}}
2. If `needs_drilldown` is true, `followup_sql` MUST:
   - Start with `SELECT` or `WITH` and be strictly read-only.
   - Query ONLY `` `{project_id}.{ALLOWED_DATASET}.fct_daily_kpi_summary` ``,
     `` `{project_id}.{ALLOWED_DATASET}.fct_game_events` ``,
     `` `{project_id}.{ALLOWED_DATASET}.dim_fx_rates` ``, and/or
     `` `{project_id}.{ALLOWED_DATASET}.mart_ai_player_churn_context` ``.
   - NEVER use `SELECT *` or `table.*`.
   - NEVER use `CURRENT_DATE()` or `CURRENT_TIMESTAMP()`.
   - NEVER select PII (`user_id` only) and include `LIMIT 50` for non-aggregated rows.
3. If baseline data already explains everything cleanly, set `"needs_drilldown": false` and
   `"followup_sql": ""`.

{semantic_metrics_md}

### Governed Marts Metadata (dbt schema.yml)
```yaml
{schema_yml}
```

### Step A Baseline: Recent Daily KPIs (fct_daily_kpi_summary)
{kpi_json}

### Step A Baseline: High-Risk Open CS Tickets (mart_ai_player_churn_context)
{high_risk_json}
""".strip()

    try:
        raw_decision = call_with_optional_timeout(
            call_llm,
            triage_prompt,
            timeout_seconds=TRIAGE_LLM_TIMEOUT_SECONDS,
            temperature=0.0,
        )
        decision = parse_drilldown_decision(raw_decision)
    except Exception as exc:
        note = f"Drill-down triage skipped due to LLM/JSON error: {exc}"
        print(f"[Step B Warning] {note}", file=sys.stderr)
        return DrilldownResult(
            needs_drilldown=False,
            reason="Triage unavailable",
            executed=False,
            skip_note=note,
        )

    needs_drilldown = bool(decision.get("needs_drilldown", False))
    reason = str(decision.get("reason", "")).strip() or "No reason provided."
    followup_sql = str(decision.get("followup_sql", "")).strip()

    if not needs_drilldown or not followup_sql:
        return DrilldownResult(
            needs_drilldown=False,
            reason=reason,
            executed=False,
        )

    try:
        safe_sql = validate_read_only_sql(followup_sql, project_id)
    except ValueError as exc:
        note = f"Follow-up SQL blocked by read-only gate: {exc}"
        print(f"[Step B Warning] {note}", file=sys.stderr)
        return DrilldownResult(
            needs_drilldown=True,
            reason=reason,
            executed=False,
            sql=followup_sql,
            skip_note=note,
        )

    try:
        rows, bytes_processed, bytes_billed = run_safe_query(bq_client, safe_sql)
    except Exception as exc:
        note = f"Follow-up BigQuery execution failed safely: {exc}"
        print(f"[Step B Warning] {note}", file=sys.stderr)
        return DrilldownResult(
            needs_drilldown=True,
            reason=reason,
            executed=False,
            sql=safe_sql,
            skip_note=note,
        )

    return DrilldownResult(
        needs_drilldown=True,
        reason=reason,
        executed=True,
        sql=safe_sql,
        rows=tuple(rows),
        bytes_processed=bytes_processed,
        bytes_billed=bytes_billed,
    )


def generate_daily_report(
    report_date_jst: str,
    generated_at_jst: str,
    kpi_rows: list[dict[str, Any]],
    high_risk_rows: list[dict[str, Any]],
    drilldown: DrilldownResult,
    freshness: dict[str, Any] | None = None,
    market_context: dict[str, Any] | None = None,
    ml_context: dict[str, Any] | None = None,
    game_id: str | None = None,
) -> LLMResult:
    """Step C: Synthesize KPIs, drill-down, market ranking, ML predictions, and SOPs into report."""
    tenant_cfg = _tenant_config.load_tenant_config(game_id=game_id)
    tenant_context = format_tenant_context_for_prompt(tenant_cfg)
    semantic_metrics_md = _semantic_layer.format_semantic_metrics_for_prompt()
    knowledge_base_md = (
        load_knowledge_base() if game_id is None else load_knowledge_base(game_id=game_id)
    )
    kpi_json = _mask_json_for_llm(kpi_rows)
    high_risk_json = _mask_json_for_llm(high_risk_rows)
    drilldown_rows_json = _mask_json_for_llm(list(drilldown.rows))

    if market_context and market_context.get("source") == "bigquery_mart":
        market_payload = {
            "latest_ranking_date_jst": market_context.get("latest_ranking_date_jst"),
            "has_prev_day_baseline": market_context.get("has_prev_day_baseline"),
            "cold_start_note": market_context.get("cold_start_note"),
            "top10": market_context.get("top10", []),
            "new_entries": market_context.get("new_entries", []),
            "big_movers_rank_delta_ge_3": market_context.get("big_movers", []),
            "top5_movers": market_context.get("top5_movers", []),
        }
        market_section = (
            "### Historical Market Context (BigQuery fct_jp_appstore_daily_ranking)\n"
            + _mask_json_for_llm(market_payload)
        )
    elif market_context:
        warning_line = market_context.get("ingest_warning", "")
        rss_md = (
            market_context.get("fallback_rss_markdown") or fetch_jp_appstore_top_grossing_games()
        )
        market_section = (
            "### Real-Time Market Context (RSS Fallback — Historical Comparison Skipped)\n"
            f"- Notice: {warning_line}\n\n{rss_md}"
        )
    else:
        market_section = (
            "### Real-Time Market Context (Apple App Store JP)\n"
            + fetch_jp_appstore_top_grossing_games()
        )

    ml_structure_section = ""
    ml_section = ""
    if ml_context is not None:
        if ml_context.get("available"):
            ml_payload = {
                "kpi_forecast": ml_context.get("kpi_forecast", []),
                "kpi_anomalies": ml_context.get("kpi_anomalies", []),
                "high_risk_churn_players": ml_context.get("high_risk_churn_players", []),
            }
            ml_section = (
                "\n\n### ML Forecast & Churn Predictions "
                "(mart_ml_kpi_forecast / mart_ml_player_churn_scores)\n"
                + _mask_json_for_llm(ml_payload)
            )
            ml_structure_section = (
                "\n5. **ML予測・離脱ドライバー分析 (mart_ml_* 準拠)**: "
                "Summarize the next 7-day DAU and revenue (JPY) forecast ranges "
                "(95% intervals) from `mart_ml_kpi_forecast`, highlight any recent actual days "
                "breaching the 95% lower bound (`is_anomaly_below_lower_bound=true`), and detail "
                "top high-LTV / high-churn-probability players (`user_id` only, NEVER PII) with "
                "their ML top churn drivers (`top_churn_driver_1` / `top_churn_driver_2`) and "
                "retention actions grounded in `cs_vip_retention_sop.md`. "
                "NEVER invent ML forecasts, intervals, or probabilities."
            )
        else:
            raw_warning = str(ml_context.get("warning", "")).strip() or "ML marts unavailable."
            masked_warning, _ = mask_pii_data(raw_warning)
            ml_section = (
                "\n\n### ML Forecast & Churn Predictions (Skipped — Unavailable)\n"
                "- Notice: BigQuery ML predictions were unavailable for this run "
                f"({masked_warning}). Skip the ML prediction section in this report and "
                "NEVER fabricate forecasts, intervals, or churn probabilities."
            )

    drilldown_section = (
        f"- Triggered: {drilldown.needs_drilldown} (Executed: {drilldown.executed})\n"
        f"- Reason: {drilldown.reason}\n"
        f"- Executed SQL: {drilldown.sql or 'N/A'}\n"
        f"- Skip Note: {drilldown.skip_note or 'None'}\n"
        f"- Drill-Down Rows ({len(drilldown.rows)}):\n"
        f"{drilldown_rows_json}"
    )

    freshness_note = ""
    if freshness and freshness.get("status") == "WARNING":
        freshness_note = (
            "\n\n### Data Freshness Warning (IMPORTANT)\n"
            f"{freshness.get('summary', '')}\n"
            "Please highlight this potential upstream telemetry gap clearly "
            "in your executive summary."
        )

    focus_stages_note = (
        ", ".join(tenant_cfg.focus_stages) if tenant_cfg.focus_stages else "target stages"
    )
    watchlist_note = (
        ", ".join(tenant_cfg.appstore_watchlist_keywords)
        if tenant_cfg.appstore_watchlist_keywords
        else "genre peers"
    )

    prompt = f"""You are the Senior LiveOps Lead for {tenant_cfg.display_name}
(`game_id={tenant_cfg.game_id}`).
Write today's Daily LiveOps Inspection Report ({report_date_jst}, generated {generated_at_jst})
in polished, natural Japanese ONLY (with standard English technical/KPI terms where helpful,
e.g., DAU, ARPPU, SLA, High-risk; NEVER include Chinese headings or phrases), ready for
leadership and the CS/LiveOps team.

### Japanese Mobile Gaming Community Terminology
- Use authentic Japanese mobile gaming (ソシャゲ / モバイルゲーム運営) expressions natural to
  Japanese players and LiveOps teams, such as 「虚無期間」「イベントの谷間（凪期間）」
  「ガチャ更新の端境期」「課金モチベーション / 課金控え」「高難度ステージでの詰まり」
  「離脱防止施策 / リテンション対策」「スタミナ消費先・周回目標」.
- Strictly NEVER use Chinese gaming community expressions or their literal kanji calques
  (such as 「長草期」「长草期」「氪金」「劝退」「白嫖」「欧皇」).

{tenant_context}

### Required Report Structure
1. **エグゼクティブサマリー**: Summarize DAU, paying users, total revenue
   ({tenant_cfg.base_currency}), ARPPU, stage fail ratio (especially focus stages:
   {focus_stages_note}), and High-risk open ticket pressure based strictly on BigQuery data
   and the governed semantic metric definitions below.
2. **異常検知・深掘り分析 (Autonomous Drill-Down Findings)**: Explain key fluctuations against
   tenant alert thresholds and incorporate Step B drill-down findings (if no drill-down was
   needed or it was skipped, note that briefly).
3. **VIP・高離脱リスクCS対応アクション (`cs_vip_retention_sop.md` 準拠)**: List concrete actions
   for High-risk open tickets (referencing `user_id` only, NEVER PII), explicitly citing
   the internal `cs_vip_retention_sop.md` SLAs and compensation caps.
4. **市場ベンチマーク・来月ロードマップ連携**: Compare performance against
   `game_ops_benchmarks.md`, the Japan App Store Top Grossing Games data below
   (paying special attention to watchlist keywords: {watchlist_note}, and highlighting
   Top 10, new entries, and rank surges >= +3 ONLY when `has_prev_day_baseline=true`;
   if cold-start or RSS fallback, explicitly state the Top 20 snapshot or fallback notice
   without inventing rank deltas), historical lessons from `event_postmortem_limited_gacha.md`,
   and upcoming milestones/KPI targets in `liveops_roadmap_next_month.md`.{ml_structure_section}

Do not invent numbers not present in the BigQuery results, ML predictions, internal documents,
or App Store ranking.{freshness_note}

{semantic_metrics_md}

### Step A: Recent Daily KPIs (fct_daily_kpi_summary)
{kpi_json}

### Step A: High-Risk Open CS Tickets (mart_ai_player_churn_context)
{high_risk_json}

### Step B: Autonomous Drill-Down Result
{drilldown_section}

### Internal Knowledge Base & Operational Benchmarks
{knowledge_base_md}

{market_section}{ml_section}
""".strip()

    return call_with_optional_timeout(
        call_llm_with_meta,
        prompt,
        timeout_seconds=resolve_report_llm_timeout_seconds(),
        temperature=0.2,
    )


def format_platform_monitoring_section(
    freshness: dict[str, Any],
    anomalies: dict[str, Any],
) -> str:
    """Format data freshness and BigQuery 24h job anomaly checks as a Markdown section."""
    alerts = anomalies.get("alerts") or []
    metrics = anomalies.get("metrics") or {}
    lines = [
        "## プラットフォーム監視・異常検知レポート（Platform Security & Cost Monitoring）",
        "",
        f"- **Data Freshness Gate (`fct_daily_kpi_summary`)**: "
        f"`{freshness.get('status', 'UNKNOWN')}` — {freshness.get('summary', '')}",
        f"- **BigQuery 24h Anomaly Status (`{anomalies.get('scope', 'unknown')}`)**: "
        f"`{anomalies.get('status', 'UNKNOWN')}` — {anomalies.get('summary', '')}",
    ]
    if metrics:
        total_mb = float(metrics.get("total_bytes_billed_24h", 0)) / (1024 * 1024)
        max_mb = float(metrics.get("max_single_job_bytes_billed", 0)) / (1024 * 1024)
        lines.append(
            f"- **24h Telemetry**: Jobs=`{metrics.get('total_jobs_24h', 0)}` | "
            f"Total Billed=`{total_mb:.2f} MB` | Max Single Job=`{max_mb:.2f} MB` | "
            f"Peak Hourly Jobs=`{metrics.get('max_hourly_jobs', 0)}` | "
            f"Suspicious DML/DDL=`{metrics.get('suspicious_job_count', 0)}`"
        )
    if alerts:
        lines.append("- **Detected Alerts**:")
        for alert in alerts:
            lines.append(f"  - {alert}")
    else:
        lines.append(
            "- **Detected Alerts**: None (All BigQuery security & cost guardrails passed)."
        )
    return "\n".join(lines)


def build_critical_freshness_report(
    report_date_jst: str,
    generated_at_jst: str,
    freshness: dict[str, Any],
    anomalies: dict[str, Any],
    game_id: str | None = None,
    display_name: str | None = None,
) -> str:
    """Build a deterministic outage alert report when data freshness gate returns CRITICAL."""
    resolved_name = (
        display_name.strip()
        if isinstance(display_name, str) and display_name.strip()
        else _tenant_config.load_tenant_config(game_id=game_id).display_name
    )
    monitoring_section = format_platform_monitoring_section(freshness, anomalies)
    return f"""# [CRITICAL ALERT] {resolved_name} データパイプライン異常検知日報 ({report_date_jst})

> **[CRITICAL] 前置データ鮮度ゲートで異常（`CRITICAL`）を検知したため、
> ハルシネーション防止のため LLM による運営分析を自動スキップしました。**
>
> - **検知時刻**: {generated_at_jst}
> - **異常詳細**:
>   {freshness.get("summary", "No data available in fct_daily_kpi_summary.")}

## 推奨一次対応（Data Engineering / SRE）
1. BigQuery データセット `analytics_marts.fct_daily_kpi_summary` のデータ件数・
   最終更新日時を確認してください。
2. dbt ELT パイプライン（`dbt seed` / `dbt run` / `dbt test`）および上流 GCS 取り込みジョブの
   実行ログを確認してください。
3. データ復旧・品質テスト合格後、手動（`workflow_dispatch`）または再実行にて
   本巡検エージェントを起動してください。

{monitoring_section}
""".strip()


def save_report(
    report_date_jst: str,
    generated_at_jst: str,
    report_result: LLMResult,
    output_dir: Path | None = None,
    freshness: dict[str, Any] | None = None,
    anomalies: dict[str, Any] | None = None,
) -> Path:
    """Persist the generated daily report as UTF-8 Markdown under reports/."""
    target_dir = output_dir or REPORTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / f"daily_report_{report_date_jst}.md"

    fallback_note = " (Fallback to DeepSeek)" if report_result.used_fallback else ""
    header = (
        f"<!-- Generated at {generated_at_jst} | "
        f"Model: {report_result.provider}/{report_result.model}{fallback_note} -->\n\n"
    )

    top_alert = ""
    if anomalies and anomalies.get("status") == "CRITICAL":
        alert_lines = "\n".join(f"> - {item}" for item in (anomalies.get("alerts") or []))
        top_alert = (
            "> **[CRITICAL SECURITY / COST ALERT]** "
            "過去24時間の BigQuery 監視で重大な異常を検知しました。\n"
            f"{alert_lines}\n\n"
        )

    body = report_result.text.strip()
    if freshness is not None and anomalies is not None and report_result.provider != "guardrail":
        monitoring_section = format_platform_monitoring_section(freshness, anomalies)
        body = f"{body}\n\n{monitoring_section}"

    report_path.write_text(
        f"{header}{top_alert}{body}\n",
        encoding="utf-8",
    )
    return report_path


def extract_kb_insight(
    kpi_data: str,
    drilldown_data: str,
    daily_report: str,
    market_data: str = "",
    has_market_baseline: bool = False,
    game_id: str | None = None,
) -> dict[str, Any]:
    """Ask LLM whether today's data reveals a verifiable, reusable LiveOps insight."""
    tenant_cfg = _tenant_config.load_tenant_config(game_id=game_id)
    masked_kpi, _ = mask_pii_data(kpi_data)
    masked_drilldown, _ = mask_pii_data(drilldown_data)
    masked_market, _ = mask_pii_data(market_data)
    masked_report, _ = mask_pii_data(daily_report)

    prompt = f"""You are a rigorous Knowledge Governance Analyst for
{tenant_cfg.display_name} ({tenant_cfg.game_id}) LiveOps.
Review today's BigQuery KPI data, autonomous drill-down output, external JP App Store market
ranking data, and generated daily report to determine if a genuinely new, reusable business
pattern, anomaly postmortem, or market trend should be proposed for the internal knowledge base
(`auto_insights_log.md`).

### Strict Anti-Hallucination Rules
1. Output ONLY a single raw JSON object with this exact schema:
{{
  "should_update_kb": true,
  "confidence": 0.85,
  "title": "Concise anomaly, KPI, VIP, or market trend title",
  "category": "anomaly_postmortem | kpi_pattern | vip_risk | market_trend",
  "evidence_metrics": "Exact verifiable BigQuery metrics cited from the input",
  "insight_markdown": "Concise, objective 2-4 sentence conclusion and future operational guidance"
}}
2. `insight_markdown` MUST NOT reference ANY field name, metric value, or timestamp that does not
   explicitly appear in `evidence_metrics`.
3. Internal KPI / VIP sample-size gate: if internal DAU in `fct_daily_kpi_summary` is `< 10`
   (small demo sample) and no major internal incident exists, do NOT propose an internal
   `anomaly_postmortem` / `kpi_pattern` / `vip_risk` KB update (`"should_update_kb": false`).
4. External `market_trend` insights: real Apple JP App Store ranking shifts (e.g., multiple core
   RPG competitors surging `rank_delta >= 3`, or a new title parachuting into Top 5 increasing
   UA competition) are NOT restricted by internal DAU sample size — ONLY propose `market_trend`
   when `has_market_baseline` is `true` (`{str(has_market_baseline).lower()}`).
   If `has_market_baseline` is `false`, NEVER propose `market_trend`.
5. If today's metrics and market ranking are steady/unremarkable, or freshness is CRITICAL,
   return `"should_update_kb": false` (`confidence: 0.0`).
   NEVER force or fabricate an update.
6. NEVER include any PII (emails, phone numbers, IPs, usernames).
   Reference `user_id` only if needed.
7. **Output Language & Japanese Mobile Gaming Community Terminology (Japanese ONLY)**:
   Write `"title"` and `"insight_markdown"` strictly in natural, polished business Japanese
   using authentic Japanese mobile gaming (ソシャゲ / モバイルゲーム運営) expressions such as
   「虚無期間」「イベントの谷間（凪期間）」「ガチャ更新の端境期」「課金モチベーション / 課金控え」
   「高難度ステージでの詰まり」「離脱防止施策 / リテンション対策」「スタミナ消費先・周回目標」.
   Strictly NEVER use Chinese phrases or literal kanji calques
   (such as 「長草期」「长草期」「氪金」「劝退」「白嫖」「欧皇」).

### BigQuery Baseline KPIs & CS Data
{masked_kpi}

### Autonomous Drill-Down Data
{masked_drilldown}

### External JP App Store Market Data (has_market_baseline={str(has_market_baseline).lower()})
{masked_market or "No market history available."}

### Generated Daily Report
{masked_report}
""".strip()

    try:
        raw_response = call_with_optional_timeout(
            call_llm,
            prompt,
            timeout_seconds=TRIAGE_LLM_TIMEOUT_SECONDS,
            temperature=0.1,
        )
        parsed = parse_drilldown_decision(raw_response)
        return parsed
    except Exception as exc:
        print(
            f"[Step D Warning] KB insight extraction skipped safely: {exc}",
            file=sys.stderr,
        )
        return {
            "should_update_kb": False,
            "confidence": 0.0,
            "title": "",
            "category": "",
            "evidence_metrics": "",
            "insight_markdown": "",
        }


def propose_kb_update(
    insight: dict[str, Any],
    report_date_jst: str,
    log_path: Path | None = None,
    pr_body_path: Path | None = None,
    has_market_baseline: bool = True,
    game_id: str | None = None,
    project_root: Path | None = None,
) -> bool:
    """Apply deterministic anti-pollution gates and stage a PR proposal for auto_insights_log.md."""
    if insight.get("should_update_kb") is not True:
        print("[Step D] No new KB insight warranted today (should_update_kb is false).")
        return False

    try:
        confidence = float(insight.get("confidence", 0.0))
    except (TypeError, ValueError):
        print("[Step D] Invalid confidence score; skipping KB update.")
        return False

    if confidence < KB_CONFIDENCE_THRESHOLD:
        print(
            f"[Step D] Confidence {confidence:.2f} < {KB_CONFIDENCE_THRESHOLD:.2f}; "
            "skipping KB update."
        )
        return False

    category = str(insight.get("category", "")).strip()
    if category not in VALID_KB_CATEGORIES:
        print(f"[Step D] Invalid category '{category}'; skipping KB update.")
        return False

    if category == "market_trend" and not has_market_baseline:
        print(
            "[Step D] Market baseline unavailable (cold-start or ingest failure); "
            "blocking market_trend KB update."
        )
        return False

    raw_title = str(insight.get("title", "")).strip() or "Daily LiveOps Insight"
    raw_evidence = str(insight.get("evidence_metrics", "")).strip()
    raw_insight = str(insight.get("insight_markdown", "")).strip()
    if not raw_evidence or not raw_insight:
        print("[Step D] Missing evidence_metrics or insight_markdown; skipping KB update.")
        return False

    title, title_masked = mask_pii_data(raw_title)
    evidence_metrics, ev_masked = mask_pii_data(raw_evidence)
    insight_markdown, ins_masked = mask_pii_data(raw_insight)
    total_masked = title_masked + ev_masked + ins_masked
    if total_masked > 0:
        print(f"[Security] Masked {total_masked} PII items before writing KB insight.")

    tenant_cfg = _tenant_config.load_tenant_config(
        game_id=game_id,
        project_root=project_root,
    )
    if log_path is not None:
        target_log = log_path
    elif (
        game_id is None
        and project_root is None
        and AUTO_INSIGHTS_LOG_PATH != _DEFAULT_AUTO_INSIGHTS_LOG_PATH
    ):
        target_log = AUTO_INSIGHTS_LOG_PATH
    else:
        target_log = tenant_cfg.auto_insights_log_path
    target_pr_body = pr_body_path or KB_PR_BODY_PATH
    log_relpath = tenant_cfg.auto_insights_log_relpath

    target_log.parent.mkdir(parents=True, exist_ok=True)
    existing_content = target_log.read_text(encoding="utf-8") if target_log.is_file() else ""

    date_anchor = f"## [{report_date_jst}]"
    if date_anchor in existing_content:
        print(
            f"[Step D] Entry for {report_date_jst} already exists in {target_log.name}; "
            "skipping duplicate append."
        )
        return False

    entry_block = (
        f"\n{date_anchor} {title}\n"
        f"- **Category**: `{category}`\n"
        f"- **Confidence**: `{confidence:.2f}`\n"
        f"- **Evidence Metrics**: {evidence_metrics}\n\n"
        f"{insight_markdown}\n"
    )
    prefix = "" if (not existing_content or existing_content.endswith("\n")) else "\n"
    target_log.write_text(
        f"{existing_content}{prefix}{entry_block.lstrip(chr(10))}",
        encoding="utf-8",
    )

    target_pr_body.parent.mkdir(parents=True, exist_ok=True)
    pr_body_content = f"""## 🤖 LiveOps Agent 知识库自动更新提案 ({report_date_jst})

> 本 PR 由 `ai_demo/daily_report_agent.py` 自动生成，
> 仅追加更新 [auto_insights_log.md]({log_relpath})，
> 需要人工审核确认后方可合并（Human-in-the-Loop）。

### 1. 洞察元数据
- **标题**: {title}
- **分类 (`category`)**: `{category}`
- **置信度 (`confidence`)**: `{confidence:.2f}`（准入门槛 `>= {KB_CONFIDENCE_THRESHOLD:.2f}`）

### 2. BigQuery 可核验数据证据 (`evidence_metrics`)
> {evidence_metrics}

### 3. 拟沉淀知识库正文 (`insight_markdown`)
{insight_markdown}

### 4. 人工审核 Checklist (Human-in-the-Loop)
- [ ] 已对照当日日报与 BigQuery 原始指标核验 `evidence_metrics` 真实准确、无幻觉数字
- [ ] 已确认内容未包含任何 PII 个人敏感信息，且未与现有核心 SOP 冲突
- [ ] 已确认该规律具备长期复用价值，同意合入 `main`
""".strip()
    target_pr_body.write_text(f"{pr_body_content}\n", encoding="utf-8")

    print(f"[Step D] Appended KB insight to {target_log} and wrote PR body to {target_pr_body}.")
    return True


def _build_github_run_url() -> str:
    """Construct the GitHub Actions run URL from CI environment variables when available."""
    server_url = os.environ.get("GITHUB_SERVER_URL", "").strip().rstrip("/")
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip().strip("/")
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if server_url and repository and run_id:
        return f"{server_url}/{repository}/actions/runs/{run_id}"
    return ""


def _mask_and_truncate(text: str, max_len: int) -> str:
    """Mask PII before truncating so boundary-crossing PII tokens cannot escape."""
    cleaned = str(text or "").strip()
    if not cleaned or max_len <= 0:
        return ""
    masked, _ = mask_pii_data(cleaned)
    if len(masked) <= max_len:
        return masked
    if max_len <= 3:
        return masked[:max_len]
    return masked[: max_len - 3].rstrip() + "..."


def build_daily_alert_summary(
    game_id: str,
    display_name: str,
    report_date_jst: str,
    freshness: dict[str, Any] | None,
    anomalies: dict[str, Any] | None,
    report_text: str,
    kpi_rows: list[dict[str, Any]] | None = None,
    high_risk_rows: list[dict[str, Any]] | None = None,
    drilldown: DrilldownResult | None = None,
    kb_proposed: bool | None = None,
    report_url: str | None = None,
) -> _notifier.AlertSummary:
    """Build a normalized AlertSummary from daily inspection outputs and gate checks."""
    severity = _notifier.derive_alert_severity(freshness, anomalies)
    freshness_status = str((freshness or {}).get("status") or "UNKNOWN").strip().upper()
    anomaly_status = str((anomalies or {}).get("status") or "UNKNOWN").strip().upper()

    headline = _notifier.extract_report_headline(report_text)
    if not headline:
        fallback_summary = str(
            (freshness or {}).get("summary") or (anomalies or {}).get("summary") or ""
        )
        headline = _notifier.extract_report_headline(fallback_summary)

    highlights: list[str] = []
    freshness_summary = str((freshness or {}).get("summary") or "").strip()
    if freshness_summary and freshness_status != "OK":
        highlights.append(
            f"Freshness ({freshness_status}): {_mask_and_truncate(freshness_summary, 180)}"
        )

    for alert in ((anomalies or {}).get("alerts") or [])[:2]:
        alert_str = str(alert).strip()
        if alert_str:
            highlights.append(f"BQ Anomaly: {_mask_and_truncate(alert_str, 180)}")

    if kpi_rows:
        latest = kpi_rows[0]
        date_label = str(latest.get("metric_date_jst") or report_date_jst)
        kpi_parts: list[str] = []
        if latest.get("dau") is not None:
            kpi_parts.append(f"DAU={latest['dau']}")
        if latest.get("total_revenue_jpy") is not None:
            kpi_parts.append(f"Revenue={latest['total_revenue_jpy']} JPY")
        if latest.get("paying_users") is not None:
            kpi_parts.append(f"PayingUsers={latest['paying_users']}")
        if kpi_parts:
            highlights.append(f"Latest KPI ({date_label}): {', '.join(kpi_parts)}")

    if high_risk_rows:
        highlights.append(f"High-risk open CS tickets: {len(high_risk_rows)}")

    if drilldown is not None and drilldown.needs_drilldown:
        highlights.append(
            f"Drill-down (executed={drilldown.executed}): "
            f"{_mask_and_truncate(drilldown.reason, 160)}"
        )

    if kb_proposed is True:
        highlights.append("HITL KB update proposal staged for review.")

    resolved_report_url = _build_github_run_url() if report_url is None else report_url.strip()
    return _notifier.AlertSummary(
        game_id=game_id,
        display_name=display_name,
        report_date_jst=report_date_jst,
        severity=severity,
        freshness_status=freshness_status,
        anomaly_status=anomaly_status,
        headline=headline,
        highlights=tuple(highlights[:5]),
        report_url=resolved_report_url,
    )


def notify_daily_report(
    game_id: str,
    display_name: str,
    report_date_jst: str,
    freshness: dict[str, Any] | None,
    anomalies: dict[str, Any] | None,
    report_text: str,
    kpi_rows: list[dict[str, Any]] | None = None,
    high_risk_rows: list[dict[str, Any]] | None = None,
    drilldown: DrilldownResult | None = None,
    kb_proposed: bool | None = None,
    report_url: str | None = None,
    webhook_url: str | None = None,
    channel: str | None = None,
    timeout_seconds: float = 10.0,
) -> _notifier.NotificationResult:
    """Step E: Summarize and dispatch a non-blocking LiveOps notification."""
    raw_channel = channel if channel is not None else os.environ.get("ALERT_CHANNEL", "")
    resolved_channel = raw_channel.strip().lower() or "slack"
    raw_url = webhook_url if webhook_url is not None else os.environ.get("ALERT_WEBHOOK_URL", "")
    try:
        summary = build_daily_alert_summary(
            game_id=game_id,
            display_name=display_name,
            report_date_jst=report_date_jst,
            freshness=freshness,
            anomalies=anomalies,
            report_text=report_text,
            kpi_rows=kpi_rows,
            high_risk_rows=high_risk_rows,
            drilldown=drilldown,
            kb_proposed=kb_proposed,
            report_url=report_url,
        )
        result = _notifier.send_liveops_alert(
            summary,
            webhook_url=webhook_url,
            channel=channel,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        safe_err = _notifier._redact_secret_url(str(exc), raw_url.strip())
        print(
            f"[Step E Warning] Notification dispatch raised unexpected error: {safe_err}",
            file=sys.stderr,
        )
        return _notifier.NotificationResult(
            sent=False,
            skipped=False,
            channel=resolved_channel,
            reason="unexpected_notification_error",
        )

    if result.sent:
        print(
            f"[Step E] Sent LiveOps alert via {result.channel} "
            f"(status={result.status_code}, severity={summary.severity}, "
            f"masked_pii={result.masked_pii_count})."
        )
    elif result.skipped:
        print(f"[Step E] Alert notification skipped ({result.reason}).")
    else:
        print(
            f"[Step E Warning] Alert notification failed "
            f"(channel={result.channel}, status={result.status_code}, reason={result.reason}).",
            file=sys.stderr,
        )
    return result


def main() -> None:
    """Run the guarded 3-step autonomous daily LiveOps inspection and save the report."""
    try:
        provider = _get_llm_provider()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    project_id = _require_env("GCP_PROJECT_ID")
    if provider == "gemini":
        _require_env("GEMINI_API_KEY")
        primary_model = _get_gemini_model()
    else:
        _require_env("DEEPSEEK_API_KEY")
        primary_model = DEEPSEEK_MODEL

    tenant_cfg = _tenant_config.load_tenant_config()
    bq_location = os.environ.get("BQ_LOCATION", DEFAULT_BQ_LOCATION).strip() or DEFAULT_BQ_LOCATION
    now_jst = datetime.datetime.now(JST)
    report_date_jst = now_jst.strftime("%Y-%m-%d")
    generated_at_jst = now_jst.strftime("%Y-%m-%d %H:%M JST")

    print("=" * 64)
    print(
        f"{tenant_cfg.display_name} ({tenant_cfg.game_id}) - "
        f"Daily LiveOps Inspection Agent ({report_date_jst})"
    )
    print(
        f"Project: {project_id} | Dataset: {ALLOWED_DATASET} | "
        f"Primary LLM: {provider} ({primary_model}) | "
        f"Max Billed: {MAX_BYTES_BILLED // (1024 * 1024)} MB"
    )
    print("=" * 64)

    bq_client = bigquery.Client(project=project_id, location=bq_location)

    print("[Pre-Check] Checking data freshness gate and 24h BigQuery anomalies...")
    freshness_params = inspect.signature(check_data_freshness).parameters
    freshness_kwargs: dict[str, Any] = {"dataset": ALLOWED_DATASET}
    if "dau_drop_pct" in freshness_params:
        freshness_kwargs["dau_drop_pct"] = tenant_cfg.alert_thresholds.get("dau_drop_pct")
    if "game_id" in freshness_params:
        freshness_kwargs["game_id"] = tenant_cfg.game_id
    freshness = check_data_freshness(bq_client, project_id, **freshness_kwargs)
    anomalies = check_bigquery_anomalies(bq_client, project_id, region=bq_location)
    print(f"[Pre-Check] Freshness: {freshness['status']} | {freshness['summary']}")
    print(f"[Pre-Check] Anomalies: {anomalies['status']} | {anomalies['summary']}")

    if freshness["status"] == "CRITICAL":
        alert_markdown = build_critical_freshness_report(
            report_date_jst=report_date_jst,
            generated_at_jst=generated_at_jst,
            freshness=freshness,
            anomalies=anomalies,
            game_id=tenant_cfg.game_id,
            display_name=tenant_cfg.display_name,
        )
        gate_result = LLMResult(
            text=alert_markdown,
            provider="guardrail",
            model="data-freshness-gate",
            used_fallback=False,
        )
        report_path = save_report(
            report_date_jst=report_date_jst,
            generated_at_jst=generated_at_jst,
            report_result=gate_result,
            freshness=freshness,
            anomalies=anomalies,
        )
        print(
            f"\n[CRITICAL Gate] Skipped LLM analysis due to empty/unavailable data. "
            f"Saved alert report to {report_path}"
        )
        print("\n[Step E] Sending CRITICAL data freshness alert notification...")
        notify_daily_report(
            game_id=tenant_cfg.game_id,
            display_name=tenant_cfg.display_name,
            report_date_jst=report_date_jst,
            freshness=freshness,
            anomalies=anomalies,
            report_text=alert_markdown,
        )
        return

    schema_yml = load_dbt_metadata()

    print(
        "[Step A] Pulling recent KPIs, High-risk CS tickets, "
        "JP App Store market mart, and ML predictions..."
    )
    kpi_rows, high_risk_rows, step_a_billed = fetch_baseline_data(bq_client, project_id)
    market_ingest_status = os.environ.get("MARKET_INGEST_STATUS", "").strip().lower()
    market_context = fetch_latest_market_ranking(
        bq_client,
        project_id,
        market_ingest_status=market_ingest_status,
    )
    ml_context = fetch_ml_predictions(bq_client, project_id)
    step_a_total_billed = (
        step_a_billed
        + int(market_context.get("bytes_billed", 0))
        + int(ml_context.get("bytes_billed", 0))
    )
    print(
        f"[Step A] KPI rows: {len(kpi_rows)} | High-risk CS rows: {len(high_risk_rows)} | "
        f"Market source: {market_context['source']} "
        f"(baseline={market_context['has_prev_day_baseline']}) | "
        f"ML available: {ml_context['available']} "
        f"(forecast={len(ml_context['kpi_forecast'])}, "
        f"anomalies={len(ml_context['kpi_anomalies'])}, "
        f"churn={len(ml_context['high_risk_churn_players'])}) | "
        f"Bytes billed: {step_a_total_billed:,}"
    )

    print("[Step B] Evaluating anomaly drill-down need...")
    drilldown = run_autonomous_drilldown(
        bq_client=bq_client,
        project_id=project_id,
        schema_yml=schema_yml,
        kpi_rows=kpi_rows,
        high_risk_rows=high_risk_rows,
    )
    print(
        f"[Step B] needs_drilldown={drilldown.needs_drilldown} | "
        f"executed={drilldown.executed} | reason={drilldown.reason}"
    )
    if drilldown.skip_note:
        print(f"[Step B] Note: {drilldown.skip_note}")

    print("[Step C] Synthesizing daily LiveOps report...")
    report_result = generate_daily_report(
        report_date_jst=report_date_jst,
        generated_at_jst=generated_at_jst,
        kpi_rows=kpi_rows,
        high_risk_rows=high_risk_rows,
        drilldown=drilldown,
        freshness=freshness,
        market_context=market_context,
        ml_context=ml_context,
    )
    report_path = save_report(
        report_date_jst=report_date_jst,
        generated_at_jst=generated_at_jst,
        report_result=report_result,
        freshness=freshness,
        anomalies=anomalies,
    )

    print(
        f"\n[Done] Saved report to {report_path} "
        f"(Responding model: {report_result.provider}/{report_result.model}, "
        f"fallback={report_result.used_fallback})"
    )
    print("-" * 64)
    preview_lines = report_result.text.splitlines()[:15]
    print("\n".join(preview_lines))
    if len(report_result.text.splitlines()) > 15:
        print("... (truncated; see full Markdown report file)")

    print("\n[Step D] Evaluating whether to propose a Human-in-the-Loop KB update...")
    baseline_payload = json.dumps(
        {"kpi_rows": kpi_rows, "high_risk_cs_rows": high_risk_rows},
        ensure_ascii=False,
        indent=2,
    )
    drilldown_payload = json.dumps(
        {
            "needs_drilldown": drilldown.needs_drilldown,
            "reason": drilldown.reason,
            "executed": drilldown.executed,
            "sql": drilldown.sql,
            "rows": list(drilldown.rows),
        },
        ensure_ascii=False,
        indent=2,
    )
    market_payload = json.dumps(
        {
            "source": market_context.get("source"),
            "has_prev_day_baseline": market_context.get("has_prev_day_baseline"),
            "latest_ranking_date_jst": market_context.get("latest_ranking_date_jst"),
            "top10": market_context.get("top10", []),
            "new_entries": market_context.get("new_entries", []),
            "big_movers": market_context.get("big_movers", []),
            "top5_movers": market_context.get("top5_movers", []),
        },
        ensure_ascii=False,
        indent=2,
    )
    has_market_baseline = bool(market_context.get("has_prev_day_baseline", False))
    insight = extract_kb_insight(
        kpi_data=baseline_payload,
        drilldown_data=drilldown_payload,
        daily_report=report_result.text,
        market_data=market_payload,
        has_market_baseline=has_market_baseline,
    )
    kb_proposed = propose_kb_update(
        insight=insight,
        report_date_jst=report_date_jst,
        has_market_baseline=has_market_baseline,
    )

    print("\n[Step E] Sending daily LiveOps alert notification...")
    notify_daily_report(
        game_id=tenant_cfg.game_id,
        display_name=tenant_cfg.display_name,
        report_date_jst=report_date_jst,
        freshness=freshness,
        anomalies=anomalies,
        report_text=report_result.text,
        kpi_rows=kpi_rows,
        high_risk_rows=high_risk_rows,
        drilldown=drilldown,
        kb_proposed=kb_proposed,
    )


if __name__ == "__main__":
    main()
