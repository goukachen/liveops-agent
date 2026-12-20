"""Self-service dynamic tenant registry and knowledge base store (local + GCS)."""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from google.cloud import bigquery

if __package__:
    from . import tenant_config as _tenant_config
    from .memory_store import JST, WorkspaceStore
    from .security_guardrails import mask_pii_data
else:
    _MODULE_DIR = Path(__file__).resolve().parent
    if str(_MODULE_DIR) not in sys.path:
        sys.path.insert(0, str(_MODULE_DIR))
    import tenant_config as _tenant_config
    from memory_store import JST, WorkspaceStore
    from security_guardrails import mask_pii_data

DYNAMIC_GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
GCP_PROJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
PRINCIPAL_ID_RE = re.compile(r"^uid_[0-9a-f]{16}$")
MAX_MEMBER_IDS_PER_TENANT = 20

SUPPORTED_CURRENCIES: tuple[str, ...] = ("JPY", "USD", "EUR", "KRW", "GBP")
SUPPORTED_TIMEZONES: tuple[str, ...] = (
    "Asia/Tokyo",
    "UTC",
    "America/Los_Angeles",
    "Europe/London",
    "Asia/Seoul",
    "Asia/Taipei",
)
SUPPORTED_BQ_LOCATIONS: tuple[str, ...] = (
    "asia-northeast1",
    "asia-northeast2",
    "US",
    "EU",
)
DEFAULT_ALERT_THRESHOLDS: dict[str, float] = {
    "dau_drop_pct": 15.0,
    "revenue_drop_pct": 20.0,
    "churn_critical_probability": 0.75,
    "stage_fail_rate_warn": 0.50,
}

BQML_ANALYTICS_TABLES: tuple[str, ...] = (
    "mart_ml_player_churn_scores",
    "mart_ml_kpi_forecast",
)

CORE_ANALYTICS_TABLES: tuple[str, ...] = (
    "fct_daily_kpi_summary",
    "fct_game_events",
    "mart_ai_player_churn_context",
    "fct_jp_appstore_daily_ranking",
    *BQML_ANALYTICS_TABLES,
)

ALLOWED_KB_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt"})
MAX_KB_FILE_BYTES = 256 * 1024  # 256 KB per KB document
MAX_KB_FILES_PER_TENANT = 20

_TENANTS_ROOT_PREFIX = "tenants"
_DYNAMIC_CONFIG_BLOB_RE = re.compile(r"^tenants/([a-z][a-z0-9_]{1,31})/config\.json$")
_FORBIDDEN_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_BQ_LOCATION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,31}$")


def validate_dynamic_game_id(game_id: Any) -> str:
    """Validate dynamic tenant game_id strictly against ^[a-z][a-z0-9_]{1,31}$."""
    if not isinstance(game_id, str):
        raise ValueError(f"Invalid game_id type: expected str, got {type(game_id).__name__}.")
    cleaned = game_id.strip()
    if not DYNAMIC_GAME_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid game_id {game_id!r}: must match ^[a-z][a-z0-9_]{{1,31}}$ "
            "(lowercase letters, digits, underscores; 2-32 chars)."
        )
    return cleaned


def validate_gcp_project_id(project_id: Any, *, allow_empty: bool = True) -> str:
    """Validate optional GCP Project ID against ^[a-z][a-z0-9-]{4,28}[a-z0-9]$."""
    if project_id is None:
        if allow_empty:
            return ""
        raise ValueError("GCP Project ID cannot be empty.")
    if not isinstance(project_id, str):
        raise ValueError(
            f"Invalid gcp_project_id type: expected str, got {type(project_id).__name__}."
        )
    cleaned = project_id.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("GCP Project ID cannot be empty.")
    if not GCP_PROJECT_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid gcp_project_id {project_id!r}: must match "
            "^[a-z][a-z0-9-]{4,28}[a-z0-9]$ (6-30 lowercase letters, digits, or hyphens)."
        )
    return cleaned


def validate_principal_id(principal_id: Any, *, allow_empty: bool = True) -> str:
    """Validate hashed principal ID against ^uid_[0-9a-f]{16}$ (never plaintext emails)."""
    if principal_id is None:
        if allow_empty:
            return ""
        raise ValueError("principal_id cannot be empty.")
    if not isinstance(principal_id, str):
        raise ValueError(
            f"Invalid principal_id type: expected str, got {type(principal_id).__name__}."
        )
    cleaned = principal_id.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("principal_id cannot be empty.")
    if not PRINCIPAL_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid principal_id {principal_id!r}: must match ^uid_[0-9a-f]{{16}}$.")
    return cleaned


def _normalize_member_ids(raw_values: Any) -> tuple[str, ...]:
    """Validate, deduplicate, and bound tenant collaborator principal_ids."""
    if raw_values is None:
        return ()
    if isinstance(raw_values, str):
        items = [part.strip() for part in re.split(r"[,、\n]+", raw_values) if part.strip()]
    elif isinstance(raw_values, Sequence) and not isinstance(raw_values, (bytes, bytearray)):
        items = []
        for elem in raw_values:
            if not isinstance(elem, str):
                raise ValueError("Invalid item in member_ids: expected str.")
            cleaned = elem.strip()
            if cleaned:
                items.append(cleaned)
    else:
        raise ValueError("Invalid member_ids: expected sequence or comma-separated string.")

    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        validated = validate_principal_id(item, allow_empty=False)
        if validated not in seen:
            seen.add(validated)
            deduped.append(validated)
    if len(deduped) > MAX_MEMBER_IDS_PER_TENANT:
        raise ValueError(
            f"member_ids cannot exceed {MAX_MEMBER_IDS_PER_TENANT} members per tenant."
        )
    return tuple(deduped)


def validate_kb_filename(filename: Any) -> str:
    """Validate uploaded KB filename against path traversal, dotfiles, and extensions."""
    if not isinstance(filename, str):
        raise ValueError(f"Invalid filename type: expected str, got {type(filename).__name__}.")
    raw = filename.strip()
    if not raw:
        raise ValueError("Knowledge base filename cannot be empty.")
    if len(raw) > 120:
        raise ValueError(f"Knowledge base filename {raw!r} exceeds 120 characters.")
    if ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw:
        raise ValueError(f"Unsafe path traversal characters in filename {filename!r}.")
    if _FORBIDDEN_FILENAME_CHARS_RE.search(raw):
        raise ValueError(f"Invalid characters in filename {filename!r}.")
    if raw.startswith("."):
        raise ValueError(f"Hidden filenames starting with '.' are not allowed: {filename!r}.")
    if Path(raw).name != raw:
        raise ValueError(f"Filename must not contain directory components: {filename!r}.")
    suffix = Path(raw).suffix.lower()
    stem = Path(raw).stem.strip()
    if not stem or suffix not in ALLOWED_KB_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_KB_EXTENSIONS))
        raise ValueError(
            f"Unsupported KB file extension for {filename!r}; allowed extensions: {allowed}."
        )
    return raw


def _normalize_str_tuple(raw_values: Any, *, field_name: str) -> tuple[str, ...]:
    """Normalize a string or sequence of strings into a PII-masked tuple."""
    if raw_values is None:
        return ()
    if isinstance(raw_values, str):
        items = [part.strip() for part in re.split(r"[,、\n]+", raw_values) if part.strip()]
    elif isinstance(raw_values, Sequence) and not isinstance(raw_values, (bytes, bytearray)):
        items = []
        for elem in raw_values:
            if not isinstance(elem, str):
                raise ValueError(f"Invalid item in {field_name}: expected str.")
            cleaned = elem.strip()
            if cleaned:
                items.append(cleaned)
    else:
        raise ValueError(f"Invalid {field_name}: expected sequence or comma-separated string.")

    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        masked, _ = mask_pii_data(item)
        if masked and masked not in seen:
            seen.add(masked)
            deduped.append(masked)
    return tuple(deduped)


def _normalize_alert_thresholds(raw_thresholds: Any) -> dict[str, int | float]:
    """Validate and normalize numeric alert threshold values."""
    if raw_thresholds is None:
        return dict(DEFAULT_ALERT_THRESHOLDS)
    if not isinstance(raw_thresholds, Mapping):
        raise ValueError("alert_thresholds must be a mapping of metric key to numeric value.")
    normalized: dict[str, int | float] = {}
    for raw_key, raw_val in raw_thresholds.items():
        key = str(raw_key or "").strip()
        if not key:
            raise ValueError("alert_thresholds contains an empty key.")
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"Threshold {key!r} must be numeric, got {type(raw_val).__name__}.")
        val_float = float(raw_val)
        if not math.isfinite(val_float) or val_float < 0.0:
            raise ValueError(f"Threshold {key!r} must be a finite non-negative number.")
        normalized[key] = raw_val
    return normalized


def _normalize_currency(base_currency: Any) -> str:
    """Validate and normalize currency code against supported choices."""
    cleaned = str(base_currency or "JPY").strip().upper()
    if cleaned not in SUPPORTED_CURRENCIES:
        allowed = ", ".join(SUPPORTED_CURRENCIES)
        raise ValueError(
            f"Unsupported base_currency {base_currency!r}; expected one of: {allowed}."
        )
    return cleaned


def _normalize_timezone(timezone: Any) -> str:
    """Validate non-empty timezone identifier."""
    cleaned = str(timezone or "Asia/Tokyo").strip()
    if not cleaned or len(cleaned) > 64 or any(ch in cleaned for ch in "\r\n\t\x00"):
        raise ValueError(f"Invalid timezone {timezone!r}.")
    return cleaned


def _normalize_bq_location(bq_location: Any) -> str:
    """Validate BigQuery location identifier."""
    cleaned = str(bq_location or "asia-northeast1").strip()
    if not cleaned or not _BQ_LOCATION_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid bq_location {bq_location!r}.")
    return cleaned


@dataclass(frozen=True)
class DynamicTenantRecord:
    """Immutable metadata record for one self-service onboarded BYOC game tenant."""

    game_id: str
    display_name: str
    gcp_project_id: str = ""
    bq_location: str = "asia-northeast1"
    base_currency: str = "JPY"
    timezone: str = "Asia/Tokyo"
    focus_stages: tuple[str, ...] = ()
    alert_thresholds: dict[str, int | float] = field(
        default_factory=lambda: dict(DEFAULT_ALERT_THRESHOLDS)
    )
    appstore_watchlist_keywords: tuple[str, ...] = ()
    allow_external_llm_fallback: bool = True
    enable_bqml: bool = True
    enabled: bool = True
    created_at_jst: str = ""
    updated_at_jst: str = ""
    owner_id: str = ""
    member_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validated_id = validate_dynamic_game_id(self.game_id)
        raw_display = str(self.display_name or "").strip()
        if not raw_display:
            raise ValueError("display_name cannot be empty.")
        masked_display, _ = mask_pii_data(raw_display)
        if not masked_display:
            raise ValueError("display_name cannot be empty.")

        validated_project = validate_gcp_project_id(self.gcp_project_id, allow_empty=True)
        validated_location = _normalize_bq_location(self.bq_location)
        validated_currency = _normalize_currency(self.base_currency)
        validated_tz = _normalize_timezone(self.timezone)
        validated_stages = _normalize_str_tuple(self.focus_stages, field_name="focus_stages")
        validated_thresholds = _normalize_alert_thresholds(self.alert_thresholds)
        validated_keywords = _normalize_str_tuple(
            self.appstore_watchlist_keywords,
            field_name="appstore_watchlist_keywords",
        )
        if isinstance(self.allow_external_llm_fallback, bool):
            allow_fallback = self.allow_external_llm_fallback
        else:
            raise ValueError("allow_external_llm_fallback must be a boolean.")
        if isinstance(self.enable_bqml, bool):
            is_bqml_enabled = self.enable_bqml
        else:
            raise ValueError("enable_bqml must be a boolean.")
        if isinstance(self.enabled, bool):
            is_enabled = self.enabled
        else:
            raise ValueError("enabled must be a boolean.")
        validated_owner_id = validate_principal_id(self.owner_id, allow_empty=True)
        validated_member_ids = _normalize_member_ids(self.member_ids)

        object.__setattr__(self, "game_id", validated_id)
        object.__setattr__(self, "display_name", masked_display)
        object.__setattr__(self, "gcp_project_id", validated_project)
        object.__setattr__(self, "bq_location", validated_location)
        object.__setattr__(self, "base_currency", validated_currency)
        object.__setattr__(self, "timezone", validated_tz)
        object.__setattr__(self, "focus_stages", validated_stages)
        object.__setattr__(self, "alert_thresholds", validated_thresholds)
        object.__setattr__(self, "appstore_watchlist_keywords", validated_keywords)
        object.__setattr__(self, "allow_external_llm_fallback", allow_fallback)
        object.__setattr__(self, "enable_bqml", is_bqml_enabled)
        object.__setattr__(self, "enabled", is_enabled)
        object.__setattr__(self, "created_at_jst", str(self.created_at_jst or "").strip())
        object.__setattr__(self, "updated_at_jst", str(self.updated_at_jst or "").strip())
        object.__setattr__(self, "owner_id", validated_owner_id)
        object.__setattr__(self, "member_ids", validated_member_ids)

    def to_dict(self) -> dict[str, Any]:
        """Serialize record to a JSON-safe, PII-masked, credential-free dictionary."""
        return {
            "game_id": self.game_id,
            "display_name": self.display_name,
            "gcp_project_id": self.gcp_project_id,
            "bq_location": self.bq_location,
            "base_currency": self.base_currency,
            "timezone": self.timezone,
            "focus_stages": list(self.focus_stages),
            "alert_thresholds": dict(self.alert_thresholds),
            "appstore_watchlist_keywords": list(self.appstore_watchlist_keywords),
            "allow_external_llm_fallback": bool(self.allow_external_llm_fallback),
            "enable_bqml": bool(self.enable_bqml),
            "enabled": bool(self.enabled),
            "created_at_jst": self.created_at_jst,
            "updated_at_jst": self.updated_at_jst,
            "owner_id": self.owner_id,
            "member_ids": list(self.member_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DynamicTenantRecord:
        """Construct and validate a DynamicTenantRecord from a parsed JSON mapping."""
        if not isinstance(data, Mapping):
            raise ValueError(f"Tenant record must be a mapping, got {type(data).__name__}.")
        raw_enable_bqml = data.get("enable_bqml", True)
        if raw_enable_bqml is None:
            parsed_enable_bqml = True
        elif isinstance(raw_enable_bqml, bool):
            parsed_enable_bqml = raw_enable_bqml
        else:
            raise ValueError(
                "Invalid enable_bqml value: expected boolean, "
                f"got {type(raw_enable_bqml).__name__}."
            )
        return cls(
            game_id=str(data.get("game_id") or ""),
            display_name=str(data.get("display_name") or ""),
            gcp_project_id=str(data.get("gcp_project_id") or ""),
            bq_location=str(data.get("bq_location") or "asia-northeast1"),
            base_currency=str(data.get("base_currency") or "JPY"),
            timezone=str(data.get("timezone") or "Asia/Tokyo"),
            focus_stages=_normalize_str_tuple(
                data.get("focus_stages"),
                field_name="focus_stages",
            ),
            alert_thresholds=_normalize_alert_thresholds(data.get("alert_thresholds")),
            appstore_watchlist_keywords=_normalize_str_tuple(
                data.get("appstore_watchlist_keywords"),
                field_name="appstore_watchlist_keywords",
            ),
            allow_external_llm_fallback=bool(data.get("allow_external_llm_fallback", True)),
            enable_bqml=parsed_enable_bqml,
            enabled=bool(data.get("enabled", True)),
            created_at_jst=str(data.get("created_at_jst") or ""),
            updated_at_jst=str(data.get("updated_at_jst") or ""),
            owner_id=str(data.get("owner_id") or ""),
            member_ids=_normalize_member_ids(data.get("member_ids")),
        )


def can_view_record(
    record: DynamicTenantRecord,
    principal_id: str | None,
    is_admin: bool = False,
) -> bool:
    """Return True if principal/admin is allowed to view/read this dynamic tenant."""
    if is_admin:
        return True
    pid = str(principal_id or "").strip()
    if not pid or not PRINCIPAL_ID_RE.fullmatch(pid):
        return False
    if not record.owner_id:
        # Legacy unowned dynamic tenants are restricted strictly to admins.
        return False
    return pid == record.owner_id or pid in record.member_ids


def can_manage_record(
    record: DynamicTenantRecord,
    principal_id: str | None,
    is_admin: bool = False,
) -> bool:
    """Return True if principal/admin is allowed to edit/delete this dynamic tenant."""
    if is_admin:
        return True
    pid = str(principal_id or "").strip()
    if not pid or not PRINCIPAL_ID_RE.fullmatch(pid):
        return False
    if not record.owner_id:
        return False
    return pid == record.owner_id


def _is_permission_denied(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 403:
        return True
    msg = str(exc).upper()
    return any(tok in msg for tok in ("403", "PERMISSION_DENIED", "ACCESS DENIED", "FORBIDDEN"))


def _is_not_found(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 404:
        return True
    msg = str(exc).upper()
    return any(tok in msg for tok in ("404", "NOT FOUND", "NOT_FOUND"))


def _is_auth_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 401:
        return True
    cls_names = " ".join(cls.__name__.upper() for cls in type(exc).__mro__)
    if "CREDENTIALS" in cls_names or "UNAUTHENTICATED" in cls_names:
        return True
    msg = str(exc).upper()
    return any(
        tok in msg
        for tok in (
            "COULD NOT AUTOMATICALLY DETERMINE CREDENTIALS",
            "DEFAULTCREDENTIALS",
            "UNAUTHENTICATED",
            "REAUTHENTICATION",
            "REFRESHING ACCESS TOKEN",
            "NO CREDENTIALS",
        )
    )


def _build_bq_diagnostic(
    *,
    status: str,
    project_id: str,
    bq_location: str,
    present_tables: set[str],
    message: str,
    expected_tables: Sequence[str] = CORE_ANALYTICS_TABLES,
) -> dict[str, Any]:
    target_tables = tuple(expected_tables)
    table_rows = [
        {
            "table_id": tbl,
            "ready": tbl in present_tables,
            "status": "ready" if tbl in present_tables else "missing",
        }
        for tbl in target_tables
    ]
    missing_tables = [tbl for tbl in target_tables if tbl not in present_tables]
    ready_count = len(target_tables) - len(missing_tables)
    return {
        "ok": status == "ready",
        "status": status,
        "project_id": project_id,
        "bq_location": bq_location,
        "dataset": "analytics_marts",
        "ready_count": ready_count,
        "total_count": len(target_tables),
        "tables": table_rows,
        "missing_tables": missing_tables,
        "message": message,
    }


def _diagnose_bq_exception(
    exc: Exception,
    project_id: str,
    bq_location: str,
    *,
    expected_tables: Sequence[str] = CORE_ANALYTICS_TABLES,
) -> dict[str, Any]:
    if _is_auth_error(exc):
        return _build_bq_diagnostic(
            status="auth_error",
            project_id=project_id,
            bq_location=bq_location,
            present_tables=set(),
            message=(
                "Google Cloud 認証情報（ADC）が利用できません。"
                "環境変数またはサービスアカウント認証を確認してください。"
            ),
            expected_tables=expected_tables,
        )
    if _is_permission_denied(exc):
        return _build_bq_diagnostic(
            status="forbidden",
            project_id=project_id,
            bq_location=bq_location,
            present_tables=set(),
            message=(
                "BigQuery への読み取り権限がありません（403 Forbidden）。"
                "対象プロジェクトで BigQuery Data Viewer / Metadata Viewer 権限を付与してください。"
            ),
            expected_tables=expected_tables,
        )
    if _is_not_found(exc):
        return _build_bq_diagnostic(
            status="not_found",
            project_id=project_id,
            bq_location=bq_location,
            present_tables=set(),
            message=(
                f"プロジェクト `{project_id}` または `analytics_marts` データセットが"
                "見つかりません（404 Not Found）。"
                "Project ID とデータセット作成状況を確認してください。"
            ),
            expected_tables=expected_tables,
        )
    masked_err, _ = mask_pii_data(str(exc))
    return _build_bq_diagnostic(
        status="error",
        project_id=project_id,
        bq_location=bq_location,
        present_tables=set(),
        message=f"BigQuery 接続テストに失敗しました：{masked_err}",
        expected_tables=expected_tables,
    )


def test_bigquery_connection(
    project_id: str,
    bq_location: str = "asia-northeast1",
    bq_client: Any | None = None,
    *,
    enable_bqml: bool = True,
) -> dict[str, Any]:
    """Perform a zero-byte metadata check on analytics_marts core tables."""
    expected_tables: tuple[str, ...] = (
        CORE_ANALYTICS_TABLES
        if enable_bqml
        else tuple(tbl for tbl in CORE_ANALYTICS_TABLES if tbl not in BQML_ANALYTICS_TABLES)
    )
    try:
        clean_project = validate_gcp_project_id(project_id, allow_empty=False)
    except ValueError:
        return _build_bq_diagnostic(
            status="invalid_input",
            project_id=str(project_id or "").strip(),
            bq_location=str(bq_location or "asia-northeast1").strip() or "asia-northeast1",
            present_tables=set(),
            message=(
                "GCP Project ID の形式が正しくありません"
                "（6〜30文字の小文字英数字・ハイフンのみ使用可能）。"
            ),
            expected_tables=expected_tables,
        )

    try:
        clean_location = _normalize_bq_location(bq_location)
    except ValueError:
        return _build_bq_diagnostic(
            status="invalid_input",
            project_id=clean_project,
            bq_location=str(bq_location or "").strip(),
            present_tables=set(),
            message="BigQuery ロケーションの指定が不正です。",
            expected_tables=expected_tables,
        )

    client = bq_client
    if client is None:
        try:
            client = bigquery.Client(project=clean_project, location=clean_location)
        except Exception as exc:
            return _diagnose_bq_exception(
                exc,
                clean_project,
                clean_location,
                expected_tables=expected_tables,
            )

    dataset_ref = f"{clean_project}.analytics_marts"
    present_tables: set[str] = set()
    use_get_table_fallback = False

    list_tables_fn = getattr(client, "list_tables", None)
    if callable(list_tables_fn):
        try:
            listed = list(list_tables_fn(dataset_ref))
            for item in listed:
                tbl_id = getattr(item, "table_id", None)
                if not tbl_id and isinstance(item, str):
                    tbl_id = item.rsplit(".", maxsplit=1)[-1]
                if tbl_id:
                    present_tables.add(str(tbl_id))
        except (AttributeError, NotImplementedError):
            use_get_table_fallback = True
        except Exception as exc:
            if _is_permission_denied(exc) and callable(getattr(client, "get_table", None)):
                use_get_table_fallback = True
            else:
                return _diagnose_bq_exception(
                    exc,
                    clean_project,
                    clean_location,
                    expected_tables=expected_tables,
                )
    else:
        use_get_table_fallback = True

    if use_get_table_fallback:
        get_table_fn = getattr(client, "get_table", None)
        if not callable(get_table_fn):
            return _build_bq_diagnostic(
                status="error",
                project_id=clean_project,
                bq_location=clean_location,
                present_tables=set(),
                message="BigQuery クライアントがメタデータ参照に対応していません。",
                expected_tables=expected_tables,
            )
        for tbl_name in expected_tables:
            table_ref = f"{dataset_ref}.{tbl_name}"
            try:
                get_table_fn(table_ref)
                present_tables.add(tbl_name)
            except Exception as exc:
                if _is_auth_error(exc) or _is_permission_denied(exc):
                    return _diagnose_bq_exception(
                        exc,
                        clean_project,
                        clean_location,
                        expected_tables=expected_tables,
                    )
                if _is_not_found(exc):
                    msg_upper = str(exc).upper()
                    if "NOT FOUND: PROJECT" in msg_upper or "NOT FOUND: DATASET" in msg_upper:
                        return _diagnose_bq_exception(
                            exc,
                            clean_project,
                            clean_location,
                            expected_tables=expected_tables,
                        )
                    continue
                return _diagnose_bq_exception(
                    exc,
                    clean_project,
                    clean_location,
                    expected_tables=expected_tables,
                )

    ready_count = sum(1 for tbl in expected_tables if tbl in present_tables)
    total_count = len(expected_tables)
    if ready_count == total_count:
        return _build_bq_diagnostic(
            status="ready",
            project_id=clean_project,
            bq_location=clean_location,
            present_tables=present_tables,
            message=(
                f"接続成功：`{dataset_ref}` のコアテーブル {ready_count}/{total_count} 件が"
                "利用可能です。"
            ),
            expected_tables=expected_tables,
        )
    return _build_bq_diagnostic(
        status="partial",
        project_id=clean_project,
        bq_location=clean_location,
        present_tables=present_tables,
        message=(
            f"`{dataset_ref}` への接続を確認しましたが、一部テーブルが未作成です"
            f"（{ready_count}/{total_count} 件利用可能）。"
        ),
        expected_tables=expected_tables,
    )


class TenantRegistryStore:
    """Thread-safe dual-backend dynamic tenant registry and KB document store."""

    def __init__(
        self,
        workspace_store: WorkspaceStore | None = None,
        *,
        bucket_name: str | None = None,
        local_dir: Path | None = None,
        storage_client: Any | None = None,
        project_root: Path | None = None,
    ) -> None:
        if workspace_store is not None and any(
            val is not None for val in (bucket_name, local_dir, storage_client)
        ):
            raise ValueError(
                "Specify either workspace_store or explicit bucket_name/local_dir/storage_client."
            )
        if workspace_store is not None:
            self._workspace_store = workspace_store
        else:
            self._workspace_store = WorkspaceStore(
                bucket_name=bucket_name,
                local_dir=local_dir,
                storage_client=storage_client,
            )
        self._project_root = project_root
        self._lock = threading.RLock()
        self._last_timestamp: datetime.datetime | None = None

    @property
    def backend_name(self) -> str:
        """Return underlying storage backend ('gcs' or 'local')."""
        return str(self._workspace_store.backend_name)

    def _resolved_project_root(self) -> Path:
        root = self._project_root if self._project_root is not None else _tenant_config.PROJECT_ROOT
        return Path(root).resolve()

    def _get_static_game_ids(self) -> frozenset[str]:
        registry_path = self._resolved_project_root() / "games" / "registry.yaml"
        if not registry_path.is_file():
            return frozenset()
        return frozenset(_tenant_config.load_registry(registry_path).keys())

    def _assert_not_static_tenant(self, game_id: str) -> None:
        if game_id in self._get_static_game_ids():
            raise ValueError(
                f"Static built-in tenant {game_id!r} in games/registry.yaml is read-only "
                "and cannot be modified or deleted."
            )

    def _now_jst_iso(self) -> str:
        now = datetime.datetime.now(JST)
        if self._last_timestamp is not None and now <= self._last_timestamp:
            now = self._last_timestamp + datetime.timedelta(microseconds=1)
        self._last_timestamp = now
        return now.isoformat()

    @staticmethod
    def _config_relpath(game_id: str) -> str:
        return f"{_TENANTS_ROOT_PREFIX}/{game_id}/config.json"

    @staticmethod
    def _kb_prefix(game_id: str) -> str:
        return f"{_TENANTS_ROOT_PREFIX}/{game_id}/knowledge_base/"

    @staticmethod
    def _kb_relpath(game_id: str, filename: str) -> str:
        return f"{_TENANTS_ROOT_PREFIX}/{game_id}/knowledge_base/{filename}"

    def _local_root_dir(self) -> Path | None:
        local_dir = getattr(self._workspace_store, "_local_dir", None)
        return Path(local_dir).resolve() if local_dir is not None else None

    def _safe_local_target(self, rel_path: str) -> Path:
        base_dir = self._local_root_dir()
        if base_dir is None:
            raise RuntimeError("Local workspace directory is not configured.")
        target = (base_dir / rel_path).resolve()
        if target == base_dir or not target.is_relative_to(base_dir):
            raise ValueError(f"Unsafe path escaping workspace root: {rel_path!r}.")
        return target

    def _read_text(self, rel_path: str) -> str | None:
        if self.backend_name == "local" and self._local_root_dir() is not None:
            target = self._safe_local_target(rel_path)
            if not target.is_file():
                return None
            return target.read_text(encoding="utf-8")
        return self._workspace_store._read_text(rel_path)

    def _write_text_atomic(
        self,
        rel_path: str,
        text: str,
        *,
        content_type: str = "application/json",
    ) -> None:
        if self.backend_name == "local" and self._local_root_dir() is not None:
            target = self._safe_local_target(rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".tmp_",
                suffix=".part",
                dir=str(target.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                os.replace(tmp_path, target)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return

        bucket = getattr(self._workspace_store, "_bucket", None)
        if bucket is not None:
            blob = bucket.blob(rel_path)
            blob.upload_from_string(text, content_type=content_type)
            return

        self._workspace_store._write_text(rel_path, text)

    def _delete_object(self, rel_path: str) -> bool:
        if self.backend_name == "local" and self._local_root_dir() is not None:
            target = self._safe_local_target(rel_path)
            if not target.is_file():
                return False
            target.unlink()
            return True
        return bool(self._workspace_store._delete_object(rel_path))

    # ------------------------------------------------------------------
    # RBAC Authorization Helpers & Dynamic Tenant CRUD
    # ------------------------------------------------------------------

    def _read_raw_tenant(self, safe_id: str) -> DynamicTenantRecord | None:
        if safe_id in self._get_static_game_ids():
            return None
        raw = self._read_text(self._config_relpath(safe_id))
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            record = DynamicTenantRecord.from_dict(parsed)
        except (json.JSONDecodeError, ValueError, TypeError):
            return None
        return record if record.game_id == safe_id else None

    def _authorize_read(
        self,
        safe_id: str,
        *,
        principal_id: str | None,
        is_admin: bool,
        enforce_ownership: bool,
    ) -> None:
        if not enforce_ownership or is_admin:
            return
        record = self._read_raw_tenant(safe_id)
        if record is None or not can_view_record(record, principal_id, is_admin=False):
            raise PermissionError(f"Permission denied to read tenant {safe_id!r}.")

    def _authorize_manage(
        self,
        safe_id: str,
        *,
        principal_id: str | None,
        is_admin: bool,
        enforce_ownership: bool,
    ) -> None:
        if not enforce_ownership or is_admin:
            return
        record = self._read_raw_tenant(safe_id)
        if record is None or not can_manage_record(record, principal_id, is_admin=False):
            raise PermissionError(f"Permission denied to manage tenant {safe_id!r}.")

    def list_tenants(
        self,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> list[DynamicTenantRecord]:
        """List valid dynamic tenants ordered by game_id ascending, filtered by RBAC if enforced."""
        with self._lock:
            static_ids = self._get_static_game_ids()
            records: list[DynamicTenantRecord] = []
            seen: set[str] = set()

            if self.backend_name == "local" and self._local_root_dir() is not None:
                local_root = self._local_root_dir()
                assert local_root is not None
                tenants_dir = local_root / _TENANTS_ROOT_PREFIX
                if not tenants_dir.is_dir():
                    return []
                for child in sorted(tenants_dir.iterdir()):
                    if not child.is_dir():
                        continue
                    try:
                        gid = validate_dynamic_game_id(child.name)
                    except ValueError:
                        continue
                    if gid in static_ids or gid in seen:
                        continue
                    raw = self._read_text(self._config_relpath(gid))
                    if not raw:
                        continue
                    try:
                        record = DynamicTenantRecord.from_dict(json.loads(raw))
                    except (json.JSONDecodeError, ValueError, TypeError):
                        continue
                    if record.game_id != gid:
                        continue
                    seen.add(gid)
                    records.append(record)
            else:
                bucket = getattr(self._workspace_store, "_bucket", None)
                if bucket is None:
                    return []
                blobs = bucket.list_blobs(prefix=f"{_TENANTS_ROOT_PREFIX}/")
                for blob in blobs:
                    name = str(getattr(blob, "name", "") or "")
                    match = _DYNAMIC_CONFIG_BLOB_RE.fullmatch(name)
                    if not match:
                        continue
                    gid = match.group(1)
                    if gid in static_ids or gid in seen:
                        continue
                    raw = self._read_text(name)
                    if not raw:
                        continue
                    try:
                        record = DynamicTenantRecord.from_dict(json.loads(raw))
                    except (json.JSONDecodeError, ValueError, TypeError):
                        continue
                    if record.game_id != gid:
                        continue
                    seen.add(gid)
                    records.append(record)
                records.sort(key=lambda item: item.game_id)

            if enforce_ownership:
                records = [
                    rec for rec in records if can_view_record(rec, principal_id, is_admin=is_admin)
                ]
            return records

    def get_tenant(
        self,
        game_id: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> DynamicTenantRecord | None:
        """Load one dynamic tenant record by game_id, enforcing RBAC read access if enabled."""
        safe_id = validate_dynamic_game_id(game_id)
        with self._lock:
            record = self._read_raw_tenant(safe_id)
            if record is None:
                return None
            if enforce_ownership and not can_view_record(record, principal_id, is_admin=is_admin):
                raise PermissionError(f"Permission denied to access tenant {safe_id!r}.")
            return record

    def upsert_tenant(
        self,
        record: DynamicTenantRecord | Mapping[str, Any] | None = None,
        *,
        game_id: str | None = None,
        display_name: str | None = None,
        gcp_project_id: str = "",
        bq_location: str = "asia-northeast1",
        base_currency: str = "JPY",
        timezone: str = "Asia/Tokyo",
        focus_stages: Sequence[str] | str = (),
        alert_thresholds: Mapping[str, int | float] | None = None,
        appstore_watchlist_keywords: Sequence[str] | str = (),
        allow_external_llm_fallback: bool = True,
        enable_bqml: bool = True,
        enabled: bool = True,
        owner_id: str | None = None,
        member_ids: Sequence[str] | str | None = None,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> DynamicTenantRecord:
        """Create or update a dynamic tenant configuration atomically with optional RBAC."""
        owner_explicit = False
        members_explicit = False
        if isinstance(record, DynamicTenantRecord):
            candidate = record
            owner_explicit = bool(candidate.owner_id)
            members_explicit = True
        elif isinstance(record, Mapping):
            candidate = DynamicTenantRecord.from_dict(record)
            owner_explicit = "owner_id" in record and bool(
                str(record.get("owner_id") or "").strip()
            )
            members_explicit = "member_ids" in record
        elif game_id is not None:
            owner_explicit = owner_id is not None
            members_explicit = member_ids is not None
            candidate = DynamicTenantRecord(
                game_id=game_id,
                display_name=str(display_name or "").strip(),
                gcp_project_id=gcp_project_id,
                bq_location=bq_location,
                base_currency=base_currency,
                timezone=timezone,
                focus_stages=_normalize_str_tuple(focus_stages, field_name="focus_stages"),
                alert_thresholds=_normalize_alert_thresholds(alert_thresholds),
                appstore_watchlist_keywords=_normalize_str_tuple(
                    appstore_watchlist_keywords,
                    field_name="appstore_watchlist_keywords",
                ),
                allow_external_llm_fallback=allow_external_llm_fallback,
                enable_bqml=enable_bqml,
                enabled=enabled,
                owner_id=owner_id or "",
                member_ids=_normalize_member_ids(member_ids),
            )
        else:
            raise ValueError("Provide a DynamicTenantRecord, mapping, or explicit game_id.")

        clean_actor_pid = ""
        if principal_id is not None and str(principal_id).strip():
            clean_actor_pid = validate_principal_id(principal_id, allow_empty=False)

        with self._lock:
            self._assert_not_static_tenant(candidate.game_id)
            existing = self._read_raw_tenant(candidate.game_id)

            if enforce_ownership:
                if not is_admin and not clean_actor_pid:
                    raise PermissionError(
                        "Authenticated principal_id is required when ownership "
                        "enforcement is enabled."
                    )
                if existing is None:
                    if not is_admin:
                        if owner_explicit and candidate.owner_id != clean_actor_pid:
                            raise PermissionError(
                                "Non-admin users cannot create tenants owned by another user."
                            )
                        effective_owner_id = clean_actor_pid
                    else:
                        if owner_explicit:
                            effective_owner_id = candidate.owner_id
                        else:
                            effective_owner_id = clean_actor_pid
                    effective_member_ids = candidate.member_ids if members_explicit else ()
                else:
                    if not can_manage_record(existing, clean_actor_pid, is_admin=is_admin):
                        raise PermissionError(
                            f"Permission denied to modify tenant {candidate.game_id!r}."
                        )
                    if not is_admin:
                        if owner_explicit and candidate.owner_id != existing.owner_id:
                            raise PermissionError(
                                "Only administrators can assign or reassign tenant ownership."
                            )
                        effective_owner_id = existing.owner_id
                    else:
                        effective_owner_id = (
                            candidate.owner_id if owner_explicit else existing.owner_id
                        )
                    effective_member_ids = (
                        candidate.member_ids if members_explicit else existing.member_ids
                    )
            else:
                if existing is None:
                    effective_owner_id = candidate.owner_id if owner_explicit else clean_actor_pid
                    effective_member_ids = candidate.member_ids if members_explicit else ()
                else:
                    effective_owner_id = candidate.owner_id if owner_explicit else existing.owner_id
                    effective_member_ids = (
                        candidate.member_ids if members_explicit else existing.member_ids
                    )

            now_iso = self._now_jst_iso()
            created_at = (
                existing.created_at_jst
                if existing is not None and existing.created_at_jst
                else (candidate.created_at_jst or now_iso)
            )
            persisted = DynamicTenantRecord(
                game_id=candidate.game_id,
                display_name=candidate.display_name,
                gcp_project_id=candidate.gcp_project_id,
                bq_location=candidate.bq_location,
                base_currency=candidate.base_currency,
                timezone=candidate.timezone,
                focus_stages=candidate.focus_stages,
                alert_thresholds=candidate.alert_thresholds,
                appstore_watchlist_keywords=candidate.appstore_watchlist_keywords,
                allow_external_llm_fallback=candidate.allow_external_llm_fallback,
                enable_bqml=candidate.enable_bqml,
                enabled=candidate.enabled,
                created_at_jst=created_at,
                updated_at_jst=now_iso,
                owner_id=effective_owner_id,
                member_ids=effective_member_ids,
            )
            self._write_text_atomic(
                self._config_relpath(persisted.game_id),
                json.dumps(persisted.to_dict(), ensure_ascii=False, indent=2),
                content_type="application/json",
            )
            return persisted

    def delete_tenant(
        self,
        game_id: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> bool:
        """Delete a dynamic tenant and its uploaded KB files; enforce ownership if enabled."""
        safe_id = validate_dynamic_game_id(game_id)
        with self._lock:
            self._assert_not_static_tenant(safe_id)
            if enforce_ownership:
                existing = self._read_raw_tenant(safe_id)
                if existing is None:
                    return False
                if not can_manage_record(existing, principal_id, is_admin=is_admin):
                    raise PermissionError(f"Permission denied to delete tenant {safe_id!r}.")
            deleted_any = False

            for kb_meta in self.list_kb_files(safe_id):
                fname = str(kb_meta.get("filename") or "")
                if fname and self._delete_object(self._kb_relpath(safe_id, fname)):
                    deleted_any = True

            if self._delete_object(self._config_relpath(safe_id)):
                deleted_any = True

            if self.backend_name == "local" and self._local_root_dir() is not None:
                local_root = self._local_root_dir()
                assert local_root is not None
                tenant_dir = local_root / _TENANTS_ROOT_PREFIX / safe_id
                kb_dir = tenant_dir / "knowledge_base"
                if kb_dir.is_dir():
                    try:
                        kb_dir.rmdir()
                    except OSError:
                        pass
                if tenant_dir.is_dir():
                    try:
                        tenant_dir.rmdir()
                    except OSError:
                        pass

            return deleted_any

    # ------------------------------------------------------------------
    # Dynamic Tenant Knowledge Base CRUD
    # ------------------------------------------------------------------

    def list_kb_files(
        self,
        game_id: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> list[dict[str, Any]]:
        """List uploaded KB document metadata (.md/.txt) for a dynamic tenant."""
        safe_id = validate_dynamic_game_id(game_id)
        with self._lock:
            self._authorize_read(
                safe_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            prefix = self._kb_prefix(safe_id)
            entries: list[dict[str, Any]] = []

            if self.backend_name == "local" and self._local_root_dir() is not None:
                local_root = self._local_root_dir()
                assert local_root is not None
                kb_dir = local_root / _TENANTS_ROOT_PREFIX / safe_id / "knowledge_base"
                if not kb_dir.is_dir():
                    return []
                for path in sorted(kb_dir.iterdir()):
                    if not path.is_file():
                        continue
                    try:
                        safe_name = validate_kb_filename(path.name)
                    except ValueError:
                        continue
                    raw_text = path.read_text(encoding="utf-8")
                    entries.append(
                        {
                            "filename": safe_name,
                            "size_bytes": len(raw_text.encode("utf-8")),
                            "char_count": len(raw_text),
                        }
                    )
                return entries

            bucket = getattr(self._workspace_store, "_bucket", None)
            if bucket is None:
                return []
            for blob in bucket.list_blobs(prefix=prefix):
                blob_name = str(getattr(blob, "name", "") or "")
                if not blob_name.startswith(prefix):
                    continue
                rel_name = blob_name[len(prefix) :]
                if not rel_name or "/" in rel_name or "\\" in rel_name:
                    continue
                try:
                    safe_name = validate_kb_filename(rel_name)
                except ValueError:
                    continue
                raw_text = self._read_text(blob_name) or ""
                entries.append(
                    {
                        "filename": safe_name,
                        "size_bytes": len(raw_text.encode("utf-8")),
                        "char_count": len(raw_text),
                    }
                )
            entries.sort(key=lambda item: item["filename"])
            return entries

    def read_kb_file(
        self,
        game_id: str,
        filename: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> str | None:
        """Read one PII-masked KB document for a dynamic tenant, or None if missing."""
        safe_id = validate_dynamic_game_id(game_id)
        safe_name = validate_kb_filename(filename)
        with self._lock:
            self._authorize_read(
                safe_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            raw = self._read_text(self._kb_relpath(safe_id, safe_name))
            if raw is None:
                return None
            masked, _ = mask_pii_data(raw.strip())
            return masked

    def save_kb_file(
        self,
        game_id: str,
        filename: str,
        content_text: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> dict[str, Any]:
        """Validate, mask PII, enforce size/count limits, and persist one KB document."""
        safe_id = validate_dynamic_game_id(game_id)
        safe_name = validate_kb_filename(filename)
        if not isinstance(content_text, str):
            raise ValueError("Knowledge base content must be UTF-8 text.")

        raw_stripped = content_text.strip()
        if not raw_stripped:
            raise ValueError(f"Knowledge base file {safe_name!r} cannot be empty.")

        raw_bytes_len = len(content_text.encode("utf-8"))
        if raw_bytes_len > MAX_KB_FILE_BYTES:
            raise ValueError(
                f"Knowledge base file {safe_name!r} is {raw_bytes_len:,} bytes, "
                f"exceeding the {MAX_KB_FILE_BYTES // 1024} KB limit."
            )

        masked_text, masked_count = mask_pii_data(raw_stripped)
        masked_bytes_len = len(masked_text.encode("utf-8"))
        if masked_bytes_len > MAX_KB_FILE_BYTES:
            raise ValueError(
                f"Sanitized KB file {safe_name!r} exceeds the {MAX_KB_FILE_BYTES // 1024} KB limit."
            )

        with self._lock:
            self._assert_not_static_tenant(safe_id)
            self._authorize_manage(
                safe_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            existing_files = {item["filename"] for item in self.list_kb_files(safe_id)}
            if safe_name not in existing_files and len(existing_files) >= MAX_KB_FILES_PER_TENANT:
                raise ValueError(
                    f"Maximum KB file limit ({MAX_KB_FILES_PER_TENANT}) reached for {safe_id!r}."
                )

            content_type = (
                "text/markdown; charset=utf-8"
                if safe_name.lower().endswith(".md")
                else "text/plain; charset=utf-8"
            )
            self._write_text_atomic(
                self._kb_relpath(safe_id, safe_name),
                masked_text,
                content_type=content_type,
            )

        return {
            "game_id": safe_id,
            "filename": safe_name,
            "size_bytes": masked_bytes_len,
            "pii_masked_count": masked_count,
        }

    def delete_kb_file(
        self,
        game_id: str,
        filename: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> bool:
        """Delete one KB document from a dynamic tenant."""
        safe_id = validate_dynamic_game_id(game_id)
        safe_name = validate_kb_filename(filename)
        with self._lock:
            self._assert_not_static_tenant(safe_id)
            self._authorize_manage(
                safe_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            return self._delete_object(self._kb_relpath(safe_id, safe_name))

    def read_all_kb_docs(
        self,
        game_id: str,
        *,
        principal_id: str | None = None,
        is_admin: bool = False,
        enforce_ownership: bool = False,
    ) -> list[dict[str, str]]:
        """Read all PII-masked KB documents for a dynamic tenant sorted by filename."""
        safe_id = validate_dynamic_game_id(game_id)
        with self._lock:
            self._authorize_read(
                safe_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            files = self.list_kb_files(safe_id)
            docs: list[dict[str, str]] = []
            for item in files:
                fname = str(item["filename"])
                raw = self._read_text(self._kb_relpath(safe_id, fname))
                if raw is None:
                    continue
                masked, _ = mask_pii_data(raw.strip())
                if masked:
                    docs.append({"filename": fname, "content": masked})
            return docs


__all__ = [
    "ALLOWED_KB_EXTENSIONS",
    "BQML_ANALYTICS_TABLES",
    "CORE_ANALYTICS_TABLES",
    "DEFAULT_ALERT_THRESHOLDS",
    "DYNAMIC_GAME_ID_RE",
    "GCP_PROJECT_ID_RE",
    "MAX_KB_FILES_PER_TENANT",
    "MAX_KB_FILE_BYTES",
    "MAX_MEMBER_IDS_PER_TENANT",
    "PRINCIPAL_ID_RE",
    "SUPPORTED_BQ_LOCATIONS",
    "SUPPORTED_CURRENCIES",
    "SUPPORTED_TIMEZONES",
    "DynamicTenantRecord",
    "TenantRegistryStore",
    "can_manage_record",
    "can_view_record",
    "test_bigquery_connection",
    "validate_dynamic_game_id",
    "validate_gcp_project_id",
    "validate_kb_filename",
    "validate_principal_id",
]
