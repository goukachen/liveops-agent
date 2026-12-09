"""Streamlit multi-turn LiveOps workspace with multimodal input and dual-layer memory."""

from __future__ import annotations

import datetime
import os
import sys
import time
from collections.abc import Mapping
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
    DEEPSEEK_MODEL,
    DEFAULT_BQ_LOCATION,
    MAX_BYTES_BILLED,
    SUPPORTED_LLM_PROVIDERS,
    _get_gemini_model,
    _get_llm_provider,
    extract_sql,
    generate_sql_with_meta,
    load_dbt_metadata,
    run_safe_query,
    summarize_answer_with_meta,
    validate_read_only_sql,
)

try:
    from ai_demo import observability as _observability  # noqa: E402
    from ai_demo import semantic_layer as _semantic_layer  # noqa: E402
    from ai_demo import tenant_config as _tenant_config  # noqa: E402
    from ai_demo.mcp_client import (  # noqa: E402
        MAX_TOTAL_BYTES_BILLED,
        resolve_tool_backend,
    )
except ImportError:
    import observability as _observability  # noqa: E402
    import semantic_layer as _semantic_layer  # noqa: E402
    import tenant_config as _tenant_config  # noqa: E402
    from mcp_client import (  # noqa: E402
        MAX_TOTAL_BYTES_BILLED,
        resolve_tool_backend,
    )

MODE_REACT = "自律型 ReAct エージェント (多段階推論・自己修復)"
MODE_FAST = "高速ワークフロー (単発 Text-to-SQL)"
AGENT_MODES: tuple[str, ...] = (MODE_REACT, MODE_FAST)

ACTOR_ROLES: tuple[str, ...] = (
    DEFAULT_ACTOR_ID,
    "liveops_lead",
    "cs_manager",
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
    "请用通俗易懂的语言分析我上传的附件内容，并结合当前游戏运营指标给出建议。"
)


def _build_attachment_only_prompt(
    tenant_cfg: _tenant_config.TenantConfig | None = None,
) -> str:
    """Build a tenant-aware default prompt for attachment-only submissions."""
    if tenant_cfg is None:
        return DEFAULT_ATTACHMENT_ONLY_PROMPT
    return (
        f"请用通俗易懂的语言分析我上传的附件内容，并结合 {tenant_cfg.display_name} "
        "运营指标给出建议。"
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
        "6. 重点关卡失败率 & 统一事件分布分析 (fct_game_events)",
        "基于 fct_game_events 统计游戏事件类型分布，"
        "并按 stage_fail_rate 标准口径分析重点关卡（focus_stages）的通关率与失败率排行",
    ),
    (
        "7. 多币种汇率波动 & JPY 换算营收构成 (dim_fx_rates)",
        "结合 dim_fx_rates 的日次汇率波动与 fct_daily_kpi_summary，"
        "分析多币种换算为基准货币 JPY 的总营收趋势与 ARPPU 变化",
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


def _render_finops_observability_panel(
    telemetry_store: Any,
    tenant_cfg: _tenant_config.TenantConfig | None,
    current_session: dict[str, Any] | None,
) -> None:
    """Render collapsed FinOps budget progress, 24h health metrics, and latest tool trace."""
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

    with st.expander(
        "FinOps 与可观测性 (24h Health & Session Budget)",
        expanded=False,
        icon=":material/monitoring:",
    ):
        st.caption(f"最近一次/当前会话查询预算消耗：已用 {used_mb:.2f} MB / {cap_mb:.2f} MB")
        st.progress(ratio, text=f"已用 {used_mb:.2f} MB / {cap_mb:.2f} MB")

        col_runs, col_elapsed, col_billed, col_fallback, col_sec = st.columns(5)
        col_runs.metric("24h 运行数", f"{summary.total_runs}", border=True, height="stretch")
        col_elapsed.metric(
            "平均耗时",
            f"{summary.avg_elapsed_seconds:.2f} s",
            border=True,
            height="stretch",
        )
        col_billed.metric(
            "24h 累计计费 MB",
            f"{summary.total_bytes_billed_mb:.2f} MB",
            border=True,
            height="stretch",
        )
        col_fallback.metric(
            "降级率 %",
            f"{summary.fallback_rate * 100:.1f}%",
            border=True,
            height="stretch",
        )
        col_sec.metric(
            "安全拦截次数",
            f"{summary.total_security_violations}",
            border=True,
            height="stretch",
        )

        if load_error:
            st.caption(f"遥测加载已安全降级：{load_error}")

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
                st.markdown("**最近一次工具 Trace 摘要**")
                st.caption(f"共 {len(trace_rows)} 次调用：{summary_steps}")
                st.dataframe(
                    pd.DataFrame(trace_rows),
                    hide_index=True,
                    width="stretch",
                    alt="Latest assistant turn tool execution trace summary",
                )
        elif latest_meta is not None:
            mode_label = str(latest_meta.get("mode") or "-")
            st.caption(f"最近一次回答模式：`{mode_label}`（本次未触发 ReAct 工具 Trace）。")
        else:
            st.caption("当前会话暂无工具 Trace，发送问题后将在此展示。")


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
    """Queue a sidebar preset question to execute immediately in the active chat."""
    st.session_state["pending_preset_question"] = question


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
            caption_text += f" | 已自动脱敏 {pii_count} 处 PII"
        st.caption(caption_text)
        for warning_msg in warnings:
            st.warning(warning_msg)


def _render_assistant_details(meta: dict[str, Any]) -> None:
    """Render collapsed execution trace, SQL, model status, and BigQuery metrics."""
    with st.expander(
        "エージェント思考・ツール実行ログ / 技术细节",
        expanded=False,
    ):
        if meta.get("fallback_triggered"):
            st.warning(
                "Gemini API unavailable or timed out (503/429/timeout). "
                f"Automatically continued with **{meta.get('model_used', DEEPSEEK_MODEL)}**."
            )

        model_used = str(meta.get("model_used") or "unknown")
        bytes_billed = int(meta.get("bytes_billed_total") or 0)
        elapsed_seconds = meta.get("elapsed_seconds", 0)
        trace = meta.get("tool_trace") or []
        sql = str(meta.get("sql") or "").strip()

        if trace or meta.get("mode") == MODE_REACT:
            st.info(
                f"**Responding Model:** `{model_used}` | "
                f"**Tool Calls:** `{len(trace)}` | "
                f"**Cumulative Billed:** `{bytes_billed:,}` bytes | "
                f"**Elapsed:** `{elapsed_seconds}s`"
            )
            if trace:
                st.dataframe(
                    pd.DataFrame(trace),
                    width="stretch",
                    alt="Agent tool execution trace",
                )
            else:
                st.caption("No external tool calls were required for this response.")
        else:
            bytes_processed = int(meta.get("bytes_processed") or 0)
            row_count = int(meta.get("row_count") or 0)
            st.info(
                f"**Responding Model:** `{model_used}` | "
                f"**Rows:** `{row_count}` | "
                f"**Bytes Processed:** `{bytes_processed:,}` | "
                f"**Bytes Billed:** `{bytes_billed:,}` | "
                f"**Elapsed:** `{elapsed_seconds}s`"
            )

        if sql:
            st.code(sql, language="sql")

        rows = meta.get("rows")
        if isinstance(rows, list):
            if rows:
                st.dataframe(
                    pd.DataFrame(rows),
                    width="stretch",
                    alt="BigQuery query result preview",
                )
            elif sql:
                st.info("Query executed successfully and returned 0 rows.")


def _render_chat_history(messages: list[dict[str, Any]]) -> None:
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
                if isinstance(meta, dict) and meta:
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


def _render_sidebar(
    store: WorkspaceStore,
    tenant_cfg: _tenant_config.TenantConfig | None = None,
) -> tuple[str, str, str]:
    """Render tenant banner, controls, semantic metrics dictionary, presets, and memory store."""
    active_tenant = tenant_cfg or _tenant_config.load_tenant_config()
    tool_backend = _resolve_active_tool_backend()
    focus_stages_display = (
        ", ".join(active_tenant.focus_stages) if active_tenant.focus_stages else "-"
    )

    with st.sidebar:
        st.header(f"{active_tenant.display_name} LiveOps")
        with st.container(border=True):
            st.caption(
                f"**Active Tenant:** `{active_tenant.game_id}` ({active_tenant.display_name})"
            )
            st.caption(f"**Tool Backend:** `{tool_backend}`")
            st.caption(
                f"**Currency:** `{active_tenant.base_currency}` | "
                f"**TZ:** `{active_tenant.timezone}`"
            )
            st.caption(f"**Focus Stages:** `{focus_stages_display}`")

        selected_actor = st.selectbox(
            "Operator Role (`actor_id`)",
            options=list(ACTOR_ROLES),
            index=0,
            key="actor_id_select",
        )
        if selected_actor not in ACTOR_ROLES:
            selected_actor = DEFAULT_ACTOR_ID

        if st.session_state.get("active_actor_id") != selected_actor:
            st.session_state["active_actor_id"] = selected_actor
            st.session_state["current_session"] = _create_empty_session(selected_actor)
            _clear_distill_state()

        backend_label = (
            "GCS (`AI_WORKSPACE_BUCKET`)"
            if store.backend_name == "gcs"
            else "Local (`local_ai_workspace/`)"
        )
        st.caption(f"Storage Backend: **{backend_label}**")

        selected_mode = st.radio(
            "Execution Mode",
            options=list(AGENT_MODES),
            index=0,
            key="execution_mode_radio",
        )

        default_provider = _resolve_default_provider()
        default_index = SUPPORTED_LLM_PROVIDERS.index(default_provider)
        gemini_model = _get_gemini_model()

        selected_provider = st.radio(
            "Primary LLM Provider (`LLM_PROVIDER`)",
            options=list(SUPPORTED_LLM_PROVIDERS),
            index=default_index,
            format_func=lambda p: (
                f"Gemini ({gemini_model})" if p == "gemini" else f"DeepSeek ({DEEPSEEK_MODEL})"
            ),
            key="llm_provider_radio",
        )

        st.divider()
        st.subheader("Conversations")

        current_session = st.session_state.get("current_session") or _create_empty_session(
            selected_actor
        )
        current_msgs = current_session.get("messages") or []

        if st.button(
            "+ 新建对话",
            key="new_session_btn",
            width="stretch",
            type="secondary",
        ):
            st.session_state["current_session"] = _create_empty_session(selected_actor)
            _clear_distill_state()
            st.rerun()

        export_markdown = store.export_session_markdown(current_session)
        export_filename = (
            f"{current_session.get('session_id') or f'{active_tenant.game_id}_session'}.md"
        )
        st.download_button(
            "导出 Markdown",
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
            st.caption("历史对话列表")
            for sess in sessions:
                sess_id = str(sess.get("session_id") or "")
                sess_title = str(sess.get("title") or "Untitled Session")
                msg_count = int(sess.get("message_count") or 0)
                prefix = "▶ " if sess_id == active_session_id else ""
                col_open, col_del = st.columns([0.74, 0.26], vertical_alignment="center")
                with col_open:
                    if st.button(
                        f"{prefix}{sess_title} ({msg_count})",
                        key=f"open_sess_{sess_id}",
                        width="stretch",
                        help=f"Updated (JST): {sess.get('updated_at_jst', 'N/A')}",
                    ):
                        loaded = store.load_session(selected_actor, sess_id)
                        if loaded is not None:
                            st.session_state["current_session"] = loaded
                            _clear_distill_state()
                            st.rerun()
                with col_del:
                    if st.button(
                        "删",
                        icon=":material/delete:",
                        key=f"del_sess_{sess_id}",
                        width="stretch",
                        help="删除此历史对话",
                    ):
                        store.delete_session(selected_actor, sess_id)
                        if sess_id == active_session_id:
                            st.session_state["current_session"] = _create_empty_session(
                                selected_actor
                            )
                            _clear_distill_state()
                        st.rerun()
        else:
            st.caption("暂无历史对话，发送消息后将自动持久化。")

        st.divider()
        st.subheader("Preset Questions (Demo)")
        for idx, (label, preset_text) in enumerate(_build_tenant_preset_questions(active_tenant)):
            st.button(
                label,
                key=f"preset_btn_{idx}",
                width="stretch",
                on_click=_set_preset_question,
                args=(preset_text,),
            )

        st.divider()
        with st.expander(
            "语义指标字典 (Semantic Metrics)",
            expanded=False,
            icon=":material/menu_book:",
        ):
            try:
                catalog = get_semantic_catalog()
                st.caption(f"已加载 {len(catalog.metrics)} 个受治理语义指标 (`analytics_marts`)")
                for metric in catalog.metrics:
                    with st.container(border=True):
                        st.markdown(f"**`{metric.name}`** — {metric.label}")
                        st.caption(
                            f"适用表: `analytics_marts.{metric.source_model}` | "
                            f"类型: `{metric.metric_type}` | 单位: `{metric.unit or '-'}`"
                        )
                        st.code(metric.canonical_sql, language="sql")
            except Exception as exc:
                st.warning(f"语义指标目录加载失败：{exc}")

        st.divider()
        memories = store.list_memories(selected_actor)
        with st.expander("🧠 已沉淀知识库 (Memory Store)", expanded=False):
            st.caption(f"角色 `{selected_actor}` 已沉淀 {len(memories)} 条长期记忆")
            if not memories:
                st.caption("暂无长期记忆。完成对话后可通过主界面「提炼本对话有价值知识」审核写入。")
            for mem in memories:
                mem_id = str(mem.get("memory_id") or "")
                category = str(mem.get("category") or "insights")
                badge_color = MEMORY_CATEGORY_BADGE_COLORS.get(category, "blue")
                with st.container(border=True):
                    st.badge(category, color=badge_color)
                    st.markdown(f"**{mem.get('title', '')}**")
                    st.markdown(str(mem.get("content", "")))
                    if mem.get("superseded_title"):
                        st.caption(
                            f"替代旧条目：{mem['superseded_title']} "
                            f"(`{mem.get('supersedes_id', '')}`)"
                        )
                    st.caption(f"更新时间 (JST): {mem.get('updated_at_jst', 'N/A')}")
                    if st.button(
                        "删除",
                        icon=":material/delete:",
                        key=f"del_mem_{mem_id}",
                        width="stretch",
                    ):
                        store.delete_memory(selected_actor, mem_id)
                        st.rerun()

        st.divider()
        st.subheader("Security & Cost Guardrails")

        has_project = bool(os.environ.get("GCP_PROJECT_ID", "").strip())
        has_gemini_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
        has_deepseek_key = bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())

        if selected_provider == "gemini":
            fallback_status = (
                f"Enabled ({DEEPSEEK_MODEL} on 503/429/timeout)"
                if has_deepseek_key
                else "Disabled (set DEEPSEEK_API_KEY)"
            )
        else:
            fallback_status = "N/A (DeepSeek is primary)"

        st.markdown(
            f"""
- **Read-Only Gate:** `ON` (`SELECT` / `WITH` only, no `SELECT *`)
- **Allowed Dataset:** `{ALLOWED_DATASET}`
- **Max Bytes Billed:** `{MAX_BYTES_BILLED // (1024 * 1024)} MB` (cumulative)
- **Timeout Guardrail:** `20s / step`, `45s total`
- **Storage Backend:** `{"GCS" if store.backend_name == "gcs" else "Local"}`
- **Fallback:** `{fallback_status}`
- **GCP_PROJECT_ID:** `{"Configured" if has_project else "Missing"}`
- **GEMINI_API_KEY:** `{"Configured" if has_gemini_key else "Missing"}`
- **DEEPSEEK_API_KEY:** `{"Configured" if has_deepseek_key else "Missing"}`
"""
        )

    return selected_provider, selected_mode, selected_actor


def _validate_runtime_env(selected_provider: str) -> tuple[str, str] | None:
    """Verify required environment variables without exposing secret values."""
    project_id = os.environ.get("GCP_PROJECT_ID", "").strip()
    if not project_id:
        st.error(
            "Environment variable `GCP_PROJECT_ID` is not set. "
            "Set it in PowerShell before running queries."
        )
        return None

    if selected_provider == "gemini" and not os.environ.get("GEMINI_API_KEY", "").strip():
        st.error(
            "Environment variable `GEMINI_API_KEY` is not set for the selected Gemini provider."
        )
        return None

    if selected_provider == "deepseek" and not os.environ.get("DEEPSEEK_API_KEY", "").strip():
        st.error(
            "Environment variable `DEEPSEEK_API_KEY` is not set for the selected DeepSeek provider."
        )
        return None

    bq_location = os.environ.get("BQ_LOCATION", DEFAULT_BQ_LOCATION).strip() or DEFAULT_BQ_LOCATION
    return project_id, bq_location


def _validate_distill_provider_env(selected_provider: str) -> bool:
    """Verify API key availability for memory distillation."""
    if selected_provider == "gemini" and not os.environ.get("GEMINI_API_KEY", "").strip():
        st.error("Environment variable `GEMINI_API_KEY` is not set for memory distillation.")
        return False
    if selected_provider == "deepseek" and not os.environ.get("DEEPSEEK_API_KEY", "").strip():
        st.error("Environment variable `DEEPSEEK_API_KEY` is not set for memory distillation.")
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


def _execute_fast_turn(
    question: str,
    selected_provider: str,
    project_id: str,
    bq_location: str,
    attachments: list[ParsedAttachment],
    telemetry_store: Any | None = None,
    game_id: str | None = None,
) -> dict[str, Any] | None:
    """Execute single-step Text-to-SQL turn and return an assistant message dict."""
    started_at = time.monotonic()
    active_game_id = _resolve_active_game_id(game_id)
    effective_question, total_masked_pii = _format_fast_mode_question_with_count(
        question, attachments
    )

    try:
        schema_yml = get_dbt_metadata()
    except OSError as exc:
        st.error(f"Failed to load dbt marts metadata: {exc}")
        return None

    with st.spinner("Generating & validating read-only BigQuery SQL..."):
        try:
            sql_result = generate_sql_with_meta(
                project_id=project_id,
                schema_yml=schema_yml,
                question=effective_question,
                provider=selected_provider,
            )
        except Exception as exc:
            st.error(f"SQL Generation Error: {exc}")
            return None

        try:
            safe_sql = validate_read_only_sql(sql_result.text, project_id)
        except ValueError as exc:
            elapsed_on_block = round(time.monotonic() - started_at, 2)
            _record_telemetry_safely(
                telemetry_store,
                _observability.AgentRunTelemetry(
                    timestamp_utc=datetime.datetime.now(datetime.UTC).isoformat(),
                    game_id=active_game_id,
                    tool_backend="fast_mode",
                    model_used=f"{sql_result.provider}/{sql_result.model}",
                    fallback_triggered=bool(sql_result.used_fallback),
                    tool_calls_count=0,
                    bytes_billed_total=0,
                    elapsed_seconds=elapsed_on_block,
                    security_violations=1,
                    masked_pii_count=total_masked_pii,
                ),
            )
            st.error(f"Blocked by Read-Only Guardrail: {exc}")
            raw_preview = extract_sql(sql_result.text)
            if raw_preview:
                with st.expander("エージェント思考・ツール実行ログ / 技术细节", expanded=False):
                    st.markdown("**Blocked Output (Not Executed)**")
                    st.code(raw_preview, language="sql")
            return None

    with st.spinner("Executing BigQuery query (100 MB billing cap)..."):
        try:
            bq_client = get_bq_client(project_id, bq_location)
            rows, bytes_processed, bytes_billed = run_safe_query(bq_client, safe_sql)
        except Exception as exc:
            st.error(f"BigQuery Execution / Cost Guardrail Error: {exc}")
            with st.expander("エージェント思考・ツール実行ログ / 技术细节", expanded=False):
                st.code(safe_sql, language="sql")
            return None

    with st.spinner("Summarizing operations insights..."):
        try:
            summary_result = summarize_answer_with_meta(
                question=effective_question,
                sql=safe_sql,
                rows=rows,
                provider=selected_provider,
            )
        except Exception as exc:
            st.error(f"Summarization Error: {exc}")
            return None

    _, answer_masked = mask_pii_data(str(summary_result.text or "").strip())
    total_masked_pii += answer_masked
    elapsed = round(time.monotonic() - started_at, 2)
    telemetry_payload = _record_telemetry_safely(
        telemetry_store,
        _observability.AgentRunTelemetry(
            timestamp_utc=datetime.datetime.now(datetime.UTC).isoformat(),
            game_id=active_game_id,
            tool_backend="fast_mode",
            model_used=f"{summary_result.provider}/{summary_result.model}",
            fallback_triggered=bool(sql_result.used_fallback or summary_result.used_fallback),
            tool_calls_count=1,
            bytes_billed_total=int(bytes_billed or 0),
            elapsed_seconds=elapsed,
            security_violations=0,
            masked_pii_count=total_masked_pii,
        ),
    )

    return _build_assistant_message(
        summary_result.text,
        meta={
            "mode": MODE_FAST,
            "model_used": f"{summary_result.provider}/{summary_result.model}",
            "fallback_triggered": bool(sql_result.used_fallback or summary_result.used_fallback),
            "sql": safe_sql,
            "rows": rows[:50],
            "row_count": len(rows),
            "bytes_processed": bytes_processed,
            "bytes_billed_total": bytes_billed,
            "elapsed_seconds": elapsed,
            "telemetry": telemetry_payload,
        },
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
) -> dict[str, Any] | None:
    """Execute bounded ReAct turn with history, attachments, and durable memory."""
    with st.spinner("自律型 ReAct エージェントが推論・データ検証を実行中..."):
        try:
            bq_client = get_bq_client(project_id, bq_location)
            result = run_react_agent(
                question=question,
                provider=selected_provider,
                bq_client=bq_client,
                project_id=project_id,
                bq_location=bq_location,
                chat_history=chat_history,
                attachments=attachments or None,
                memory_store=store,
                actor_id=actor_id,
                game_id=game_id,
                telemetry_store=telemetry_store,
            )
        except SecurityViolationError as exc:
            st.error(f"Blocked by Read-Only Guardrail (Hard Halt): {exc}")
            return None
        except Exception as exc:
            st.error(f"ReAct Agent Error: {exc}")
            return None

    meta_payload: dict[str, Any] = {
        "mode": MODE_REACT,
        "model_used": str(result.get("model_used") or "unknown"),
        "fallback_triggered": bool(result.get("fallback_triggered")),
        "tool_trace": result.get("tool_trace") or [],
        "bytes_billed_total": int(result.get("bytes_billed_total") or 0),
        "elapsed_seconds": result.get("elapsed_seconds", 0),
    }
    if isinstance(result.get("telemetry"), dict):
        meta_payload["telemetry"] = result["telemetry"]

    return _build_assistant_message(
        str(result.get("answer") or ""),
        meta=meta_payload,
    )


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

    st.divider()
    if st.button("✨ 提炼本对话有价值知识", key="distill_memories_btn"):
        if _validate_distill_provider_env(selected_provider):
            with st.spinner("正在提炼可跨会话复用的运营知识候选..."):
                try:
                    candidates = distill_session_memories(
                        messages=messages,
                        existing_memory_index=store.build_memory_index(actor_id),
                        provider=selected_provider,
                    )
                except Exception as exc:
                    st.error(f"知识提炼失败：{exc}")
                    candidates = None

            if candidates is not None:
                st.session_state["distill_candidates"] = candidates
                st.session_state["distill_empty_notice"] = len(candidates) == 0
                st.session_state["distill_batch_id"] = (
                    int(st.session_state.get("distill_batch_id", 0)) + 1
                )

    candidates = st.session_state.get("distill_candidates") or []
    if st.session_state.get("distill_empty_notice") and not candidates:
        st.info("本次对话暂未发现需长期沉淀的新规律")
        return

    if not candidates:
        return

    existing_by_id = {
        str(item.get("memory_id")): item
        for item in store.list_memories(actor_id)
        if item.get("memory_id")
    }
    batch_id = int(st.session_state.get("distill_batch_id", 0))

    st.subheader("待确认知识候选 (Human-in-the-Loop)")
    st.caption("请人工核对并可微调标题与正文；勾选确认后将写入长期记忆库。")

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
                    "勾选收录此条目",
                    value=True,
                    key=f"distill_keep_{batch_id}_{idx}",
                )
            with top_right:
                st.badge(
                    f"{cat} · 置信度 {confidence:.2f}",
                    color=badge_color,
                )

            if supersedes_id:
                old_title = str(sup_item.get("title") or "") if isinstance(sup_item, dict) else ""
                target_label = f"`{supersedes_id}`" + (
                    f"（原条目：{old_title}）" if old_title else ""
                )
                st.warning(f"确认写入后将替代旧条目：{target_label}")

            edited_title = st.text_input(
                "标题",
                value=str(cand.get("title") or ""),
                key=f"distill_title_{batch_id}_{idx}",
            )
            edited_content = st.text_area(
                "知识正文",
                value=str(cand.get("content") or ""),
                key=f"distill_content_{batch_id}_{idx}",
                height=90,
            )
            st.caption(f"核验证据：{cand.get('evidence', '')} | 置信度：{confidence:.2f}")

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
            "确认写入知识库",
            type="primary",
            key="distill_confirm_btn",
        )
        cancel_clicked = st.button(
            "取消",
            key="distill_cancel_btn",
        )

    if confirm_clicked:
        if not selected_entries:
            st.warning("请至少勾选一条待写入的知识条目。")
            return
        if any(
            not str(entry["title"]).strip() or not str(entry["content"]).strip()
            for entry in selected_entries
        ):
            st.warning("已勾选条目的标题和正文不能为空。")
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
        st.session_state["distill_flash_success"] = (
            f"已写入 {written_count} 条长期知识至 `{actor_id}` 知识库，下一轮对话将立即生效。"
        )
        st.rerun()

    if cancel_clicked:
        _clear_distill_state()
        st.rerun()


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
) -> bool:
    """Validate attachments/env, execute one chat turn, and persist if successful."""
    parsed_attachments: list[ParsedAttachment] = []
    if raw_files:
        try:
            parsed_attachments = parse_attachments(raw_files)
        except Exception as exc:
            st.error(f"附件解析失败：{exc}")
            return False

    if not question_text:
        st.warning("Please enter a question or attach a valid file.")
        return False

    user_msg = _build_user_message(question_text, parsed_attachments)
    with st.chat_message("user"):
        st.markdown(user_msg["content"])
        if user_msg["attachments"]:
            _render_attachment_summary_tags(user_msg["attachments"])

    env_config = _validate_runtime_env(selected_provider)
    if env_config is None:
        return False
    project_id, bq_location = env_config

    active_telemetry_store = (
        telemetry_store if telemetry_store is not None else _create_telemetry_store(store)
    )
    active_game_id = _resolve_active_game_id(game_id)

    with st.chat_message("assistant"):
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
            )

        if assistant_msg is None:
            return False

        st.markdown(assistant_msg["content"])
        if assistant_msg.get("meta"):
            _render_assistant_details(assistant_msg["meta"])

    saved_session = _append_turn_and_save_session(
        store=store,
        actor_id=actor_id,
        session_data=current_session,
        user_msg=user_msg,
        assistant_msg=assistant_msg,
    )
    st.session_state["current_session"] = saved_session
    return True


def main() -> None:
    """Render the Streamlit multi-tenant LiveOps AI Data Analytics Demo page."""
    tenant_cfg = _tenant_config.load_tenant_config()
    st.set_page_config(
        page_title=f"{tenant_cfg.display_name} - AI Data Analytics Demo",
        page_icon="🛡️",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    bucket_name = _resolve_workspace_bucket()
    try:
        store = get_workspace_store(bucket_name)
    except Exception as exc:
        st.error(f"Failed to initialize WorkspaceStore: {exc}")
        return

    st.session_state.setdefault("active_actor_id", DEFAULT_ACTOR_ID)
    st.session_state.setdefault(
        "current_session",
        _create_empty_session(st.session_state["active_actor_id"]),
    )

    selected_provider, selected_mode, actor_id = _render_sidebar(store, tenant_cfg=tenant_cfg)

    st.title(f"{tenant_cfg.display_name} - AI Data Analytics Demo")
    st.caption(
        f"[{tenant_cfg.display_name} ({tenant_cfg.game_id})] "
        "dbt Metadata-Driven ReAct Agent + BigQuery ML (analytics_marts / mart_ml_*) + "
        "Read-Only Guardrail & 100MB Cost Cap"
    )

    telemetry_store = _create_telemetry_store(store)
    current_session = st.session_state.get("current_session") or _create_empty_session(actor_id)
    _render_finops_observability_panel(telemetry_store, tenant_cfg, current_session)

    flash_success = st.session_state.pop("distill_flash_success", None)
    if flash_success:
        st.success(str(flash_success))

    history_messages = list(current_session.get("messages") or [])
    if not history_messages:
        st.info(
            f"欢迎使用 {tenant_cfg.display_name} ({tenant_cfg.game_id}) 多轮运营分析工作台！"
            "可直接提问、点击左侧预设问题，或上传截图 / PDF / CSV / TXT 附件。"
        )
    else:
        _render_chat_history(history_messages)

    chat_submission = st.chat_input(
        "Ask an operations question or attach images / PDF / CSV / TXT...",
        accept_file="multiple",
        file_type=list(ALLOWED_UPLOAD_TYPES),
        key="chat_input",
    )
    pending_preset = st.session_state.pop("pending_preset_question", None)

    if chat_submission is not None:
        try:
            question_text, raw_files = _extract_chat_input_payload(
                chat_submission,
                tenant_cfg=tenant_cfg,
            )
        except Exception as exc:
            st.error(f"附件读取失败：{exc}")
            question_text, raw_files = "", []
    elif pending_preset:
        question_text, raw_files = str(pending_preset).strip(), []
    else:
        question_text, raw_files = "", []

    if question_text or raw_files:
        _clear_distill_state()
        turn_saved = _run_submitted_turn(
            question_text=question_text,
            raw_files=raw_files,
            selected_provider=selected_provider,
            selected_mode=selected_mode,
            store=store,
            actor_id=actor_id,
            current_session=current_session,
            history_messages=history_messages,
            telemetry_store=telemetry_store,
            game_id=tenant_cfg.game_id,
        )
        if turn_saved:
            st.rerun()

    _render_hitl_distillation_panel(
        store,
        actor_id,
        current_session,
        selected_provider,
    )


if __name__ == "__main__":
    main()
