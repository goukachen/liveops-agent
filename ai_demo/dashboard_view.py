"""Streamlit LiveOps business dashboard view with ECharts and flat SaaS cards."""

from __future__ import annotations

import inspect
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from google.cloud import bigquery

_MODULE_DIR = Path(__file__).resolve().parent
if str(_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_MODULE_DIR))

try:
    from ai_demo import background_jobs as _background_jobs
    from ai_demo import bqml_self_service as _bqml_self_service
    from ai_demo import dashboard_data as _dashboard_data
    from ai_demo import tenant_config as _tenant_config
    from ai_demo.memory_store import DEFAULT_ACTOR_ID
    from ai_demo.tenant_registry_store import validate_gcp_project_id
    from ai_demo.text_to_sql_demo import DEFAULT_BQ_LOCATION
except ImportError:
    import background_jobs as _background_jobs
    import bqml_self_service as _bqml_self_service
    import dashboard_data as _dashboard_data
    import tenant_config as _tenant_config
    from memory_store import DEFAULT_ACTOR_ID
    from tenant_registry_store import validate_gcp_project_id
    from text_to_sql_demo import DEFAULT_BQ_LOCATION

DAYS_OPTION_LABELS: dict[int, str] = {
    7: "7日間",
    14: "14日間",
    30: "30日間",
}
RIGHT_CHART_MODES: tuple[str, ...] = ("ステージ失敗率", "離脱リスク構成")
CHART_HEIGHT = 300
TABLE_HEIGHT = 330

_CURRENCY_SYMBOLS: dict[str, str] = {
    "JPY": "¥",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "TWD": "NT$",
    "KRW": "₩",
}


class _DashboardLoadDeferred(Exception):
    """Internal signal to bypass cache persistence for transient unavailable states."""

    def __init__(self, bundle: _dashboard_data.DashboardBundle) -> None:
        super().__init__(bundle.status_message)
        self.bundle = bundle


@dataclass(frozen=True)
class KpiCardMetric:
    """Computed KPI summary card payload with sparkline series."""

    label: str
    value: str
    delta: int | str | None
    delta_description: str
    delta_color: str
    icon: str
    chart_data: list[float] | None
    chart_type: str
    help_text: str


def _call_load_dashboard_bundle(
    *,
    project_id: str,
    bq_location: str,
    game_id: str,
    days: int,
    enable_bqml: bool,
    client_factory: Callable[[str, str], bigquery.Client] | None = None,
) -> _dashboard_data.DashboardBundle:
    """Invoke load_dashboard_bundle while staying compatible with legacy monkeypatches."""
    kwargs: dict[str, Any] = {
        "project_id": project_id,
        "bq_location": bq_location,
        "game_id": game_id,
        "days": days,
    }
    if client_factory is not None:
        kwargs["client_factory"] = client_factory
    try:
        params = inspect.signature(_dashboard_data.load_dashboard_bundle).parameters
        accepts_bqml = "enable_bqml" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_bqml = False
    if accepts_bqml:
        kwargs["enable_bqml"] = bool(enable_bqml)
    return _dashboard_data.load_dashboard_bundle(**kwargs)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_dashboard_bundle_cached(
    project_id: str,
    bq_location: str,
    game_id: str,
    days: int,
    enable_bqml: bool = True,
) -> _dashboard_data.DashboardBundle:
    """Fetch and cache read-only dashboard data per tenant, lookback, and BQML toggle."""
    bundle = _call_load_dashboard_bundle(
        project_id=project_id,
        bq_location=bq_location,
        game_id=game_id,
        days=days,
        enable_bqml=bool(enable_bqml),
        client_factory=lambda proj, loc: bigquery.Client(project=proj, location=loc),
    )
    if bundle.status == "unavailable":
        raise _DashboardLoadDeferred(bundle)
    return bundle


def load_dashboard_bundle_with_cache(
    project_id: str,
    bq_location: str,
    game_id: str,
    days: int,
    enable_bqml: bool = True,
) -> _dashboard_data.DashboardBundle:
    """Load cached dashboard bundle when available, avoiding caching transient failures."""
    if not str(project_id or "").strip():
        return _call_load_dashboard_bundle(
            project_id="",
            bq_location=bq_location,
            game_id=game_id,
            days=days,
            enable_bqml=bool(enable_bqml),
        )
    try:
        return fetch_dashboard_bundle_cached(
            project_id=project_id.strip(),
            bq_location=bq_location.strip() or DEFAULT_BQ_LOCATION,
            game_id=game_id.strip().lower(),
            days=int(days),
            enable_bqml=bool(enable_bqml),
        )
    except _DashboardLoadDeferred as exc:
        return exc.bundle


def clear_dashboard_cache() -> None:
    """Clear the cached BigQuery dashboard payload."""
    fetch_dashboard_bundle_cached.clear()


def format_currency_value(amount: float | int | None, base_currency: str) -> str:
    """Format a monetary figure with the tenant base_currency prefix."""
    if amount is None or pd.isna(amount):
        return "—"
    symbol = _CURRENCY_SYMBOLS.get(base_currency.upper(), f"{base_currency.upper()} ")
    rounded = round(float(amount))
    return f"{symbol}{rounded:,}"


def _format_pct_delta(latest: float | None, previous: float | None) -> int | str | None:
    """Return a clean percentage delta or integer 0 when flat."""
    if latest is None or previous is None or pd.isna(latest) or pd.isna(previous):
        return None
    if previous == 0:
        return 0 if latest == 0 else None
    ratio = (float(latest) - float(previous)) / abs(float(previous))
    if abs(ratio) < 0.0005:
        return 0
    return f"{ratio:+.1%}"


def compute_kpi_card_metrics(
    bundle: _dashboard_data.DashboardBundle,
    base_currency: str = "JPY",
) -> list[KpiCardMetric]:
    """Compute the 4 top-row KPI cards with sparklines and previous-day deltas."""
    kpi_df = bundle.kpi_daily_df.copy()
    if not kpi_df.empty:
        kpi_df = kpi_df.sort_values("metric_date_jst").reset_index(drop=True)
        for col in ("dau", "total_revenue_jpy", "arppu_jpy", "total_cs_ticket_count"):
            kpi_df[col] = pd.to_numeric(kpi_df[col], errors="coerce")

    latest_dau: float | None = None
    prev_dau: float | None = None
    latest_rev: float | None = None
    prev_rev: float | None = None
    latest_arppu: float | None = None
    prev_arppu: float | None = None
    dau_series: list[float] | None = None
    rev_series: list[float] | None = None
    arppu_series: list[float] | None = None
    cs_series: list[float] | None = None

    if not kpi_df.empty:
        dau_vals = kpi_df["dau"].dropna()
        if not dau_vals.empty:
            latest_dau = float(dau_vals.iloc[-1])
            prev_dau = float(dau_vals.iloc[-2]) if len(dau_vals) >= 2 else None
            dau_series = [float(v) for v in dau_vals.tolist()]

        rev_vals = kpi_df["total_revenue_jpy"].dropna()
        if not rev_vals.empty:
            latest_rev = float(rev_vals.iloc[-1])
            prev_rev = float(rev_vals.iloc[-2]) if len(rev_vals) >= 2 else None
            rev_series = [float(v) for v in rev_vals.tolist()]

        arppu_vals = kpi_df["arppu_jpy"].dropna()
        if not arppu_vals.empty:
            latest_arppu = float(arppu_vals.iloc[-1])
            prev_arppu = float(arppu_vals.iloc[-2]) if len(arppu_vals) >= 2 else None
            arppu_series = [float(v) for v in arppu_vals.tolist()]

        cs_vals = kpi_df["total_cs_ticket_count"].dropna()
        if not cs_vals.empty:
            cs_series = [float(v) for v in cs_vals.tolist()]

    churn_df = bundle.churn_distribution_df
    high_risk_count = 0
    total_players = 0
    if not churn_df.empty:
        counts = pd.to_numeric(churn_df["player_count"], errors="coerce").fillna(0)
        total_players = int(counts.sum())
        high_mask = churn_df["churn_risk_level"].astype(str) == "High"
        high_risk_count = int(counts[high_mask].sum())

    if total_players > 0:
        high_share = high_risk_count / total_players
        high_delta: int | str | None = 0 if high_risk_count == 0 else f"{high_share:.1%}"
        high_desc = "全プレイヤー比率"
    else:
        high_delta = 0 if not churn_df.empty else None
        high_desc = "未集計"

    return [
        KpiCardMetric(
            label="DAU",
            value=f"{round(latest_dau):,}" if latest_dau is not None else "—",
            delta=_format_pct_delta(latest_dau, prev_dau),
            delta_description="前日比",
            delta_color="normal",
            icon=":material/group:",
            chart_data=dau_series,
            chart_type="area",
            help_text="日次アクティブユーザー数（非テストプレイヤー）",
        ),
        KpiCardMetric(
            label=f"日次売上 ({base_currency})",
            value=format_currency_value(latest_rev, base_currency),
            delta=_format_pct_delta(latest_rev, prev_rev),
            delta_description="前日比",
            delta_color="normal",
            icon=":material/payments:",
            chart_data=rev_series,
            chart_type="bar",
            help_text=f"日次総売上（{base_currency} 換算）",
        ),
        KpiCardMetric(
            label=f"ARPPU ({base_currency})",
            value=format_currency_value(latest_arppu, base_currency),
            delta=_format_pct_delta(latest_arppu, prev_arppu),
            delta_description="前日比",
            delta_color="normal",
            icon=":material/paid:",
            chart_data=arppu_series,
            chart_type="line",
            help_text=f"課金ユーザー1人あたり平均売上（{base_currency}）",
        ),
        KpiCardMetric(
            label="高リスク離脱プレイヤー",
            value=f"{high_risk_count:,}" if not churn_df.empty else "—",
            delta=high_delta,
            delta_description=high_desc,
            delta_color="inverse",
            icon=":material/person_alert:",
            chart_data=cs_series,
            chart_type="bar",
            help_text="未解決CSやステージ失敗により離脱リスクが高まっている人数",
        ),
    ]


def build_kpi_trend_echarts_option(
    kpi_daily_df: pd.DataFrame,
    kpi_forecast_df: pd.DataFrame,
    base_currency: str = "JPY",
) -> tuple[dict[str, Any], str]:
    """Build an ECharts dual-axis option for DAU & revenue trend with optional ML forecast."""
    actual = kpi_daily_df.copy()
    actual["date_label"] = pd.to_datetime(actual["metric_date_jst"]).dt.strftime("%m/%d")
    actual["dau_val"] = pd.to_numeric(actual["dau"], errors="coerce")
    actual["rev_val"] = pd.to_numeric(actual["total_revenue_jpy"], errors="coerce")
    actual = actual[["metric_date_jst", "date_label", "dau_val", "rev_val"]].sort_values(
        "metric_date_jst"
    )

    merged = actual.rename(columns={"dau_val": "DAU", "rev_val": f"売上 ({base_currency})"})
    rev_col = f"売上 ({base_currency})"
    forecast_start_label: str | None = None
    forecast_end_label: str | None = None

    has_forecast = False
    if not kpi_forecast_df.empty:
        fc = kpi_forecast_df[kpi_forecast_df["record_type"] == "forecast"].copy()
        if not fc.empty:
            fc["forecast_value"] = pd.to_numeric(fc["forecast_value"], errors="coerce")
            fc["date_label"] = pd.to_datetime(fc["metric_date_jst"]).dt.strftime("%m/%d")
            dau_fc = fc[fc["metric_name"] == "dau"][
                ["metric_date_jst", "date_label", "forecast_value"]
            ].rename(columns={"forecast_value": "DAU 予測"})
            rev_fc = fc[fc["metric_name"] == "total_revenue_jpy"][
                ["metric_date_jst", "date_label", "forecast_value"]
            ].rename(columns={"forecast_value": "売上予測"})
            fc_wide = pd.merge(
                dau_fc,
                rev_fc,
                on=["metric_date_jst", "date_label"],
                how="outer",
            )
            if not fc_wide.empty:
                has_forecast = True
                fc_wide = fc_wide.sort_values("metric_date_jst")
                forecast_start_label = str(fc_wide["date_label"].iloc[0])
                forecast_end_label = str(fc_wide["date_label"].iloc[-1])
                merged = pd.merge(
                    merged,
                    fc_wide,
                    on=["metric_date_jst", "date_label"],
                    how="outer",
                ).sort_values("metric_date_jst")

    source_cols = ["date_label", "DAU", rev_col]
    if has_forecast:
        for fc_col in ("DAU 予測", "売上予測"):
            if fc_col not in merged.columns:
                merged[fc_col] = None
            source_cols.append(fc_col)

    source_df = merged[source_cols].reset_index(drop=True)

    series: list[dict[str, Any]] = [
        {
            "name": "DAU",
            "type": "line",
            "yAxisIndex": 0,
            "smooth": 0.25,
            "showSymbol": len(source_df) <= 14,
            "lineStyle": {"width": 2.5},
            "areaStyle": {"opacity": 0.10},
            "encode": {"x": "date_label", "y": "DAU"},
        },
        {
            "name": rev_col,
            "type": "bar",
            "yAxisIndex": 1,
            "barMaxWidth": 22,
            "itemStyle": {"opacity": 0.80},
            "encode": {"x": "date_label", "y": rev_col},
        },
    ]

    if has_forecast:
        dau_fc_series: dict[str, Any] = {
            "name": "DAU 予測",
            "type": "line",
            "yAxisIndex": 0,
            "smooth": 0.25,
            "showSymbol": False,
            "lineStyle": {"width": 2, "type": "dashed"},
            "encode": {"x": "date_label", "y": "DAU 予測"},
        }
        if forecast_start_label and forecast_end_label:
            dau_fc_series["markArea"] = {
                "silent": True,
                "itemStyle": {"color": "rgba(100, 116, 139, 0.10)"},
                "label": {"position": "top", "fontSize": 11},
                "data": [
                    [
                        {"name": "予測区間", "xAxis": forecast_start_label},
                        {"xAxis": forecast_end_label},
                    ]
                ],
            }
        series.extend(
            [
                dau_fc_series,
                {
                    "name": "売上予測",
                    "type": "line",
                    "yAxisIndex": 1,
                    "smooth": 0.25,
                    "showSymbol": False,
                    "lineStyle": {"width": 2, "type": "dashed"},
                    "encode": {"x": "date_label", "y": "売上予測"},
                },
            ]
        )

    latest_dau = actual["dau_val"].dropna().iloc[-1] if actual["dau_val"].notna().any() else 0
    alt_text = (
        f"DAU と日次売上（{base_currency}）の日次推移。"
        f"直近日の DAU は {round(float(latest_dau)):,} 名。"
    )

    option: dict[str, Any] = {
        "dataset": {"source": source_df},
        "tooltip": {"trigger": "axis"},
        "legend": {"top": 0, "left": 0, "icon": "roundRect", "itemWidth": 10, "itemHeight": 10},
        "grid": {"left": 48, "right": 56, "top": 38, "bottom": 24},
        "xAxis": {"type": "category", "axisTick": {"show": False}},
        "yAxis": [
            {
                "type": "value",
                "name": "DAU",
                "axisLabel": {"formatter": "compact"},
            },
            {
                "type": "value",
                "name": base_currency,
                "axisLabel": {"formatter": "compact"},
                "splitLine": {"show": False},
            },
        ],
        "series": series,
    }
    return option, alt_text


def build_stage_fail_echarts_option(
    stage_metrics_df: pd.DataFrame,
    focus_stages: tuple[str, ...] = (),
) -> tuple[dict[str, Any], str]:
    """Build an ECharts horizontal bar chart for stage failure rates."""
    df = stage_metrics_df.copy()
    df["stage_fail_rate"] = pd.to_numeric(df["stage_fail_rate"], errors="coerce").fillna(0.0)
    df["attempt_count"] = pd.to_numeric(df["attempt_count"], errors="coerce").fillna(0)
    focus_set = set(focus_stages)
    df["is_focus"] = df["stage_id"].astype(str).isin(focus_set)
    df = df.sort_values(["is_focus", "stage_fail_rate"], ascending=[False, False]).head(10)
    df["stage_label"] = df.apply(
        lambda r: f"★ {r['stage_id']}" if r["is_focus"] else str(r["stage_id"]),
        axis=1,
    )
    # Reverse order so highest priority/failure rate appears at the top of the horizontal chart.
    source_df = (
        df[["stage_label", "stage_fail_rate", "attempt_count"]].iloc[::-1].reset_index(drop=True)
    )

    top_row = df.iloc[0]
    alt_text = (
        f"ステージ別の失敗率ランキング。"
        f"最高失敗率は {top_row['stage_id']} ({float(top_row['stage_fail_rate']):.1%})。"
    )

    option: dict[str, Any] = {
        "dataset": {"source": source_df},
        "tooltip": {"trigger": "axis", "valueFormatter": "percent"},
        "grid": {"left": 86, "right": 28, "top": 12, "bottom": 24},
        "xAxis": {
            "type": "value",
            "min": 0,
            "max": 1,
            "axisLabel": {"formatter": "percent"},
        },
        "yAxis": {
            "type": "category",
            "axisTick": {"show": False},
        },
        "series": [
            {
                "name": "ステージ失敗率",
                "type": "bar",
                "barMaxWidth": 20,
                "label": {"show": True, "position": "right", "formatter": "percent"},
                "encode": {
                    "x": "stage_fail_rate",
                    "y": "stage_label",
                    "tooltip": ["stage_fail_rate"],
                },
            }
        ],
    }
    return option, alt_text


def build_churn_mix_echarts_option(
    churn_distribution_df: pd.DataFrame,
) -> tuple[dict[str, Any], str]:
    """Build an ECharts donut chart summarizing player churn risk tier distribution."""
    df = churn_distribution_df.copy()
    df["player_count"] = pd.to_numeric(df["player_count"], errors="coerce").fillna(0).astype(int)
    tier_labels = {
        "High": "High (高リスク)",
        "Medium": "Medium (中リスク)",
        "Low": "Low (低リスク)",
    }
    df["risk_label"] = df["churn_risk_level"].astype(str).map(lambda v: tier_labels.get(v, v))
    source_df = df[["risk_label", "player_count"]].reset_index(drop=True)
    total_players = int(source_df["player_count"].sum())

    alt_text = f"プレイヤー離脱リスク構成（対象計 {total_players:,} 名）。"
    option: dict[str, Any] = {
        "dataset": {"source": source_df},
        "tooltip": {"trigger": "item", "formatter": "{b}: {@player_count}名 ({d}%)"},
        "legend": {"bottom": 0, "icon": "circle", "itemWidth": 8, "itemHeight": 8},
        "title": {
            "text": f"{total_players:,}",
            "subtext": "対象プレイヤー",
            "left": "center",
            "top": "36%",
            "textStyle": {"fontSize": 20, "fontWeight": 600},
        },
        "series": [
            {
                "name": "離脱リスク構成",
                "type": "pie",
                "radius": ["56%", "78%"],
                "center": ["50%", "44%"],
                "padAngle": 2,
                "label": {"show": False},
                "encode": {"itemName": "risk_label", "value": "player_count"},
            }
        ],
    }
    return option, alt_text


def _format_rank_delta(row: pd.Series) -> str:
    """Format App Store rank delta with explicit text indicators (never color-only)."""
    if not bool(row.get("has_prev_day_baseline")):
        return "—"
    if bool(row.get("is_new_entry")):
        return "NEW"
    delta = row.get("rank_delta")
    if delta is None or pd.isna(delta):
        return "—"
    val = int(delta)
    if val > 0:
        return f"▲ +{val}"
    if val < 0:
        return f"▼ {val}"
    return "±0"


def _render_card_header(
    title: str,
    caption: str,
    *,
    drill_key: str,
    drill_prompt: str,
    on_drilldown: Callable[[str], None] | None,
) -> Any:
    """Render a consistent flat SaaS card header with optional AI drill-down button."""
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container(gap=None):
            st.markdown(f"**{title}**")
            if caption:
                st.caption(caption)
        right_slot = st.container(
            horizontal=True,
            horizontal_alignment="right",
            width="content",
            vertical_alignment="center",
        )
        if on_drilldown is not None:
            right_slot.button(
                "AI で深掘り",
                icon=":material/auto_awesome:",
                type="tertiary",
                key=drill_key,
                on_click=on_drilldown,
                args=(drill_prompt,),
            )
        return right_slot


@st.fragment(run_every="2s")
def _render_bqml_polling_fragment(
    *,
    manager: _background_jobs.CopilotJobManager,
    actor_id: str,
    game_id: str,
    job_id: str,
) -> None:
    """Poll running background BQML training job every 2s until completion."""
    latest_job = manager.get_bqml_job(job_id, actor_id=actor_id, game_id=game_id)
    if latest_job is None or latest_job.status != "running":
        st.rerun(scope="app")
        return

    elapsed = max(0, int(time.monotonic() - latest_job.started_at))
    latest_step = (
        latest_job.progress_steps[-1]
        if latest_job.progress_steps
        else "BigQuery ML モデル学習を実行しています…"
    )
    st.info(
        f"{latest_step}（経過 {elapsed} 秒）",
        title="BigQuery ML バックグラウンド学習中",
        icon=":material/sync:",
    )


def _render_bqml_missing_panel(
    *,
    tenant_cfg: _tenant_config.TenantConfig,
    project_id: str,
    bq_location: str,
    missing_tables: tuple[str, ...],
    actor_id: str,
    can_trigger_training: bool,
    readonly_restricted: bool = False,
) -> None:
    """Render pure-Japanese missing ML tables warning with dual self-service paths."""
    table_list = ", ".join(f"`analytics_marts.{tbl}`" for tbl in missing_tables)
    try:
        validated_project_id = validate_gcp_project_id(project_id, allow_empty=False)
        is_valid_project_id = True
    except ValueError:
        validated_project_id = ""
        is_valid_project_id = False

    display_project_id = validated_project_id or "<INVALID_PROJECT_ID>"
    effective_can_train = bool(can_trigger_training and is_valid_project_id)
    manager = _background_jobs.get_copilot_job_manager()
    jobs = manager.list_bqml_jobs(actor_id=actor_id, game_id=tenant_cfg.game_id)
    active_job = next((job for job in jobs if job.status == "running"), None)
    unack_finished = next(
        (job for job in jobs if job.status != "running" and not job.acknowledged),
        None,
    )

    with st.container(border=True):
        st.warning(
            f"次の予測テーブルが見つかりません：{table_list}。\n"
            f"BigQuery ML のモデル学習・予測テーブル作成には、対象 GCP プロジェクト"
            f"（`{display_project_id}`）側で BigQuery ML 課金および書き込み権限"
            "（`roles/bigquery.dataEditor`）が発生します。",
            title="BigQuery ML 予測テーブルが未作成です",
            icon=":material/warning:",
        )

        if active_job is not None:
            _render_bqml_polling_fragment(
                manager=manager,
                actor_id=actor_id,
                game_id=tenant_cfg.game_id,
                job_id=active_job.job_id,
            )
        elif unack_finished is not None:
            if unack_finished.status == "completed":
                st.success(
                    "BigQuery ML モデルの学習と予測テーブルの作成が完了しました。"
                    "更新ボタンで最新の予測データを読み込んでください。",
                    title="BigQuery ML 学習完了",
                    icon=":material/check_circle:",
                )
                if st.button(
                    "ダッシュボードを更新",
                    key=f"bqml_refresh_after_train_{tenant_cfg.game_id}",
                    icon=":material/refresh:",
                    type="primary",
                    width="content",
                ):
                    manager.acknowledge_bqml_job(
                        unack_finished.job_id,
                        actor_id=actor_id,
                        game_id=tenant_cfg.game_id,
                    )
                    clear_dashboard_cache()
                    st.rerun()
            else:
                st.error(
                    unack_finished.error_message,
                    title="BigQuery ML 学習エラー",
                    icon=":material/error:",
                )
                if unack_finished.grant_command:
                    st.caption(
                        "対象データセットに `roles/bigquery.dataEditor` 権限を設定する"
                        "コマンド（Cloud Shell 等で実行）:"
                    )
                    st.code(unack_finished.grant_command, language="bash")
                if st.button(
                    "通知を閉じる",
                    key=f"bqml_ack_failed_{tenant_cfg.game_id}",
                    icon=":material/close:",
                    type="secondary",
                    width="content",
                ):
                    manager.acknowledge_bqml_job(
                        unack_finished.job_id,
                        actor_id=actor_id,
                        game_id=tenant_cfg.game_id,
                    )
                    st.rerun()

        st.markdown("**有効化方法 A：バックグラウンドで一括学習・作成**")
        if not effective_can_train:
            if readonly_restricted:
                st.caption(
                    "読み取り専用アカウントでは組み込みテナントまたはホストプロジェクトに対する"
                    "バックグラウンド学習は実行できません。"
                    "ご自身の GCP Project ID を接続した動的テナントで利用するか、"
                    "下の SQL を BigQuery Console で実行してください。"
                )
            else:
                st.caption(
                    "有効な対象 GCP Project ID が構成されていないため、"
                    "このアカウントからはバックグラウンド学習を実行できません。"
                )
        consent_key = f"bqml_train_consent_{tenant_cfg.game_id}"
        confirmed = st.checkbox(
            "BigQuery ML の課金および対象プロジェクトへのモデル・予測テーブル書き込みに同意する",
            key=consent_key,
            disabled=(active_job is not None) or (not effective_can_train),
        )
        start_clicked = st.button(
            "BigQuery ML をバックグラウンドで学習・作成",
            key=f"bqml_train_start_btn_{tenant_cfg.game_id}",
            type="primary",
            icon=":material/model_training:",
            disabled=(not confirmed) or (active_job is not None) or (not effective_can_train),
            width="content",
        )
        if start_clicked and confirmed and effective_can_train:
            target_proj = validated_project_id

            def _train_worker(on_progress: Callable[[str], None]) -> dict[str, Any]:
                return _bqml_self_service.run_bqml_training_pipeline(
                    project_id=target_proj,
                    location=bq_location,
                    on_progress=on_progress,
                )

            def _classify_err(exc: BaseException) -> tuple[str, str]:
                return _bqml_self_service.classify_bqml_training_error(
                    exc,
                    project_id=target_proj,
                )

            try:
                manager.submit_bqml_job(
                    actor_id=actor_id,
                    game_id=tenant_cfg.game_id,
                    project_id=target_proj,
                    location=bq_location,
                    worker_fn=_train_worker,
                    error_classifier=_classify_err,
                )
                st.rerun()
            except _background_jobs.DuplicateBqmlJobError as exc:
                st.warning(str(exc), icon=":material/sync:")
            except ValueError as exc:
                st.error(
                    f"BigQuery ML 学習の開始に失敗しました：{exc}",
                    title="入力検証エラー",
                    icon=":material/error:",
                )

        with st.expander(
            "有効化方法 B（読み取り専用権限のみ）：BigQuery Console 用 SQL をコピー",
            icon=":material/code:",
        ):
            if is_valid_project_id:
                try:
                    self_service_sql = _bqml_self_service.build_bqml_self_service_sql(
                        validated_project_id,
                        location=bq_location,
                    )
                    console_url = _bqml_self_service.build_bigquery_console_url(
                        validated_project_id
                    )
                except Exception as exc:
                    st.caption(f"SQL テンプレートの生成に失敗しました：{exc}")
                else:
                    st.caption(
                        "アプリへ書き込み権限を持たせず、ご自身で BigQuery Console から"
                        "実行できる純粋な BigQuery ML SQL です"
                        f"（対象プロジェクト `{validated_project_id}` を自動反映済み）。"
                    )
                    st.code(self_service_sql, language="sql")
                    st.link_button(
                        "BigQuery Console を開く",
                        url=console_url,
                        icon=":material/open_in_new:",
                    )
            else:
                st.caption(
                    "GCP Project ID の形式が有効な場合のみ、BigQuery Console 用 SQL と"
                    "直リンクを生成します。"
                )


def render_dashboard(
    tenant_cfg: _tenant_config.TenantConfig,
    *,
    on_drilldown: Callable[[str], None] | None = None,
    allow_host_project_fallback: bool = True,
    kb_only: bool = False,
    actor_id: str | None = None,
    enable_bqml: bool | None = None,
    is_admin: bool = True,
    enforce_ownership: bool = False,
) -> None:
    """Render the flat light SaaS LiveOps business dashboard for the active game tenant."""
    project_id = _tenant_config.resolve_effective_project_id(
        tenant_cfg,
        allow_host_fallback=allow_host_project_fallback,
    )
    is_kb_only_mode = bool(kb_only) or (
        bool(getattr(tenant_cfg, "is_dynamic", False))
        and not allow_host_project_fallback
        and not project_id
    )
    if is_kb_only_mode:
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.badge(
                    "ナレッジベース専用モード",
                    icon=":material/menu_book:",
                    color="blue",
                )
                st.caption(f"有効テナント: {tenant_cfg.display_name} (`{tenant_cfg.game_id}`)")
            st.markdown(
                "BigQuery は未接続のため、KPI 集計や BigQuery スキャンは実行されません。"
                "AI コパイロットで社内ナレッジベースへの質問が可能です。"
                "後から「ゲーム接続・管理」で GCP Project ID を設定すると"
                "ダッシュボードが有効になります。"
            )
        return

    effective_enable_bqml = (
        bool(enable_bqml)
        if enable_bqml is not None
        else bool(getattr(tenant_cfg, "enable_bqml", True))
    )
    resolved_actor_id = (
        str(actor_id or st.session_state.get("active_actor_id") or DEFAULT_ACTOR_ID).strip()
        or DEFAULT_ACTOR_ID
    )
    has_own_byoc_project = bool(
        getattr(tenant_cfg, "is_dynamic", False)
        and str(getattr(tenant_cfg, "gcp_project_id", "") or "").strip()
    )
    readonly_restricted = bool(enforce_ownership and not is_admin and not has_own_byoc_project)
    if enforce_ownership and not is_admin:
        can_trigger_bqml_training = has_own_byoc_project and bool(project_id)
    else:
        can_trigger_bqml_training = bool(project_id) and (
            bool(allow_host_project_fallback)
            or bool(str(getattr(tenant_cfg, "gcp_project_id", "") or "").strip())
        )

    with st.container(horizontal=True, vertical_alignment="center"):
        selected_days = st.segmented_control(
            "集計期間",
            options=list(_dashboard_data.SUPPORTED_LOOKBACK_DAYS),
            default=7,
            required=True,
            format_func=lambda d: DAYS_OPTION_LABELS.get(int(d), f"{d}日間"),
            key="dashboard_days",
            label_visibility="collapsed",
        )
        days_int = int(selected_days or _dashboard_data.DEFAULT_LOOKBACK_DAYS)

        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            width="content",
            vertical_alignment="center",
        ):
            refresh_clicked = st.button(
                "更新",
                icon=":material/refresh:",
                type="secondary",
                key="dashboard_refresh_btn",
            )
            if refresh_clicked:
                clear_dashboard_cache()
                st.rerun()

    bq_location = _tenant_config.resolve_effective_bq_location(
        tenant_cfg,
        default_location=DEFAULT_BQ_LOCATION,
    )

    try:
        cache_loader_params = inspect.signature(load_dashboard_bundle_with_cache).parameters
        loader_accepts_bqml = "enable_bqml" in cache_loader_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in cache_loader_params.values()
        )
    except (TypeError, ValueError):
        loader_accepts_bqml = False
    if loader_accepts_bqml or not effective_enable_bqml:
        bundle = load_dashboard_bundle_with_cache(
            project_id=project_id,
            bq_location=bq_location,
            game_id=tenant_cfg.game_id,
            days=days_int,
            enable_bqml=effective_enable_bqml,
        )
    else:
        bundle = load_dashboard_bundle_with_cache(
            project_id=project_id,
            bq_location=bq_location,
            game_id=tenant_cfg.game_id,
            days=days_int,
        )

    status_parts = [f"対象期間: 直近 {days_int} 日間", f"通貨: {tenant_cfg.base_currency}"]
    if bundle.latest_metric_date:
        status_parts.append(f"最新データ日 (JST): {bundle.latest_metric_date}")
    if bundle.total_bytes_billed > 0:
        billed_mb = bundle.total_bytes_billed / (1024 * 1024)
        status_parts.append(f"スキャン課金: {billed_mb:.2f} MB")
    if not effective_enable_bqml:
        status_parts.append("BQML 予測: オフ")
    st.caption(" · ".join(status_parts))

    if bundle.status == "unavailable":
        with st.container(border=True):
            st.info(bundle.status_message, icon=":material/cloud_off:")
            if on_drilldown is not None:
                st.button(
                    "AI コパイロットで調査",
                    icon=":material/smart_toy:",
                    type="primary",
                    key="dashboard_unavailable_copilot_btn",
                    on_click=on_drilldown,
                    args=(
                        f"{tenant_cfg.display_name} の直近 {days_int} 日間の "
                        "DAU・売上・離脱状況を分析して",
                    ),
                )
        return

    if bundle.status in {"partial", "empty"} and bundle.status_message:
        st.caption(f":material/info: {bundle.status_message}")

    if not effective_enable_bqml:
        st.info(
            "BQML 予測機能はオフです。必要な場合はテナント設定（「ゲーム接続・管理」）から"
            "有効化できます。",
            title="BigQuery ML 予測機能：無効",
            icon=":material/visibility_off:",
        )
    elif bundle.missing_bqml_tables:
        _render_bqml_missing_panel(
            tenant_cfg=tenant_cfg,
            project_id=project_id,
            bq_location=bq_location,
            missing_tables=bundle.missing_bqml_tables,
            actor_id=resolved_actor_id,
            can_trigger_training=can_trigger_bqml_training,
            readonly_restricted=readonly_restricted,
        )

    # Top row: 4 equal-height KPI metric cards
    kpi_cards = compute_kpi_card_metrics(bundle, base_currency=tenant_cfg.base_currency)
    kpi_cols = st.columns(4)
    for col, card in zip(kpi_cols, kpi_cards, strict=True):
        col.metric(
            label=card.label,
            value=card.value,
            delta=card.delta,
            delta_color=card.delta_color,
            delta_description=card.delta_description,
            icon=card.icon,
            help=card.help_text,
            chart_data=card.chart_data,
            chart_type=card.chart_type,
            border=True,
            height="stretch",
        )

    # Middle row: Dual ECharts visualizations
    left_chart_col, right_chart_col = st.columns(2)
    with left_chart_col.container(border=True, height="stretch"):
        kpi_prompt = (
            f"{tenant_cfg.display_name} の直近 {days_int} 日間の "
            f"DAU・売上推移（{tenant_cfg.base_currency}）と "
            "BigQuery ML 予測・異常検知の有無を分析して"
            if effective_enable_bqml
            else (
                f"{tenant_cfg.display_name} の直近 {days_int} 日間の "
                f"DAU・売上推移（{tenant_cfg.base_currency}）の実績傾向を分析して"
            )
        )
        kpi_caption = (
            f"直近 {days_int} 日間の実績と ML 予測推移"
            if effective_enable_bqml
            else f"直近 {days_int} 日間の実績推移"
        )
        _render_card_header(
            "DAU・売上推移",
            kpi_caption,
            drill_key="dashboard_drill_kpi_btn",
            drill_prompt=kpi_prompt,
            on_drilldown=on_drilldown,
        )
        if not bundle.kpi_daily_df.empty:
            kpi_option, kpi_alt = build_kpi_trend_echarts_option(
                bundle.kpi_daily_df,
                bundle.kpi_forecast_df if effective_enable_bqml else pd.DataFrame(),
                base_currency=tenant_cfg.base_currency,
            )
            st.echarts_chart(
                kpi_option,
                height=CHART_HEIGHT,
                key="dashboard_kpi_trend_chart",
                alt=kpi_alt,
            )
        else:
            st.caption("表示可能な DAU・売上推移データがありません。")

    with right_chart_col.container(border=True, height="stretch"):
        focus_note = ", ".join(tenant_cfg.focus_stages) if tenant_cfg.focus_stages else "全ステージ"
        risk_prompt = (
            f"{tenant_cfg.display_name} の重点ステージ（{focus_note}）失敗率と "
            "離脱リスク構成の要因および改善アクションを提案して"
        )
        controls = _render_card_header(
            "離脱リスク・重点ステージ",
            f"重点ステージ: {focus_note}",
            drill_key="dashboard_drill_risk_btn",
            drill_prompt=risk_prompt,
            on_drilldown=on_drilldown,
        )
        right_mode = controls.segmented_control(
            "分析表示切替",
            options=list(RIGHT_CHART_MODES),
            default=RIGHT_CHART_MODES[0],
            required=True,
            key="dashboard_risk_chart_mode",
            label_visibility="collapsed",
        )

        if not bundle.churn_distribution_df.empty:
            dist_parts = [
                f"{row['churn_risk_level']}: {int(row['player_count']):,}名"
                for _, row in bundle.churn_distribution_df.iterrows()
            ]
            st.caption("離脱リスク内訳 — " + " · ".join(dist_parts))

        if right_mode == RIGHT_CHART_MODES[1]:
            if not bundle.churn_distribution_df.empty:
                churn_option, churn_alt = build_churn_mix_echarts_option(
                    bundle.churn_distribution_df
                )
                st.echarts_chart(
                    churn_option,
                    height=CHART_HEIGHT,
                    key="dashboard_churn_mix_chart",
                    alt=churn_alt,
                )
            else:
                st.caption("表示可能な離脱リスク集計データがありません。")
        else:
            if not bundle.stage_metrics_df.empty:
                stage_option, stage_alt = build_stage_fail_echarts_option(
                    bundle.stage_metrics_df,
                    focus_stages=tenant_cfg.focus_stages,
                )
                st.echarts_chart(
                    stage_option,
                    height=CHART_HEIGHT,
                    key="dashboard_stage_fail_chart",
                    alt=stage_alt,
                )
            else:
                st.caption("表示可能なステージ失敗率データがありません。")

    # Bottom row: Market ranking + High-risk VIP table (strictly PII-free)
    market_col, vip_col = st.columns(2)
    with market_col.container(border=True, height="stretch"):
        market_date = ""
        if (
            not bundle.appstore_ranking_df.empty
            and bundle.appstore_ranking_df["ranking_date_jst"].notna().any()
        ):
            market_date = str(bundle.appstore_ranking_df["ranking_date_jst"].dropna().iloc[0])
        market_caption = (
            f"基準日 (JST): {market_date}" if market_date else "日本ゲームセールス Top 10"
        )
        market_prompt = (
            f"最新の App Store 日本トップセールス（Top 10）と競合動向を踏まえ、"
            f"{tenant_cfg.display_name} の売上・イベント施策の打ち手を提案して"
        )
        _render_card_header(
            "App Store 日本トップセールス (Top 10)",
            market_caption,
            drill_key="dashboard_drill_market_btn",
            drill_prompt=market_prompt,
            on_drilldown=on_drilldown,
        )
        if not bundle.appstore_ranking_df.empty:
            market_df = bundle.appstore_ranking_df.copy()
            market_df["delta_label"] = market_df.apply(_format_rank_delta, axis=1)
            market_display = market_df[["rank", "delta_label", "app_name", "publisher", "category"]]
            st.dataframe(
                market_display,
                width="stretch",
                height=TABLE_HEIGHT,
                hide_index=True,
                key="dashboard_market_df",
                column_config={
                    "rank": st.column_config.NumberColumn("順位", format="%d"),
                    "delta_label": st.column_config.TextColumn("前日比"),
                    "app_name": st.column_config.TextColumn("タイトル"),
                    "publisher": st.column_config.TextColumn("パブリッシャー"),
                    "category": st.column_config.TextColumn("カテゴリ"),
                },
                alt="日本 App Store ゲームセールスランキング Top 10 と前日比一覧",
            )
        else:
            st.caption("表示可能な App Store ランキングデータがありません。")

    with vip_col.container(border=True, height="stretch"):
        vip_count = len(bundle.high_risk_players_df)
        vip_prompt = (
            f"{tenant_cfg.display_name} の高リスク VIP プレイヤー"
            f"（上位 {min(vip_count, 5)} 名）について、"
            "ML 離脱要因・未解決 CS 件数と VIP 離脱防止 SOP に基づく優先対応を提案して"
            if effective_enable_bqml
            else (
                f"{tenant_cfg.display_name} の高リスク VIP プレイヤー"
                f"（上位 {min(vip_count, 5)} 名）について、"
                "未解決 CS 件数と VIP 離脱防止 SOP に基づく優先対応を提案して"
            )
        )
        _render_card_header(
            "高リスク VIP プレイヤー",
            f"対象抽出: {vip_count} 名（PII 非表示）",
            drill_key="dashboard_drill_vip_btn",
            drill_prompt=vip_prompt,
            on_drilldown=on_drilldown,
        )
        if not bundle.high_risk_players_df.empty:
            vip_df = bundle.high_risk_players_df.copy()
            vip_df["lifetime_value_jpy"] = pd.to_numeric(
                vip_df["lifetime_value_jpy"], errors="coerce"
            ).fillna(0)
            vip_df["open_ticket_count"] = pd.to_numeric(
                vip_df["open_ticket_count"], errors="coerce"
            ).fillna(0)

            has_ml_prob = (
                effective_enable_bqml
                and "churn_probability" in vip_df.columns
                and vip_df["churn_probability"].notna().any()
            )
            display_cols = [
                "user_id",
                "platform",
                "lifetime_value_jpy",
                "churn_risk_level",
                "open_ticket_count",
            ]
            ltv_format = (
                "yen"
                if tenant_cfg.base_currency == "JPY"
                else "dollar"
                if tenant_cfg.base_currency == "USD"
                else "euro"
                if tenant_cfg.base_currency == "EUR"
                else "£%,d"
                if tenant_cfg.base_currency == "GBP"
                else "₩%,d"
                if tenant_cfg.base_currency == "KRW"
                else "%,d"
            )
            col_cfg: dict[str, Any] = {
                "user_id": st.column_config.TextColumn("ユーザーID"),
                "platform": st.column_config.TextColumn("端末"),
                "lifetime_value_jpy": st.column_config.NumberColumn(
                    f"累計LTV ({tenant_cfg.base_currency})",
                    format=ltv_format,
                ),
                "churn_risk_level": st.column_config.TextColumn("リスク"),
                "open_ticket_count": st.column_config.NumberColumn("未解決CS", format="%d"),
            }
            if has_ml_prob:
                vip_df["churn_probability"] = pd.to_numeric(
                    vip_df["churn_probability"], errors="coerce"
                )
                display_cols.insert(4, "churn_probability")
                col_cfg["churn_probability"] = st.column_config.ProgressColumn(
                    "ML 離脱確率",
                    min_value=0.0,
                    max_value=1.0,
                    format="percent",
                    color="auto-inverse",
                )

            st.dataframe(
                vip_df[display_cols],
                width="stretch",
                height=TABLE_HEIGHT,
                hide_index=True,
                key="dashboard_vip_df",
                column_config=col_cfg,
                alt="高リスク VIP プレイヤーの累計LTV・離脱リスク・未解決CS件数一覧",
            )
        else:
            st.caption("現在、高リスク VIP プレイヤーは検出されていません。")


__all__ = [
    "CHART_HEIGHT",
    "DAYS_OPTION_LABELS",
    "RIGHT_CHART_MODES",
    "TABLE_HEIGHT",
    "KpiCardMetric",
    "build_churn_mix_echarts_option",
    "build_kpi_trend_echarts_option",
    "build_stage_fail_echarts_option",
    "clear_dashboard_cache",
    "compute_kpi_card_metrics",
    "fetch_dashboard_bundle_cached",
    "format_currency_value",
    "load_dashboard_bundle_with_cache",
    "render_dashboard",
]
