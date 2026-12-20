"""Self-service BYOC multi-tenant onboarding and management UI (pure Japanese)."""

from __future__ import annotations

import hashlib
import inspect
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd
import streamlit as st

try:
    from ai_demo import auth as _auth
    from ai_demo import dashboard_view as _dashboard_view
    from ai_demo import tenant_config as _tenant_config
    from ai_demo.tenant_registry_store import (
        ALLOWED_KB_EXTENSIONS,
        BQML_ANALYTICS_TABLES,
        CORE_ANALYTICS_TABLES,
        DEFAULT_ALERT_THRESHOLDS,
        MAX_KB_FILE_BYTES,
        MAX_KB_FILES_PER_TENANT,
        MAX_MEMBER_IDS_PER_TENANT,
        SUPPORTED_BQ_LOCATIONS,
        SUPPORTED_CURRENCIES,
        SUPPORTED_TIMEZONES,
        DynamicTenantRecord,
        TenantRegistryStore,
        can_manage_record,
        test_bigquery_connection,
        validate_dynamic_game_id,
        validate_gcp_project_id,
        validate_kb_filename,
    )
except ImportError:
    import auth as _auth  # type: ignore[no-redef]
    import dashboard_view as _dashboard_view  # type: ignore[no-redef]
    import tenant_config as _tenant_config  # type: ignore[no-redef]
    from tenant_registry_store import (  # type: ignore[no-redef]
        ALLOWED_KB_EXTENSIONS,
        BQML_ANALYTICS_TABLES,
        CORE_ANALYTICS_TABLES,
        DEFAULT_ALERT_THRESHOLDS,
        MAX_KB_FILE_BYTES,
        MAX_KB_FILES_PER_TENANT,
        MAX_MEMBER_IDS_PER_TENANT,
        SUPPORTED_BQ_LOCATIONS,
        SUPPORTED_CURRENCIES,
        SUPPORTED_TIMEZONES,
        DynamicTenantRecord,
        TenantRegistryStore,
        can_manage_record,
        test_bigquery_connection,
        validate_dynamic_game_id,
        validate_gcp_project_id,
        validate_kb_filename,
    )


DEFAULT_EXAMPLE_PROJECT_ID = "my-gcp-project"
DEFAULT_RUNTIME_SA_PLACEHOLDER = "<LIVEOPS_AGENT_RUNTIME_SA>"

CONNECTION_MODE_BQ = "BigQuery 接続モード（GCP Project ID 必須）"
CONNECTION_MODE_KB_ONLY = "ナレッジベース専用モード（BigQuery クエリなし）"
CONNECTION_MODES: tuple[str, ...] = (
    CONNECTION_MODE_BQ,
    CONNECTION_MODE_KB_ONLY,
)


@dataclass(frozen=True)
class OnboardingValidationResult:
    """Real-time validation state for the 3-step BYOC onboarding wizard."""

    display_name_error: str = ""
    game_id_error: str = ""
    gcp_project_id_error: str = ""

    @property
    def missing_or_invalid_items(self) -> tuple[tuple[str, str], ...]:
        """Return ordered (field_label, reason) pairs for all incomplete or invalid fields."""
        items: list[tuple[str, str]] = []
        if self.display_name_error:
            items.append(("ゲーム表示名", self.display_name_error))
        if self.game_id_error:
            items.append(("ゲーム識別子 (game_id)", self.game_id_error))
        if self.gcp_project_id_error:
            items.append(("GCP Project ID", self.gcp_project_id_error))
        return tuple(items)

    @property
    def is_valid(self) -> bool:
        """Return True when all required fields pass inline validation."""
        return not self.missing_or_invalid_items


def _resolve_static_game_ids(registry_store: TenantRegistryStore) -> frozenset[str]:
    """Return built-in static game_ids from games/registry.yaml safely."""
    getter = getattr(registry_store, "_get_static_game_ids", None)
    if callable(getter):
        try:
            return frozenset(str(gid).strip().lower() for gid in getter())
        except (OSError, ValueError):
            return frozenset()
    return frozenset()


def validate_onboarding_inputs(
    *,
    display_name: str,
    game_id: str,
    edit_game_id: str,
    connection_mode: str,
    gcp_project_id: str,
    require_gcp_project_id: bool,
    static_game_ids: frozenset[str] = frozenset(),
) -> OnboardingValidationResult:
    """Validate onboarding form fields for immediate inline & pre-save feedback."""
    clean_display = str(display_name or "").strip()
    display_err = "" if clean_display else "必須項目です：ゲーム表示名を入力してください。"

    target_gid = str(edit_game_id or game_id or "").strip()
    game_id_err = ""
    if not str(edit_game_id or "").strip():
        if not target_gid:
            game_id_err = (
                "必須項目です：半角英小文字・数字・アンダースコア（2〜32文字）で入力してください。"
            )
        else:
            try:
                validated_gid = validate_dynamic_game_id(target_gid)
                if validated_gid in static_game_ids:
                    game_id_err = (
                        f"重複エラー：`{validated_gid}` は既定の組み込みゲームと重複しています。"
                        "組み込みテナント名とは別の識別子を指定してください。"
                    )
            except ValueError:
                game_id_err = (
                    "形式エラー：先頭は半角英小文字、全体は半角英小文字・数字・アンダースコア"
                    "（2〜32文字）で入力してください。"
                )

    proj_err = ""
    if connection_mode == CONNECTION_MODE_BQ:
        clean_proj = str(gcp_project_id or "").strip()
        if require_gcp_project_id and not clean_proj:
            proj_err = (
                "必須項目です：GCP Project ID を入力してください"
                "（ホスト既定プロジェクトへの自動フォールバックは無効です）。"
            )
        elif clean_proj:
            try:
                validate_gcp_project_id(clean_proj, allow_empty=False)
            except ValueError:
                proj_err = (
                    "形式エラー：6〜30文字の小文字英数字とハイフンのみ指定できます"
                    "（先頭は英小文字、末尾は英小文字または数字）。"
                )

    return OnboardingValidationResult(
        display_name_error=display_err,
        game_id_error=game_id_err,
        gcp_project_id_error=proj_err,
    )


def parse_focus_stages(raw_text: str) -> tuple[str, ...]:
    """Parse comma/newline separated focus stage IDs into a deduplicated tuple."""
    stages: list[str] = []
    seen: set[str] = set()
    normalized = str(raw_text or "").replace("\n", ",").replace("、", ",")
    for token in normalized.split(","):
        cleaned = token.strip().upper()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        stages.append(cleaned)
    return tuple(stages)


def build_iam_command_template(project_id: str, service_account: str = "") -> str:
    """Build copyable read-only BigQuery IAM binding commands for BYOC onboarding."""
    target_project = (project_id or "").strip() or DEFAULT_EXAMPLE_PROJECT_ID
    runtime_sa = (
        service_account or os.environ.get("PLATFORM_RUNTIME_SA", "")
    ).strip() or DEFAULT_RUNTIME_SA_PLACEHOLDER
    return (
        f'RUNTIME_SA="serviceAccount:{runtime_sa}"\n\n'
        "# 1. BigQuery データ参照権限 (analytics_marts を含む読み取り専用)\n"
        f'gcloud projects add-iam-policy-binding "{target_project}" \\\n'
        '  --member="${RUNTIME_SA}" \\\n'
        '  --role="roles/bigquery.dataViewer"\n\n'
        "# 2. BigQuery クエリジョブ実行権限 (100 MB 上限で集計を実行)\n"
        f'gcloud projects add-iam-policy-binding "{target_project}" \\\n'
        '  --member="${RUNTIME_SA}" \\\n'
        '  --role="roles/bigquery.jobUser"'
    )


def _decode_kb_bytes(raw_bytes: bytes) -> str:
    """Decode uploaded KB text file bytes cleanly."""
    for encoding in ("utf-8-sig", "utf-8", "cp932"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("ファイルの文字コードを UTF-8 として読み込めませんでした。")


def _ensure_form_defaults() -> None:
    """Initialize onboarding form session state keys if absent."""
    defaults: dict[str, Any] = {
        "onb_edit_game_id": "",
        "onb_display_name": "",
        "onb_game_id": "",
        "onb_base_currency": "JPY",
        "onb_timezone": "Asia/Tokyo",
        "onb_focus_stages": "",
        "onb_dau_drop_pct": float(DEFAULT_ALERT_THRESHOLDS["dau_drop_pct"]),
        "onb_allow_fallback": True,
        "onb_enable_bqml": True,
        "onb_connection_mode": CONNECTION_MODE_BQ,
        "onb_gcp_project_id": "",
        "onb_bq_location": "asia-northeast1",
        "onb_staged_kb": {},
        "onb_processed_upload_tokens": [],
        "onb_member_ids": [],
        "onb_bq_test_result": None,
        "onb_last_saved_game_id": "",
        "onb_last_saved_name": "",
        "onb_last_owner_notice": "",
        "onb_error_message": "",
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def reset_onboarding_form() -> None:
    """Reset onboarding form state back to new-tenant creation mode."""
    st.session_state["onb_edit_game_id"] = ""
    st.session_state["onb_display_name"] = ""
    st.session_state["onb_game_id"] = ""
    st.session_state["onb_base_currency"] = "JPY"
    st.session_state["onb_timezone"] = "Asia/Tokyo"
    st.session_state["onb_focus_stages"] = ""
    st.session_state["onb_dau_drop_pct"] = float(DEFAULT_ALERT_THRESHOLDS["dau_drop_pct"])
    st.session_state["onb_allow_fallback"] = True
    st.session_state["onb_enable_bqml"] = True
    st.session_state["onb_connection_mode"] = CONNECTION_MODE_BQ
    st.session_state["onb_gcp_project_id"] = ""
    st.session_state["onb_bq_location"] = "asia-northeast1"
    st.session_state["onb_staged_kb"] = {}
    st.session_state["onb_processed_upload_tokens"] = []
    st.session_state["onb_member_ids"] = []
    st.session_state["onb_clear_member_input"] = True
    st.session_state["onb_clear_reassign_input"] = True
    st.session_state["onb_bq_test_result"] = None
    st.session_state["onb_last_saved_game_id"] = ""
    st.session_state["onb_last_saved_name"] = ""
    st.session_state["onb_last_owner_notice"] = ""
    st.session_state["onb_error_message"] = ""


def _load_record_into_form(
    record: DynamicTenantRecord,
    registry_store: TenantRegistryStore,
    *,
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
) -> None:
    """Populate onboarding form session state from an existing DynamicTenantRecord."""
    st.session_state["onb_edit_game_id"] = record.game_id
    st.session_state["onb_display_name"] = record.display_name
    st.session_state["onb_game_id"] = record.game_id
    st.session_state["onb_base_currency"] = (
        record.base_currency if record.base_currency in SUPPORTED_CURRENCIES else "JPY"
    )
    st.session_state["onb_timezone"] = (
        record.timezone if record.timezone in SUPPORTED_TIMEZONES else "Asia/Tokyo"
    )
    st.session_state["onb_focus_stages"] = ", ".join(record.focus_stages)
    thresholds = record.alert_thresholds or {}
    dau_val = thresholds.get("dau_drop_pct", DEFAULT_ALERT_THRESHOLDS["dau_drop_pct"])
    try:
        st.session_state["onb_dau_drop_pct"] = max(1.0, min(95.0, float(dau_val)))
    except (TypeError, ValueError):
        st.session_state["onb_dau_drop_pct"] = float(DEFAULT_ALERT_THRESHOLDS["dau_drop_pct"])
    st.session_state["onb_allow_fallback"] = bool(record.allow_external_llm_fallback)
    st.session_state["onb_enable_bqml"] = bool(getattr(record, "enable_bqml", True))
    has_project_id = bool(str(record.gcp_project_id or "").strip())
    if not has_project_id and enforce_ownership and not is_admin:
        st.session_state["onb_connection_mode"] = CONNECTION_MODE_KB_ONLY
    else:
        st.session_state["onb_connection_mode"] = CONNECTION_MODE_BQ
    st.session_state["onb_gcp_project_id"] = record.gcp_project_id
    st.session_state["onb_bq_location"] = (
        record.bq_location if record.bq_location in SUPPORTED_BQ_LOCATIONS else "asia-northeast1"
    )
    kb_docs = registry_store.read_all_kb_docs(
        record.game_id,
        principal_id=principal_id,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
    )
    st.session_state["onb_staged_kb"] = {doc["filename"]: doc["content"] for doc in kb_docs}
    st.session_state["onb_processed_upload_tokens"] = []
    st.session_state["onb_member_ids"] = list(record.member_ids)
    st.session_state["onb_clear_member_input"] = True
    st.session_state["onb_clear_reassign_input"] = True
    st.session_state["onb_bq_test_result"] = None
    st.session_state["onb_last_saved_game_id"] = ""
    st.session_state["onb_last_saved_name"] = ""
    st.session_state["onb_last_owner_notice"] = ""
    st.session_state["onb_error_message"] = ""


def _render_connected_tenants_list(
    registry_store: TenantRegistryStore,
    *,
    active_game_id: str,
    on_switch_tenant: Callable[[str], None],
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
    static_access_mode: str | None = None,
) -> None:
    """Render connected built-in and dynamic BYOC tenants with RBAC-enforced actions."""
    available = _tenant_config.list_available_tenants(
        registry_store=registry_store,
        project_root=getattr(registry_store, "_project_root", None),
        include_disabled_static=False,
        ensure_game_id=active_game_id if not enforce_ownership else None,
        principal_id=principal_id,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
        static_access_mode=static_access_mode,
    )
    dynamic_records = {
        rec.game_id: rec
        for rec in registry_store.list_tenants(
            principal_id=principal_id,
            is_admin=is_admin,
            enforce_ownership=enforce_ownership,
        )
    }

    with st.container(border=True):
        header_col, action_col = st.columns([3, 1], vertical_alignment="center")
        with header_col:
            st.markdown("**接続済みゲームタイトル一覧**")
            st.caption(
                "組み込みゲームは読み取り専用で保護されています。"
                "ご自身が所有する BYOC ゲームは編集・切り替え・削除が可能です。"
            )
        with action_col:
            if st.button(
                "新規ゲーム入力をリセット",
                key="onb_new_btn",
                icon=":material/add_circle:",
                width="stretch",
            ):
                reset_onboarding_form()
                st.rerun()

        if not available:
            st.info(
                "現在アクセス可能なゲームはまだ登録されていません。"
                "下のウィザードから最初のゲームを接続してください。",
                icon=":material/sports_esports:",
            )
            return

        for entry in available:
            gid = str(entry["game_id"])
            display_name = str(entry["display_name"])
            is_dynamic = bool(entry.get("is_dynamic"))
            is_active = gid == active_game_id
            rec = dynamic_records.get(gid)
            can_manage = (
                is_dynamic
                and rec is not None
                and (
                    (not enforce_ownership)
                    or can_manage_record(rec, principal_id, is_admin=is_admin)
                )
            )

            with st.container(border=True):
                info_col, btn_col = st.columns([3, 2], vertical_alignment="center")
                with info_col:
                    title_line = f"**{display_name}** (`{gid}`)"
                    if is_active:
                        title_line += " · 有効中"
                    st.markdown(title_line)

                    badge_row = st.container(horizontal=True, vertical_alignment="center")
                    with badge_row:
                        if is_dynamic:
                            st.badge("BYOC 接続", icon=":material/cloud_done:", color="blue")
                            if rec and rec.gcp_project_id:
                                st.badge(
                                    f"GCP: {rec.gcp_project_id}",
                                    icon=":material/database:",
                                    color="gray",
                                )
                            elif enforce_ownership and not is_admin:
                                st.badge(
                                    "KB 専用 (BQ 未接続)",
                                    icon=":material/menu_book:",
                                    color="green",
                                )
                            else:
                                st.badge(
                                    "GCP: 環境変数を使用",
                                    icon=":material/settings:",
                                    color="gray",
                                )
                            if enforce_ownership and rec is not None:
                                if not rec.owner_id:
                                    st.badge(
                                        "オーナー未設定",
                                        icon=":material/person_off:",
                                        color="orange",
                                    )
                                elif principal_id and rec.owner_id == principal_id:
                                    st.badge(
                                        "オーナー",
                                        icon=":material/person:",
                                        color="green",
                                    )
                                elif principal_id and principal_id in rec.member_ids:
                                    st.badge(
                                        "共有メンバー (閲覧のみ)",
                                        icon=":material/visibility:",
                                        color="gray",
                                    )
                                elif is_admin:
                                    st.badge(
                                        f"オーナー: {rec.owner_id}",
                                        icon=":material/person:",
                                        color="gray",
                                    )
                        else:
                            st.badge(
                                "組み込み (読み取り専用)",
                                icon=":material/lock:",
                                color="gray",
                            )
                        st.badge(
                            f"{entry['base_currency']} · {entry['timezone']}",
                            icon=":material/schedule:",
                            color="gray",
                        )
                        if is_dynamic and rec is not None and not getattr(rec, "enable_bqml", True):
                            st.badge(
                                "BQML オフ",
                                icon=":material/visibility_off:",
                                color="gray",
                            )

                with btn_col:
                    cols = st.columns(3 if can_manage else 1)
                    with cols[0]:
                        if st.button(
                            "使用中" if is_active else "切替",
                            key=f"onb_switch_{gid}",
                            disabled=is_active,
                            icon=":material/check:" if is_active else ":material/swap_horiz:",
                            width="stretch",
                        ):
                            on_switch_tenant(gid)
                    if can_manage and rec is not None:
                        with cols[1]:
                            if st.button(
                                "編集",
                                key=f"onb_edit_{gid}",
                                icon=":material/edit:",
                                width="stretch",
                            ):
                                _load_record_into_form(
                                    rec,
                                    registry_store,
                                    principal_id=principal_id,
                                    is_admin=is_admin,
                                    enforce_ownership=enforce_ownership,
                                )
                                st.rerun()
                        with cols[2]:
                            if st.button(
                                "削除",
                                key=f"onb_del_{gid}",
                                icon=":material/delete:",
                                width="stretch",
                            ):
                                try:
                                    registry_store.delete_tenant(
                                        gid,
                                        principal_id=principal_id,
                                        is_admin=is_admin,
                                        enforce_ownership=enforce_ownership,
                                    )
                                except PermissionError as exc:
                                    st.session_state["onb_error_message"] = str(exc)
                                    st.rerun()
                                _dashboard_view.clear_dashboard_cache()
                                if st.session_state.get("onb_edit_game_id") == gid:
                                    reset_onboarding_form()
                                if st.session_state.get("onb_last_saved_game_id") == gid:
                                    st.session_state["onb_last_saved_game_id"] = ""
                                    st.session_state["onb_last_saved_name"] = ""
                                if is_active:
                                    remaining = [
                                        str(item["game_id"])
                                        for item in available
                                        if str(item["game_id"]) != gid
                                    ]
                                    fallback_gid = (
                                        remaining[0]
                                        if remaining
                                        else (
                                            ""
                                            if enforce_ownership
                                            else _tenant_config.DEFAULT_GAME_ID
                                        )
                                    )
                                    on_switch_tenant(fallback_gid)
                                else:
                                    st.rerun()


def _ingest_uploaded_kb_files(
    uploaded_files: list[Any] | None,
    staged_kb: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Process newly uploaded Streamlit files into staged KB dictionary."""
    if not uploaded_files:
        return staged_kb, []

    processed_tokens: list[str] = list(st.session_state.get("onb_processed_upload_tokens", []))
    token_set = set(processed_tokens)
    errors: list[str] = []

    for uploaded in uploaded_files:
        raw_name = str(getattr(uploaded, "name", "") or "")
        raw_bytes = uploaded.getvalue()
        token = f"{raw_name}:{len(raw_bytes)}:{hash(raw_bytes)}"
        if token in token_set:
            continue
        token_set.add(token)
        processed_tokens.append(token)

        try:
            safe_name = validate_kb_filename(raw_name)
        except ValueError as exc:
            errors.append(f"{raw_name}: {exc}")
            continue

        if len(raw_bytes) > MAX_KB_FILE_BYTES:
            errors.append(
                f"{safe_name}: ファイルサイズ上限 "
                f"({MAX_KB_FILE_BYTES // 1024} KB) を超過しています。"
            )
            continue

        if safe_name not in staged_kb and len(staged_kb) >= MAX_KB_FILES_PER_TENANT:
            errors.append(
                f"{safe_name}: テナントあたり登録可能ファイル数 "
                f"({MAX_KB_FILES_PER_TENANT} 件) を超過しています。"
            )
            continue

        try:
            decoded = _decode_kb_bytes(raw_bytes)
        except ValueError as exc:
            errors.append(f"{safe_name}: {exc}")
            continue

        staged_kb[safe_name] = decoded

    st.session_state["onb_processed_upload_tokens"] = processed_tokens[-100:]
    return staged_kb, errors


def _render_bq_test_result(result: dict[str, Any]) -> None:
    """Render structured BigQuery zero-scan connectivity diagnostics without progress widgets."""
    status = str(result.get("status", "error"))
    message = str(result.get("message", ""))
    if status == "ready":
        st.success(message, title="BigQuery 接続確認完了", icon=":material/check_circle:")
    elif status == "partial":
        st.warning(message, title="一部テーブルが未作成です", icon=":material/warning:")
    else:
        st.error(message, title="BigQuery 接続エラー", icon=":material/error:")

    tables = result.get("tables") or []
    if tables:
        rows = [
            {
                "テーブル名": row.get("table_id", ""),
                "状態": "✅ 利用可能" if row.get("ready") else "⚠️ 未作成",
                "テーブルパス": f"analytics_marts.{row.get('table_id', '')}",
            }
            for row in tables
        ]
        st.dataframe(
            pd.DataFrame(rows),
            width="stretch",
            hide_index=True,
            alt=f"BigQuery analytics_marts コアテーブル {len(rows)} 種の接続検証結果一覧",
        )


def _render_collaborator_management(
    *,
    principal_id: str | None,
    is_admin: bool,
) -> None:
    """Render shared member (read-only collaborator) management inside the form."""
    if st.session_state.pop("onb_clear_member_input", False):
        st.session_state["onb_new_member_email"] = ""

    with st.container(border=True):
        st.markdown("**アクセス権限 · 共有メンバー (閲覧のみ)**")
        st.caption(
            "メールアドレスを入力して追加すると、保存前にハッシュ化 ID（`uid_...`）へ変換されます。"
            "平文のメールアドレスは保存されません。共有メンバーは閲覧・AI 分析のみ可能です。"
        )
        m_col1, m_col2 = st.columns([3, 1], vertical_alignment="bottom")
        with m_col1:
            new_member_email = st.text_input(
                "共有メンバーのメールアドレスを追加",
                placeholder="例: member@example.com",
                key="onb_new_member_email",
            )
        with m_col2:
            add_clicked = st.button(
                "メンバー追加",
                key="onb_add_member_btn",
                icon=":material/person_add:",
                width="stretch",
            )

        if add_clicked:
            current_members = list(st.session_state.get("onb_member_ids") or [])
            try:
                member_uid = _auth.derive_principal_id(new_member_email)
                if principal_id and member_uid == principal_id and not is_admin:
                    raise ValueError("現在のオーナー自身を共有メンバーに追加する必要はありません。")
                if member_uid in current_members:
                    raise ValueError("このアカウントは既に共有メンバーに含まれています。")
                if len(current_members) >= MAX_MEMBER_IDS_PER_TENANT:
                    raise ValueError(
                        f"共有メンバーは最大 {MAX_MEMBER_IDS_PER_TENANT} 名まで登録できます。"
                    )
                current_members.append(member_uid)
                st.session_state["onb_member_ids"] = current_members
                st.session_state["onb_clear_member_input"] = True
                st.rerun()
            except ValueError as exc:
                st.session_state["onb_error_message"] = str(exc)
                st.rerun()

        member_ids = list(st.session_state.get("onb_member_ids") or [])
        if not member_ids:
            st.caption("共有メンバーは登録されていません（オーナーと管理者のみアクセス可能）。")
        else:
            st.caption(
                f"登録済み共有メンバー ({len(member_ids)} / {MAX_MEMBER_IDS_PER_TENANT} 名):"
            )
            for mid in member_ids:
                row_left, row_right = st.columns([4, 1], vertical_alignment="center")
                with row_left:
                    st.markdown(f"- `{mid}` （閲覧のみ）")
                with row_right:
                    if st.button(
                        "削除",
                        key=f"onb_member_del_{mid}",
                        icon=":material/person_remove:",
                        width="stretch",
                    ):
                        st.session_state["onb_member_ids"] = [
                            item for item in member_ids if item != mid
                        ]
                        st.rerun()


def _render_admin_ownership_panel(
    registry_store: TenantRegistryStore,
    editing_record: DynamicTenantRecord,
    *,
    principal_id: str | None,
    enforce_ownership: bool,
) -> None:
    """Render admin-only ownership claim and email-based hashed reassignment controls."""
    if st.session_state.pop("onb_clear_reassign_input", False):
        st.session_state["onb_reassign_owner_email"] = ""

    with st.container(border=True):
        st.markdown("**管理者機能 · オーナー帰属設定**")
        if editing_record.owner_id:
            st.caption(f"現在のオーナー ID: `{editing_record.owner_id}`")
        else:
            st.caption("現在のオーナー: 未設定（レガシー動的テナント — 管理者のみ表示・操作可能）")

        if st.button(
            "自分が引き継ぐ",
            key="onb_claim_owner_btn",
            icon=":material/person_check:",
            disabled=(not bool(principal_id)) or (editing_record.owner_id == principal_id),
            width="content",
        ):
            try:
                updated = registry_store.upsert_tenant(
                    game_id=editing_record.game_id,
                    display_name=editing_record.display_name,
                    gcp_project_id=editing_record.gcp_project_id,
                    bq_location=editing_record.bq_location,
                    base_currency=editing_record.base_currency,
                    timezone=editing_record.timezone,
                    focus_stages=editing_record.focus_stages,
                    alert_thresholds=editing_record.alert_thresholds,
                    appstore_watchlist_keywords=editing_record.appstore_watchlist_keywords,
                    allow_external_llm_fallback=editing_record.allow_external_llm_fallback,
                    enable_bqml=bool(getattr(editing_record, "enable_bqml", True)),
                    enabled=editing_record.enabled,
                    owner_id=principal_id,
                    member_ids=editing_record.member_ids,
                    principal_id=principal_id,
                    is_admin=True,
                    enforce_ownership=enforce_ownership,
                )
                st.session_state["onb_last_owner_notice"] = (
                    f"ゲーム `{updated.game_id}` のオーナーを現在のアカウント"
                    f"（`{updated.owner_id}`）へ設定しました。"
                )
                _dashboard_view.clear_dashboard_cache()
                st.rerun()
            except (ValueError, PermissionError) as exc:
                st.session_state["onb_error_message"] = str(exc)
                st.rerun()

        r_col1, r_col2 = st.columns([3, 1], vertical_alignment="bottom")
        with r_col1:
            reassign_email = st.text_input(
                "オーナーメールアドレスで再割当",
                placeholder="例: new-owner@example.com",
                key="onb_reassign_owner_email",
            )
        with r_col2:
            reassign_clicked = st.button(
                "オーナー再割当",
                key="onb_reassign_owner_btn",
                icon=":material/manage_accounts:",
                width="stretch",
            )

        if reassign_clicked:
            try:
                target_owner_id = _auth.derive_principal_id(reassign_email)
                updated = registry_store.upsert_tenant(
                    game_id=editing_record.game_id,
                    display_name=editing_record.display_name,
                    gcp_project_id=editing_record.gcp_project_id,
                    bq_location=editing_record.bq_location,
                    base_currency=editing_record.base_currency,
                    timezone=editing_record.timezone,
                    focus_stages=editing_record.focus_stages,
                    alert_thresholds=editing_record.alert_thresholds,
                    appstore_watchlist_keywords=editing_record.appstore_watchlist_keywords,
                    allow_external_llm_fallback=editing_record.allow_external_llm_fallback,
                    enable_bqml=bool(getattr(editing_record, "enable_bqml", True)),
                    enabled=editing_record.enabled,
                    owner_id=target_owner_id,
                    member_ids=editing_record.member_ids,
                    principal_id=principal_id,
                    is_admin=True,
                    enforce_ownership=enforce_ownership,
                )
                st.session_state["onb_clear_reassign_input"] = True
                st.session_state["onb_last_owner_notice"] = (
                    f"ゲーム `{updated.game_id}` のオーナーをハッシュ化 ID "
                    f"`{updated.owner_id}` に再割当しました（平文メールアドレスは保存されません）。"
                )
                _dashboard_view.clear_dashboard_cache()
                st.rerun()
            except (ValueError, PermissionError) as exc:
                st.session_state["onb_error_message"] = str(exc)
                st.rerun()


def render_onboarding_panel(
    registry_store: TenantRegistryStore,
    *,
    active_game_id: str,
    on_switch_tenant: Callable[[str], None],
    default_project_id: str = "",
    principal_id: str | None = None,
    is_admin: bool = False,
    enforce_ownership: bool = False,
    static_access_mode: str | None = None,
    show_header: bool = True,
) -> None:
    """Render pure-Japanese 3-step BYOC tenant onboarding & RBAC management console."""
    _ensure_form_defaults()

    if show_header:
        st.subheader("ゲーム接続・テナント管理 (BYOC)", anchor=False)
        st.caption(
            "新しいゲームの BigQuery プロジェクト接続、設定登録、"
            "およびテナント専用ナレッジベース管理をセルフサービスで実行できます。"
        )

    owner_notice = str(st.session_state.get("onb_last_owner_notice", "") or "")
    if owner_notice:
        st.success(
            owner_notice,
            title="オーナー設定完了",
            icon=":material/check_circle:",
        )
        st.session_state["onb_last_owner_notice"] = ""

    last_saved_id = str(st.session_state.get("onb_last_saved_game_id", "") or "")
    last_saved_name = str(st.session_state.get("onb_last_saved_name", "") or "")
    if last_saved_id:
        st.success(
            f"ゲーム「{last_saved_name}」(`{last_saved_id}`) の接続設定と"
            "ナレッジベースを保存しました。",
            title="保存完了",
            icon=":material/check_circle:",
        )
        if last_saved_id != active_game_id:
            if st.button(
                f"「{last_saved_name}」に今すぐ切り替え",
                key="onb_switch_saved_btn",
                type="primary",
                icon=":material/swap_horiz:",
                width="content",
            ):
                st.session_state["onb_last_saved_game_id"] = ""
                st.session_state["onb_last_saved_name"] = ""
                on_switch_tenant(last_saved_id)

    err_msg = str(st.session_state.get("onb_error_message", "") or "")
    if err_msg:
        st.error(err_msg, title="入力内容または保存処理エラー", icon=":material/error:")
        st.session_state["onb_error_message"] = ""

    _render_connected_tenants_list(
        registry_store,
        active_game_id=active_game_id,
        on_switch_tenant=on_switch_tenant,
        principal_id=principal_id,
        is_admin=is_admin,
        enforce_ownership=enforce_ownership,
        static_access_mode=static_access_mode,
    )

    edit_game_id = str(st.session_state.get("onb_edit_game_id", "") or "")
    editing_record: DynamicTenantRecord | None = None
    if edit_game_id:
        try:
            editing_record = registry_store.get_tenant(
                edit_game_id,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
        except PermissionError:
            editing_record = None
        if editing_record is None or (
            enforce_ownership
            and not can_manage_record(editing_record, principal_id, is_admin=is_admin)
        ):
            reset_onboarding_form()
            edit_game_id = ""
            editing_record = None

    form_title = (
        f"テナント設定編集: {edit_game_id}"
        if edit_game_id
        else "新規ゲーム接続ウィザード (3 ステップ)"
    )
    st.markdown(f"#### {form_title}")
    st.info(
        "赤い :red[*] マークは必須入力項目です。"
        "未入力や形式エラーがある場合は即座に警告が表示されます。",
        icon=":material/info:",
    )

    static_game_ids = _resolve_static_game_ids(registry_store)
    is_non_admin_oidc = bool(enforce_ownership and not is_admin)

    # Step 1: Basic configuration
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge("STEP 1 / 3 · 基本設定", color="blue", icon=":material/tune:")
        st.markdown("### ゲーム基本情報")

        step1_row1_col1, step1_row1_col2 = st.columns(2)
        with step1_row1_col1:
            display_name = st.text_input(
                "ゲーム表示名 :red[*]",
                placeholder="例: Astral Knights",
                live="300ms",
                key="onb_display_name",
            )
        with step1_row1_col2:
            game_id_input = st.text_input(
                "ゲーム識別子 (game_id) :red[*]",
                placeholder="例: astral_knights",
                disabled=bool(edit_game_id),
                help=(
                    "先頭は半角英小文字、全体は半角英小文字・数字・アンダースコア "
                    "(2〜32文字) のみ指定できます。"
                ),
                live="300ms",
                key="onb_game_id",
            )

        step1_row2_col1, step1_row2_col2 = st.columns(2)
        with step1_row2_col1:
            base_currency = st.selectbox(
                "基準通貨 :red[*]",
                options=list(SUPPORTED_CURRENCIES),
                key="onb_base_currency",
            )
        with step1_row2_col2:
            timezone = st.selectbox(
                "タイムゾーン :red[*]",
                options=list(SUPPORTED_TIMEZONES),
                key="onb_timezone",
            )

        focus_stages_raw = st.text_input(
            "重点監視ステージ (カンマ区切り・任意)",
            placeholder="例: STAGE_10, BOSS_3, RAID_EX",
            key="onb_focus_stages",
        )
        col3, col4 = st.columns(2, vertical_alignment="center")
        with col3:
            dau_drop_pct = st.number_input(
                "DAU 急減アラート閾値 (%)",
                min_value=1.0,
                max_value=95.0,
                step=1.0,
                key="onb_dau_drop_pct",
            )
        with col4:
            allow_fallback = st.toggle(
                "一般運用知識フォールバックを許可",
                key="onb_allow_fallback",
                help=(
                    "対象ゲームの社内ドキュメントに一致しない質問に対し、"
                    "一般的な LiveOps 知見での補完を許可します。"
                ),
            )

    # Step 2: Data connection mode & Google Cloud (BYOC) connection
    if st.session_state.get("onb_connection_mode") not in CONNECTION_MODES:
        st.session_state["onb_connection_mode"] = CONNECTION_MODE_BQ

    with st.container(border=True):
        step2_header = st.container()
        st.markdown("### Google Cloud / データ接続設定")

        def _format_mode_option(mode: str) -> str:
            if mode == CONNECTION_MODE_KB_ONLY:
                return ":material/menu_book: ナレッジベース専用モード（BigQuery クエリなし）"
            if is_non_admin_oidc:
                return ":material/database: BigQuery 接続モード（GCP Project ID 必須）"
            return ":material/database: BigQuery 接続モード（未指定時は既定環境）"

        connection_mode = st.segmented_control(
            "データ接続モード :red[*]",
            options=list(CONNECTION_MODES),
            required=True,
            format_func=_format_mode_option,
            key="onb_connection_mode",
        )
        if connection_mode not in CONNECTION_MODES:
            connection_mode = CONNECTION_MODE_BQ

        require_bq_project_id = (connection_mode == CONNECTION_MODE_BQ) and is_non_admin_oidc

        with step2_header:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.badge("STEP 2 / 3 · データ接続", color="orange", icon=":material/database:")
                if connection_mode == CONNECTION_MODE_KB_ONLY:
                    st.badge(
                        "ナレッジベース専用（BQ なし）",
                        color="green",
                        icon=":material/menu_book:",
                    )
                elif require_bq_project_id:
                    st.badge(
                        "BigQuery 接続（必須）",
                        color="red",
                        icon=":material/verified_user:",
                    )
                else:
                    st.badge(
                        "BigQuery 接続（任意）",
                        color="orange",
                        icon=":material/database:",
                    )

        gcp_project_slot = st.container()
        if connection_mode == CONNECTION_MODE_KB_ONLY:
            gcp_project_id = ""
            enable_bqml = bool(st.session_state.get("onb_enable_bqml", True))
            bq_location = (
                str(st.session_state.get("onb_bq_location") or "asia-northeast1").strip()
                or "asia-northeast1"
            )
            st.info(
                "BigQuery への接続・クエリ実行は一切行わず、"
                "ステップ 3 のナレッジベースのみを使用します。",
                title="ナレッジベース専用モード",
                icon=":material/menu_book:",
            )
        else:
            if require_bq_project_id:
                st.caption(
                    "対象ゲームの BigQuery プロジェクト ID を入力してください"
                    "（非管理者アカウントでは必須項目です。ホスト環境の既定 `GCP_PROJECT_ID` "
                    "へのフォールバックは無効化されています）。"
                    "認証鍵 JSON ファイルは保存されず、Workload Identity / ADC のみで接続します。"
                )
            else:
                st.caption(
                    "対象ゲームの BigQuery プロジェクト ID を入力します。"
                    "未指定時は実行環境の既定 `GCP_PROJECT_ID` を使用します。"
                    "認証鍵 JSON ファイルは保存されず、Workload Identity / ADC のみで接続します。"
                )

            col_gcp1, col_gcp2 = st.columns([2, 1])
            with col_gcp1:
                gcp_label = (
                    "GCP Project ID :red[* 必須]"
                    if require_bq_project_id
                    else "GCP Project ID (任意)"
                )
                gcp_project_id = st.text_input(
                    gcp_label,
                    placeholder=f"例: {DEFAULT_EXAMPLE_PROJECT_ID}",
                    help="6〜30文字の小文字英数字とハイフンで指定してください。",
                    live="300ms",
                    key="onb_gcp_project_id",
                )
            with col_gcp2:
                bq_location = st.selectbox(
                    "BigQuery ロケーション",
                    options=list(SUPPORTED_BQ_LOCATIONS),
                    key="onb_bq_location",
                )

            enable_bqml = st.toggle(
                "BigQuery ML 予測機能（離脱予測・7日間KPI予測）を有効にする",
                key="onb_enable_bqml",
                help=(
                    "オフにすると mart_ml_* テーブルへのクエリをスキップし、"
                    "BigQuery スキャン量と課金を削減できます。"
                ),
            )
            st.caption(
                "オフにすると mart_ml_* へのクエリをスキップし、BigQuery スキャン量を削減できます。"
            )

            st.caption(
                "BYOC 環境へ付与する読み取り専用 IAM 権限コマンド "
                "(Cloud Shell 等で一度だけ実行してください):"
            )
            st.code(build_iam_command_template(gcp_project_id), language="bash")

            expected_check_count = (
                len(CORE_ANALYTICS_TABLES)
                if enable_bqml
                else len(CORE_ANALYTICS_TABLES) - len(BQML_ANALYTICS_TABLES)
            )
            test_col, hint_col = st.columns([1, 2], vertical_alignment="center")
            with test_col:
                test_clicked = st.button(
                    "接続テスト",
                    key="onb_bq_test_btn",
                    icon=":material/cable:",
                    width="stretch",
                )
            with hint_col:
                check_note = (
                    f"`analytics_marts` 配下のコアテーブル {expected_check_count} 種の"
                    "存在を 0 バイトスキャンで検証します。"
                    if enable_bqml
                    else (
                        f"`analytics_marts` 配下のコアテーブル {expected_check_count} 種"
                        "（BQML 予測テーブル除外）の存在を 0 バイトスキャンで検証します。"
                    )
                )
                st.caption(check_note)

            if test_clicked:
                allow_host_fallback = not is_non_admin_oidc
                target_project = gcp_project_id.strip() or (
                    default_project_id.strip() if allow_host_fallback else ""
                )
                if not target_project:
                    missing_msg = (
                        "非管理者アカウントではホスト既定プロジェクトへのフォールバックが"
                        "禁止されています。"
                        "GCP Project ID を入力してから接続テストを実行してください。"
                        if not allow_host_fallback
                        else (
                            "接続テストを実行するには GCP Project ID を入力するか、"
                            "環境変数 GCP_PROJECT_ID を設定してください。"
                        )
                    )
                    st.session_state["onb_bq_test_result"] = {
                        "ok": False,
                        "status": "missing_project",
                        "message": missing_msg,
                        "tables": [],
                    }
                else:
                    try:
                        conn_params = inspect.signature(test_bigquery_connection).parameters
                        accepts_bqml = "enable_bqml" in conn_params or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in conn_params.values()
                        )
                    except (TypeError, ValueError):
                        accepts_bqml = False
                    if accepts_bqml:
                        st.session_state["onb_bq_test_result"] = test_bigquery_connection(
                            project_id=target_project,
                            bq_location=bq_location,
                            enable_bqml=bool(enable_bqml),
                        )
                    else:
                        st.session_state["onb_bq_test_result"] = test_bigquery_connection(
                            project_id=target_project,
                            bq_location=bq_location,
                        )

            bq_result = st.session_state.get("onb_bq_test_result")
            if isinstance(bq_result, dict):
                _render_bq_test_result(bq_result)

    validation = validate_onboarding_inputs(
        display_name=display_name,
        game_id=game_id_input,
        edit_game_id=edit_game_id,
        connection_mode=connection_mode,
        gcp_project_id=gcp_project_id,
        require_gcp_project_id=require_bq_project_id,
        static_game_ids=static_game_ids,
    )

    if validation.display_name_error:
        with step1_row1_col1:
            st.markdown(f":red[:material/error: {validation.display_name_error}]")
    if validation.game_id_error:
        with step1_row1_col2:
            st.markdown(f":red[:material/error: {validation.game_id_error}]")

    if connection_mode == CONNECTION_MODE_BQ:
        with gcp_project_slot:
            if validation.gcp_project_id_error:
                st.markdown(f":red[:material/error: {validation.gcp_project_id_error}]")
            elif not gcp_project_id.strip() and not is_non_admin_oidc:
                if default_project_id.strip():
                    st.caption(
                        ":material/info: 未入力のため、保存・実行時は実行環境の既定 "
                        "`GCP_PROJECT_ID` を使用します。"
                    )
                else:
                    st.caption(
                        ":material/info: 未入力の場合、BigQuery クエリには実行環境の "
                        "`GCP_PROJECT_ID` 設定が必要になります。"
                    )

    # Step 3: Tenant-isolated Knowledge Base
    with st.container(border=True):
        step3_header = st.container()
        st.markdown("### テナント専用ナレッジベース (.md / .txt)")
        allowed_exts_label = ", ".join(sorted(ALLOWED_KB_EXTENSIONS))
        st.caption(
            f"仕様書・障害対応 Runbook を追加できます (許可形式: {allowed_exts_label} / "
            f"1ファイル最大 {MAX_KB_FILE_BYTES // 1024} KB / "
            f"最大 {MAX_KB_FILES_PER_TENANT} 件)。"
            "保存時に PII (メールアドレス・カード番号・電話番号) は自動マスク処理されます。"
        )
        uploaded_files = st.file_uploader(
            "ナレッジ文書ファイルをアップロード",
            type=["md", "txt"],
            accept_multiple_files=True,
            key="onb_kb_uploader",
        )
        staged_kb: dict[str, str] = dict(st.session_state.get("onb_staged_kb") or {})
        staged_kb, upload_errors = _ingest_uploaded_kb_files(uploaded_files, staged_kb)
        st.session_state["onb_staged_kb"] = staged_kb
        with step3_header:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.badge(
                    "STEP 3 / 3 · ナレッジベース",
                    color="green",
                    icon=":material/menu_book:",
                )
                st.badge(
                    f"登録予定ドキュメント: {len(staged_kb)} / {MAX_KB_FILES_PER_TENANT} 件",
                    color="blue" if staged_kb else "gray",
                    icon=":material/description:",
                )
        for upload_err in upload_errors:
            st.error(upload_err, icon=":material/error:")

        if not staged_kb:
            st.info(
                "現在このテナントに登録されたナレッジ文書はありません。",
                icon=":material/menu_book:",
            )
        else:
            st.caption(f"登録予定ファイル一覧 ({len(staged_kb)} / {MAX_KB_FILES_PER_TENANT} 件):")
            for fname, content in sorted(staged_kb.items()):
                size_kb = max(0.1, len(content.encode("utf-8")) / 1024.0)
                fname_key = hashlib.sha256(fname.encode("utf-8")).hexdigest()[:12]
                fcol1, fcol2 = st.columns([4, 1], vertical_alignment="center")
                with fcol1:
                    st.markdown(f"- `{fname}` ({size_kb:.1f} KB · {len(content)} 文字)")
                with fcol2:
                    if st.button(
                        "削除",
                        key=f"onb_kb_del_{fname_key}",
                        icon=":material/delete:",
                        width="stretch",
                    ):
                        staged_kb.pop(fname, None)
                        st.session_state["onb_staged_kb"] = staged_kb
                        if edit_game_id:
                            try:
                                registry_store.delete_kb_file(
                                    edit_game_id,
                                    fname,
                                    principal_id=principal_id,
                                    is_admin=is_admin,
                                    enforce_ownership=enforce_ownership,
                                )
                            except (ValueError, PermissionError) as exc:
                                st.session_state["onb_error_message"] = (
                                    f"ナレッジ文書 `{fname}` の削除に失敗しました: {exc}"
                                )
                        st.rerun()

    if enforce_ownership or bool(principal_id) or is_admin:
        _render_collaborator_management(
            principal_id=principal_id,
            is_admin=is_admin,
        )

    if is_admin and editing_record is not None:
        _render_admin_ownership_panel(
            registry_store,
            editing_record,
            principal_id=principal_id,
            enforce_ownership=enforce_ownership,
        )

    # Real-time validation status summary bar right above Save button
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown("**入力チェック状況**")
            if validation.missing_or_invalid_items:
                st.badge(
                    f"要確認: {len(validation.missing_or_invalid_items)} 件",
                    color="red",
                    icon=":material/error:",
                )
            else:
                st.badge(
                    "入力完了",
                    color="green",
                    icon=":material/check_circle:",
                )
        if validation.missing_or_invalid_items:
            summary_lines = "\n".join(
                f"- :red[**{field_label}**]：{reason}"
                for field_label, reason in validation.missing_or_invalid_items
            )
            st.warning(
                f"以下の必須項目を確認してください：\n{summary_lines}",
                title="未入力またはエラーのある必須項目があります",
                icon=":material/warning:",
            )
        else:
            st.markdown(
                ":green[:material/check_circle: 必須項目はすべて入力済みです。保存できます。]"
            )

    # Save button
    save_clicked = st.button(
        "設定を保存",
        key="onb_save_btn",
        type="primary",
        icon=":material/save:",
        width="stretch",
    )
    if save_clicked:
        target_gid = (edit_game_id or game_id_input).strip()
        cleaned_display = display_name.strip()
        try:
            if validation.display_name_error:
                raise ValueError(validation.display_name_error)
            if validation.game_id_error:
                raise ValueError(validation.game_id_error)
            validated_gid = validate_dynamic_game_id(target_gid)
            if not edit_game_id and validated_gid in static_game_ids:
                raise ValueError("組み込みテナント名とは別の識別子を指定してください。")
            if not cleaned_display:
                raise ValueError("必須項目です：ゲーム表示名を入力してください。")

            if connection_mode == CONNECTION_MODE_KB_ONLY:
                validated_proj = ""
            else:
                if validation.gcp_project_id_error:
                    raise ValueError(validation.gcp_project_id_error)
                validated_proj = validate_gcp_project_id(
                    gcp_project_id,
                    allow_empty=not require_bq_project_id,
                )

            thresholds = dict(DEFAULT_ALERT_THRESHOLDS)
            thresholds["dau_drop_pct"] = float(dau_drop_pct)

            member_ids_arg = (
                list(st.session_state.get("onb_member_ids") or ())
                if (enforce_ownership or bool(principal_id) or is_admin)
                else None
            )

            saved_record = registry_store.upsert_tenant(
                game_id=validated_gid,
                display_name=cleaned_display,
                gcp_project_id=validated_proj,
                bq_location=bq_location,
                base_currency=base_currency,
                timezone=timezone,
                focus_stages=parse_focus_stages(focus_stages_raw),
                alert_thresholds=thresholds,
                allow_external_llm_fallback=bool(allow_fallback),
                enable_bqml=bool(enable_bqml),
                member_ids=member_ids_arg,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )

            # Sync staged KB files atomically against persisted store for this tenant.
            existing_kb_names = {
                item["filename"]
                for item in registry_store.list_kb_files(
                    validated_gid,
                    principal_id=principal_id,
                    is_admin=is_admin,
                    enforce_ownership=enforce_ownership,
                )
            }
            for stale_name in existing_kb_names - set(staged_kb.keys()):
                registry_store.delete_kb_file(
                    validated_gid,
                    stale_name,
                    principal_id=principal_id,
                    is_admin=is_admin,
                    enforce_ownership=enforce_ownership,
                )
            for fname, text_body in sorted(staged_kb.items()):
                registry_store.save_kb_file(
                    validated_gid,
                    fname,
                    text_body,
                    principal_id=principal_id,
                    is_admin=is_admin,
                    enforce_ownership=enforce_ownership,
                )

            persisted_docs = registry_store.read_all_kb_docs(
                validated_gid,
                principal_id=principal_id,
                is_admin=is_admin,
                enforce_ownership=enforce_ownership,
            )
            st.session_state["onb_staged_kb"] = {
                doc["filename"]: doc["content"] for doc in persisted_docs
            }
            st.session_state["onb_edit_game_id"] = saved_record.game_id
            if connection_mode == CONNECTION_MODE_KB_ONLY:
                st.session_state["onb_bq_test_result"] = None
            st.session_state["onb_member_ids"] = list(saved_record.member_ids)
            st.session_state["onb_last_saved_game_id"] = saved_record.game_id
            st.session_state["onb_last_saved_name"] = saved_record.display_name
            _dashboard_view.clear_dashboard_cache()
            st.rerun()
        except (ValueError, PermissionError) as exc:
            st.session_state["onb_error_message"] = str(exc)
            st.rerun()


__all__ = [
    "CONNECTION_MODES",
    "CONNECTION_MODE_BQ",
    "CONNECTION_MODE_KB_ONLY",
    "OnboardingValidationResult",
    "build_iam_command_template",
    "parse_focus_stages",
    "render_onboarding_panel",
    "reset_onboarding_form",
    "validate_onboarding_inputs",
]
