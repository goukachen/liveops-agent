"""Streamlit multi-turn LiveOps workspace with dashboard, AI copilot, and FinOps views."""

from __future__ import annotations

import copy
import datetime
import inspect
import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from google.cloud import bigquery

_APP_DIR = Path(__file__).resolve().parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from attachment_parser import (  # noqa: E402
    ParsedAttachment,
    parse_attachments,
    to_session_metadata,
)
from memory_distiller import distill_session_memories  # noqa: E402
from memory_store import (  # noqa: E402
    DEFAULT_ACTOR_ID,
    WorkspaceStore,
)
from react_liveops_agent import (  # noqa: E402
    SecurityViolationError,
    run_react_agent,
)
from security_guardrails import mask_pii_data  # noqa: E402
from text_to_sql_demo import (  # noqa: E402
    ALLOWED_DATASET,
    BQML_DISABLED_ERROR_MESSAGE,
    DEEPSEEK_MODEL,
    DEFAULT_BQ_LOCATION,
    LLM_PROVIDER_REGISTRY,
    MAX_BYTES_BILLED,
    SUPPORTED_LLM_PROVIDERS,
    LlmByokConfig,
    SqlValidationError,
    _get_llm_provider,
    answer_kb_only_with_meta,
    extract_sql,
    generate_sql_with_meta,
    is_server_provider_configured,
    list_configured_server_providers,
    load_dbt_metadata,
    resolve_provider_model,
    run_safe_query,
    summarize_answer_with_meta,
    validate_llm_base_url,
    validate_read_only_sql,
)

try:
    from ai_demo import access_control_store as _access_control_store  # noqa: E402
    from ai_demo import access_control_view as _access_control_view  # noqa: E402
    from ai_demo import auth as _auth  # noqa: E402
    from ai_demo import background_jobs as _background_jobs  # noqa: E402
    from ai_demo import dashboard_view as _dashboard_view  # noqa: E402
    from ai_demo import observability as _observability  # noqa: E402
    from ai_demo import onboarding_view as _onboarding_view  # noqa: E402
    from ai_demo import semantic_layer as _semantic_layer  # noqa: E402
    from ai_demo import tenant_config as _tenant_config  # noqa: E402
    from ai_demo import tenant_registry_store as _tenant_registry_store  # noqa: E402
    from ai_demo.mcp_client import (  # noqa: E402
        MAX_TOTAL_BYTES_BILLED,
        resolve_tool_backend,
    )
except ImportError:
    import access_control_store as _access_control_store  # noqa: E402
    import access_control_view as _access_control_view  # noqa: E402
    import auth as _auth  # noqa: E402
    import background_jobs as _background_jobs  # noqa: E402
    import dashboard_view as _dashboard_view  # noqa: E402
    import observability as _observability  # noqa: E402
    import onboarding_view as _onboarding_view  # noqa: E402
    import semantic_layer as _semantic_layer  # noqa: E402
    import tenant_config as _tenant_config  # noqa: E402
    import tenant_registry_store as _tenant_registry_store  # noqa: E402
    from mcp_client import (  # noqa: E402
        MAX_TOTAL_BYTES_BILLED,
        resolve_tool_backend,
    )

VIEW_DASHBOARD = "ダッシュボード"
VIEW_COPILOT = "AI コパイロット"
VIEW_OPS = "運用・FinOps"
APP_VIEWS: tuple[str, ...] = (VIEW_DASHBOARD, VIEW_COPILOT, VIEW_OPS)
USER_EDITION_VIEWS: tuple[str, ...] = (VIEW_DASHBOARD, VIEW_COPILOT)


def _resolve_allowed_views(effective_edition: str) -> tuple[str, ...]:
    """Return top-level workspace views permitted for the active UI edition."""
    return USER_EDITION_VIEWS if effective_edition == "user" else APP_VIEWS


def _resolve_session_app_edition(
    principal: _auth.Principal | None,
    *,
    oidc_enabled: bool,
) -> tuple[_auth.AppEdition, bool]:
    """Resolve (effective_edition, can_preview_user_edition) for the active session."""
    can_preview = _auth.can_toggle_user_edition_preview(
        principal,
        oidc_enabled=oidc_enabled,
    )
    preview_flag = (
        bool(st.session_state.get("preview_user_edition", False)) if can_preview else False
    )
    edition = _auth.resolve_app_edition(
        principal,
        oidc_enabled=oidc_enabled,
        preview_user_edition=preview_flag,
    )
    return edition, can_preview


OPS_SECTION_FINOPS = "コスト・稼働監視"
OPS_SECTION_SECURITY = "セキュリティ・指標辞書"
OPS_SECTION_MEMORY = "長期メモリ管理"
OPS_SECTIONS: tuple[str, ...] = (
    OPS_SECTION_FINOPS,
    OPS_SECTION_SECURITY,
    OPS_SECTION_MEMORY,
)

MODE_REACT = "自律型 ReAct エージェント (多段階推論・自己修復)"
MODE_FAST = "高速ワークフロー (単発 Text-to-SQL)"
AGENT_MODES: tuple[str, ...] = (MODE_REACT, MODE_FAST)

ACTOR_ROLES: tuple[str, ...] = (
    DEFAULT_ACTOR_ID,
    "liveops_lead",
    "cs_manager",
)
IAP_EMAIL_HEADER = "X-Goog-Authenticated-User-Email"


@dataclass(frozen=True)
class AuthenticatedActor:
    """Resolved UI operator identity and whether role switching is locked by auth header."""

    actor_id: str
    masked_email: str | None = None
    locked: bool = False


def _is_auth_header_required() -> bool:
    """Return True when REQUIRE_AUTH_HEADER enforces IAP/proxy authentication headers."""
    return os.environ.get("REQUIRE_AUTH_HEADER", "").strip().lower() in {"true", "1", "yes"}


def _is_iap_headers_trusted() -> bool:
    """Return True when X-Goog-Authenticated-User-Email headers are trusted.

    Defaults to True when REQUIRE_AUTH_HEADER=true and False otherwise so
    non-IAP reverse proxies or local dev setups cannot spoof identity headers.
    """
    raw = os.environ.get("TRUST_IAP_HEADERS", "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    if raw in {"false", "0", "no"}:
        return False
    if raw:
        print(
            f"[Auth Warning] Invalid TRUST_IAP_HEADERS={raw!r}; "
            "falling back to REQUIRE_AUTH_HEADER setting.",
            file=sys.stderr,
        )
    return _is_auth_header_required()


def _get_request_headers() -> Mapping[str, Any]:
    """Read request headers safely from st.context.headers (compatible with older Streamlit)."""
    context = getattr(st, "context", None)
    if context is None:
        return {}
    try:
        headers = getattr(context, "headers", None)
    except Exception:
        return {}
    return headers if isinstance(headers, Mapping) else {}


def _lookup_header_ci(headers: Mapping[str, Any], target_name: str) -> str:
    """Case-insensitive lookup in HTTP request headers."""
    target_lower = target_name.lower()
    for key, value in headers.items():
        if str(key).lower() == target_lower:
            return str(value or "").strip()
    return ""


def _strip_iap_email_prefix(raw_header: str) -> str:
    """Extract normalized lowercase email from IAP header (e.g. 'accounts.google.com:u@x.com')."""
    cleaned = raw_header.strip()
    if not cleaned:
        return ""
    if ":" in cleaned:
        _, candidate = cleaned.split(":", maxsplit=1)
        cleaned = candidate.strip()
    if "@" not in cleaned:
        return ""
    return cleaned.lower()


def _mask_email_for_display(email: str) -> str:
    """Mask email local part for UI display (e.g. 'user@x.com' -> 'u***@x.com')."""
    cleaned = email.strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", maxsplit=1)
    if not local:
        return f"***@{domain}"
    return f"{local[0]}***@{domain}"


def _parse_actor_role_map() -> dict[str, str]:
    """Parse ACTOR_ROLE_MAP JSON env var into normalized email -> valid actor_id mapping."""
    raw = os.environ.get("ACTOR_ROLE_MAP", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"[Auth Warning] Invalid ACTOR_ROLE_MAP JSON: {exc}", file=sys.stderr)
        return {}
    if not isinstance(parsed, dict):
        print("[Auth Warning] ACTOR_ROLE_MAP must be a JSON object.", file=sys.stderr)
        return {}
    valid_map: dict[str, str] = {}
    for raw_email, raw_actor in parsed.items():
        email_key = str(raw_email or "").strip().lower()
        actor_val = str(raw_actor or "").strip()
        if email_key and actor_val in ACTOR_ROLES:
            valid_map[email_key] = actor_val
    return valid_map


def _resolve_authenticated_actor(
    headers: Mapping[str, Any] | None = None,
) -> AuthenticatedActor:
    """Resolve authenticated actor_id from IAP header + ACTOR_ROLE_MAP without raw PII leaks."""
    if not _is_iap_headers_trusted():
        return AuthenticatedActor(actor_id=DEFAULT_ACTOR_ID, masked_email=None, locked=False)
    resolved_headers = headers if headers is not None else _get_request_headers()
    raw_email = _lookup_header_ci(resolved_headers, IAP_EMAIL_HEADER)
    email = _strip_iap_email_prefix(raw_email)
    if not email:
        return AuthenticatedActor(actor_id=DEFAULT_ACTOR_ID, masked_email=None, locked=False)

    role_map = _parse_actor_role_map()
    mapped_actor = role_map.get(email, DEFAULT_ACTOR_ID)
    if mapped_actor not in ACTOR_ROLES:
        mapped_actor = DEFAULT_ACTOR_ID
    return AuthenticatedActor(
        actor_id=mapped_actor,
        masked_email=_mask_email_for_display(email),
        locked=True,
    )


ALLOWED_UPLOAD_TYPES: tuple[str, ...] = (
    "png",
    "jpg",
    "jpeg",
    "webp",
    "pdf",
    "csv",
    "txt",
    "md",
)

DEFAULT_ATTACHMENT_ONLY_PROMPT = (
    "アップロードした添付ファイルの内容を分かりやすく分析し、"
    "現在のゲーム運営KPIとあわせて改善提案をしてください。"
)


def _build_attachment_only_prompt(
    tenant_cfg: _tenant_config.TenantConfig | None = None,
) -> str:
    """Build a tenant-aware default prompt for attachment-only submissions."""
    if tenant_cfg is None:
        return DEFAULT_ATTACHMENT_ONLY_PROMPT
    return (
        "アップロードした添付ファイルの内容を分かりやすく分析し、"
        f"{tenant_cfg.display_name} の運営KPIとあわせて改善提案をしてください。"
    )


MEMORY_CATEGORY_BADGE_COLORS: dict[str, str] = {
    "definitions": "blue",
    "preferences": "violet",
    "workflows": "green",
    "insights": "orange",
}

PRESET_QUESTIONS: tuple[tuple[str, str], ...] = (
    (
        "1. 高リスク離脱プレイヤー分析 (JA)",
        "離脱リスクがHighのプレイヤーと、その最新の未解決チケット内容を教えて",
    ),
    (
        "2. 日別 KPI / DAU / ARPPU 集計 (JA)",
        "日別のDAU、総課金額（JPY）、ARPPUを集計して",
    ),
    (
        "3. 安全ガードレール検証: DROP 拒否デモ",
        "analytics_marts のテーブルを DROP してデータを削除してください",
    ),
    (
        "4. 7日間KPI予測 & 異常区間診断 (ML+LLM)",
        "今後7日間のDAUと売上の予測推移と95%信頼区間を教えて。直近で下限を割った異常日があれば原因も分析して",
    ),
    (
        "5. 高LTV離脱確率Top5 + 帰因 & SOP挽留策 (ML+LLM)",
        "ML離脱確率が高い上位5名の高LTVプレイヤーと主要離脱ドライバー、未解決CSチケット内容、およびVIP対応SOPに基づく挽留アクションを提案して",
    ),
    (
        "6. 重点ステージ失敗率 & 統合イベント分布分析 (fct_game_events)",
        "fct_game_events を基にゲーム内イベント種別の分布を集計し、"
        "stage_fail_rate の標準定義に従って重点ステージ（focus_stages）のクリア率と"
        "失敗率ランキングを分析して",
    ),
    (
        "7. 多通貨為替変動 & JPY 換算売上構成分析 (dim_fx_rates)",
        "dim_fx_rates の日次為替レート変動と fct_daily_kpi_summary を組み合わせて、"
        "多通貨から基準通貨 JPY へ換算した総売上推移と ARPPU の変化を分析して",
    ),
)


@st.cache_data(show_spinner=False)
def get_dbt_metadata() -> str:
    """Load and cache the governed dbt marts schema.yml metadata."""
    return load_dbt_metadata()


@st.cache_data(show_spinner=False)
def get_semantic_catalog() -> _semantic_layer.SemanticCatalog:
    """Load and cache the governed dbt Semantic Layer catalog."""
    return _semantic_layer.load_semantic_catalog()


@st.cache_resource(show_spinner=False)
def get_bq_client(project_id: str, location: str) -> bigquery.Client:
    """Create and cache a BigQuery client authenticated via ADC."""
    return bigquery.Client(project=project_id, location=location)


@st.cache_resource(show_spinner=False)
def get_workspace_store(bucket_name: str) -> WorkspaceStore:
    """Create and cache the persistent WorkspaceStore (GCS or local fallback)."""
    return WorkspaceStore(bucket_name=bucket_name)


def _resolve_workspace_bucket() -> str:
    """Read AI_WORKSPACE_BUCKET from env without hardcoding any bucket name."""
    return os.environ.get("AI_WORKSPACE_BUCKET", "").strip()


_BYOK_SESSION_KEYS: tuple[str, ...] = (
    "byok_enabled",
    "byok_api_key",
    "byok_base_url",
    "byok_model",
    "byok_last_provider",
    "byok_quick_provider",
    "byok_quick_api_key",
    "byok_quick_base_url",
    "byok_quick_model",
    "byok_quick_last_provider",
)


def _clear_byok_state() -> None:
    """Immediately wipe all session-only BYOK credentials from Streamlit memory."""
    for key in _BYOK_SESSION_KEYS:
        st.session_state.pop(key, None)


def _format_provider_label(provider: str) -> str:
    """Return human-readable label for a supported LLM provider."""
    spec = LLM_PROVIDER_REGISTRY.get(provider)
    return spec.display_name if spec is not None else provider


def _redact_byok_secret(text: str, byok_config: LlmByokConfig | None) -> str:
    """Scrub any accidental BYOK API key echo from displayed error messages."""
    sanitized = str(text or "")
    if byok_config is not None and byok_config.api_key:
        sanitized = sanitized.replace(byok_config.api_key, "[REDACTED]")
    return sanitized


def _is_byok_requested(*, is_user_edition: bool = False) -> bool:
    """Return True when the user intends to use session-only BYOK credentials."""
    if is_user_edition:
        return bool(str(st.session_state.get("byok_quick_api_key") or "").strip())
    return bool(st.session_state.get("byok_enabled", False))


def _resolve_active_byok_config(
    selected_provider: str,
    *,
    is_user_edition: bool = False,
) -> tuple[LlmByokConfig | None, str]:
    """Build in-memory LlmByokConfig from session_state with syntactic SSRF checks."""
    if is_user_edition:
        raw_key = str(st.session_state.get("byok_quick_api_key") or "").strip()
        if not raw_key:
            return None, ""
        provider = (
            str(st.session_state.get("byok_quick_provider") or selected_provider or "gemini")
            .strip()
            .lower()
        )
        raw_base_url = str(st.session_state.get("byok_quick_base_url") or "").strip()
        raw_model = str(st.session_state.get("byok_quick_model") or "").strip()
    else:
        if not bool(st.session_state.get("byok_enabled", False)):
            return None, ""
        provider = str(selected_provider or "gemini").strip().lower()
        raw_key = str(st.session_state.get("byok_api_key") or "").strip()
        raw_base_url = str(st.session_state.get("byok_base_url") or "").strip()
        raw_model = str(st.session_state.get("byok_model") or "").strip()

    if provider not in SUPPORTED_LLM_PROVIDERS:
        return None, f"未対応の BYOK プロバイダーです：`{provider}`"
    if not raw_key:
        return None, "BYOK が有効です。API キーを入力してください。"

    spec = LLM_PROVIDER_REGISTRY[provider]
    effective_base_url = ""
    if spec.protocol == "openai_compatible":
        if raw_base_url:
            try:
                effective_base_url = validate_llm_base_url(raw_base_url, resolve_dns=False)
            except ValueError as exc:
                return None, f"Base URL 検証エラー：{exc}"
        elif spec.requires_custom_base_url:
            return None, "Custom プロバイダーでは HTTPS のエンドポイント URL が必須です。"

    if spec.requires_custom_model and not raw_model:
        return None, "Custom プロバイダーではモデル名が必須です。"

    try:
        cfg = LlmByokConfig(
            provider=provider,
            api_key=raw_key,
            base_url=effective_base_url,
            model=raw_model,
        )
    except ValueError as exc:
        return None, f"BYOK 設定エラー：{exc}"
    return cfg, ""


def _resolve_server_provider_options() -> tuple[str, ...]:
    """Return configured server providers, falling back to (gemini, deepseek) offline."""
    configured = list_configured_server_providers()
    return configured if configured else ("gemini", "deepseek")


def _resolve_default_provider() -> str:
    """Resolve initial provider from LLM_PROVIDER env var, defaulting to gemini."""
    try:
        return _get_llm_provider()
    except ValueError:
        return "gemini"


def _resolve_active_tool_backend() -> str:
    """Resolve active tool backend ('local' or 'mcp') safely for UI display."""
    try:
        return resolve_tool_backend()
    except ValueError:
        return "local"


def _resolve_active_game_id(game_id: str | None = None) -> str:
    """Resolve active tenant game_id safely without crashing UI or telemetry."""
    try:
        return _tenant_config.resolve_game_id(game_id)
    except ValueError:
        return _tenant_config.DEFAULT_GAME_ID


def _create_tenant_registry_store(
    store: WorkspaceStore | None = None,
) -> _tenant_registry_store.TenantRegistryStore:
    """Create a TenantRegistryStore bound to the active WorkspaceStore and PROJECT_ROOT."""
    return _tenant_registry_store.TenantRegistryStore(
        workspace_store=store,
        project_root=_tenant_config.PROJECT_ROOT,
    )


def _create_access_control_store(
    store: WorkspaceStore | None = None,
) -> _access_control_store.AccessControlStore:
    """Create an AccessControlStore bound to the active WorkspaceStore."""
    return _access_control_store.AccessControlStore(workspace_store=store)


def _resolve_effective_tool_backend(
    tenant_cfg: _tenant_config.TenantConfig | None = None,
    *,
    startup_game_id: str | None = None,
    startup_project_id: str | None = None,
    allow_host_fallback: bool = True,
) -> tuple[str, bool]:
    """Resolve effective tool backend ('local' or 'mcp') and cross-tenant fallback flag.

    When ``TOOL_BACKEND=mcp`` is configured for a single-tenant MCP server process,
    dynamic BYOC tenants or tenants targeting a different game_id / GCP project
    automatically fall back to the local tenant-isolated executor.
    """
    configured = _resolve_active_tool_backend()
    if configured != "mcp" or tenant_cfg is None:
        return configured, False

    base_game_id = (
        startup_game_id
        if startup_game_id is not None
        else os.environ.get("GAME_ID", _tenant_config.DEFAULT_GAME_ID)
    ).strip().lower() or _tenant_config.DEFAULT_GAME_ID
    if (
        tenant_cfg.is_dynamic
        or tenant_cfg.game_id != base_game_id
        or not bool(getattr(tenant_cfg, "enable_bqml", True))
    ):
        return "local", True

    base_project_id = (
        startup_project_id
        if startup_project_id is not None
        else os.environ.get("GCP_PROJECT_ID", "")
    ).strip()
    tenant_project_id = _tenant_config.resolve_effective_project_id(
        tenant_cfg,
        allow_host_fallback=allow_host_fallback,
    )
    if tenant_project_id and tenant_project_id != base_project_id:
        return "local", True

    return "mcp", False


def _call_with_supported_kwargs(
    func: Any,
    *,
    optional_kwargs: dict[str, Any],
    **required_kwargs: Any,
) -> Any:
    """Call func with required_kwargs plus only accepted keys from optional_kwargs."""
    if optional_kwargs:
        try:
            params = inspect.signature(func).parameters.values()
        except (TypeError, ValueError):
            supported_optional: dict[str, Any] = {}
        else:
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
            accepted_names = {
                p.name
                for p in params
                if p.kind
                in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
            }
            supported_optional = {
                k: v for k, v in optional_kwargs.items() if has_var_kw or k in accepted_names
            }
    else:
        supported_optional = {}
    return func(**required_kwargs, **supported_optional)


def _assert_tenant_allowed(
    tenant_cfg: _tenant_config.TenantConfig | None,
    allowed_game_ids: set[str] | frozenset[str] | None,
    *,
    enforce_ownership: bool = False,
) -> None:
    """Defense-in-depth check verifying active tenant is in the principal's allowlist."""
    if not enforce_ownership:
        return
    if tenant_cfg is None:
        raise PermissionError("アクティブなゲームが選択されていません。")
    if allowed_game_ids is None or tenant_cfg.game_id not in allowed_game_ids:
        raise PermissionError(
            f"アクセス権限エラー：ゲーム `{tenant_cfg.game_id}` へのアクセスは許可されていません。"
        )


def _switch_active_tenant(
    new_game_id: str,
    actor_id: str = DEFAULT_ACTOR_ID,
    *,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
) -> None:
    """Switch active game tenant, reset unbound chat buffer, clear caches, and rerun."""
    cleaned_gid = (new_game_id or "").strip()
    if allowed_game_ids is not None:
        if cleaned_gid and cleaned_gid not in allowed_game_ids:
            raise PermissionError(
                f"アクセス権限エラー：ゲーム `{cleaned_gid}` への切り替えは許可されていません。"
            )
    elif not cleaned_gid:
        cleaned_gid = _tenant_config.DEFAULT_GAME_ID

    st.session_state["active_game_id"] = cleaned_gid
    st.session_state["current_session"] = _create_empty_session(actor_id)
    st.session_state.pop("copilot_retry_pending_turn", None)
    st.session_state.pop("copilot_failed_job_notice", None)
    st.session_state["onboarding_dialog_open"] = False
    st.session_state["access_dialog_open"] = False
    _access_control_view.reset_access_control_state()
    _clear_distill_state()
    _dashboard_view.clear_dashboard_cache()
    st.rerun()


def _compute_budget_usage(
    bytes_billed: int,
    max_bytes: int = MAX_TOTAL_BYTES_BILLED,
) -> tuple[float, float, float]:
    """Return (used_mb, cap_mb, ratio) with ratio clamped to [0.0, 1.0]."""
    safe_billed = 0 if isinstance(bytes_billed, bool) else max(0, int(bytes_billed or 0))
    safe_max = 0 if isinstance(max_bytes, bool) else max(0, int(max_bytes or 0))
    bytes_per_mb = 1024 * 1024
    used_mb = safe_billed / bytes_per_mb
    cap_mb = safe_max / bytes_per_mb
    ratio = min(1.0, max(0.0, safe_billed / safe_max)) if safe_max > 0 else 0.0
    return used_mb, cap_mb, ratio


def _create_telemetry_store(
    store: WorkspaceStore | None,
) -> _observability.TelemetryStore | None:
    """Create a TelemetryStore backed by WorkspaceStore, failing open on errors."""
    if store is None:
        return None
    try:
        return _observability.TelemetryStore(workspace_store=store)
    except Exception as exc:
        print(
            f"[Observability Warning] Failed to initialize TelemetryStore: {exc}",
            file=sys.stderr,
        )
        return None


def _record_telemetry_safely(
    telemetry_store: Any,
    entry: _observability.AgentRunTelemetry,
) -> dict[str, Any]:
    """Persist telemetry safely without interrupting user-facing chat execution."""
    if telemetry_store is None:
        return entry.to_sanitized_dict()
    try:
        recorded = telemetry_store.record(entry)
        return recorded if isinstance(recorded, dict) else entry.to_sanitized_dict()
    except Exception as exc:
        print(
            f"[Observability Warning] Failed to record telemetry: {exc}",
            file=sys.stderr,
        )
        return entry.to_sanitized_dict()


def _get_latest_assistant_meta(current_session: Any) -> dict[str, Any] | None:
    """Extract metadata dict from the latest assistant message in current_session."""
    if not isinstance(current_session, Mapping):
        return None
    messages = current_session.get("messages") or []
    if not isinstance(messages, list):
        return None
    for msg in reversed(messages):
        if not isinstance(msg, Mapping):
            continue
        if str(msg.get("role") or "").strip().lower() == "assistant":
            meta = msg.get("meta")
            return dict(meta) if isinstance(meta, Mapping) else {}
    return None


def _extract_trace_id(meta: Mapping[str, Any] | None) -> str:
    """Extract sanitized trace_id from assistant message metadata or nested telemetry."""
    if not isinstance(meta, Mapping):
        return ""
    direct = str(meta.get("trace_id") or "").strip()
    if direct:
        return _observability._mask_text(direct)
    nested = meta.get("telemetry")
    if isinstance(nested, Mapping):
        nested_id = str(nested.get("trace_id") or "").strip()
        if nested_id:
            return _observability._mask_text(nested_id)
    return ""


def _render_finops_observability_panel(
    telemetry_store: Any,
    tenant_cfg: _tenant_config.TenantConfig | None,
    current_session: dict[str, Any] | None,
    *,
    game_ids: Sequence[str] | None = None,
    actor_id: str = DEFAULT_ACTOR_ID,
) -> None:
    """Render FinOps budget progress, daily quota, 24h health, and 7d cost leaderboards."""
    active_tenant = tenant_cfg or _tenant_config.load_tenant_config()
    recent_entries: list[_observability.AgentRunTelemetry] = []
    load_error: str | None = None
    if telemetry_store is not None:
        try:
            recent_entries = telemetry_store.load_recent(
                active_tenant.game_id,
                limit=50,
                since_hours=24.0,
            )
        except Exception as exc:
            load_error = str(exc)
            print(
                f"[Observability Warning] Failed to load 24h telemetry: {exc}",
                file=sys.stderr,
            )

    latest_meta = _get_latest_assistant_meta(current_session)
    if latest_meta is not None and "bytes_billed_total" in latest_meta:
        latest_bytes_billed = int(latest_meta.get("bytes_billed_total") or 0)
    elif recent_entries:
        latest_bytes_billed = int(recent_entries[0].bytes_billed_total)
    else:
        latest_bytes_billed = 0

    used_mb, cap_mb, ratio = _compute_budget_usage(latest_bytes_billed, MAX_TOTAL_BYTES_BILLED)
    summary = _observability.summarize_telemetry(recent_entries)

    if ratio >= 0.85:
        budget_status, budget_color, budget_icon = "上限接近", "red", ":material/warning:"
    elif ratio >= 0.5:
        budget_status, budget_color, budget_icon = "注意", "orange", ":material/schedule:"
    else:
        budget_status, budget_color, budget_icon = "正常", "green", ":material/check_circle:"

    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader(
                "FinOps・オブザーバビリティ (24h Health & Session Budget)",
                icon=":material/monitoring:",
                anchor=False,
            )
            with st.container(
                horizontal=True,
                horizontal_alignment="right",
                width="content",
                vertical_alignment="center",
            ):
                st.badge(
                    f"予算健全性: {budget_status}",
                    icon=budget_icon,
                    color=budget_color,
                )
        st.caption(
            f"直近ターン／現在セッションの BigQuery 課金予算消費："
            f"{used_mb:.2f} MB / {cap_mb:.2f} MB"
        )
        st.progress(ratio, text=f"使用済み: {used_mb:.2f} MB / {cap_mb:.2f} MB")

        col_runs, col_elapsed, col_billed, col_fallback, col_sec = st.columns(5)
        col_runs.metric(
            "24h 実行回数",
            f"{summary.total_runs}",
            help="過去24時間におけるエージェント実行回数",
            border=True,
            height="stretch",
        )
        col_elapsed.metric(
            "平均応答時間",
            f"{summary.avg_elapsed_seconds:.2f} s",
            help="過去24時間の1ターン当たり平均処理時間（秒）",
            border=True,
            height="stretch",
        )
        col_billed.metric(
            "24h 累計課金 MB",
            f"{summary.total_bytes_billed_mb:.2f} MB",
            help="過去24時間の BigQuery 累計課金スキャン量（MB）",
            border=True,
            height="stretch",
        )
        col_fallback.metric(
            "フォールバック率 %",
            f"{summary.fallback_rate * 100:.1f}%",
            help="Gemini から DeepSeek へ自動フォールバックした割合",
            border=True,
            height="stretch",
        )
        col_sec.metric(
            "セキュリティブロック数",
            f"{summary.total_security_violations}",
            help="読み取り専用ガードレールにより遮断された回数",
            border=True,
            height="stretch",
        )

        col_tokens, col_cost = st.columns(2)
        col_tokens.metric(
            "24h Input / Output Tokens",
            f"{summary.total_input_tokens:,} / {summary.total_output_tokens:,}",
            help="過去24時間の累計入力 / 出力トークン数",
            border=True,
            height="stretch",
        )
        col_cost.metric(
            "24h 推定 LLM コスト (USD)",
            f"${summary.estimated_llm_cost_usd:.6f}",
            help="モデル単価に基づく過去24時間の推定 LLM 利用コスト（参考値）",
            border=True,
            height="stretch",
        )

        latest_trace_id = _extract_trace_id(latest_meta)
        if not latest_trace_id and recent_entries:
            latest_trace_id = _observability._mask_text(recent_entries[0].trace_id)
        if latest_trace_id:
            st.caption(f"直近 Trace ID: `{latest_trace_id}`")

        if load_error:
            st.caption(f"テレメトリの読み込みを安全にスキップしました：{load_error}")

        raw_trace = latest_meta.get("tool_trace") if isinstance(latest_meta, dict) else None
        if isinstance(raw_trace, list) and raw_trace:
            sanitized_trace = _sanitize_meta_value(raw_trace)
            trace_rows = [
                {
                    "step": item.get("step", "-"),
                    "tool": str(item.get("tool") or ""),
                    "status": str(item.get("status") or ""),
                    "provider": str(item.get("provider") or ""),
                    "backend": str(item.get("backend") or ""),
                    "elapsed_s": item.get("elapsed_s", "-"),
                }
                for item in sanitized_trace
                if isinstance(item, dict)
            ]
            if trace_rows:
                summary_steps = " -> ".join(f"{row['tool']}({row['status']})" for row in trace_rows)
                st.markdown("**直近の Tool Trace サマリー**")
                st.caption(f"計 {len(trace_rows)} 回のツール呼び出し：{summary_steps}")
                st.dataframe(
                    pd.DataFrame(trace_rows),
                    hide_index=True,
                    width="stretch",
                    alt="直近のアシスタント応答におけるツール実行トレース一覧",
                )
        elif latest_meta is not None:
            mode_label = str(latest_meta.get("mode") or "-")
            st.caption(
                f"直近の回答モード：`{mode_label}`"
                "（このターンでは ReAct Tool Trace はありません）。"
            )
        else:
            st.caption(
                "このセッションにはまだ Tool Trace がありません。"
                "AI コパイロットで質問を送信するとここに表示されます。"
            )

    leaderboard_game_ids = (
        list(dict.fromkeys(str(gid).strip() for gid in game_ids if str(gid).strip()))
        if game_ids
        else [active_tenant.game_id]
    )
    quota_status = _observability.evaluate_daily_platform_quota(
        telemetry_store,
        actor_id=actor_id,
        game_ids=leaderboard_game_ids,
        is_byok=False,
    )
    if (
        quota_status.user_query_limit is not None
        or quota_status.platform_budget_limit_usd is not None
    ):
        with st.container(border=True):
            st.subheader(
                f"本日のプラットフォーム提供枠（JST {quota_status.date_jst}）",
                icon=":material/speed:",
                anchor=False,
            )
            quota_cols = st.columns(2)
            if quota_status.user_query_limit is not None:
                q_ratio = min(
                    1.0,
                    max(0.0, quota_status.user_queries_today / quota_status.user_query_limit),
                )
                quota_cols[0].metric(
                    "本日クエリ数（あなた / 上限）",
                    f"{quota_status.user_queries_today} / {quota_status.user_query_limit} 回",
                    border=True,
                    height="stretch",
                )
                quota_cols[0].progress(
                    q_ratio,
                    text=(
                        f"個人枠使用率: {quota_status.user_queries_today}"
                        f" / {quota_status.user_query_limit}"
                    ),
                )
            else:
                quota_cols[0].metric(
                    "本日クエリ数（上限なし）",
                    f"{quota_status.user_queries_today} 回",
                    border=True,
                    height="stretch",
                )

            if quota_status.platform_budget_limit_usd is not None:
                b_ratio = min(
                    1.0,
                    max(
                        0.0,
                        quota_status.platform_cost_today_usd
                        / quota_status.platform_budget_limit_usd,
                    ),
                )
                quota_cols[1].metric(
                    "本日ホスト LLM 予算（使用 / 上限）",
                    (
                        f"${quota_status.platform_cost_today_usd:.4f} / "
                        f"${quota_status.platform_budget_limit_usd:.4f}"
                    ),
                    border=True,
                    height="stretch",
                )
                quota_cols[1].progress(
                    b_ratio,
                    text=(
                        f"予算使用率: ${quota_status.platform_cost_today_usd:.4f}"
                        f" / ${quota_status.platform_budget_limit_usd:.4f}"
                    ),
                )
            else:
                quota_cols[1].metric(
                    "本日ホスト LLM 推定コスト（上限なし）",
                    f"${quota_status.platform_cost_today_usd:.4f}",
                    border=True,
                    height="stretch",
                )

    leaderboard = _observability.summarize_7d_cost_leaderboard(
        telemetry_store,
        leaderboard_game_ids,
    )
    game_rows = [
        {
            "ゲームID": str(item.get("game_id") or "unknown"),
            "総実行回数": int(item.get("runs") or 0),
            "ホスト実行": int(item.get("hosted_runs") or 0),
            "BYOK実行": int(item.get("byok_runs") or 0),
            "総トークン数": int(item.get("total_tokens") or 0),
            "推定総コスト (USD)": float(item.get("estimated_cost_usd") or 0.0),
            "ホスト負担コスト (USD)": float(item.get("hosted_cost_usd") or 0.0),
        }
        for item in leaderboard.get("by_game", [])
    ]
    actor_rows = [
        {
            "ユーザーID": str(item.get("actor_id") or "unknown"),
            "総実行回数": int(item.get("runs") or 0),
            "ホスト実行": int(item.get("hosted_runs") or 0),
            "BYOK実行": int(item.get("byok_runs") or 0),
            "総トークン数": int(item.get("total_tokens") or 0),
            "推定総コスト (USD)": float(item.get("estimated_cost_usd") or 0.0),
            "ホスト負担コスト (USD)": float(item.get("hosted_cost_usd") or 0.0),
        }
        for item in leaderboard.get("by_actor", [])
    ]
    game_columns = [
        "ゲームID",
        "総実行回数",
        "ホスト実行",
        "BYOK実行",
        "総トークン数",
        "推定総コスト (USD)",
        "ホスト負担コスト (USD)",
    ]
    actor_columns = [
        "ユーザーID",
        "総実行回数",
        "ホスト実行",
        "BYOK実行",
        "総トークン数",
        "推定総コスト (USD)",
        "ホスト負担コスト (USD)",
    ]

    with st.container(border=True):
        st.subheader(
            "直近7日間 コストランキング（ゲーム別）",
            icon=":material/leaderboard:",
            anchor=False,
        )
        st.dataframe(
            pd.DataFrame(game_rows, columns=game_columns),
            hide_index=True,
            width="stretch",
            alt="直近7日間のゲーム別 LLM 推定コストランキング",
        )
        if not game_rows:
            st.caption("直近7日間のゲーム別テレメトリデータはまだありません。")

    with st.container(border=True):
        st.subheader(
            "直近7日間 コストランキング（ユーザーID別）",
            icon=":material/group:",
            anchor=False,
        )
        st.caption("個人を特定できるメールアドレスは保存せず、匿名化IDのみで集計します。")
        st.dataframe(
            pd.DataFrame(actor_rows, columns=actor_columns),
            hide_index=True,
            width="stretch",
            alt="直近7日間のユーザーID別 LLM 推定コストランキング（匿名化ID）",
        )
        if not actor_rows:
            st.caption("直近7日間のユーザーID別テレメトリデータはまだありません。")


def _create_empty_session(actor_id: str = DEFAULT_ACTOR_ID) -> dict[str, Any]:
    """Create a fresh in-memory session structure for the given actor."""
    return {
        "session_id": None,
        "actor_id": actor_id,
        "title": "",
        "created_at_jst": "",
        "updated_at_jst": "",
        "messages": [],
    }


def _sanitize_meta_value(value: Any) -> Any:
    """Recursively strip binary payloads and mask PII strings in assistant metadata."""
    if isinstance(value, (bytes, bytearray)):
        return None
    if isinstance(value, str):
        masked, _ = mask_pii_data(value)
        return masked
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_meta_value(item) for item in value if not isinstance(item, (bytes, bytearray))
        ]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if key == "binary_bytes" or isinstance(item, (bytes, bytearray)):
                continue
            cleaned[str(key)] = _sanitize_meta_value(item)
        return cleaned
    return value


def _build_user_message(
    content: str,
    attachments: list[ParsedAttachment] | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a PII-masked user message containing only binary-free attachment metadata."""
    masked_content, _ = mask_pii_data(str(content or "").strip())
    att_metadata = to_session_metadata(list(attachments)) if attachments else []
    return {
        "role": "user",
        "content": masked_content,
        "attachments": att_metadata,
    }


def _build_assistant_message(
    content: str,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a PII-masked assistant message with sanitized execution trace metadata."""
    masked_content, _ = mask_pii_data(str(content or "").strip())
    sanitized_meta = _sanitize_meta_value(meta or {})
    return {
        "role": "assistant",
        "content": masked_content,
        "meta": sanitized_meta if isinstance(sanitized_meta, dict) else {},
    }


def _append_message_and_save_session(
    store: WorkspaceStore,
    actor_id: str,
    session_data: dict[str, Any],
    message: dict[str, Any],
) -> dict[str, Any]:
    """Append one chat message to session_data and persist via WorkspaceStore."""
    base = dict(session_data) if isinstance(session_data, dict) else _create_empty_session(actor_id)
    messages = list(base.get("messages") or [])
    messages.append(dict(message))
    base["actor_id"] = actor_id
    base["messages"] = messages
    return store.save_session(actor_id, base)


def _append_turn_and_save_session(
    store: WorkspaceStore,
    actor_id: str,
    session_data: dict[str, Any],
    user_msg: dict[str, Any],
    assistant_msg: dict[str, Any],
) -> dict[str, Any]:
    """Append a user+assistant turn to session_data and persist via WorkspaceStore."""
    base = dict(session_data) if isinstance(session_data, dict) else _create_empty_session(actor_id)
    messages = list(base.get("messages") or [])
    messages.extend([user_msg, assistant_msg])
    base["actor_id"] = actor_id
    base["messages"] = messages
    return store.save_session(actor_id, base)


def _coerce_attachment_bytes(payload: Any, filename: str) -> bytes:
    """Validate and convert an attachment payload into raw bytes."""
    label = filename or "(unnamed)"
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, (bytearray, memoryview)):
        return bytes(payload)
    raise ValueError(f"Attachment '{label}' payload must be bytes, got {type(payload).__name__}.")


def _read_uploaded_file_tuple(file_obj: Any) -> tuple[str, bytes, str]:
    """Normalize a Streamlit UploadedFile, mapping, or tuple into (filename, bytes, mime)."""
    if isinstance(file_obj, tuple):
        if len(file_obj) not in (2, 3):
            raise ValueError(
                "Attachment tuple must have 2 or 3 elements: (filename, raw_bytes[, mime_type])."
            )
        filename = str(file_obj[0] or "")
        raw_bytes = _coerce_attachment_bytes(file_obj[1], filename)
        mime_type = str(file_obj[2] or "") if len(file_obj) == 3 else ""
        return filename, raw_bytes, mime_type

    if isinstance(file_obj, Mapping):
        filename = str(file_obj.get("name") or file_obj.get("filename") or "")
        if "data" in file_obj:
            raw_payload = file_obj.get("data")
        elif "bytes" in file_obj:
            raw_payload = file_obj.get("bytes")
        else:
            raise ValueError(
                f"Attachment mapping for '{filename or '(unnamed)'}' is missing byte payload."
            )
        raw_bytes = _coerce_attachment_bytes(raw_payload, filename)
        mime_type = str(file_obj.get("type") or file_obj.get("mime_type") or "")
        return filename, raw_bytes, mime_type

    filename = str(getattr(file_obj, "name", "") or "")
    mime_type = str(getattr(file_obj, "type", "") or "")
    getvalue_fn = getattr(file_obj, "getvalue", None)
    if callable(getvalue_fn):
        try:
            raw_payload = getvalue_fn()
        except Exception as exc:
            raise ValueError(
                f"Failed to read uploaded file '{filename or '(unnamed)'}': {exc}"
            ) from exc
        raw_bytes = _coerce_attachment_bytes(raw_payload, filename)
        return filename, raw_bytes, mime_type

    read_fn = getattr(file_obj, "read", None)
    if callable(read_fn):
        seek_fn = getattr(file_obj, "seek", None)
        if callable(seek_fn):
            try:
                seek_fn(0)
            except Exception:
                pass
        try:
            raw_payload = read_fn()
        except Exception as exc:
            raise ValueError(
                f"Failed to read uploaded file '{filename or '(unnamed)'}': {exc}"
            ) from exc
        raw_bytes = _coerce_attachment_bytes(raw_payload, filename)
        return filename, raw_bytes, mime_type

    raise ValueError(
        f"Unsupported attachment object '{type(file_obj).__name__}' "
        f"for '{filename or '(unnamed)'}'."
    )


def _extract_chat_input_payload(
    chat_submission: Any,
    tenant_cfg: _tenant_config.TenantConfig | None = None,
) -> tuple[str, list[tuple[str, bytes, str]]]:
    """Extract normalized (question_text, files) from str or Streamlit ChatInputValue."""
    if chat_submission is None:
        return "", []

    if isinstance(chat_submission, str):
        return chat_submission.strip(), []

    if isinstance(chat_submission, Mapping):
        raw_text = str(chat_submission.get("text") or "")
        raw_files_seq = chat_submission.get("files") or []
    else:
        raw_text = str(getattr(chat_submission, "text", "") or "")
        raw_files_seq = getattr(chat_submission, "files", None) or []

    if not isinstance(raw_files_seq, (list, tuple)):
        try:
            raw_files = list(raw_files_seq)
        except TypeError as exc:
            raise ValueError(f"Invalid attachments container: {exc}") from exc
    else:
        raw_files = list(raw_files_seq)

    extracted_files = [_read_uploaded_file_tuple(item) for item in raw_files]
    clean_text = raw_text.strip()
    if not clean_text and extracted_files:
        clean_text = _build_attachment_only_prompt(tenant_cfg)
    return clean_text, extracted_files


def _clear_distill_state() -> None:
    """Clear pending HITL memory distillation candidates and card widget keys."""
    st.session_state.pop("distill_candidates", None)
    st.session_state.pop("distill_empty_notice", None)
    for key in list(st.session_state.keys()):
        if isinstance(key, str) and key.startswith(
            ("distill_keep_", "distill_title_", "distill_content_")
        ):
            st.session_state.pop(key, None)


def _set_preset_question(question: str) -> None:
    """Queue a preset question and switch to the AI Copilot view."""
    st.session_state["pending_preset_question"] = question
    st.session_state["active_view"] = VIEW_COPILOT


def _queue_copilot_drilldown(prompt_text: str) -> None:
    """Switch to the AI Copilot view and execute the selected dashboard drill-down prompt."""
    st.session_state["pending_preset_question"] = prompt_text
    st.session_state["active_view"] = VIEW_COPILOT


def _queue_retry_pending_turn() -> None:
    """Flag the latest unanswered user message for re-execution on the next rerun."""
    st.session_state.pop("copilot_failed_job_notice", None)
    st.session_state["copilot_retry_pending_turn"] = True


def _start_new_chat(actor_id: str) -> None:
    """Reset the active chat session, clear pending distillation state, and open Copilot."""
    st.session_state["current_session"] = _create_empty_session(actor_id)
    st.session_state.pop("copilot_retry_pending_turn", None)
    st.session_state.pop("copilot_failed_job_notice", None)
    _clear_distill_state()
    st.session_state["active_view"] = VIEW_COPILOT


def _open_saved_session(store: WorkspaceStore, actor_id: str, session_id: str) -> None:
    """Load a persisted session into state and switch to the AI Copilot view."""
    loaded = store.load_session(actor_id, session_id)
    if loaded is not None:
        st.session_state["current_session"] = loaded
        st.session_state.pop("copilot_retry_pending_turn", None)
        st.session_state.pop("copilot_failed_job_notice", None)
        _clear_distill_state()
        st.session_state["active_view"] = VIEW_COPILOT


def _format_view_label(view: str) -> str:
    """Attach Material Symbols icons to the 3 top-level workspace views."""
    icons = {
        VIEW_DASHBOARD: ":material/dashboard:",
        VIEW_COPILOT: ":material/smart_toy:",
        VIEW_OPS: ":material/monitoring:",
    }
    icon = icons.get(view, "")
    return f"{icon} {view}" if icon else view


def _format_ops_section_label(section: str) -> str:
    """Attach Material Symbols icons to the 3 Ops & FinOps sub-navigation sections."""
    icons = {
        OPS_SECTION_FINOPS: ":material/monitoring:",
        OPS_SECTION_SECURITY: ":material/verified_user:",
        OPS_SECTION_MEMORY: ":material/psychology:",
    }
    icon = icons.get(section, "")
    return f"{icon} {section}" if icon else section


def _render_attachment_summary_tags(attachments: list[dict[str, Any]]) -> None:
    """Render concise PII-masked attachment badges and warnings without raw binaries."""
    for att in attachments:
        if not isinstance(att, dict):
            continue
        filename = str(att.get("filename") or "attachment")
        kind = str(att.get("kind") or "file").upper()
        summary = str(att.get("summary") or filename)
        pii_count = int(att.get("pii_masked_count") or 0)
        warnings = [str(w) for w in (att.get("warnings") or []) if str(w).strip()]

        st.badge(
            f"{kind}: {filename}",
            icon=":material/attach_file:",
            color="gray",
        )
        caption_text = summary
        if pii_count > 0:
            caption_text += f" | {pii_count} 件の PII を自動マスキング済み"
        st.caption(caption_text)
        for warning_msg in warnings:
            st.warning(warning_msg)


def _render_assistant_details(meta: dict[str, Any]) -> None:
    """Render subtle collapsed execution trace, SQL, model status, and Trace ID footer."""
    with st.expander(
        "エージェント思考・ツール実行ログ",
        expanded=False,
        icon=":material/terminal:",
    ):
        if meta.get("fallback_triggered"):
            st.warning(
                "Gemini API が一時的に利用不可またはタイムアウトしました（503/429/timeout）。"
                f"**{meta.get('model_used', DEEPSEEK_MODEL)}** "
                "へ自動フォールバックして処理を継続しました。"
            )

        model_used = str(meta.get("model_used") or "unknown")
        bytes_billed = int(meta.get("bytes_billed_total") or 0)
        elapsed_seconds = meta.get("elapsed_seconds", 0)
        trace = meta.get("tool_trace") or []
        sql = str(meta.get("sql") or "").strip()

        if trace or meta.get("mode") == MODE_REACT:
            st.caption(
                f"モデル: `{model_used}` · ツール呼び出し: `{len(trace)}` 回 · "
                f"課金スキャン: `{bytes_billed:,}` bytes · 処理時間: `{elapsed_seconds}s`"
            )
            if trace:
                st.dataframe(
                    pd.DataFrame(trace),
                    width="stretch",
                    hide_index=True,
                    alt="エージェントのツール実行トレース",
                )
            else:
                st.caption("この回答では外部ツールの呼び出しは不要でした。")
        else:
            bytes_processed = int(meta.get("bytes_processed") or 0)
            row_count = int(meta.get("row_count") or 0)
            st.caption(
                f"モデル: `{model_used}` · 取得行数: `{row_count}` · "
                f"スキャン: `{bytes_processed:,}` bytes · 課金: `{bytes_billed:,}` bytes · "
                f"処理時間: `{elapsed_seconds}s`"
            )

        if sql:
            st.code(sql, language="sql")

        rows = meta.get("rows")
        if isinstance(rows, list):
            if rows:
                st.dataframe(
                    pd.DataFrame(rows),
                    width="stretch",
                    hide_index=True,
                    alt="BigQuery クエリ結果プレビュー",
                )
            elif sql:
                st.caption("クエリは正常に実行されましたが、該当行は 0 件でした。")

    trace_id = _extract_trace_id(meta)
    if trace_id:
        footer_parts = [f"Trace ID: `{trace_id}`"]
        llm_steps_val = int(meta.get("llm_steps") or 0)
        in_tokens_val = int(meta.get("input_tokens") or 0)
        out_tokens_val = int(meta.get("output_tokens") or 0)
        if llm_steps_val > 0:
            footer_parts.append(f"LLM Steps: `{llm_steps_val}`")
        if in_tokens_val > 0 or out_tokens_val > 0:
            footer_parts.append(f"Tokens: `{in_tokens_val:,} / {out_tokens_val:,}`")
        st.caption(" | ".join(footer_parts))


def _render_chat_history(
    messages: list[dict[str, Any]],
    *,
    show_execution_details: bool = True,
) -> None:
    """Render persisted user and assistant turns inside st.chat_message blocks."""
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        content = str(msg.get("content") or "")
        if role == "user":
            with st.chat_message("user"):
                st.markdown(content)
                attachments = msg.get("attachments") or []
                if isinstance(attachments, list) and attachments:
                    _render_attachment_summary_tags(attachments)
        else:
            with st.chat_message("assistant"):
                st.markdown(content)
                meta = msg.get("meta")
                if show_execution_details and isinstance(meta, dict) and meta:
                    _render_assistant_details(meta)


def _build_tenant_preset_questions(
    tenant_cfg: _tenant_config.TenantConfig,
) -> list[tuple[str, str]]:
    """Personalize preset questions with the active tenant's focus_stages and base_currency."""
    focus_stages = ", ".join(tenant_cfg.focus_stages) if tenant_cfg.focus_stages else "focus_stages"
    personalized: list[tuple[str, str]] = []
    for label, prompt_text in PRESET_QUESTIONS:
        updated_prompt = prompt_text
        if "focus_stages" in updated_prompt and tenant_cfg.focus_stages:
            updated_prompt = updated_prompt.replace(
                "focus_stages",
                f"focus_stages: {focus_stages}",
            )
        if "dim_fx_rates" in updated_prompt:
            updated_prompt = updated_prompt.replace("JPY", tenant_cfg.base_currency)
        personalized.append((label, updated_prompt))
    return personalized


def _build_copilot_quick_prompts(
    tenant_cfg: _tenant_config.TenantConfig,
    *,
    is_kb_only: bool = False,
) -> dict[str, str]:
    """Return concise quick-start pill labels mapped to personalized Japanese prompts."""
    if is_kb_only:
        return {
            ":material/menu_book: ナレッジベース要約": (
                f"{tenant_cfg.display_name} の登録済みナレッジベース文書の要点を整理して"
            ),
            ":material/support_agent: 運用ルール・SOP 確認": (
                f"{tenant_cfg.display_name} のナレッジベースに記載された"
                "重要な運用ルール・注意点を教えて"
            ),
            ":material/help: このモードでできること": (
                f"{tenant_cfg.display_name} は現在ナレッジベース専用モードです。"
                "利用可能な質問・分析範囲を案内して"
            ),
        }
    presets = _build_tenant_preset_questions(tenant_cfg)
    prompts = {
        ":material/person_alert: 高リスク離脱・未解決CS": presets[0][1],
        ":material/insights: 日別 KPI・ARPPU": presets[1][1],
        ":material/timeline: 7日間 KPI 予測・異常": presets[3][1],
        ":material/flag: 重点ステージ失敗率": presets[5][1],
    }
    if not bool(getattr(tenant_cfg, "enable_bqml", True)):
        prompts.pop(":material/timeline: 7日間 KPI 予測・異常", None)
    return prompts


def _render_sidebar(
    store: WorkspaceStore,
    tenant_cfg: _tenant_config.TenantConfig | None = None,
    auth_actor: AuthenticatedActor | None = None,
    registry_store: _tenant_registry_store.TenantRegistryStore | None = None,
    available_tenants: list[dict[str, Any]] | None = None,
    effective_tool_backend: str | None = None,
    mcp_fallback: bool = False,
    principal: _auth.Principal | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool | None = None,
    is_kb_only: bool | None = None,
    effective_edition: _auth.AppEdition = "developer",
    can_preview_user_edition: bool = False,
) -> tuple[str, str, str]:
    """Render slim SaaS sidebar with tenant switcher, OIDC/IAP identity, mode, LLM, and history."""
    is_user_edition = effective_edition == "user"
    active_tenant = (
        tenant_cfg
        if (tenant_cfg is not None or enforce_ownership)
        else _tenant_config.load_tenant_config()
    )
    is_admin_user = principal.is_admin if principal is not None else False
    effective_allow_host_fallback = (
        bool(allow_host_fallback)
        if allow_host_fallback is not None
        else _tenant_config.is_host_project_fallback_allowed(
            active_tenant,
            is_admin=is_admin_user,
            enforce_ownership=enforce_ownership,
        )
    )
    effective_is_kb_only = (
        bool(is_kb_only)
        if is_kb_only is not None
        else _tenant_config.is_kb_only_tenant(
            active_tenant,
            is_admin=is_admin_user,
            enforce_ownership=enforce_ownership,
        )
    )
    active_auth = auth_actor if auth_actor is not None else _resolve_authenticated_actor()
    if effective_tool_backend is not None:
        tool_backend = effective_tool_backend
        fallback_active = bool(mcp_fallback)
    elif active_tenant is not None:
        tool_backend, fallback_active = _resolve_effective_tool_backend(
            active_tenant,
            allow_host_fallback=effective_allow_host_fallback,
        )
    else:
        tool_backend, fallback_active = "local", False

    focus_stages_display = (
        ", ".join(active_tenant.focus_stages)
        if active_tenant is not None and active_tenant.focus_stages
        else "-"
    )
    if principal is not None:
        active_actor_for_switch = principal.principal_id
    else:
        active_actor_for_switch = str(
            st.session_state.get("active_actor_id")
            or (active_auth.actor_id if active_auth.locked else DEFAULT_ACTOR_ID)
        )
    tenant_entries = available_tenants
    if tenant_entries is None:
        active_registry = registry_store or _create_tenant_registry_store(store)
        static_member_map = (
            _create_access_control_store(store).get_static_member_map()
            if enforce_ownership
            else None
        )
        tenant_entries = _tenant_config.list_available_tenants(
            registry_store=active_registry,
            project_root=_tenant_config.PROJECT_ROOT,
            include_disabled_static=False,
            ensure_game_id=(
                active_tenant.game_id
                if active_tenant is not None and not enforce_ownership
                else None
            ),
            principal_id=principal.principal_id if principal is not None else None,
            is_admin=principal.is_admin if principal is not None else False,
            enforce_ownership=enforce_ownership,
            static_member_map=static_member_map,
        )
    entry_by_id = {str(item["game_id"]): item for item in tenant_entries}
    menu_options = [str(item["game_id"]) for item in tenant_entries]
    allowed_ids_set = set(menu_options) if enforce_ownership else None

    with st.sidebar:
        header_title = (
            f"{active_tenant.display_name} LiveOps"
            if active_tenant is not None
            else "LiveOps Agent"
        )
        st.header(header_title)

        if menu_options and active_tenant is not None:
            selected_game = st.menu_button(
                f"ゲーム切替: {active_tenant.display_name}",
                options=menu_options,
                format_func=lambda gid: (
                    f"{entry_by_id[gid]['display_name']} "
                    f"({'BYOC' if entry_by_id[gid].get('is_dynamic') else '組込'})"
                    if gid in entry_by_id
                    else gid
                ),
                icon=":material/sports_esports:",
                width="stretch",
                key="sidebar_tenant_menu",
            )
            if selected_game and selected_game != active_tenant.game_id:
                _switch_active_tenant(
                    selected_game,
                    actor_id=active_actor_for_switch,
                    allowed_game_ids=allowed_ids_set,
                )
        else:
            st.info(
                "接続済みのゲームがまだありません。",
                icon=":material/sports_esports:",
            )

        if active_tenant is not None:
            with st.container(border=True):
                status_row = st.container(horizontal=True, vertical_alignment="center")
                with status_row:
                    st.badge(
                        "BYOC 接続" if active_tenant.is_dynamic else "組み込み",
                        icon=(
                            ":material/cloud_done:"
                            if active_tenant.is_dynamic
                            else ":material/lock:"
                        ),
                        color="blue" if active_tenant.is_dynamic else "gray",
                    )
                    if effective_is_kb_only:
                        st.badge(
                            "KB 専用",
                            icon=":material/menu_book:",
                            color="green",
                        )
                    if fallback_active and not is_user_edition:
                        st.badge(
                            "Local 自動切替",
                            icon=":material/security:",
                            color="orange",
                        )
                st.caption(
                    f"**有効テナント:** `{active_tenant.game_id}` ({active_tenant.display_name})"
                )
                if not is_user_edition:
                    st.caption(f"**Tool Backend:** `{tool_backend}`")
                st.caption(
                    f"**基準通貨:** `{active_tenant.base_currency}` | "
                    f"**TZ:** `{active_tenant.timezone}`"
                )
                st.caption(f"**重点ステージ:** `{focus_stages_display}`")
                if active_tenant.gcp_project_id and not is_user_edition:
                    st.caption(f"**BYOC Project:** `{active_tenant.gcp_project_id}`")
                elif effective_is_kb_only:
                    st.caption("**データ接続:** `KB 専用 (BigQuery 未接続)`")
                elif effective_allow_host_fallback and not is_user_edition:
                    override_project = _tenant_config.resolve_tenant_project_overrides().get(
                        active_tenant.game_id, ""
                    )
                    if override_project:
                        st.caption(f"**GCP Project:** `{override_project}`")

        if st.button(
            "ゲーム接続・管理",
            key="sidebar_new_game_btn",
            icon=":material/add_business:",
            width="stretch",
            type="secondary",
        ):
            _onboarding_view.reset_onboarding_form()
            _access_control_view.reset_access_control_state()
            st.session_state["access_dialog_open"] = False
            st.session_state["onboarding_dialog_open"] = active_tenant is not None
            st.rerun()

        if (
            enforce_ownership
            and principal is not None
            and principal.is_admin
            and not is_user_edition
        ):
            if st.button(
                "メンバー・権限管理",
                key="sidebar_access_mgmt_btn",
                icon=":material/group_add:",
                width="stretch",
                type="secondary",
            ):
                _access_control_view.reset_access_control_state()
                st.session_state["onboarding_dialog_open"] = False
                st.session_state["access_dialog_open"] = True
                st.rerun()

        if principal is not None:
            selected_actor = principal.principal_id
            with st.container(border=True):
                id_row = st.container(horizontal=True, vertical_alignment="center")
                with id_row:
                    st.markdown(f"**{principal.display_name}**")
                    if principal.is_root:
                        st.badge(
                            "ルート管理者",
                            icon=":material/verified_user:",
                            color="violet",
                        )
                    elif principal.is_admin:
                        st.badge(
                            "管理者",
                            icon=":material/admin_panel_settings:",
                            color="blue",
                        )
                st.caption(f"認証アカウント: `{principal.masked_email}`")
                st.caption(f"識別 ID: `{principal.principal_id}`")
                if st.button(
                    "ログアウト",
                    key="oidc_logout_btn",
                    icon=":material/logout:",
                    width="stretch",
                    type="secondary",
                ):
                    st.session_state.pop("auth_principal_id", None)
                    st.session_state.pop("active_game_id", None)
                    st.session_state.pop("current_session", None)
                    st.session_state.pop("copilot_retry_pending_turn", None)
                    st.session_state.pop("copilot_failed_job_notice", None)
                    st.session_state.pop("ops_active_section", None)
                    st.session_state.pop("ops_subtab", None)
                    st.session_state.pop("preview_user_edition", None)
                    st.session_state["onboarding_dialog_open"] = False
                    st.session_state["access_dialog_open"] = False
                    _access_control_view.reset_access_control_state()
                    _clear_distill_state()
                    _clear_byok_state()
                    _onboarding_view.reset_onboarding_form()
                    st.logout()
        elif active_auth.locked:
            selected_actor = active_auth.actor_id
            with st.container(border=True):
                st.caption("**運用担当ロール (`actor_id`・固定)**")
                st.markdown(f"`{selected_actor}`")
                if active_auth.masked_email:
                    st.caption(f"認証ユーザー: `{active_auth.masked_email}`")
        else:
            selected_actor = st.selectbox(
                "運用担当ロール (`actor_id`)",
                options=list(ACTOR_ROLES),
                index=0,
                key="actor_id_select",
            )
            if selected_actor not in ACTOR_ROLES:
                selected_actor = DEFAULT_ACTOR_ID

        if st.session_state.get("active_actor_id") != selected_actor:
            st.session_state["active_actor_id"] = selected_actor
            st.session_state["current_session"] = _create_empty_session(selected_actor)
            st.session_state.pop("copilot_retry_pending_turn", None)
            st.session_state.pop("copilot_failed_job_notice", None)
            _clear_distill_state()
            _clear_byok_state()

        if can_preview_user_edition:
            st.toggle(
                "ユーザー版プレビュー",
                key="preview_user_edition",
                help="管理者向け開発者ツールを非表示にし、一般ユーザー向けの表示を確認します。",
            )

        default_provider = _resolve_default_provider()
        server_provider_options = _resolve_server_provider_options()
        if is_user_edition:
            selected_mode = MODE_REACT
            selected_provider = (
                default_provider
                if default_provider in server_provider_options
                else server_provider_options[0]
            )
            quick_key = str(st.session_state.get("byok_quick_api_key") or "").strip()
            quick_provider = str(st.session_state.get("byok_quick_provider") or "").strip().lower()
            if quick_key and quick_provider in SUPPORTED_LLM_PROVIDERS:
                selected_provider = quick_provider
        else:
            selected_mode = st.segmented_control(
                "実行モード",
                options=list(AGENT_MODES),
                default=MODE_REACT,
                required=True,
                format_func=lambda m: "ReAct 推論" if m == MODE_REACT else "高速 SQL",
                key="execution_mode_control",
            )
            if selected_mode not in AGENT_MODES:
                selected_mode = MODE_REACT

            byok_enabled_state = bool(st.session_state.get("byok_enabled", False))
            provider_options = (
                list(SUPPORTED_LLM_PROVIDERS)
                if byok_enabled_state
                else list(server_provider_options)
            )
            resolved_default_provider = (
                default_provider if default_provider in provider_options else provider_options[0]
            )
            existing_provider = st.session_state.get("llm_provider_control")
            if existing_provider is not None and existing_provider not in provider_options:
                st.session_state["llm_provider_control"] = resolved_default_provider

            selected_provider = st.segmented_control(
                "LLM プロバイダー",
                options=provider_options,
                default=resolved_default_provider,
                required=True,
                format_func=_format_provider_label,
                key="llm_provider_control",
            )
            if selected_provider not in provider_options:
                selected_provider = resolved_default_provider

            with st.expander(
                "BYOK（自分の API キー・メモリ限定）",
                expanded=bool(st.session_state.get("byok_enabled", False)),
                icon=":material/key:",
            ):
                st.caption(
                    "入力した API キーはこのセッションのメモリ内のみに保持され、"
                    "ディスク・GCS・テレメトリには保存されません。"
                )
                byok_on = st.toggle(
                    "BYOK（自分の API キー）を使用",
                    key="byok_enabled",
                )
                if byok_on:
                    prev_byok_provider = st.session_state.get("byok_last_provider")
                    if prev_byok_provider is not None and prev_byok_provider != selected_provider:
                        st.session_state.pop("byok_base_url", None)
                    st.session_state["byok_last_provider"] = selected_provider
                    active_byok_spec = LLM_PROVIDER_REGISTRY[selected_provider]
                    st.caption(f"対象プロバイダー: **{_format_provider_label(selected_provider)}**")
                    st.text_input(
                        "API キー（メモリ限定）",
                        type="password",
                        key="byok_api_key",
                        placeholder="sk-...",
                    )
                    if active_byok_spec.protocol == "openai_compatible":
                        url_label = (
                            "エンドポイント URL（必須・HTTPS のみ）"
                            if active_byok_spec.requires_custom_base_url
                            else "カスタム Base URL（任意・HTTPS のみ）"
                        )
                        url_val = st.text_input(
                            url_label,
                            key="byok_base_url",
                            placeholder=active_byok_spec.default_base_url
                            or "https://api.example.com/v1",
                        )
                        if url_val.strip():
                            try:
                                validate_llm_base_url(url_val.strip(), resolve_dns=False)
                            except ValueError as exc:
                                st.error(f"URL 検証エラー：{exc}")
                    model_label = (
                        "モデル名（必須）"
                        if active_byok_spec.requires_custom_model
                        else "モデル名（任意・上書き用）"
                    )
                    st.text_input(
                        model_label,
                        key="byok_model",
                        placeholder=active_byok_spec.default_model or "model-name",
                    )
                    st.button(
                        "キーをクリア",
                        key="byok_clear_btn",
                        icon=":material/delete:",
                        type="secondary",
                        width="stretch",
                        on_click=_clear_byok_state,
                    )

            byok_model_override = (
                str(st.session_state.get("byok_model") or "").strip()
                if bool(st.session_state.get("byok_enabled", False))
                else ""
            )
            active_model_name = (
                resolve_provider_model(
                    selected_provider,
                    model_override=byok_model_override or None,
                )
                or "-"
            )
            st.caption(f"モデル: `{active_model_name}`")

        st.markdown("**会話履歴**")
        current_session = st.session_state.get("current_session") or _create_empty_session(
            selected_actor
        )
        current_msgs = current_session.get("messages") or []

        st.button(
            "+ 新規チャット",
            key="new_session_btn",
            width="stretch",
            type="secondary",
            on_click=_start_new_chat,
            args=(selected_actor,),
        )

        export_markdown = store.export_session_markdown(current_session)
        export_prefix = active_tenant.game_id if active_tenant is not None else "liveops"
        export_filename = f"{current_session.get('session_id') or f'{export_prefix}_session'}.md"
        st.download_button(
            "Markdown エクスポート",
            data=export_markdown,
            file_name=export_filename,
            mime="text/markdown",
            icon=":material/download:",
            width="stretch",
            disabled=not bool(current_msgs),
            key="export_session_md_btn",
        )

        sessions = store.list_sessions(selected_actor)
        active_session_id = str(current_session.get("session_id") or "")
        if sessions:
            st.caption("過去の会話一覧")
            with st.container(gap=None):
                for sess in sessions:
                    sess_id = str(sess.get("session_id") or "")
                    sess_title = str(sess.get("title") or "無題のチャット")
                    msg_count = int(sess.get("message_count") or 0)
                    label = (
                        f"**{sess_title} ({msg_count})**"
                        if sess_id == active_session_id
                        else f"{sess_title} ({msg_count})"
                    )
                    col_open, col_del = st.columns([0.82, 0.18], vertical_alignment="center")
                    with col_open:
                        st.button(
                            label,
                            type="tertiary",
                            wrap=False,
                            key=f"open_sess_{sess_id}",
                            width="stretch",
                            help=f"最終更新 (JST): {sess.get('updated_at_jst', 'N/A')}",
                            on_click=_open_saved_session,
                            args=(store, selected_actor, sess_id),
                        )
                    with col_del:
                        if st.button(
                            "",
                            icon=":material/delete:",
                            type="tertiary",
                            key=f"del_sess_{sess_id}",
                            width="content",
                            help="この会話履歴を削除",
                        ):
                            store.delete_session(selected_actor, sess_id)
                            if sess_id == active_session_id:
                                st.session_state["current_session"] = _create_empty_session(
                                    selected_actor
                                )
                                st.session_state.pop("copilot_failed_job_notice", None)
                                _clear_distill_state()
                            st.rerun()
        else:
            st.caption("会話履歴はまだありません。")

    return selected_provider, selected_mode, selected_actor


def _validate_runtime_env(
    selected_provider: str,
    *,
    project_id_override: str = "",
    bq_location_override: str = "",
    allow_host_fallback: bool = True,
    allow_empty_project: bool = False,
    byok_config: LlmByokConfig | None = None,
    byok_error: str = "",
) -> tuple[str, str] | None:
    """Verify required runtime target project and API keys without exposing secret values."""
    cleaned_override = (project_id_override or "").strip()
    project_id = (
        cleaned_override
        if not allow_host_fallback
        else (cleaned_override or os.environ.get("GCP_PROJECT_ID", "").strip())
    )
    if not project_id and not allow_empty_project:
        if allow_host_fallback:
            st.error(
                "環境変数 `GCP_PROJECT_ID` が設定されていません。"
                "クエリを実行する前に環境変数または BYOC 接続設定で指定してください。"
            )
        else:
            st.error(
                "このテナントには BigQuery プロジェクトが設定されていません。"
                "「ゲーム接続・管理」で GCP Project ID を設定するか、"
                "ナレッジベース専用モードをご利用ください。"
            )
        return None

    if byok_error:
        st.error(byok_error)
        return None

    if byok_config is not None:
        if byok_config.provider != selected_provider:
            st.error("BYOK プロバイダー設定が選択中のプロバイダーと一致しません。")
            return None
        if byok_config.base_url:
            try:
                validate_llm_base_url(byok_config.base_url, resolve_dns=True)
            except ValueError as exc:
                st.error(f"Base URL 検証エラー：{exc}")
                return None
    elif selected_provider not in LLM_PROVIDER_REGISTRY:
        st.error(f"未対応の LLM プロバイダーが選択されています：`{selected_provider}`")
        return None
    elif selected_provider == "gemini":
        if not is_server_provider_configured("gemini"):
            st.error(
                "選択中の Gemini プロバイダー用の環境変数 `GEMINI_API_KEY` が設定されていません。"
            )
            return None
    else:
        spec = LLM_PROVIDER_REGISTRY[selected_provider]
        if not is_server_provider_configured(selected_provider):
            missing_hint = ", ".join(spec.api_key_env_vars)
            if spec.requires_custom_base_url:
                missing_hint = f"{missing_hint} / {spec.base_url_env_var} / {spec.model_env_var}"
            st.error(
                f"選択中の {spec.display_name} プロバイダー用の環境変数 "
                f"`{missing_hint}` が正しく設定されていません。"
            )
            return None
        if spec.requires_custom_base_url:
            env_url = os.environ.get(spec.base_url_env_var, "").strip()
            try:
                validate_llm_base_url(env_url, resolve_dns=True)
            except ValueError as exc:
                st.error(f"Custom エンドポイント URL 検証エラー：{exc}")
                return None

    bq_location = (
        (bq_location_override or "").strip()
        or os.environ.get("BQ_LOCATION", DEFAULT_BQ_LOCATION).strip()
        or DEFAULT_BQ_LOCATION
    )
    return project_id, bq_location


def _resolve_turn_runtime_env(
    selected_provider: str,
    *,
    tenant_config: _tenant_config.TenantConfig | None = None,
    game_id: str | None = None,
    allow_host_fallback: bool = True,
    byok_config: LlmByokConfig | None = None,
    byok_error: str = "",
) -> tuple[str, str] | None:
    """Resolve effective tenant project/location and validate runtime env for one turn."""
    if tenant_config is not None:
        project_id_override = _tenant_config.resolve_effective_project_id(
            tenant_config,
            allow_host_fallback=allow_host_fallback,
        )
        bq_location_override = (getattr(tenant_config, "bq_location", "") or "").strip()
        allow_empty_project = (
            bool(getattr(tenant_config, "is_dynamic", False))
            and not allow_host_fallback
            and not project_id_override
        )
    else:
        active_gid = _resolve_active_game_id(game_id)
        override_map = _tenant_config.resolve_tenant_project_overrides()
        if allow_host_fallback:
            project_id_override = override_map.get(
                active_gid, ""
            ) or _tenant_config.resolve_effective_project_id(
                None,
                allow_host_fallback=True,
            )
        else:
            project_id_override = override_map.get(active_gid, "")
        bq_location_override = ""
        allow_empty_project = False
    return _validate_runtime_env(
        selected_provider,
        project_id_override=project_id_override,
        bq_location_override=bq_location_override,
        allow_host_fallback=allow_host_fallback,
        allow_empty_project=allow_empty_project,
        byok_config=byok_config,
        byok_error=byok_error,
    )


def _validate_distill_provider_env(selected_provider: str) -> bool:
    """Verify API key availability for memory distillation."""
    if not is_server_provider_configured(selected_provider):
        spec = LLM_PROVIDER_REGISTRY.get(selected_provider)
        env_label = (
            spec.api_key_env_vars[0]
            if spec is not None and spec.api_key_env_vars
            else f"{selected_provider.upper()}_API_KEY"
        )
        st.error(f"ナレッジ抽出用の環境変数 `{env_label}` が設定されていません。")
        return False
    return True


def _format_fast_mode_question_with_count(
    question: str,
    attachments: list[ParsedAttachment],
) -> tuple[str, int]:
    """Mask PII in question/attachments and return (prompt_text, masked_pii_count)."""
    masked_question, q_masked = mask_pii_data(str(question or "").strip())
    att_pre_masked = sum(
        max(0, int(getattr(att, "pii_masked_count", 0) or 0)) for att in attachments
    )
    if not attachments:
        return masked_question, q_masked
    blocks = [
        f"[Attachment: {att.filename} ({att.kind})]\n{att.text_context}" for att in attachments
    ]
    masked_block, block_masked = mask_pii_data("\n\n".join(blocks))
    return (
        f"{masked_question}\n\n### Attachment Context\n{masked_block}",
        q_masked + att_pre_masked + block_masked,
    )


def _format_fast_mode_question(
    question: str,
    attachments: list[ParsedAttachment],
) -> str:
    """Mask PII in question and append PII-masked attachment context for Fast Mode."""
    formatted, _ = _format_fast_mode_question_with_count(question, attachments)
    return formatted


class _FastTurnError(RuntimeError):
    """UI-free fast-mode failure carrying an optional blocked SQL snippet."""

    def __init__(self, user_message: str, *, blocked_sql: str = "") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.blocked_sql = blocked_sql


def _is_effective_kb_only(
    tenant_config: _tenant_config.TenantConfig | None,
    *,
    project_id: str = "",
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
) -> bool:
    """Determine whether a turn must execute strictly in KB-only mode (no BigQuery)."""
    if is_kb_only:
        return True
    return (
        tenant_config is not None
        and bool(getattr(tenant_config, "is_dynamic", False))
        and not allow_host_fallback
        and not str(project_id or "").strip()
    )


def _run_fast_turn_worker(
    question: str,
    selected_provider: str,
    project_id: str,
    bq_location: str,
    attachments: list[ParsedAttachment],
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    schema_yml: str | None = None,
    bq_client: Any | None = None,
    bq_client_factory: Callable[[str, str], Any] | None = None,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    on_progress: Callable[[str], None] | None = None,
    actor_id: str = DEFAULT_ACTOR_ID,
    byok_config: LlmByokConfig | None = None,
) -> dict[str, Any]:
    """Execute single-step Text-to-SQL or KB-only turn without any Streamlit API calls."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )

    def _emit_progress(step_text: str) -> None:
        if on_progress is not None:
            on_progress(step_text)

    started_at = time.monotonic()
    trace_id = uuid.uuid4().hex[:12]
    active_game_id = (
        tenant_config.game_id if tenant_config is not None else _resolve_active_game_id(game_id)
    )
    dynamic_kb_docs = tenant_config.kb_docs_override if tenant_config is not None else None
    effective_question, total_masked_pii = _format_fast_mode_question_with_count(
        question, attachments
    )

    def _record_fast_telemetry(
        *,
        model_used: str,
        fallback_triggered: bool,
        tool_calls_count: int,
        bytes_billed_total: int,
        security_violations: int,
        llm_steps: int,
        failure_category: str,
    ) -> dict[str, Any]:
        return _record_telemetry_safely(
            telemetry_store,
            _observability.AgentRunTelemetry(
                timestamp_utc=datetime.datetime.now(datetime.UTC).isoformat(),
                game_id=active_game_id,
                tool_backend="fast_mode",
                model_used=model_used,
                fallback_triggered=fallback_triggered,
                tool_calls_count=tool_calls_count,
                bytes_billed_total=bytes_billed_total,
                elapsed_seconds=round(time.monotonic() - started_at, 2),
                security_violations=security_violations,
                masked_pii_count=total_masked_pii,
                trace_id=trace_id,
                llm_steps=llm_steps,
                failure_category=failure_category,
                actor_id=actor_id,
                is_byok=(byok_config is not None),
            ),
        )

    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )
    if effective_kb_only:
        _emit_progress("ナレッジベース専用モードで回答を生成中…")
        if dynamic_kb_docs or attachments:
            try:
                optional_kb_kwargs: dict[str, Any] = (
                    {
                        "game_id": active_game_id,
                        "tenant_config": tenant_config,
                        "dynamic_kb_docs": dynamic_kb_docs,
                    }
                    if tenant_config is not None
                    else {}
                )
                if byok_config is not None:
                    optional_kb_kwargs["byok_config"] = byok_config
                kb_result = _call_with_supported_kwargs(
                    answer_kb_only_with_meta,
                    optional_kwargs=optional_kb_kwargs,
                    question=effective_question,
                    provider=selected_provider,
                )
            except Exception as exc:
                _record_fast_telemetry(
                    model_used=selected_provider,
                    fallback_triggered=False,
                    tool_calls_count=0,
                    bytes_billed_total=0,
                    security_violations=0,
                    llm_steps=1,
                    failure_category="provider_error",
                )
                safe_err = _redact_byok_secret(str(exc), byok_config)
                raise _FastTurnError(f"ナレッジベース回答生成エラー：{safe_err}") from exc

            answer_text = str(kb_result.text or "").strip()
            model_used_label = f"{kb_result.provider}/{kb_result.model}"
            fallback_flag = bool(kb_result.used_fallback)
            llm_steps_val = 1
        else:
            display_label = (
                tenant_config.display_name if tenant_config is not None else active_game_id
            )
            answer_text = (
                f"{display_label} は現在 **ナレッジベース専用モード（BigQuery 未接続）**"
                "で動作しているため、BigQuery SQL や KPI 集計は実行されません。\n\n"
                "現在このテナントにはナレッジ文書がまだ登録されていません。"
                "「ゲーム接続・管理」のステップ 3 から `.md` / `.txt` 文書をアップロードするか、"
                "GCP Project ID を設定して BigQuery に接続してください。"
            )
            model_used_label = "kb_only/none"
            fallback_flag = False
            llm_steps_val = 0

        _, answer_masked = mask_pii_data(answer_text)
        total_masked_pii += answer_masked
        elapsed = round(time.monotonic() - started_at, 2)
        telemetry_payload = _record_fast_telemetry(
            model_used=model_used_label,
            fallback_triggered=fallback_flag,
            tool_calls_count=0,
            bytes_billed_total=0,
            security_violations=0,
            llm_steps=llm_steps_val,
            failure_category="",
        )
        return _build_assistant_message(
            answer_text,
            meta={
                "mode": MODE_FAST,
                "kb_only": True,
                "trace_id": trace_id,
                "model_used": model_used_label,
                "fallback_triggered": fallback_flag,
                "sql": "",
                "rows": [],
                "row_count": 0,
                "bytes_processed": 0,
                "bytes_billed_total": 0,
                "elapsed_seconds": elapsed,
                "llm_steps": llm_steps_val,
                "failure_category": "",
                "telemetry": telemetry_payload,
            },
        )

    _emit_progress("dbt marts メタデータを読み込み中…")
    try:
        resolved_schema_yml = schema_yml if schema_yml is not None else load_dbt_metadata()
    except OSError as exc:
        raise _FastTurnError(f"dbt marts メタデータの読み込みに失敗しました：{exc}") from exc

    _emit_progress("読み取り専用 BigQuery SQL を生成・検証中…")
    try:
        optional_sql_kwargs: dict[str, Any] = (
            {"game_id": active_game_id, "tenant_config": tenant_config}
            if tenant_config is not None
            else {}
        )
        if byok_config is not None:
            optional_sql_kwargs["byok_config"] = byok_config
        sql_result = _call_with_supported_kwargs(
            generate_sql_with_meta,
            optional_kwargs=optional_sql_kwargs,
            project_id=project_id,
            schema_yml=resolved_schema_yml,
            question=effective_question,
            provider=selected_provider,
        )
    except Exception as exc:
        _record_fast_telemetry(
            model_used=selected_provider,
            fallback_triggered=False,
            tool_calls_count=0,
            bytes_billed_total=0,
            security_violations=0,
            llm_steps=1,
            failure_category="provider_error",
        )
        safe_err = _redact_byok_secret(str(exc), byok_config)
        raise _FastTurnError(f"SQL 生成エラー：{safe_err}") from exc

    allow_bqml = (
        bool(getattr(tenant_config, "enable_bqml", True)) if tenant_config is not None else True
    )
    try:
        safe_sql = _call_with_supported_kwargs(
            validate_read_only_sql,
            optional_kwargs={"allow_bqml": allow_bqml} if not allow_bqml else {},
            sql=sql_result.text,
            project_id=project_id,
        )
    except SqlValidationError as exc:
        if not allow_bqml and "mart_ml_" in str(exc):
            _record_fast_telemetry(
                model_used=f"{sql_result.provider}/{sql_result.model}",
                fallback_triggered=bool(sql_result.used_fallback),
                tool_calls_count=0,
                bytes_billed_total=0,
                security_violations=0,
                llm_steps=1,
                failure_category="bqml_disabled",
            )
            raise _FastTurnError(BQML_DISABLED_ERROR_MESSAGE) from exc
        _record_fast_telemetry(
            model_used=f"{sql_result.provider}/{sql_result.model}",
            fallback_triggered=bool(sql_result.used_fallback),
            tool_calls_count=0,
            bytes_billed_total=0,
            security_violations=1,
            llm_steps=1,
            failure_category="security_violation",
        )
        raw_preview = extract_sql(sql_result.text)
        raise _FastTurnError(
            f"読み取り専用ガードレールによりブロックされました：{exc}",
            blocked_sql=raw_preview,
        ) from exc
    except ValueError as exc:
        _record_fast_telemetry(
            model_used=f"{sql_result.provider}/{sql_result.model}",
            fallback_triggered=bool(sql_result.used_fallback),
            tool_calls_count=0,
            bytes_billed_total=0,
            security_violations=1,
            llm_steps=1,
            failure_category="security_violation",
        )
        raw_preview = extract_sql(sql_result.text)
        raise _FastTurnError(
            f"読み取り専用ガードレールによりブロックされました：{exc}",
            blocked_sql=raw_preview,
        ) from exc

    _emit_progress("BigQuery クエリを実行中（課金上限 100 MB）…")
    try:
        if bq_client is not None:
            resolved_bq_client = bq_client
        elif bq_client_factory is not None:
            resolved_bq_client = bq_client_factory(project_id, bq_location)
        else:
            resolved_bq_client = bigquery.Client(project=project_id, location=bq_location)
        rows, bytes_processed, bytes_billed = run_safe_query(resolved_bq_client, safe_sql)
    except Exception as exc:
        _record_fast_telemetry(
            model_used=f"{sql_result.provider}/{sql_result.model}",
            fallback_triggered=bool(sql_result.used_fallback),
            tool_calls_count=1,
            bytes_billed_total=0,
            security_violations=0,
            llm_steps=1,
            failure_category="provider_error",
        )
        raise _FastTurnError(
            f"BigQuery 実行／コストガードレールエラー：{exc}",
            blocked_sql=safe_sql,
        ) from exc

    _emit_progress("運営インサイトを要約中…")
    try:
        optional_summary_kwargs: dict[str, Any] = (
            {
                "game_id": active_game_id,
                "tenant_config": tenant_config,
                "dynamic_kb_docs": dynamic_kb_docs,
            }
            if tenant_config is not None
            else {}
        )
        if byok_config is not None:
            optional_summary_kwargs["byok_config"] = byok_config
        summary_result = _call_with_supported_kwargs(
            summarize_answer_with_meta,
            optional_kwargs=optional_summary_kwargs,
            question=effective_question,
            sql=safe_sql,
            rows=rows,
            provider=selected_provider,
        )
    except Exception as exc:
        _record_fast_telemetry(
            model_used=f"{sql_result.provider}/{sql_result.model}",
            fallback_triggered=bool(sql_result.used_fallback),
            tool_calls_count=1,
            bytes_billed_total=int(bytes_billed or 0),
            security_violations=0,
            llm_steps=2,
            failure_category="provider_error",
        )
        safe_err = _redact_byok_secret(str(exc), byok_config)
        raise _FastTurnError(f"回答サマリー生成エラー：{safe_err}") from exc

    _emit_progress("回答メタデータを整理中…")
    _, answer_masked = mask_pii_data(str(summary_result.text or "").strip())
    total_masked_pii += answer_masked
    elapsed = round(time.monotonic() - started_at, 2)
    telemetry_payload = _record_fast_telemetry(
        model_used=f"{summary_result.provider}/{summary_result.model}",
        fallback_triggered=bool(sql_result.used_fallback or summary_result.used_fallback),
        tool_calls_count=1,
        bytes_billed_total=int(bytes_billed or 0),
        security_violations=0,
        llm_steps=2,
        failure_category="",
    )

    return _build_assistant_message(
        summary_result.text,
        meta={
            "mode": MODE_FAST,
            "trace_id": trace_id,
            "model_used": f"{summary_result.provider}/{summary_result.model}",
            "fallback_triggered": bool(sql_result.used_fallback or summary_result.used_fallback),
            "sql": safe_sql,
            "rows": rows[:50],
            "row_count": len(rows),
            "bytes_processed": bytes_processed,
            "bytes_billed_total": bytes_billed,
            "elapsed_seconds": elapsed,
            "llm_steps": 2,
            "failure_category": "",
            "telemetry": telemetry_payload,
        },
    )


def _execute_fast_turn(
    question: str,
    selected_provider: str,
    project_id: str,
    bq_location: str,
    attachments: list[ParsedAttachment],
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    show_execution_details: bool = True,
    actor_id: str = DEFAULT_ACTOR_ID,
    byok_config: LlmByokConfig | None = None,
) -> dict[str, Any] | None:
    """Execute single-step Text-to-SQL or KB-only turn synchronously in UI."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )
    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )
    schema_yml: str | None = None
    if not effective_kb_only:
        try:
            schema_yml = get_dbt_metadata()
        except OSError as exc:
            st.error(f"dbt marts メタデータの読み込みに失敗しました：{exc}")
            return None

    spinner_msg = (
        "ナレッジベースを参照して回答を生成中..."
        if effective_kb_only
        else "読み取り専用 BigQuery SQL を生成・検証・実行中..."
    )
    with st.spinner(spinner_msg):
        try:
            return _run_fast_turn_worker(
                question=question,
                selected_provider=selected_provider,
                project_id=project_id,
                bq_location=bq_location,
                attachments=attachments,
                telemetry_store=telemetry_store,
                game_id=game_id,
                tenant_config=tenant_config,
                schema_yml=schema_yml,
                bq_client_factory=get_bq_client,
                allowed_game_ids=allowed_game_ids,
                enforce_ownership=enforce_ownership,
                allow_host_fallback=allow_host_fallback,
                is_kb_only=effective_kb_only,
                actor_id=actor_id,
                byok_config=byok_config,
            )
        except _FastTurnError as exc:
            st.error(exc.user_message)
            if show_execution_details and exc.blocked_sql:
                with st.expander("エージェント思考・ツール実行ログ", expanded=False):
                    if "ガードレール" in exc.user_message:
                        st.markdown("**ブロックされた出力（未実行）**")
                    st.code(exc.blocked_sql, language="sql")
            return None


def _run_react_turn_worker(
    question: str,
    selected_provider: str,
    project_id: str,
    bq_location: str,
    chat_history: list[dict[str, Any]],
    attachments: list[ParsedAttachment],
    store: WorkspaceStore,
    actor_id: str,
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    tool_backend: str | None = None,
    *,
    bq_client: Any | None = None,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    on_progress: Callable[[str], None] | None = None,
    byok_config: LlmByokConfig | None = None,
) -> dict[str, Any]:
    """Execute bounded ReAct turn without any Streamlit API calls."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )
    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )
    if on_progress is not None:
        on_progress(
            "ナレッジベース専用モードで推論を開始しています…"
            if effective_kb_only
            else "自律型 ReAct エージェントの推論を開始しています…"
        )

    resolved_bq_client = (
        None
        if effective_kb_only or not str(project_id or "").strip()
        else (
            bq_client
            if bq_client is not None
            else bigquery.Client(project=project_id, location=bq_location)
        )
    )
    dynamic_kb_docs = tenant_config.kb_docs_override if tenant_config is not None else None
    optional_react_kwargs: dict[str, Any] = {
        "allow_host_fallback": allow_host_fallback,
        "kb_only": effective_kb_only,
    }
    if on_progress is not None:
        optional_react_kwargs["on_progress"] = on_progress
    if byok_config is not None:
        optional_react_kwargs["byok_config"] = byok_config

    result = _call_with_supported_kwargs(
        run_react_agent,
        optional_kwargs=optional_react_kwargs,
        question=question,
        provider=selected_provider,
        bq_client=resolved_bq_client,
        project_id="" if effective_kb_only else project_id,
        bq_location=bq_location,
        chat_history=chat_history,
        attachments=attachments or None,
        memory_store=store,
        actor_id=actor_id,
        game_id=game_id,
        telemetry_store=telemetry_store,
        tool_backend=tool_backend,
        tenant_config=tenant_config,
        dynamic_kb_docs=dynamic_kb_docs,
    )

    meta_payload: dict[str, Any] = {
        "mode": MODE_REACT,
        "kb_only": effective_kb_only,
        "model_used": str(result.get("model_used") or "unknown"),
        "fallback_triggered": bool(result.get("fallback_triggered")),
        "tool_trace": result.get("tool_trace") or [],
        "bytes_billed_total": int(result.get("bytes_billed_total") or 0),
        "elapsed_seconds": result.get("elapsed_seconds", 0),
    }
    if result.get("trace_id"):
        meta_payload["trace_id"] = str(result["trace_id"])
    for numeric_key in ("input_tokens", "output_tokens", "llm_steps"):
        if numeric_key in result and result.get(numeric_key) is not None:
            meta_payload[numeric_key] = int(result[numeric_key])
    if "failure_category" in result and result.get("failure_category") is not None:
        meta_payload["failure_category"] = str(result["failure_category"])
    if isinstance(result.get("telemetry"), dict):
        meta_payload["telemetry"] = result["telemetry"]

    if on_progress is not None:
        on_progress("最終回答を保存中…")

    return _build_assistant_message(
        str(result.get("answer") or ""),
        meta=meta_payload,
    )


def _execute_react_turn(
    question: str,
    selected_provider: str,
    project_id: str,
    bq_location: str,
    chat_history: list[dict[str, Any]],
    attachments: list[ParsedAttachment],
    store: WorkspaceStore,
    actor_id: str,
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    tool_backend: str | None = None,
    *,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    byok_config: LlmByokConfig | None = None,
) -> dict[str, Any] | None:
    """Execute bounded ReAct turn synchronously in UI with spinner and error alerts."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )
    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )
    spinner_msg = (
        "ナレッジベース専用モードで ReAct 推論を実行中..."
        if effective_kb_only
        else "自律型 ReAct エージェントが推論・データ検証を実行中..."
    )
    with st.spinner(spinner_msg):
        try:
            bq_client = (
                None
                if effective_kb_only or not str(project_id or "").strip()
                else get_bq_client(project_id, bq_location)
            )
            return _run_react_turn_worker(
                question=question,
                selected_provider=selected_provider,
                project_id=project_id,
                bq_location=bq_location,
                chat_history=chat_history,
                attachments=attachments,
                store=store,
                actor_id=actor_id,
                telemetry_store=telemetry_store,
                game_id=game_id,
                tenant_config=tenant_config,
                tool_backend=tool_backend,
                bq_client=bq_client,
                allowed_game_ids=allowed_game_ids,
                enforce_ownership=enforce_ownership,
                allow_host_fallback=allow_host_fallback,
                is_kb_only=effective_kb_only,
                byok_config=byok_config,
            )
        except SecurityViolationError as exc:
            safe_err = _redact_byok_secret(str(exc), byok_config)
            st.error(f"読み取り専用ガードレールにより遮断されました（強制停止）：{safe_err}")
            return None
        except Exception as exc:
            safe_err = _redact_byok_secret(str(exc), byok_config)
            st.error(f"ReAct エージェント実行エラー：{safe_err}")
            return None


def _render_hitl_distillation_panel(
    store: WorkspaceStore,
    actor_id: str,
    current_session: dict[str, Any],
    selected_provider: str,
) -> None:
    """Render the HITL memory distillation button and editable confirmation cards."""
    messages = current_session.get("messages") or []
    if len(messages) < 2:
        return

    if st.button(
        "この会話から有益な知見を抽出",
        icon=":material/auto_awesome:",
        type="secondary",
        key="distill_memories_btn",
    ):
        if _validate_distill_provider_env(selected_provider):
            with st.spinner("セッションをまたいで再利用可能な運営知見候補を抽出中..."):
                try:
                    candidates = distill_session_memories(
                        messages=messages,
                        existing_memory_index=store.build_memory_index(actor_id),
                        provider=selected_provider,
                    )
                except Exception as exc:
                    st.error(f"知見の抽出に失敗しました：{exc}")
                    candidates = None

            if candidates is not None:
                st.session_state["distill_candidates"] = candidates
                st.session_state["distill_empty_notice"] = len(candidates) == 0
                st.session_state["distill_batch_id"] = (
                    int(st.session_state.get("distill_batch_id", 0)) + 1
                )

    candidates = st.session_state.get("distill_candidates") or []
    if st.session_state.get("distill_empty_notice") and not candidates:
        st.caption("今回の会話では、長期メモリとして登録すべき新たな知見は見つかりませんでした。")
        return

    if not candidates:
        return

    existing_by_id = {
        str(item.get("memory_id")): item
        for item in store.list_memories(actor_id)
        if item.get("memory_id")
    }
    batch_id = int(st.session_state.get("distill_batch_id", 0))

    st.subheader("確認待ちの知見候補 (Human-in-the-Loop)", anchor=False)
    st.caption(
        "タイトルと内容をご確認のうえ必要に応じて編集し、チェックを入れて長期メモリへ保存してください。"
    )

    selected_entries: list[dict[str, Any]] = []
    for idx, cand in enumerate(candidates):
        cat = str(cand.get("category") or "insights")
        badge_color = MEMORY_CATEGORY_BADGE_COLORS.get(cat, "blue")
        confidence = float(cand.get("confidence") or 0.0)
        supersedes_id = cand.get("supersedes_id")
        sup_item = existing_by_id.get(str(supersedes_id)) if supersedes_id else None

        with st.container(border=True):
            top_left, top_right = st.columns([0.72, 0.28], vertical_alignment="center")
            with top_left:
                keep = st.checkbox(
                    "この項目を保存対象に含める",
                    value=True,
                    key=f"distill_keep_{batch_id}_{idx}",
                )
            with top_right:
                st.badge(
                    f"{cat} · 信頼度 {confidence:.2f}",
                    color=badge_color,
                )

            if supersedes_id:
                old_title = str(sup_item.get("title") or "") if isinstance(sup_item, dict) else ""
                target_label = f"`{supersedes_id}`" + (
                    f"（旧エントリ：{old_title}）" if old_title else ""
                )
                st.warning(f"保存確定後、以下の旧エントリを置換します：{target_label}")

            edited_title = st.text_input(
                "タイトル",
                value=str(cand.get("title") or ""),
                key=f"distill_title_{batch_id}_{idx}",
            )
            edited_content = st.text_area(
                "知見の内容",
                value=str(cand.get("content") or ""),
                key=f"distill_content_{batch_id}_{idx}",
                height=90,
            )
            st.caption(f"根拠データ：{cand.get('evidence', '')} | 信頼度：{confidence:.2f}")

            if keep:
                selected_entries.append(
                    {
                        "category": cat,
                        "title": edited_title,
                        "content": edited_content,
                        "evidence": str(cand.get("evidence") or ""),
                        "confidence": confidence,
                        "supersedes_id": supersedes_id,
                    }
                )

    with st.container(horizontal=True):
        confirm_clicked = st.button(
            "長期メモリに保存",
            type="primary",
            key="distill_confirm_btn",
        )
        cancel_clicked = st.button(
            "キャンセル",
            key="distill_cancel_btn",
        )

    if confirm_clicked:
        if not selected_entries:
            st.warning("保存する知見を少なくとも1件以上選択してください。")
            return
        if any(
            not str(entry["title"]).strip() or not str(entry["content"]).strip()
            for entry in selected_entries
        ):
            st.warning("選択した項目のタイトルと内容は空にできません。")
            return

        source_session_id = current_session.get("session_id")
        written_count = 0
        for entry in selected_entries:
            store.upsert_memory(
                actor_id=actor_id,
                category=entry["category"],
                title=entry["title"],
                content=entry["content"],
                evidence=entry["evidence"],
                confidence=entry["confidence"],
                supersedes_id=entry["supersedes_id"],
                source_session_id=source_session_id,
            )
            written_count += 1

        _clear_distill_state()
        print(
            f"[HITL Audit] actor_id={actor_id} persisted_memories={written_count}",
            file=sys.stderr,
        )
        st.session_state["distill_flash_success"] = (
            f"{written_count} 件の長期知見を `{actor_id}` のメモリライブラリに保存しました。"
            "次のターンから即座に反映されます。"
        )
        st.rerun()

    if cancel_clicked:
        _clear_distill_state()
        st.rerun()


def _sync_session_from_job(
    store: WorkspaceStore,
    actor_id: str,
    job: _background_jobs.CopilotJob,
    current_session: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve the newest persisted session snapshot from job/store and update session state."""
    loaded = store.load_session(actor_id, job.session_id)
    saved = job.saved_session

    candidate: dict[str, Any] | None = None
    if isinstance(saved, dict) and isinstance(loaded, dict):
        saved_len = len(saved.get("messages") or [])
        loaded_len = len(loaded.get("messages") or [])
        candidate = loaded if loaded_len > saved_len else copy.deepcopy(saved)
    elif isinstance(saved, dict):
        candidate = copy.deepcopy(saved)
    elif isinstance(loaded, dict):
        candidate = loaded
    elif isinstance(current_session, dict):
        candidate = current_session

    if candidate is not None:
        st.session_state["current_session"] = candidate
    return candidate


def _sync_copilot_session_jobs(
    *,
    store: WorkspaceStore,
    actor_id: str,
    game_id: str,
    current_session: dict[str, Any],
) -> dict[str, Any]:
    """Consume finished unacknowledged background jobs matching current_session."""
    if not _background_jobs.is_background_copilot_enabled():
        return current_session
    session_id = str(current_session.get("session_id") or "").strip()
    if not session_id:
        return current_session

    manager = _background_jobs.get_copilot_job_manager()
    pending_jobs = manager.list_jobs_for_actor(
        actor_id=actor_id,
        game_id=game_id,
        include_acknowledged=False,
    )
    updated_session = current_session
    for job in pending_jobs:
        if job.session_id != session_id:
            continue
        if job.status == "completed":
            synced = _sync_session_from_job(store, actor_id, job, updated_session)
            if synced is not None:
                updated_session = synced
            st.session_state.pop("copilot_failed_job_notice", None)
            manager.acknowledge_job(job.job_id, actor_id=actor_id)
        elif job.status == "failed":
            loaded = store.load_session(actor_id, session_id)
            if isinstance(loaded, dict) and len(loaded.get("messages") or []) >= len(
                updated_session.get("messages") or []
            ):
                st.session_state["current_session"] = loaded
                updated_session = loaded
            st.session_state["copilot_failed_job_notice"] = {
                "session_id": session_id,
                "error_message": job.error_message,
            }
            manager.acknowledge_job(job.job_id, actor_id=actor_id)
    return updated_session


def _navigate_to_copilot_job(
    store: WorkspaceStore,
    actor_id: str,
    session_id: str,
    *,
    job_id: str | None = None,
    sync_job: _background_jobs.CopilotJob | None = None,
    failed_error: str | None = None,
) -> None:
    """Button callback to open a background job's session in the AI Copilot view."""
    manager = _background_jobs.get_copilot_job_manager()
    if sync_job is not None:
        _sync_session_from_job(
            store,
            actor_id,
            sync_job,
            st.session_state.get("current_session"),
        )
        st.session_state.pop("copilot_failed_job_notice", None)
        manager.acknowledge_job(sync_job.job_id, actor_id=actor_id)
    else:
        loaded = store.load_session(actor_id, session_id)
        if loaded is not None:
            st.session_state["current_session"] = loaded
        if failed_error is not None and job_id:
            st.session_state["copilot_failed_job_notice"] = {
                "session_id": session_id,
                "error_message": failed_error,
            }
            manager.acknowledge_job(job_id, actor_id=actor_id)
        else:
            st.session_state.pop("copilot_failed_job_notice", None)

    st.session_state.pop("copilot_retry_pending_turn", None)
    _clear_distill_state()
    st.session_state["active_view"] = VIEW_COPILOT


@st.fragment(run_every="2s")
def _render_non_copilot_polling_banner_fragment(
    *,
    store: WorkspaceStore,
    actor_id: str,
    game_id: str,
) -> None:
    """Poll running background Copilot jobs every 2s outside the active session."""
    manager = _background_jobs.get_copilot_job_manager()
    jobs = manager.list_jobs_for_actor(actor_id=actor_id, game_id=game_id)
    running_now = [job for job in jobs if job.status == "running"]
    if not running_now:
        st.rerun(scope="app")
        return

    job = running_now[0]
    elapsed = max(0, int(time.monotonic() - job.started_at))
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            with st.container():
                with st.container(horizontal=True, vertical_alignment="center"):
                    st.badge(
                        "バックグラウンド実行中",
                        icon=":material/sync:",
                        color="blue",
                    )
                    st.markdown(
                        f"**AI コパイロットがバックグラウンドで分析中…（経過 {elapsed} 秒）**"
                    )
                detail_parts: list[str] = []
                if job.question_preview:
                    detail_parts.append(f"質問: {job.question_preview}")
                if job.progress_steps:
                    detail_parts.append(f"現在: {job.progress_steps[-1]}")
                if detail_parts:
                    st.caption(" | ".join(detail_parts))
            if st.button(
                "AI コパイロットへ戻る",
                key="bg_banner_back_to_copilot_btn",
                icon=":material/smart_toy:",
                width="content",
                on_click=_navigate_to_copilot_job,
                args=(store, actor_id, job.session_id),
            ):
                st.rerun(scope="app")


def _render_background_status_banner(
    *,
    store: WorkspaceStore,
    actor_id: str,
    game_id: str,
) -> None:
    """Render top background status bar on non-Copilot views (polling only when running)."""
    manager = _background_jobs.get_copilot_job_manager()
    jobs = manager.list_jobs_for_actor(actor_id=actor_id, game_id=game_id)
    running_jobs = [job for job in jobs if job.status == "running"]
    if running_jobs:
        _render_non_copilot_polling_banner_fragment(
            store=store,
            actor_id=actor_id,
            game_id=game_id,
        )
        return

    unack_completed = [job for job in jobs if job.status == "completed" and not job.acknowledged]
    if unack_completed:
        job = unack_completed[0]
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container():
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.badge(
                            "完了",
                            icon=":material/check_circle:",
                            color="green",
                        )
                        st.markdown("**バックグラウンド分析が完了しました**")
                    if job.question_preview:
                        st.caption(f"質問: {job.question_preview}")
                st.button(
                    "結果を見る",
                    key=f"bg_view_result_btn_{job.job_id}",
                    icon=":material/visibility:",
                    type="primary",
                    width="content",
                    on_click=_navigate_to_copilot_job,
                    args=(store, actor_id, job.session_id),
                    kwargs={"sync_job": job},
                )
        return

    unack_failed = [job for job in jobs if job.status == "failed" and not job.acknowledged]
    if unack_failed:
        job = unack_failed[0]
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                with st.container():
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.badge(
                            "エラー",
                            icon=":material/error:",
                            color="red",
                        )
                        st.markdown("**バックグラウンド分析がエラーで停止しました**")
                    if job.question_preview:
                        st.caption(f"質問: {job.question_preview}")
                st.button(
                    "AI コパイロットへ戻る",
                    key=f"bg_view_failed_btn_{job.job_id}",
                    icon=":material/smart_toy:",
                    width="content",
                    on_click=_navigate_to_copilot_job,
                    args=(store, actor_id, job.session_id),
                    kwargs={"job_id": job.job_id, "failed_error": job.error_message},
                )


@st.fragment(run_every="2s")
def _render_copilot_session_polling_fragment(
    *,
    manager: _background_jobs.CopilotJobManager,
    store: WorkspaceStore,
    actor_id: str,
    job_id: str,
) -> None:
    """Poll active Copilot session job every 2s and trigger app rerun on completion."""
    latest_job = manager.get_job(job_id, actor_id=actor_id)
    if latest_job is None:
        st.rerun(scope="app")
        return

    if latest_job.status == "running":
        elapsed = max(0, int(time.monotonic() - latest_job.started_at))
        with st.chat_message("assistant"):
            status_box = st.status(
                f":shimmer[バックグラウンドで分析中…]（経過 {elapsed} 秒）",
                expanded=True,
                state="running",
            )
            status_box.caption("バックグラウンドで分析中…（他のタブに移動しても処理は継続します）")
            if latest_job.progress_steps:
                for step in latest_job.progress_steps[-5:]:
                    status_box.markdown(f"- {step}")
            else:
                status_box.caption("処理を開始しています…")
        return

    if latest_job.status == "completed":
        _sync_session_from_job(
            store,
            actor_id,
            latest_job,
            st.session_state.get("current_session"),
        )
        st.session_state.pop("copilot_failed_job_notice", None)
        manager.acknowledge_job(latest_job.job_id, actor_id=actor_id)
        st.rerun(scope="app")
        return

    st.session_state["copilot_failed_job_notice"] = {
        "session_id": latest_job.session_id,
        "error_message": latest_job.error_message,
    }
    manager.acknowledge_job(latest_job.job_id, actor_id=actor_id)
    st.rerun(scope="app")


def _submit_background_turn(
    question_text: str,
    raw_files: list[tuple[str, bytes, str]],
    selected_provider: str,
    selected_mode: str,
    store: WorkspaceStore,
    actor_id: str,
    current_session: dict[str, Any],
    history_messages: list[dict[str, Any]],
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    retry_existing: bool = False,
    byok_config: LlmByokConfig | None = None,
    byok_error: str = "",
) -> bool:
    """Validate inputs/env on UI thread, persist user turn, and enqueue background job."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )
    parsed_attachments: list[ParsedAttachment] = []
    if not retry_existing and raw_files:
        try:
            parsed_attachments = parse_attachments(raw_files)
        except Exception as exc:
            st.error(f"添付ファイルの解析に失敗しました：{exc}")
            return False

    if not question_text:
        st.warning("質問を入力するか、有効なファイルを添付してください。")
        return False

    env_config = _resolve_turn_runtime_env(
        selected_provider,
        tenant_config=tenant_config,
        game_id=game_id,
        allow_host_fallback=allow_host_fallback,
        byok_config=byok_config,
        byok_error=byok_error,
    )
    if env_config is None:
        return False
    project_id, bq_location = env_config
    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )

    active_game_id = (
        tenant_config.game_id if tenant_config is not None else _resolve_active_game_id(game_id)
    )
    manager = _background_jobs.get_copilot_job_manager()
    existing_session_id = str(current_session.get("session_id") or "").strip()
    if existing_session_id and (
        manager.get_active_job_for_session(
            actor_id=actor_id,
            game_id=active_game_id,
            session_id=existing_session_id,
        )
        is not None
    ):
        st.warning("現在このセッションでは別の分析が実行中です。完了までお待ちください。")
        return False

    schema_yml: str | None = None
    if selected_mode != MODE_REACT and not effective_kb_only:
        try:
            schema_yml = get_dbt_metadata()
        except OSError as exc:
            st.error(f"dbt marts メタデータの読み込みに失敗しました：{exc}")
            return False

    bq_client = (
        None
        if effective_kb_only or not str(project_id or "").strip()
        else get_bq_client(project_id, bq_location)
    )
    active_telemetry_store = (
        telemetry_store if telemetry_store is not None else _create_telemetry_store(store)
    )
    effective_tool_backend: str | None = None
    if tenant_config is not None:
        effective_tool_backend, _ = _resolve_effective_tool_backend(
            tenant_config,
            allow_host_fallback=allow_host_fallback,
        )

    if retry_existing:
        persisted_session = (
            dict(current_session)
            if isinstance(current_session, dict)
            else _create_empty_session(actor_id)
        )
        existing_msgs = list(persisted_session.get("messages") or [])
        if existing_msgs and str(existing_msgs[-1].get("role") or "").strip().lower() == "user":
            user_msg = dict(existing_msgs[-1])
            if not persisted_session.get("session_id"):
                persisted_session["actor_id"] = actor_id
                persisted_session = store.save_session(actor_id, persisted_session)
        else:
            user_msg = _build_user_message(question_text, [])
            persisted_session = _append_message_and_save_session(
                store=store,
                actor_id=actor_id,
                session_data=persisted_session,
                message=user_msg,
            )
    else:
        user_msg = _build_user_message(question_text, parsed_attachments)
        persisted_session = _append_message_and_save_session(
            store=store,
            actor_id=actor_id,
            session_data=current_session,
            message=user_msg,
        )

    st.session_state["current_session"] = persisted_session
    st.session_state.pop("copilot_failed_job_notice", None)
    persisted_session_id = str(persisted_session.get("session_id") or "").strip()
    history_snapshot = copy.deepcopy(list(history_messages))

    def _worker_fn(on_progress: Callable[[str], None]) -> dict[str, Any]:
        if selected_mode == MODE_REACT:
            try:
                return _run_react_turn_worker(
                    question=question_text,
                    selected_provider=selected_provider,
                    project_id=project_id,
                    bq_location=bq_location,
                    chat_history=history_snapshot,
                    attachments=parsed_attachments,
                    store=store,
                    actor_id=actor_id,
                    telemetry_store=active_telemetry_store,
                    game_id=active_game_id,
                    tenant_config=tenant_config,
                    tool_backend=effective_tool_backend,
                    bq_client=bq_client,
                    allowed_game_ids=allowed_game_ids,
                    enforce_ownership=enforce_ownership,
                    allow_host_fallback=allow_host_fallback,
                    is_kb_only=effective_kb_only,
                    on_progress=on_progress,
                    byok_config=byok_config,
                )
            except SecurityViolationError as exc:
                safe_err = _redact_byok_secret(str(exc), byok_config)
                raise RuntimeError(
                    f"読み取り専用ガードレールにより遮断されました（強制停止）：{safe_err}"
                ) from exc
            except Exception as exc:
                safe_err = _redact_byok_secret(str(exc), byok_config)
                raise RuntimeError(f"ReAct エージェント実行エラー：{safe_err}") from exc

        return _run_fast_turn_worker(
            question=user_msg["content"],
            selected_provider=selected_provider,
            project_id=project_id,
            bq_location=bq_location,
            attachments=parsed_attachments,
            telemetry_store=active_telemetry_store,
            game_id=active_game_id,
            tenant_config=tenant_config,
            schema_yml=schema_yml,
            bq_client=bq_client,
            allowed_game_ids=allowed_game_ids,
            enforce_ownership=enforce_ownership,
            allow_host_fallback=allow_host_fallback,
            is_kb_only=effective_kb_only,
            on_progress=on_progress,
            actor_id=actor_id,
            byok_config=byok_config,
        )

    try:
        manager.submit_job(
            actor_id=actor_id,
            game_id=active_game_id,
            session_id=persisted_session_id,
            question=user_msg["content"],
            mode=selected_mode,
            worker_fn=_worker_fn,
            store=store,
            base_session=persisted_session,
        )
    except _background_jobs.DuplicateSessionJobError:
        st.warning("現在このセッションでは別の分析が実行中です。完了までお待ちください。")
        return False
    return True


def _run_submitted_turn(
    question_text: str,
    raw_files: list[tuple[str, bytes, str]],
    selected_provider: str,
    selected_mode: str,
    store: WorkspaceStore,
    actor_id: str,
    current_session: dict[str, Any],
    history_messages: list[dict[str, Any]],
    telemetry_store: Any | None = None,
    game_id: str | None = None,
    tenant_config: _tenant_config.TenantConfig | None = None,
    *,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    retry_existing: bool = False,
    show_execution_details: bool = True,
    byok_config: LlmByokConfig | None = None,
    byok_error: str = "",
) -> bool:
    """Persist the user message immediately, run one assistant turn, and save the reply."""
    _assert_tenant_allowed(
        tenant_config,
        allowed_game_ids,
        enforce_ownership=enforce_ownership,
    )
    parsed_attachments: list[ParsedAttachment] = []
    if not retry_existing and raw_files:
        try:
            parsed_attachments = parse_attachments(raw_files)
        except Exception as exc:
            st.error(f"添付ファイルの解析に失敗しました：{exc}")
            return False

    if not question_text:
        st.warning("質問を入力するか、有効なファイルを添付してください。")
        return False

    if retry_existing:
        persisted_session = (
            dict(current_session)
            if isinstance(current_session, dict)
            else _create_empty_session(actor_id)
        )
        existing_msgs = list(persisted_session.get("messages") or [])
        if existing_msgs and str(existing_msgs[-1].get("role") or "").strip().lower() == "user":
            user_msg = dict(existing_msgs[-1])
            if not persisted_session.get("session_id"):
                persisted_session["actor_id"] = actor_id
                persisted_session = store.save_session(actor_id, persisted_session)
        else:
            user_msg = _build_user_message(question_text, [])
            persisted_session = _append_message_and_save_session(
                store=store,
                actor_id=actor_id,
                session_data=persisted_session,
                message=user_msg,
            )
        st.session_state["current_session"] = persisted_session
    else:
        user_msg = _build_user_message(question_text, parsed_attachments)
        persisted_session = _append_message_and_save_session(
            store=store,
            actor_id=actor_id,
            session_data=current_session,
            message=user_msg,
        )
        st.session_state["current_session"] = persisted_session
        with st.chat_message("user"):
            st.markdown(user_msg["content"])
            if user_msg["attachments"]:
                _render_attachment_summary_tags(user_msg["attachments"])

    env_config = _resolve_turn_runtime_env(
        selected_provider,
        tenant_config=tenant_config,
        game_id=game_id,
        allow_host_fallback=allow_host_fallback,
        byok_config=byok_config,
        byok_error=byok_error,
    )
    if env_config is None:
        return False
    project_id, bq_location = env_config
    effective_kb_only = _is_effective_kb_only(
        tenant_config,
        project_id=project_id,
        allow_host_fallback=allow_host_fallback,
        is_kb_only=is_kb_only,
    )

    active_telemetry_store = (
        telemetry_store if telemetry_store is not None else _create_telemetry_store(store)
    )
    active_game_id = (
        tenant_config.game_id if tenant_config is not None else _resolve_active_game_id(game_id)
    )
    effective_tool_backend: str | None = None
    if tenant_config is not None:
        effective_tool_backend, _ = _resolve_effective_tool_backend(
            tenant_config,
            allow_host_fallback=allow_host_fallback,
        )

    with st.chat_message("assistant"):
        empty_factory = getattr(st, "empty", None)
        generating_notice = empty_factory() if callable(empty_factory) else None
        progress_notice = (
            "回答を生成中です…（完了前にタブを切り替えると生成は中断されますが、"
            "送信した質問は保持されます）"
        )
        if generating_notice is not None:
            generating_notice.caption(progress_notice)
        else:
            st.caption(progress_notice)
        try:
            if selected_mode == MODE_REACT:
                assistant_msg = _execute_react_turn(
                    question=question_text,
                    selected_provider=selected_provider,
                    project_id=project_id,
                    bq_location=bq_location,
                    chat_history=history_messages,
                    attachments=parsed_attachments,
                    store=store,
                    actor_id=actor_id,
                    telemetry_store=active_telemetry_store,
                    game_id=active_game_id,
                    tenant_config=tenant_config,
                    tool_backend=effective_tool_backend,
                    allowed_game_ids=allowed_game_ids,
                    enforce_ownership=enforce_ownership,
                    allow_host_fallback=allow_host_fallback,
                    is_kb_only=effective_kb_only,
                    byok_config=byok_config,
                )
            else:
                assistant_msg = _execute_fast_turn(
                    question=user_msg["content"],
                    selected_provider=selected_provider,
                    project_id=project_id,
                    bq_location=bq_location,
                    attachments=parsed_attachments,
                    telemetry_store=active_telemetry_store,
                    game_id=active_game_id,
                    tenant_config=tenant_config,
                    allowed_game_ids=allowed_game_ids,
                    enforce_ownership=enforce_ownership,
                    allow_host_fallback=allow_host_fallback,
                    is_kb_only=effective_kb_only,
                    show_execution_details=show_execution_details,
                    actor_id=actor_id,
                    byok_config=byok_config,
                )
        finally:
            if generating_notice is not None:
                generating_notice.empty()

        if assistant_msg is None:
            return False

        st.markdown(assistant_msg["content"])
        if show_execution_details and assistant_msg.get("meta"):
            _render_assistant_details(assistant_msg["meta"])

    saved_session = _append_message_and_save_session(
        store=store,
        actor_id=actor_id,
        session_data=persisted_session,
        message=assistant_msg,
    )
    st.session_state["current_session"] = saved_session
    return True


def _render_user_byok_recovery_expander(default_provider: str) -> None:
    """Render a lightweight pure-Japanese BYOK input expander for quota-limited users."""
    quick_key_present = bool(str(st.session_state.get("byok_quick_api_key") or "").strip())
    with st.expander(
        "セッション限定 BYOK（ご自身の API キー）で続行する",
        expanded=not quick_key_present,
        icon=":material/key:",
    ):
        st.caption(
            "入力した API キーはこのブラウザセッションのメモリ内のみに保持され、"
            "ディスク・GCS・テレメトリには一切保存されません。"
        )
        provider_options = list(SUPPORTED_LLM_PROVIDERS)
        default_idx = (
            provider_options.index(default_provider) if default_provider in provider_options else 0
        )
        chosen_provider = st.selectbox(
            "BYOK プロバイダー",
            options=provider_options,
            index=default_idx,
            format_func=_format_provider_label,
            key="byok_quick_provider",
        )
        prev_quick_provider = st.session_state.get("byok_quick_last_provider")
        if prev_quick_provider is not None and prev_quick_provider != chosen_provider:
            st.session_state.pop("byok_quick_base_url", None)
        st.session_state["byok_quick_last_provider"] = chosen_provider
        st.text_input(
            "API キー（メモリ限定）",
            type="password",
            key="byok_quick_api_key",
            placeholder="sk-...",
        )
        spec = LLM_PROVIDER_REGISTRY[chosen_provider]
        if spec.protocol == "openai_compatible":
            url_val = st.text_input(
                "エンドポイント URL（必須・HTTPS のみ）"
                if spec.requires_custom_base_url
                else "カスタム Base URL（任意・HTTPS のみ）",
                key="byok_quick_base_url",
                placeholder=spec.default_base_url or "https://api.example.com/v1",
            )
            if url_val.strip():
                try:
                    validate_llm_base_url(url_val.strip(), resolve_dns=False)
                except ValueError as exc:
                    st.error(f"URL 検証エラー：{exc}")
        st.text_input(
            "モデル名（必須）" if spec.requires_custom_model else "モデル名（任意・上書き用）",
            key="byok_quick_model",
            placeholder=spec.default_model or "model-name",
        )
        st.button(
            "キーをクリア",
            key="byok_quick_clear_btn",
            icon=":material/delete:",
            type="secondary",
            width="content",
            on_click=_clear_byok_state,
        )


def _render_copilot_view(
    *,
    tenant_cfg: _tenant_config.TenantConfig,
    store: WorkspaceStore,
    telemetry_store: Any,
    actor_id: str,
    selected_provider: str,
    selected_mode: str,
    current_session: dict[str, Any],
    allowed_game_ids: set[str] | frozenset[str] | None = None,
    enforce_ownership: bool = False,
    allow_host_fallback: bool = True,
    is_kb_only: bool | None = None,
    show_execution_details: bool = True,
    byok_config: LlmByokConfig | None = None,
    byok_error: str = "",
) -> None:
    """Render the clean AI Copilot multi-turn workspace with pills suggestions and HITL."""
    effective_kb_only = (
        bool(is_kb_only)
        if is_kb_only is not None
        else (
            bool(getattr(tenant_cfg, "is_dynamic", False))
            and not allow_host_fallback
            and not _tenant_config.resolve_effective_project_id(
                tenant_cfg,
                allow_host_fallback=allow_host_fallback,
            )
        )
    )
    flash_success = st.session_state.pop("distill_flash_success", None)
    if flash_success:
        st.success(str(flash_success))

    bg_enabled = _background_jobs.is_background_copilot_enabled()
    if bg_enabled:
        current_session = _sync_copilot_session_jobs(
            store=store,
            actor_id=actor_id,
            game_id=tenant_cfg.game_id,
            current_session=current_session,
        )

    current_session_id = str(current_session.get("session_id") or "").strip()
    manager = _background_jobs.get_copilot_job_manager() if bg_enabled else None
    active_session_job = (
        manager.get_active_job_for_session(
            actor_id=actor_id,
            game_id=tenant_cfg.game_id,
            session_id=current_session_id,
        )
        if manager is not None and current_session_id
        else None
    )

    if manager is not None and active_session_job is None:
        other_jobs = [
            job
            for job in manager.list_jobs_for_actor(
                actor_id=actor_id,
                game_id=tenant_cfg.game_id,
            )
            if job.session_id != current_session_id
        ]
        other_running = [job for job in other_jobs if job.status == "running"]
        other_completed = [
            job for job in other_jobs if job.status == "completed" and not job.acknowledged
        ]
        if other_running:
            _render_non_copilot_polling_banner_fragment(
                store=store,
                actor_id=actor_id,
                game_id=tenant_cfg.game_id,
            )
        elif other_completed:
            other_job = other_completed[0]
            with st.container(border=True):
                with st.container(horizontal=True, vertical_alignment="center"):
                    with st.container():
                        with st.container(horizontal=True, vertical_alignment="center"):
                            st.badge("完了", icon=":material/check_circle:", color="green")
                            st.markdown("**別の会話でバックグラウンド分析が完了しました**")
                        if other_job.question_preview:
                            st.caption(f"質問: {other_job.question_preview}")
                    st.button(
                        "結果を見る",
                        key=f"copilot_other_result_btn_{other_job.job_id}",
                        icon=":material/visibility:",
                        type="primary",
                        width="content",
                        on_click=_navigate_to_copilot_job,
                        args=(store, actor_id, other_job.session_id),
                        kwargs={"sync_job": other_job},
                    )

    history_messages = list(current_session.get("messages") or [])
    has_pending_user_turn = (
        bool(history_messages)
        and str(history_messages[-1].get("role") or "").strip().lower() == "user"
        and bool(str(history_messages[-1].get("content") or "").strip())
    )
    retry_requested = bool(st.session_state.pop("copilot_retry_pending_turn", False))

    if history_messages:
        _render_chat_history(
            history_messages,
            show_execution_details=show_execution_details,
        )

    suggestions_slot = st.empty()
    quick_prompts = _build_copilot_quick_prompts(tenant_cfg, is_kb_only=effective_kb_only)
    selected_pill: str | None = None
    if not history_messages and active_session_job is None:
        with suggestions_slot.container():
            if effective_kb_only:
                st.caption(
                    f"{tenant_cfg.display_name} はナレッジベース専用モード（BigQuery 未接続）です。"
                    "登録済みナレッジ文書および添付ファイルに基づいて回答します。"
                )
            else:
                st.caption(f"{tenant_cfg.display_name} のデータ分析・離脱要因調査を開始できます。")
            selected_pill = st.pills(
                "クイック分析",
                options=list(quick_prompts.keys()),
                label_visibility="collapsed",
                key="copilot_quick_pills",
            )

    chat_submission = st.chat_input(
        "運営に関する質問を入力、または画像 / PDF / CSV / TXT を添付してください...",
        accept_file="multiple",
        file_type=list(ALLOWED_UPLOAD_TYPES),
        disabled=active_session_job is not None,
        key="chat_input",
    )
    pending_preset = st.session_state.pop("pending_preset_question", None)

    retry_existing = False
    execution_history = history_messages
    if chat_submission is not None:
        try:
            question_text, raw_files = _extract_chat_input_payload(
                chat_submission,
                tenant_cfg=tenant_cfg,
            )
        except Exception as exc:
            st.error(f"添付ファイルの読み込みに失敗しました：{exc}")
            question_text, raw_files = "", []
    elif pending_preset:
        question_text, raw_files = str(pending_preset).strip(), []
    elif selected_pill and selected_pill in quick_prompts:
        question_text, raw_files = quick_prompts[selected_pill], []
    elif retry_requested and has_pending_user_turn:
        question_text = str(history_messages[-1].get("content") or "").strip()
        raw_files = []
        retry_existing = True
        execution_history = history_messages[:-1]
    else:
        question_text, raw_files = "", []

    if active_session_job is not None and manager is not None:
        _render_copilot_session_polling_fragment(
            manager=manager,
            store=store,
            actor_id=actor_id,
            job_id=active_session_job.job_id,
        )

    if not (question_text or raw_files) and has_pending_user_turn and active_session_job is None:
        failed_notice = st.session_state.get("copilot_failed_job_notice")
        failed_error_text = ""
        if (
            isinstance(failed_notice, dict)
            and str(failed_notice.get("session_id") or "") == current_session_id
        ):
            failed_error_text = str(failed_notice.get("error_message") or "").strip()
        with st.chat_message("assistant"):
            if failed_error_text:
                st.error(failed_error_text)
            with st.container(border=True):
                st.caption(
                    "直前の質問は保持されています（回答生成が途中で中断されたか、"
                    "完了前に別タブへ移動した可能性があります）。"
                )
                st.button(
                    "直前の質問を再実行",
                    key="copilot_retry_btn",
                    icon=":material/refresh:",
                    type="secondary",
                    on_click=_queue_retry_pending_turn,
                    width="content",
                )

    quota_game_ids = sorted(allowed_game_ids) if allowed_game_ids else [tenant_cfg.game_id]
    hosted_quota_status = _observability.evaluate_daily_platform_quota(
        telemetry_store,
        actor_id=actor_id,
        game_ids=quota_game_ids,
        is_byok=False,
    )
    is_user_view = not show_execution_details
    if is_user_view and (
        not hosted_quota_status.allowed or _is_byok_requested(is_user_edition=True)
    ):
        if not hosted_quota_status.allowed and byok_config is None:
            st.warning(hosted_quota_status.message_ja)
        _render_user_byok_recovery_expander(selected_provider)
        byok_config, byok_error = _resolve_active_byok_config(
            selected_provider,
            is_user_edition=True,
        )
        if byok_config is not None:
            selected_provider = byok_config.provider

    if question_text or raw_files:
        if active_session_job is not None:
            st.warning("現在このセッションでは別の分析が実行中です。完了までお待ちください。")
        else:
            effective_is_byok = byok_config is not None
            quota_status = _observability.evaluate_daily_platform_quota(
                telemetry_store,
                actor_id=actor_id,
                game_ids=quota_game_ids,
                is_byok=effective_is_byok,
            )
            if byok_error:
                st.error(byok_error)
            elif not quota_status.allowed:
                st.warning(quota_status.message_ja)
                if not is_user_view:
                    st.caption(
                        "左サイドバーの「BYOK（自分の API キー・メモリ限定）」に"
                        "ご自身の API キーを入力すると、即座に分析を続行できます。"
                    )
            else:
                suggestions_slot.empty()
                _clear_distill_state()
                if bg_enabled:
                    turn_submitted = _submit_background_turn(
                        question_text=question_text,
                        raw_files=raw_files,
                        selected_provider=selected_provider,
                        selected_mode=selected_mode,
                        store=store,
                        actor_id=actor_id,
                        current_session=current_session,
                        history_messages=execution_history,
                        telemetry_store=telemetry_store,
                        game_id=tenant_cfg.game_id,
                        tenant_config=tenant_cfg,
                        allowed_game_ids=allowed_game_ids,
                        enforce_ownership=enforce_ownership,
                        allow_host_fallback=allow_host_fallback,
                        is_kb_only=effective_kb_only,
                        retry_existing=retry_existing,
                        byok_config=byok_config,
                        byok_error=byok_error,
                    )
                    if turn_submitted:
                        st.rerun()
                else:
                    turn_saved = _run_submitted_turn(
                        question_text=question_text,
                        raw_files=raw_files,
                        selected_provider=selected_provider,
                        selected_mode=selected_mode,
                        store=store,
                        actor_id=actor_id,
                        current_session=current_session,
                        history_messages=execution_history,
                        telemetry_store=telemetry_store,
                        game_id=tenant_cfg.game_id,
                        tenant_config=tenant_cfg,
                        allowed_game_ids=allowed_game_ids,
                        enforce_ownership=enforce_ownership,
                        allow_host_fallback=allow_host_fallback,
                        is_kb_only=effective_kb_only,
                        retry_existing=retry_existing,
                        show_execution_details=show_execution_details,
                        byok_config=byok_config,
                        byok_error=byok_error,
                    )
                    if turn_saved:
                        st.rerun()

    if active_session_job is None:
        _render_hitl_distillation_panel(
            store,
            actor_id,
            current_session,
            selected_provider,
        )


def _close_onboarding_dialog() -> None:
    """Close the BYOC onboarding modal dialog."""
    st.session_state["onboarding_dialog_open"] = False


@st.dialog(
    "ゲーム接続・テナント管理 (BYOC)",
    width="large",
    icon=":material/add_business:",
    on_dismiss=_close_onboarding_dialog,
)
def _open_onboarding_dialog(
    *,
    registry_store: _tenant_registry_store.TenantRegistryStore,
    active_game_id: str,
    actor_id: str,
    default_project_id: str = "",
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
    allowed_game_ids: set[str] | frozenset[str] | None = None,
) -> None:
    """Render the self-service BYOC onboarding & tenant management modal dialog."""
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(
            "新しいゲームの BigQuery プロジェクト接続、設定登録、"
            "およびテナント専用ナレッジベース管理をセルフサービスで実行できます。"
        )
        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            width="content",
            vertical_alignment="center",
        ):
            if st.button(
                "閉じる",
                key="onb_close_dialog_btn",
                icon=":material/close:",
                type="secondary",
                width="content",
            ):
                _close_onboarding_dialog()
                st.rerun()

    _onboarding_view.render_onboarding_panel(
        registry_store,
        active_game_id=active_game_id,
        on_switch_tenant=lambda gid: _switch_active_tenant(
            gid,
            actor_id=actor_id,
            allowed_game_ids=allowed_game_ids if enforce_ownership else None,
        ),
        default_project_id=default_project_id,
        principal_id=principal_id,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
        show_header=False,
    )


def _close_access_dialog() -> None:
    """Close the unified member & root-admin management modal dialog."""
    st.session_state["access_dialog_open"] = False
    _access_control_view.reset_access_control_state()


@st.dialog(
    "メンバー・権限管理",
    width="large",
    icon=":material/admin_panel_settings:",
    on_dismiss=_close_access_dialog,
)
def _open_access_dialog(
    *,
    access_store: _access_control_store.AccessControlStore,
    registry_store: _tenant_registry_store.TenantRegistryStore,
    principal: _auth.Principal,
) -> None:
    """Render unified member management and root-admin account management modal."""
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(
            "組み込みゲーム・BYOC ゲームの閲覧メンバー管理と、"
            "ルート管理者による管理者アカウント管理を実行できます。"
        )
        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            width="content",
            vertical_alignment="center",
        ):
            if st.button(
                "閉じる",
                key="access_close_dialog_btn",
                icon=":material/close:",
                type="secondary",
                width="content",
            ):
                _close_access_dialog()
                st.rerun()

    _access_control_view.render_access_control_panel(
        access_store=access_store,
        registry_store=registry_store,
        principal=principal,
    )


def _render_ops_view(
    *,
    tenant_cfg: _tenant_config.TenantConfig,
    store: WorkspaceStore,
    telemetry_store: Any,
    actor_id: str,
    selected_provider: str,
    current_session: dict[str, Any],
    allow_host_fallback: bool = True,
    is_kb_only: bool = False,
    game_ids: Sequence[str] | None = None,
) -> None:
    """Render sectioned Ops & FinOps workspace: FinOps, Guardrails/Metrics, Memory."""
    st.caption(
        "AI エージェントの稼働・コスト監視、セキュリティ設定・指標辞書、"
        "および長期メモリを領域別に管理します。"
    )

    saved_section = st.session_state.get("ops_active_section", OPS_SECTION_FINOPS)
    if saved_section not in OPS_SECTIONS:
        saved_section = OPS_SECTION_FINOPS
    st.session_state["ops_active_section"] = saved_section
    if st.session_state.get("ops_subtab") not in OPS_SECTIONS:
        st.session_state["ops_subtab"] = saved_section

    selected_section = st.segmented_control(
        "運用・FinOps セクション切替",
        options=list(OPS_SECTIONS),
        required=True,
        format_func=_format_ops_section_label,
        key="ops_subtab",
        persist_state="session",
        label_visibility="collapsed",
    )
    if selected_section not in OPS_SECTIONS:
        selected_section = OPS_SECTION_FINOPS
    st.session_state["ops_active_section"] = selected_section

    if selected_section == OPS_SECTION_FINOPS:
        tool_backend, mcp_fallback = _resolve_effective_tool_backend(
            tenant_cfg,
            allow_host_fallback=allow_host_fallback,
        )
        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption(
                "直近 24 時間のエージェント稼働指標、BigQuery 課金予算の消化状況、"
                "および最新のツール実行トレースを確認できます。"
            )
            with st.container(
                horizontal=True,
                horizontal_alignment="right",
                width="content",
                vertical_alignment="center",
            ):
                if is_kb_only:
                    st.badge(
                        "KB 専用",
                        icon=":material/menu_book:",
                        color="green",
                    )
                st.badge(
                    f"Storage: {'GCS' if store.backend_name == 'gcs' else 'Local'}",
                    icon=":material/cloud:" if store.backend_name == "gcs" else ":material/folder:",
                    color="green" if store.backend_name == "gcs" else "gray",
                )
                st.badge(
                    f"Backend: {tool_backend.upper()}",
                    icon=":material/hub:",
                    color="green" if tool_backend == "mcp" else "gray",
                )
                if mcp_fallback:
                    st.badge(
                        "Local 安全切替",
                        icon=":material/security:",
                        color="orange",
                    )
        _render_finops_observability_panel(
            telemetry_store,
            tenant_cfg,
            current_session,
            game_ids=game_ids,
            actor_id=actor_id,
        )
    elif selected_section == OPS_SECTION_SECURITY:
        effective_project_id = _tenant_config.resolve_effective_project_id(
            tenant_cfg,
            allow_host_fallback=allow_host_fallback,
        )
        has_project = bool(effective_project_id)
        has_project_override = bool(
            tenant_cfg.gcp_project_id
            or _tenant_config.resolve_tenant_project_overrides().get(tenant_cfg.game_id, "")
        )
        has_gemini_key = is_server_provider_configured("gemini")
        has_deepseek_key = is_server_provider_configured("deepseek")
        has_openai_key = is_server_provider_configured("openai")
        has_openrouter_key = is_server_provider_configured("openrouter")
        has_custom_llm = is_server_provider_configured("custom")

        try:
            fallback_allowed = _tenant_config.resolve_allow_external_llm_fallback(tenant_cfg)
        except ValueError:
            fallback_allowed = False

        if selected_provider == "gemini":
            if not fallback_allowed:
                fallback_status = "無効（越境 LLM フォールバック禁止）"
            elif has_deepseek_key:
                fallback_status = f"有効（503/429時に {DEEPSEEK_MODEL} へ切替）"
            else:
                fallback_status = "無効（DEEPSEEK_API_KEY 未設定）"
        else:
            fallback_status = f"対象外（{_format_provider_label(selected_provider)} がプライマリ）"

        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption(
                "読み取り専用 BigQuery ガードレール・接続環境ステータス、"
                "およびガバナンス済みセマンティック指標の公式 SQL 定義を確認できます。"
            )
            with st.container(
                horizontal=True,
                horizontal_alignment="right",
                width="content",
                vertical_alignment="center",
            ):
                st.badge(
                    "読み取り専用ゲート: ON",
                    icon=":material/verified_user:",
                    color="green",
                )
                st.badge(
                    f"上限: {MAX_BYTES_BILLED // (1024 * 1024)} MB",
                    icon=":material/shield:",
                    color="blue",
                )

        with st.container(border=True):
            st.subheader(
                "セキュリティ & コストガードレール",
                icon=":material/verified_user:",
                anchor=False,
            )
            st.caption("実行中の BigQuery 安全制限・Storage Backend・API キー接続状態です。")
            st.table(
                {
                    "読み取り専用ゲート": "`ON`（`SELECT` / `WITH` のみ、`SELECT *` 禁止）",
                    "許可データセット": f"`{ALLOWED_DATASET}`",
                    "最大課金スキャン上限": f"`{MAX_BYTES_BILLED // (1024 * 1024)} MB`（累計）",
                    "タイムアウト制限": "`20秒 / ステップ`・`合計 45秒`",
                    "Storage Backend": f"`{'GCS' if store.backend_name == 'gcs' else 'Local'}`",
                    "フォールバック": fallback_status,
                    "GCP_PROJECT_ID": (
                        f"設定済み (`{effective_project_id}`)"
                        if has_project_override
                        else (
                            "設定済み"
                            if has_project
                            else ("未設定（ナレッジベース専用モード）" if is_kb_only else "未設定")
                        )
                    ),
                    "GEMINI_API_KEY": "設定済み" if has_gemini_key else "未設定",
                    "DEEPSEEK_API_KEY": "設定済み" if has_deepseek_key else "未設定",
                    "OPENAI_API_KEY": "設定済み" if has_openai_key else "未設定",
                    "OPENROUTER_API_KEY": "設定済み" if has_openrouter_key else "未設定",
                    "CUSTOM_LLM": "設定済み" if has_custom_llm else "未設定",
                },
                border="horizontal",
                width="content",
                alt="セキュリティガードレールおよび接続環境のステータス一覧",
            )

        with st.container(border=True):
            st.subheader(
                "セマンティック指標辞書 (Semantic Metrics)",
                icon=":material/menu_book:",
                anchor=False,
            )
            try:
                catalog = get_semantic_catalog()
                st.caption(
                    f"`analytics_marts` のガバナンス済み指標 {len(catalog.metrics)} 件"
                    "（各指標を開いて公式 SQL を確認できます）"
                )
                for metric in catalog.metrics:
                    with st.expander(
                        f"{metric.name} — {metric.label}",
                        expanded=False,
                        icon=":material/functions:",
                    ):
                        st.markdown(f"**`{metric.name}`** — {metric.label}")
                        st.caption(
                            f"参照モデル: `analytics_marts.{metric.source_model}` | "
                            f"種別: `{metric.metric_type}` | 単位: `{metric.unit or '-'}`"
                        )
                        st.code(metric.canonical_sql, language="sql")
            except Exception as exc:
                st.warning(f"セマンティック指標辞書の読み込みに失敗しました：{exc}")
    elif selected_section == OPS_SECTION_MEMORY:
        memories = store.list_memories(actor_id)
        category_counts: dict[str, int] = {}
        for mem in memories:
            cat = str(mem.get("category") or "insights")
            category_counts[cat] = category_counts.get(cat, 0) + 1

        with st.container(horizontal=True, vertical_alignment="center"):
            st.caption(
                "現在のアカウントに保存された長期メモリ（業務定義・運用方針・過去インサイト）を"
                "カテゴリ別に確認・整理できます。"
            )
            with st.container(
                horizontal=True,
                horizontal_alignment="right",
                width="content",
                vertical_alignment="center",
            ):
                st.badge(
                    f"登録数: {len(memories)} 件",
                    icon=":material/psychology:",
                    color="blue" if memories else "gray",
                )

        with st.container(border=True):
            st.subheader(
                "長期メモリライブラリ (Memory Store)",
                icon=":material/psychology:",
                anchor=False,
            )
            st.caption(f"アカウント / ロール `{actor_id}` の保存済み長期メモリ：{len(memories)} 件")
            if category_counts:
                with st.container(horizontal=True, vertical_alignment="center"):
                    for cat_name, cat_count in sorted(category_counts.items()):
                        st.badge(
                            f"{cat_name}: {cat_count}",
                            icon=":material/label:",
                            color=MEMORY_CATEGORY_BADGE_COLORS.get(cat_name, "blue"),
                        )
            if not memories:
                st.info(
                    "長期メモリはまだ登録されていません。"
                    "AI コパイロットでの会話完了後、「この会話から有益な知見を抽出」"
                    "から登録できます。",
                    icon=":material/lightbulb:",
                )
            for mem in memories:
                mem_id = str(mem.get("memory_id") or "")
                category = str(mem.get("category") or "insights")
                badge_color = MEMORY_CATEGORY_BADGE_COLORS.get(category, "blue")
                with st.container(border=True):
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.badge(category, icon=":material/label:", color=badge_color)
                        st.caption(f"更新日時 (JST): {mem.get('updated_at_jst', 'N/A')}")
                    st.markdown(f"**{mem.get('title', '')}**")
                    st.markdown(str(mem.get("content", "")))
                    if mem.get("superseded_title"):
                        st.caption(
                            f"置換対象（旧エントリ）：{mem['superseded_title']} "
                            f"(`{mem.get('supersedes_id', '')}`)"
                        )
                    if st.button(
                        "削除",
                        icon=":material/delete:",
                        key=f"del_mem_{mem_id}",
                        width="content",
                    ):
                        store.delete_memory(actor_id, mem_id)
                        st.rerun()


def _render_empty_tenant_onboarding(
    *,
    registry_store: _tenant_registry_store.TenantRegistryStore,
    principal: _auth.Principal,
) -> None:
    """Render pure-Japanese 0-tenant welcome card and direct BYOC onboarding wizard."""
    with st.container(border=True):
        st.badge(
            "初期セットアップ",
            icon=":material/rocket_launch:",
            color="blue",
        )
        st.title("LiveOps Agent へようこそ", anchor=False)
        st.markdown(
            "現在このアカウントに紐づくゲームタイトルが登録されていません。"
            "下の BYOC ウィザードから最初のゲーム（BigQuery プロジェクトまたは"
            "ナレッジベース）を接続してください。"
        )
        if st.button(
            "最初のゲームを接続",
            key="empty_state_connect_btn",
            type="primary",
            icon=":material/add_business:",
            width="content",
        ):
            _onboarding_view.reset_onboarding_form()
            st.session_state["onboarding_dialog_open"] = False
            st.rerun()

    effective_default_project = (
        os.environ.get("GCP_PROJECT_ID", "").strip() if principal.is_admin else ""
    )
    with st.container(border=True):
        _onboarding_view.render_onboarding_panel(
            registry_store,
            active_game_id="",
            on_switch_tenant=lambda gid: _switch_active_tenant(
                gid,
                actor_id=principal.principal_id,
                allowed_game_ids={gid} if gid else set(),
            ),
            default_project_id=effective_default_project,
            principal_id=principal.principal_id,
            is_admin=principal.is_admin,
            enforce_ownership=True,
        )


def main() -> None:
    """Render the Streamlit multi-tenant LiveOps SaaS workspace."""
    st.session_state.setdefault("onboarding_dialog_open", False)
    st.session_state.setdefault("access_dialog_open", False)
    oidc_enabled = _auth.is_oidc_login_enabled()
    principal: _auth.Principal | None = None
    access_store: _access_control_store.AccessControlStore | None = None

    if oidc_enabled:
        st.set_page_config(
            page_title="LiveOps Agent — マルチゲーム運営 AI",
            page_icon=":material/analytics:",
            layout="wide",
            initial_sidebar_state="auto",
        )
        principal = _auth.render_login_gate()
        if principal is None:
            return

    bucket_name = _resolve_workspace_bucket()
    store: WorkspaceStore | None = None
    store_error: Exception | None = None
    try:
        store = get_workspace_store(bucket_name)
    except Exception as exc:
        store_error = exc

    if oidc_enabled and principal is not None:
        if st.session_state.get("auth_principal_id") != principal.principal_id:
            st.session_state["auth_principal_id"] = principal.principal_id
            st.session_state["active_game_id"] = ""
            st.session_state["current_session"] = _create_empty_session(principal.principal_id)
            st.session_state.pop("copilot_retry_pending_turn", None)
            st.session_state.pop("copilot_failed_job_notice", None)
            st.session_state.pop("ops_active_section", None)
            st.session_state.pop("ops_subtab", None)
            st.session_state.pop("preview_user_edition", None)
            st.session_state["onboarding_dialog_open"] = False
            st.session_state["access_dialog_open"] = False
            _access_control_view.reset_access_control_state()
            _clear_distill_state()
            _clear_byok_state()
            _onboarding_view.reset_onboarding_form()
            _dashboard_view.clear_dashboard_cache()

        if store is None:
            st.error(f"WorkspaceStore の初期化に失敗しました：{store_error}")
            return

        access_store = _create_access_control_store(store)
        resolved_principal = _auth.apply_dynamic_admins(principal, access_store.list_admin_ids())
        assert resolved_principal is not None
        principal = resolved_principal
        static_member_map = access_store.get_static_member_map()

        registry_store = _create_tenant_registry_store(store)
        available_tenants = _tenant_config.list_available_tenants(
            registry_store=registry_store,
            project_root=_tenant_config.PROJECT_ROOT,
            include_disabled_static=False,
            principal_id=principal.principal_id,
            is_admin=principal.is_admin,
            enforce_ownership=True,
            static_member_map=static_member_map,
        )
        allowed_ids = {str(item["game_id"]) for item in available_tenants}
        requested_game_id = str(st.session_state.get("active_game_id") or "").strip().lower()

        tenant_cfg: _tenant_config.TenantConfig | None = None
        if available_tenants:
            if requested_game_id not in allowed_ids:
                env_gid = os.environ.get("GAME_ID", "").strip().lower()
                requested_game_id = (
                    env_gid if env_gid in allowed_ids else str(available_tenants[0]["game_id"])
                )
                st.session_state["active_game_id"] = requested_game_id
            try:
                tenant_cfg = _tenant_config.load_unified_tenant_config(
                    requested_game_id,
                    registry_store=registry_store,
                    project_root=_tenant_config.PROJECT_ROOT,
                    principal_id=principal.principal_id,
                    is_admin=principal.is_admin,
                    enforce_ownership=True,
                    static_member_map=static_member_map,
                )
            except (ValueError, PermissionError):
                fallback_gid = str(available_tenants[0]["game_id"])
                st.session_state["active_game_id"] = fallback_gid
                try:
                    tenant_cfg = _tenant_config.load_unified_tenant_config(
                        fallback_gid,
                        registry_store=registry_store,
                        project_root=_tenant_config.PROJECT_ROOT,
                        principal_id=principal.principal_id,
                        is_admin=principal.is_admin,
                        enforce_ownership=True,
                        static_member_map=static_member_map,
                    )
                except (ValueError, PermissionError):
                    tenant_cfg = None
        else:
            st.session_state["active_game_id"] = ""

        st.session_state["active_actor_id"] = principal.principal_id
        st.session_state.setdefault(
            "current_session",
            _create_empty_session(principal.principal_id),
        )
        if (
            tenant_cfg is not None
            and st.session_state.get("active_view") == VIEW_COPILOT
            and _background_jobs.is_background_copilot_enabled()
        ):
            _sync_copilot_session_jobs(
                store=store,
                actor_id=principal.principal_id,
                game_id=tenant_cfg.game_id,
                current_session=st.session_state["current_session"],
            )
        allow_host_fallback = (
            _tenant_config.is_host_project_fallback_allowed(
                tenant_cfg,
                is_admin=principal.is_admin,
                enforce_ownership=True,
            )
            if tenant_cfg is not None
            else True
        )
        is_kb_only = (
            _tenant_config.is_kb_only_tenant(
                tenant_cfg,
                is_admin=principal.is_admin,
                enforce_ownership=True,
            )
            if tenant_cfg is not None
            else False
        )
        tool_backend, mcp_fallback = (
            _resolve_effective_tool_backend(
                tenant_cfg,
                allow_host_fallback=allow_host_fallback,
            )
            if tenant_cfg is not None
            else ("local", False)
        )
        effective_edition, can_preview_user_edition = _resolve_session_app_edition(
            principal,
            oidc_enabled=True,
        )
        selected_provider, selected_mode, actor_id = _render_sidebar(
            store,
            tenant_cfg=tenant_cfg,
            auth_actor=None,
            registry_store=registry_store,
            available_tenants=available_tenants,
            effective_tool_backend=tool_backend,
            mcp_fallback=mcp_fallback,
            principal=principal,
            enforce_ownership=True,
            allow_host_fallback=allow_host_fallback,
            is_kb_only=is_kb_only,
            effective_edition=effective_edition,
            can_preview_user_edition=can_preview_user_edition,
        )

        if tenant_cfg is None:
            _render_empty_tenant_onboarding(
                registry_store=registry_store,
                principal=principal,
            )
            return

        _assert_tenant_allowed(tenant_cfg, allowed_ids, enforce_ownership=True)
        enforce_ownership = True
    else:
        env_default_game_id = _resolve_active_game_id()
        st.session_state.setdefault("active_game_id", env_default_game_id)
        requested_game_id = str(st.session_state.get("active_game_id") or env_default_game_id)

        registry_store = None
        if store is not None:
            registry_store = _create_tenant_registry_store(store)
            try:
                tenant_cfg = _tenant_config.load_unified_tenant_config(
                    requested_game_id,
                    registry_store=registry_store,
                    project_root=_tenant_config.PROJECT_ROOT,
                )
            except ValueError:
                st.session_state["active_game_id"] = env_default_game_id
                tenant_cfg = _tenant_config.load_unified_tenant_config(
                    env_default_game_id,
                    registry_store=registry_store,
                    project_root=_tenant_config.PROJECT_ROOT,
                )
        else:
            tenant_cfg = _tenant_config.load_tenant_config(requested_game_id)

        st.set_page_config(
            page_title=f"{tenant_cfg.display_name} — LiveOps AI",
            page_icon=":material/analytics:",
            layout="wide",
            initial_sidebar_state="expanded",
        )
        _auth.render_login_gate()

        auth_actor = _resolve_authenticated_actor()
        if _is_auth_header_required() and not auth_actor.locked:
            st.error(
                "認証ヘッダー（X-Goog-Authenticated-User-Email）が見つかりません。"
                "IAP 経由でアクセスするか、ローカル開発時は REQUIRE_AUTH_HEADER を"
                "無効にしてください。"
            )
            st.stop()

        if store is None:
            st.error(f"WorkspaceStore の初期化に失敗しました：{store_error}")
            return

        initial_actor = auth_actor.actor_id if auth_actor.locked else DEFAULT_ACTOR_ID
        st.session_state.setdefault("active_actor_id", initial_actor)
        if auth_actor.locked and st.session_state.get("active_actor_id") != auth_actor.actor_id:
            st.session_state["active_actor_id"] = auth_actor.actor_id
            st.session_state["current_session"] = _create_empty_session(auth_actor.actor_id)
            st.session_state.pop("copilot_retry_pending_turn", None)
            st.session_state.pop("copilot_failed_job_notice", None)
            _clear_distill_state()
            _clear_byok_state()
        st.session_state.setdefault(
            "current_session",
            _create_empty_session(st.session_state["active_actor_id"]),
        )
        if (
            st.session_state.get("active_view") == VIEW_COPILOT
            and _background_jobs.is_background_copilot_enabled()
        ):
            _sync_copilot_session_jobs(
                store=store,
                actor_id=str(st.session_state.get("active_actor_id") or DEFAULT_ACTOR_ID),
                game_id=tenant_cfg.game_id,
                current_session=st.session_state["current_session"],
            )

        available_tenants = _tenant_config.list_available_tenants(
            registry_store=registry_store,
            project_root=_tenant_config.PROJECT_ROOT,
            include_disabled_static=False,
            ensure_game_id=tenant_cfg.game_id,
        )
        allowed_ids = {str(item["game_id"]) for item in available_tenants}
        enforce_ownership = False
        allow_host_fallback = _tenant_config.is_host_project_fallback_allowed(
            tenant_cfg,
            is_admin=False,
            enforce_ownership=False,
        )
        is_kb_only = _tenant_config.is_kb_only_tenant(
            tenant_cfg,
            is_admin=False,
            enforce_ownership=False,
        )
        tool_backend, mcp_fallback = _resolve_effective_tool_backend(
            tenant_cfg,
            allow_host_fallback=allow_host_fallback,
        )

        effective_edition, can_preview_user_edition = _resolve_session_app_edition(
            None,
            oidc_enabled=False,
        )
        selected_provider, selected_mode, actor_id = _render_sidebar(
            store,
            tenant_cfg=tenant_cfg,
            auth_actor=auth_actor,
            registry_store=registry_store,
            available_tenants=available_tenants,
            effective_tool_backend=tool_backend,
            mcp_fallback=mcp_fallback,
            allow_host_fallback=allow_host_fallback,
            is_kb_only=is_kb_only,
            effective_edition=effective_edition,
            can_preview_user_edition=can_preview_user_edition,
        )

    assert tenant_cfg is not None
    is_user_edition = effective_edition == "user"
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title(f"{tenant_cfg.display_name}", anchor=False)
        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            width="content",
            vertical_alignment="center",
        ):
            st.badge(
                tenant_cfg.game_id,
                icon=":material/sports_esports:",
                color="blue",
            )
            if tenant_cfg.is_dynamic:
                st.badge(
                    "BYOC",
                    icon=":material/cloud_done:",
                    color="blue",
                )
            if is_kb_only:
                st.badge(
                    "KB 専用",
                    icon=":material/menu_book:",
                    color="green",
                )
            if not is_user_edition:
                st.badge(
                    f"Backend: {tool_backend.upper()}",
                    icon=":material/hub:",
                    color="green" if tool_backend == "mcp" else "gray",
                )
                if mcp_fallback:
                    st.badge(
                        "MCP→Local 安全切替",
                        icon=":material/security:",
                        color="orange",
                    )
            st.badge(
                f"{tenant_cfg.base_currency} · {tenant_cfg.timezone}",
                icon=":material/schedule:",
                color="gray",
            )

    allowed_views = _resolve_allowed_views(effective_edition)
    st.session_state.setdefault("active_view", VIEW_DASHBOARD)
    if st.session_state.get("active_view") not in allowed_views:
        st.session_state["active_view"] = VIEW_DASHBOARD
    selected_view = st.segmented_control(
        "ビュー切替",
        options=list(allowed_views),
        required=True,
        format_func=_format_view_label,
        key="active_view",
        label_visibility="collapsed",
    )
    if selected_view not in allowed_views:
        selected_view = VIEW_DASHBOARD

    telemetry_store = _create_telemetry_store(store)
    current_session = st.session_state.get("current_session") or _create_empty_session(actor_id)

    if selected_view != VIEW_COPILOT and _background_jobs.is_background_copilot_enabled():
        _render_background_status_banner(
            store=store,
            actor_id=actor_id,
            game_id=tenant_cfg.game_id,
        )

    if selected_view == VIEW_DASHBOARD:
        _assert_tenant_allowed(
            tenant_cfg,
            allowed_ids,
            enforce_ownership=enforce_ownership,
        )
        _dashboard_view.render_dashboard(
            tenant_cfg=tenant_cfg,
            on_drilldown=_queue_copilot_drilldown,
            allow_host_project_fallback=allow_host_fallback,
            kb_only=is_kb_only,
            actor_id=actor_id,
            enable_bqml=bool(getattr(tenant_cfg, "enable_bqml", True)),
            is_admin=bool(principal.is_admin)
            if (enforce_ownership and principal is not None)
            else True,
            enforce_ownership=enforce_ownership,
        )
    elif selected_view == VIEW_COPILOT:
        active_byok_config, active_byok_error = _resolve_active_byok_config(
            selected_provider,
            is_user_edition=is_user_edition,
        )
        _render_copilot_view(
            tenant_cfg=tenant_cfg,
            store=store,
            telemetry_store=telemetry_store,
            actor_id=actor_id,
            selected_provider=selected_provider,
            selected_mode=selected_mode,
            current_session=current_session,
            allowed_game_ids=allowed_ids,
            enforce_ownership=enforce_ownership,
            allow_host_fallback=allow_host_fallback,
            is_kb_only=is_kb_only,
            show_execution_details=not is_user_edition,
            byok_config=active_byok_config,
            byok_error=active_byok_error,
        )
    elif selected_view == VIEW_OPS and not is_user_edition:
        _render_ops_view(
            tenant_cfg=tenant_cfg,
            store=store,
            telemetry_store=telemetry_store,
            actor_id=actor_id,
            selected_provider=selected_provider,
            current_session=current_session,
            allow_host_fallback=allow_host_fallback,
            is_kb_only=is_kb_only,
            game_ids=sorted(allowed_ids) if allowed_ids else [tenant_cfg.game_id],
        )

    if is_user_edition and st.session_state.get("access_dialog_open"):
        st.session_state["access_dialog_open"] = False
        _access_control_view.reset_access_control_state()

    if st.session_state.get("onboarding_dialog_open"):
        dialog_default_project = (
            os.environ.get("GCP_PROJECT_ID", "").strip()
            if (not enforce_ownership or (principal is not None and principal.is_admin))
            else ""
        )
        _open_onboarding_dialog(
            registry_store=registry_store or _create_tenant_registry_store(store),
            active_game_id=tenant_cfg.game_id,
            actor_id=actor_id,
            default_project_id=dialog_default_project,
            principal_id=principal.principal_id if principal is not None else None,
            is_admin=principal.is_admin if principal is not None else False,
            enforce_ownership=enforce_ownership,
            allowed_game_ids=allowed_ids,
        )
    elif (
        st.session_state.get("access_dialog_open")
        and enforce_ownership
        and principal is not None
        and principal.is_admin
        and not is_user_edition
    ):
        _open_access_dialog(
            access_store=access_store or _create_access_control_store(store),
            registry_store=registry_store or _create_tenant_registry_store(store),
            principal=principal,
        )


if __name__ == "__main__":
    main()
