"""Self-service BigQuery ML SQL generation, error classification, and runner helpers.

This module intentionally has zero Streamlit (`st.*`) imports so it can execute
safely inside background worker threads as well as unit tests and CLI scripts.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

if __package__:
    from .security_guardrails import mask_pii_data
    from .tenant_registry_store import validate_gcp_project_id
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    from security_guardrails import mask_pii_data
    from tenant_registry_store import validate_gcp_project_id

DEFAULT_MODEL_DATASET = "staging"
DEFAULT_MARTS_DATASET = "analytics_marts"
DEFAULT_BQML_LOCATION = "asia-northeast1"
DEFAULT_SA_PLACEHOLDER = "<SERVICE_ACCOUNT_EMAIL>"
REQUIRED_BQML_TABLES: tuple[str, ...] = (
    "mart_ml_kpi_forecast",
    "mart_ml_player_churn_scores",
)

_SAFE_DATASET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,1023}$")
_SAFE_LOCATION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,31}$")
_SAFE_SA_EMAIL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_ALLOWED_SA_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "<SERVICE_ACCOUNT_EMAIL>",
        "<CLOUD_RUN_SERVICE_ACCOUNT>",
        "<LIVEOPS_AGENT_RUNTIME_SA>",
    }
)

_BQML_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "train_and_score_bqml.py"
_BQML_MODULE_LOCK = threading.Lock()
_BQML_MODULE_CACHE: Any | None = None


def _load_bqml_module() -> Any:
    """Safely load scripts/train_and_score_bqml.py across local and container layouts."""
    global _BQML_MODULE_CACHE
    with _BQML_MODULE_LOCK:
        if _BQML_MODULE_CACHE is not None:
            return _BQML_MODULE_CACHE
        existing = sys.modules.get("scripts.train_and_score_bqml")
        if existing is not None:
            _BQML_MODULE_CACHE = existing
            return existing
        try:
            from scripts import train_and_score_bqml as bqml_mod  # type: ignore[import-not-found]

            _BQML_MODULE_CACHE = bqml_mod
            return bqml_mod
        except ImportError:
            pass

        if not _BQML_SCRIPT_PATH.is_file():
            raise FileNotFoundError(
                f"BQML training script not found at {_BQML_SCRIPT_PATH}. "
                "Verify scripts/train_and_score_bqml.py is included in the runtime image."
            )
        spec = importlib.util.spec_from_file_location(
            "liveops_train_and_score_bqml",
            str(_BQML_SCRIPT_PATH),
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load module spec from {_BQML_SCRIPT_PATH}.")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _BQML_MODULE_CACHE = module
        return module


def _validate_dataset_id(dataset_id: str, label: str) -> str:
    """Validate BigQuery dataset identifier to prevent SQL or shell injection."""
    cleaned = str(dataset_id or "").strip()
    if not cleaned or not _SAFE_DATASET_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label}: {dataset_id!r}.")
    return cleaned


def _validate_bq_location(location: str) -> str:
    """Validate BigQuery processing location identifier."""
    cleaned = str(location or DEFAULT_BQML_LOCATION).strip() or DEFAULT_BQML_LOCATION
    if not _SAFE_LOCATION_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid location: {location!r}.")
    return cleaned


def _validate_service_account_email(raw_email: str | None) -> str:
    """Validate service account email or approved placeholder without shell metacharacters."""
    if raw_email is not None and str(raw_email).strip():
        candidate = str(raw_email).strip()
    else:
        candidate = (
            os.environ.get("CLOUD_RUN_SERVICE_ACCOUNT", "").strip()
            or os.environ.get("PLATFORM_RUNTIME_SA", "").strip()
            or DEFAULT_SA_PLACEHOLDER
        )
    if candidate in _ALLOWED_SA_PLACEHOLDERS:
        return candidate
    if not _SAFE_SA_EMAIL_RE.fullmatch(candidate):
        raise ValueError(f"Invalid service_account_email: {raw_email!r}.")
    return candidate


def build_bqml_self_service_sql(
    project_id: str,
    *,
    location: str = DEFAULT_BQML_LOCATION,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
    horizon_days: int = 7,
    lookback_days: int = 14,
    model_version: str = "v1",
) -> str:
    """Build copy-pasteable BigQuery ML SQL statements for the target project_id."""
    clean_proj = validate_gcp_project_id(project_id, allow_empty=False)
    clean_location = _validate_bq_location(location)
    clean_model_ds = _validate_dataset_id(model_dataset, "model_dataset")
    clean_marts_ds = _validate_dataset_id(marts_dataset, "marts_dataset")

    bqml_mod = _load_bqml_module()
    config = bqml_mod.BqmlPipelineConfig(
        project_id=clean_proj,
        model_dataset=clean_model_ds,
        marts_dataset=clean_marts_ds,
        location=clean_location,
        horizon_days=horizon_days,
        lookback_days=lookback_days,
        model_version=model_version,
    )
    steps = bqml_mod.build_pipeline_sql_steps(config)

    blocks = [
        "-- BigQuery ML 予測モデル学習・予測テーブル作成 SQL",
        f"-- 対象プロジェクト: {clean_proj} / ロケーション: {clean_location}",
        f"-- 作成先モデルデータセット: {clean_model_ds} / 出力先マート: {clean_marts_ds}",
    ]
    for idx, (step_name, sql_body) in enumerate(steps, start=1):
        blocks.append(f"\n-- Step {idx}: {step_name}\n{sql_body.strip()};")
    return "\n".join(blocks).strip()


def build_bigquery_console_url(project_id: str) -> str:
    """Return a strictly validated BigQuery Console deep link for project_id."""
    clean_proj = validate_gcp_project_id(project_id, allow_empty=False)
    encoded_proj = urllib.parse.quote(clean_proj, safe="-")
    return f"https://console.cloud.google.com/bigquery?project={encoded_proj}"


def build_bqml_grant_command(
    project_id: str,
    service_account_email: str | None = None,
    *,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> str:
    """Return a single-line dataset-level roles/bigquery.dataEditor grant command."""
    clean_proj = validate_gcp_project_id(project_id, allow_empty=False)
    clean_model_ds = _validate_dataset_id(model_dataset, "model_dataset")
    clean_marts_ds = _validate_dataset_id(marts_dataset, "marts_dataset")
    sa_value = _validate_service_account_email(service_account_email)

    datasets: list[str] = [clean_model_ds]
    if clean_marts_ds not in datasets:
        datasets.append(clean_marts_ds)

    return " && ".join(
        f'bq add-iam-policy-binding -d --member="serviceAccount:{sa_value}" '
        f'--role="roles/bigquery.dataEditor" "{clean_proj}:{ds}"'
        for ds in datasets
    )


def _is_bqml_permission_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 403:
        return True
    msg_lower = str(exc).lower()
    return any(
        token in msg_lower
        for token in (
            "403",
            "access denied",
            "permission denied",
            "permission_denied",
            "forbidden",
            "bigquery.tables.create",
            "bigquery.models.create",
            "bigquery.tables.update",
            "bigquery.jobs.create",
            "does not have permission",
        )
    )


def _is_bqml_not_found_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 404:
        return True
    msg_lower = str(exc).lower()
    return any(token in msg_lower for token in ("404", "not found", "not_found"))


def classify_bqml_training_error(
    exc: BaseException,
    *,
    project_id: str,
    service_account_email: str | None = None,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
) -> tuple[str, str]:
    """Classify a BQML pipeline failure into (Japanese message, optional grant command)."""
    masked_detail, _ = mask_pii_data(str(exc) or type(exc).__name__)
    if len(masked_detail) > 300:
        masked_detail = masked_detail[:297].rstrip() + "..."

    if _is_bqml_permission_error(exc):
        grant_cmd = ""
        try:
            grant_cmd = build_bqml_grant_command(
                project_id,
                service_account_email=service_account_email,
                model_dataset=model_dataset,
                marts_dataset=marts_dataset,
            )
        except ValueError:
            grant_cmd = ""
        message = (
            "BigQuery ML の学習・予測テーブル作成に必要な書き込み権限が不足しています"
            f"（403 Permission Denied）。対象データセット（`{model_dataset}` / "
            f"`{marts_dataset}`）に `roles/bigquery.dataEditor` 権限を設定し、"
            "実行サービスアカウントに `roles/bigquery.jobUser`（ジョブ作成権限）も"
            "設定されているか確認してから再実行してください。"
        )
        return message, grant_cmd

    if _is_bqml_not_found_error(exc):
        message = (
            "学習元のテーブルまたはデータセットが見つかりませんでした（404 Not Found）。"
            f"`{model_dataset}` の `stg_*` テーブルおよび `{marts_dataset}.fct_daily_kpi_summary` "
            "が dbt で作成済みか確認してください。"
        )
        return message, ""

    return f"BigQuery ML の学習・予測テーブル作成に失敗しました：{masked_detail}", ""


def run_bqml_training_pipeline(
    project_id: str,
    *,
    location: str = DEFAULT_BQML_LOCATION,
    model_dataset: str = DEFAULT_MODEL_DATASET,
    marts_dataset: str = DEFAULT_MARTS_DATASET,
    model_version: str = "v1",
    horizon_days: int = 7,
    lookback_days: int = 14,
    client: Any | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute the validated BQML training and scoring pipeline for a tenant project."""
    clean_proj = validate_gcp_project_id(project_id, allow_empty=False)
    clean_location = _validate_bq_location(location)
    clean_model_ds = _validate_dataset_id(model_dataset, "model_dataset")
    clean_marts_ds = _validate_dataset_id(marts_dataset, "marts_dataset")

    if on_progress is not None:
        on_progress(f"対象プロジェクト `{clean_proj}` の BigQuery ML 学習を開始しています…")

    bqml_mod = _load_bqml_module()
    result = bqml_mod.run_bqml_pipeline(
        project_id=clean_proj,
        model_dataset=clean_model_ds,
        marts_dataset=clean_marts_ds,
        location=clean_location,
        horizon_days=horizon_days,
        lookback_days=lookback_days,
        model_version=model_version,
        client=client,
        dry_run=False,
    )
    if on_progress is not None:
        on_progress("BigQuery ML モデル学習と予測テーブル作成が完了しました。")
    return dict(result) if isinstance(result, dict) else {"executed": True}


__all__ = [
    "DEFAULT_BQML_LOCATION",
    "DEFAULT_MARTS_DATASET",
    "DEFAULT_MODEL_DATASET",
    "DEFAULT_SA_PLACEHOLDER",
    "REQUIRED_BQML_TABLES",
    "build_bigquery_console_url",
    "build_bqml_grant_command",
    "build_bqml_self_service_sql",
    "classify_bqml_training_error",
    "run_bqml_training_pipeline",
]
