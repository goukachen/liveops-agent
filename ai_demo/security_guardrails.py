"""Enterprise security guardrails, PII masking, and BigQuery monitoring helpers."""

from __future__ import annotations

import datetime
import re
import sys
from typing import Any

from google.cloud import bigquery

try:
    from ai_demo import tenant_config as _tenant_config
except ImportError:
    import tenant_config as _tenant_config

MAX_MONITORING_BYTES_BILLED = 100 * 1024 * 1024  # 100 MB cap for monitoring queries
SINGLE_JOB_COST_SPIKE_BYTES = 100 * 1024 * 1024  # 100 MB
SINGLE_JOB_CRITICAL_BYTES = 1024 * 1024 * 1024  # 1 GB
DAILY_TOTAL_COST_SPIKE_BYTES = 1024 * 1024 * 1024  # 1 GB
HOURLY_BURST_THRESHOLD = 50
DAU_DROP_WARNING_RATIO = 0.80
MAX_KPI_AGE_DAYS = 1  # yesterday (JST) is the newest complete day a morning run can expect
JST = datetime.timezone(datetime.timedelta(hours=9))

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9_.+])\d(?:[ -]?\d){12,18}(?![A-Za-z0-9_.])")
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"
)
_PHONE_RE = re.compile(
    r"(?:"
    r"(?<!\d)\+\d{1,3}[-\s]?(?:\(?\d{1,4}\)?[-\s]?){2,4}\d{2,4}\b"
    r"|\b0[789]0[-\s]?\d{4}[-\s]?\d{4}\b"
    r"|\b0[1-9]\d{0,3}-\d{1,4}-\d{3,4}\b"
    r"|\b1[3-9]\d(?:[-\s]?\d{4}){2}\b"
    r"|(?<!\d)\(\d{3}\)[-\s]?\d{3}[-\s]?\d{4}\b"
    r"|\b\d{3}-\d{3}-\d{4}\b"
    r")"
)
_SUSPICIOUS_DML_DDL_RE = re.compile(
    r"\b(DROP|TRUNCATE|DELETE|UPDATE)\b",
    re.IGNORECASE,
)


def _passes_luhn(digits: str) -> bool:
    """Return True if a 13-19 digit string passes Luhn checksum validation."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    if set(digits) == {"0"}:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def _mask_pan_numbers(text: str) -> tuple[str, int]:
    """Mask Luhn-valid payment card numbers (13-19 digits, space/hyphen separated)."""
    masked_count = 0

    def _replace_if_valid_pan(match: re.Match[str]) -> str:
        nonlocal masked_count
        raw = match.group(0)
        if "-" in raw and " " in raw:
            return raw
        sep = "-" if "-" in raw else (" " if " " in raw else "")
        if sep:
            groups = raw.split(sep)
            if "" in groups or len(groups[0]) < 4 or any(len(g) < 3 for g in groups[:-1]):
                return raw
        digits = raw.replace("-", "").replace(" ", "")
        if not _passes_luhn(digits):
            return raw
        masked_count += 1
        return "[MASKED_CARD]"

    masked_text = _PAN_CANDIDATE_RE.sub(_replace_if_valid_pan, text)
    return masked_text, masked_count


def mask_pii_data(text: str) -> tuple[str, int]:
    """Mask emails, payment card PANs, phone numbers, and IPv4 addresses before LLM exposure."""
    if not text:
        return text, 0

    total_masked = 0
    masked_text, email_count = _EMAIL_RE.subn("[MASKED_EMAIL]", text)
    total_masked += email_count

    # PAN masking runs before phone masking so dashed/spaced card numbers are not partially eaten.
    masked_text, card_count = _mask_pan_numbers(masked_text)
    total_masked += card_count

    masked_text, ip_count = _IPV4_RE.subn("[MASKED_IP]", masked_text)
    total_masked += ip_count

    masked_text, phone_count = _PHONE_RE.subn("[MASKED_PHONE]", masked_text)
    total_masked += phone_count

    return masked_text, total_masked


def _is_permission_denied(exc: Exception) -> bool:
    """Return True if an exception indicates a 403 / Access Denied error."""
    if getattr(exc, "code", None) == 403 or getattr(exc, "status_code", None) == 403:
        return True
    msg = str(exc).upper()
    return any(token in msg for token in ("403", "ACCESS DENIED", "PERMISSION_DENIED", "FORBIDDEN"))


def _format_mb(num_bytes: int) -> str:
    """Format byte counts in human-readable MB."""
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _analyze_job_rows(rows: list[Any], scope_label: str) -> dict[str, Any]:
    """Evaluate 24h BigQuery job telemetry for cost spikes, bursts, and risky DML/DDL."""
    alerts: list[str] = []
    status = "OK"

    total_jobs = len(rows)
    total_bytes_billed = 0
    max_single_bytes = 0
    hourly_counts: dict[str, int] = {}
    suspicious_jobs: list[str] = []
    cost_spike_jobs: list[str] = []

    for row in rows:
        job_id = str(row.get("job_id") or "unknown")
        statement_type = str(row.get("statement_type") or "").upper()
        bytes_billed = int(row.get("total_bytes_billed") or 0)
        creation_time = row.get("creation_time")
        query_preview = str(row.get("query_preview") or "")

        total_bytes_billed += bytes_billed
        if bytes_billed > max_single_bytes:
            max_single_bytes = bytes_billed

        if bytes_billed > SINGLE_JOB_COST_SPIKE_BYTES:
            cost_spike_jobs.append(f"{job_id} ({_format_mb(bytes_billed)})")

        if isinstance(creation_time, datetime.datetime):
            hour_bucket = creation_time.strftime("%Y-%m-%d %H:00")
        elif creation_time:
            hour_bucket = str(creation_time)[:13]
        else:
            hour_bucket = "unknown"
        hourly_counts[hour_bucket] = hourly_counts.get(hour_bucket, 0) + 1

        if statement_type in {
            "DROP",
            "TRUNCATE",
            "DELETE",
            "UPDATE",
            "DROP_TABLE",
            "TRUNCATE_TABLE",
        }:
            suspicious_jobs.append(f"{job_id} ({statement_type})")
        elif not statement_type:
            match = _SUSPICIOUS_DML_DDL_RE.search(query_preview)
            if match:
                suspicious_jobs.append(f"{job_id} ({match.group(1).upper()})")

    max_hourly_jobs = max(hourly_counts.values(), default=0)

    if suspicious_jobs:
        status = "CRITICAL"
        sample = ", ".join(suspicious_jobs[:5])
        alerts.append(
            f"[CRITICAL] Detected {len(suspicious_jobs)} high-risk DML/DDL job(s) "
            f"(DROP/TRUNCATE/DELETE/UPDATE): {sample}"
        )

    if max_single_bytes > SINGLE_JOB_CRITICAL_BYTES:
        status = "CRITICAL"
    elif (
        cost_spike_jobs or total_bytes_billed > DAILY_TOTAL_COST_SPIKE_BYTES
    ) and status != "CRITICAL":
        status = "WARNING"

    if cost_spike_jobs:
        alerts.append(
            f"[Cost Spike] {len(cost_spike_jobs)} job(s) exceeded 100 MB billed: "
            f"{', '.join(cost_spike_jobs[:5])}"
        )
    elif total_bytes_billed > DAILY_TOTAL_COST_SPIKE_BYTES:
        alerts.append(
            "[Cost Spike] 24h cumulative billed bytes reached "
            f"{_format_mb(total_bytes_billed)} (> 1 GB)."
        )

    if max_hourly_jobs > HOURLY_BURST_THRESHOLD:
        if status == "OK":
            status = "WARNING"
        alerts.append(
            f"[Burst] Peak hourly job volume reached {max_hourly_jobs} jobs/hour "
            f"(threshold: {HOURLY_BURST_THRESHOLD})."
        )

    if not alerts:
        summary = (
            f"BigQuery {scope_label} healthy: {total_jobs} jobs in 24h, "
            f"total billed {_format_mb(total_bytes_billed)}, "
            f"max single job {_format_mb(max_single_bytes)}, "
            f"peak hourly jobs {max_hourly_jobs}."
        )
    else:
        summary = (
            f"BigQuery {scope_label} detected {len(alerts)} alert(s) "
            f"across {total_jobs} jobs in 24h."
        )

    return {
        "status": status,
        "scope": scope_label,
        "alerts": alerts,
        "summary": summary,
        "metrics": {
            "total_jobs_24h": total_jobs,
            "total_bytes_billed_24h": total_bytes_billed,
            "max_single_job_bytes_billed": max_single_bytes,
            "max_hourly_jobs": max_hourly_jobs,
            "suspicious_job_count": len(suspicious_jobs),
        },
    }


def check_bigquery_anomalies(
    client: bigquery.Client,
    project_id: str,
    region: str = "asia-northeast1",
) -> dict[str, Any]:
    """Monitor last-24h BigQuery jobs for cost spikes, bursts, and risky DML/DDL."""
    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_MONITORING_BYTES_BILLED)

    def _build_jobs_sql(view_name: str) -> str:
        return (
            "SELECT job_id, statement_type, total_bytes_billed, creation_time, "
            "LEFT(query, 200) AS query_preview "
            f"FROM `{project_id}.region-{region}.INFORMATION_SCHEMA.{view_name}` "
            "WHERE creation_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR) "
            "AND job_type = 'QUERY' "
            "ORDER BY creation_time DESC "
            "LIMIT 1000"
        )

    try:
        rows = list(
            client.query(_build_jobs_sql("JOBS_BY_PROJECT"), job_config=job_config).result()
        )
        return _analyze_job_rows(rows, "JOBS_BY_PROJECT")
    except Exception as project_exc:
        if not _is_permission_denied(project_exc):
            msg = f"BigQuery JOBS_BY_PROJECT check unavailable: {project_exc}"
            print(f"[Monitoring Warning] {msg}", file=sys.stderr)
            return {
                "status": "WARNING",
                "scope": "unavailable",
                "alerts": [msg],
                "summary": msg,
                "metrics": {},
            }

        print(
            "[Monitoring] Access denied on JOBS_BY_PROJECT (403); falling back to JOBS_BY_USER.",
            file=sys.stderr,
        )
        try:
            user_rows = list(
                client.query(_build_jobs_sql("JOBS_BY_USER"), job_config=job_config).result()
            )
            return _analyze_job_rows(user_rows, "JOBS_BY_USER (403 fallback)")
        except Exception as user_exc:
            msg = (
                "BigQuery monitoring unavailable: lacks permissions for JOBS_BY_PROJECT "
                f"and JOBS_BY_USER fallback failed ({user_exc})."
            )
            print(f"[Monitoring Warning] {msg}", file=sys.stderr)
            return {
                "status": "WARNING",
                "scope": "unavailable",
                "alerts": [msg],
                "summary": msg,
                "metrics": {},
            }


def _resolve_dau_drop_threshold(
    dau_drop_pct: float | None = None,
    dau_drop_warning_ratio: float | None = None,
    game_id: str | None = None,
) -> float:
    """Resolve max allowed DAU drop ratio before warning (0..1], falling back to 0.80."""
    if dau_drop_warning_ratio is not None and not isinstance(dau_drop_warning_ratio, bool):
        try:
            ratio = float(dau_drop_warning_ratio)
            if 0.0 < ratio <= 1.0:
                return ratio
        except (TypeError, ValueError):
            pass

    if dau_drop_pct is not None and not isinstance(dau_drop_pct, bool):
        try:
            pct = float(dau_drop_pct)
            if 0.0 < pct <= 100.0:
                return pct / 100.0
        except (TypeError, ValueError):
            pass

    try:
        tenant_cfg = _tenant_config.load_tenant_config(game_id=game_id)
        raw_pct = tenant_cfg.alert_thresholds.get("dau_drop_pct")
        if raw_pct is not None and not isinstance(raw_pct, bool):
            pct = float(raw_pct)
            if 0.0 < pct <= 100.0:
                # e.g. dau_drop_pct=15.0 -> 0.15 max drop ratio (0.85 DAU retention floor)
                return pct / 100.0
    except Exception:
        pass

    return DAU_DROP_WARNING_RATIO


def _data_age_days(latest_date_jst: str | None, today_jst: datetime.date) -> int | None:
    """Return how many days old the latest KPI date is, or None when it cannot be determined."""
    try:
        return (today_jst - datetime.date.fromisoformat(str(latest_date_jst)[:10])).days
    except ValueError:
        return None


def check_data_freshness(
    client: bigquery.Client,
    project_id: str,
    dataset: str = "analytics_marts",
    dau_drop_pct: float | None = None,
    dau_drop_warning_ratio: float | None = None,
    game_id: str | None = None,
    today_jst: datetime.date | None = None,
) -> dict[str, Any]:
    """Verify fct_daily_kpi_summary row count, data age in days, and sudden DAU drops."""
    max_drop_ratio = _resolve_dau_drop_threshold(
        dau_drop_pct=dau_drop_pct,
        dau_drop_warning_ratio=dau_drop_warning_ratio,
        game_id=game_id,
    )
    sql = (
        "WITH ordered_kpis AS ("
        "  SELECT metric_date_jst, dau, "
        "  ROW_NUMBER() OVER (ORDER BY metric_date_jst DESC) AS rn "
        f"  FROM `{project_id}.{dataset}.fct_daily_kpi_summary`"
        ") "
        "SELECT "
        "  COUNT(*) AS total_rows, "
        "  MAX(metric_date_jst) AS latest_date_jst, "
        "  MAX(IF(rn = 1, dau, NULL)) AS latest_dau, "
        "  AVG(IF(rn BETWEEN 2 AND 8, CAST(dau AS FLOAT64), NULL)) AS prev_7d_avg_dau "
        "FROM ordered_kpis"
    )
    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_MONITORING_BYTES_BILLED)

    try:
        rows = list(client.query(sql, job_config=job_config).result())
    except Exception as exc:
        msg = (
            f"Data freshness check failed on `{project_id}.{dataset}.fct_daily_kpi_summary`: {exc}"
        )
        print(f"[Freshness Gate CRITICAL] {msg}", file=sys.stderr)
        return {
            "status": "CRITICAL",
            "total_rows": 0,
            "latest_date_jst": None,
            "latest_dau": None,
            "prev_7d_avg_dau": None,
            "dau_drop_pct": None,
            "summary": msg,
        }

    if not rows:
        return {
            "status": "CRITICAL",
            "total_rows": 0,
            "latest_date_jst": None,
            "latest_dau": None,
            "prev_7d_avg_dau": None,
            "dau_drop_pct": None,
            "summary": f"`{project_id}.{dataset}.fct_daily_kpi_summary` returned no summary row.",
        }

    row = rows[0]
    total_rows = int(row.get("total_rows") or 0)
    latest_date_raw = row.get("latest_date_jst")
    latest_date_jst = (
        latest_date_raw.isoformat()
        if hasattr(latest_date_raw, "isoformat")
        else (str(latest_date_raw) if latest_date_raw is not None else None)
    )
    latest_dau = int(row.get("latest_dau")) if row.get("latest_dau") is not None else None
    prev_7d_avg_dau = (
        float(row.get("prev_7d_avg_dau")) if row.get("prev_7d_avg_dau") is not None else None
    )

    if total_rows == 0:
        return {
            "status": "CRITICAL",
            "total_rows": 0,
            "latest_date_jst": None,
            "latest_dau": None,
            "prev_7d_avg_dau": None,
            "dau_drop_pct": None,
            "summary": (
                f"CRITICAL: `{project_id}.{dataset}.fct_daily_kpi_summary` is empty (0 rows). "
                "Blocking AI analysis to prevent hallucinations."
            ),
        }

    warnings: list[str] = []
    data_age_days = _data_age_days(latest_date_jst, today_jst or datetime.datetime.now(JST).date())
    if data_age_days is None:
        warnings.append(f"Latest KPI date is missing or unreadable ({latest_date_jst!r}).")
    elif data_age_days > MAX_KPI_AGE_DAYS:
        warnings.append(
            f"KPI data is stale: latest JST date {latest_date_jst} is {data_age_days} days old "
            f"(max: {MAX_KPI_AGE_DAYS}). Do not present these figures as current."
        )

    observed_drop_pct: float | None = None
    if prev_7d_avg_dau and prev_7d_avg_dau > 0 and latest_dau is not None:
        drop_ratio = (prev_7d_avg_dau - latest_dau) / prev_7d_avg_dau
        observed_drop_pct = round(drop_ratio * 100, 2)
        if drop_ratio > max_drop_ratio:
            threshold_pct = round(max_drop_ratio * 100, 1)
            warnings.append(
                f"Latest DAU ({latest_dau}) on {latest_date_jst} dropped by "
                f"{observed_drop_pct:.1f}% vs prior 7-day average ({prev_7d_avg_dau:.1f}) "
                f"(threshold: {threshold_pct:.1f}%). "
                "Upstream telemetry may be delayed or incomplete."
            )

    return {
        "status": "WARNING" if warnings else "OK",
        "total_rows": total_rows,
        "latest_date_jst": latest_date_jst,
        "data_age_days": data_age_days,
        "latest_dau": latest_dau,
        "prev_7d_avg_dau": round(prev_7d_avg_dau, 2) if prev_7d_avg_dau is not None else None,
        "dau_drop_pct": observed_drop_pct,
        "summary": (
            "WARNING: " + " ".join(warnings)
            if warnings
            else f"OK: {total_rows} rows available; latest JST date {latest_date_jst} "
            f"(DAU={latest_dau})."
        ),
    }
