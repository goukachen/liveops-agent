"""Unified member and root-administrator RBAC management UI (pure Japanese)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import streamlit as st

try:
    from ai_demo import access_control_store as _access_control_store
    from ai_demo import auth as _auth
    from ai_demo import tenant_config as _tenant_config
    from ai_demo import tenant_registry_store as _tenant_registry_store
except ImportError:
    import access_control_store as _access_control_store  # type: ignore[no-redef]
    import auth as _auth  # type: ignore[no-redef]
    import tenant_config as _tenant_config  # type: ignore[no-redef]
    import tenant_registry_store as _tenant_registry_store  # type: ignore[no-redef]

_TRANSIENT_STATE_KEYS: tuple[str, ...] = (
    "access_notice",
    "access_error",
    "access_clear_member_email",
    "access_clear_admin_email",
    "access_new_member_email",
    "access_new_admin_email",
)


def reset_access_control_state() -> None:
    """Clear transient notices and input fields for the access management dialog."""
    for key in _TRANSIENT_STATE_KEYS:
        st.session_state.pop(key, None)


def _format_member_label(principal_id: str, masked_email: str = "") -> str:
    clean_masked = str(masked_email or "").strip()
    if clean_masked and clean_masked != "***":
        return f"**{clean_masked}** · `{principal_id}`"
    return f"`{principal_id}`"


def _update_dynamic_tenant_members(
    registry_store: _tenant_registry_store.TenantRegistryStore,
    record: _tenant_registry_store.DynamicTenantRecord,
    *,
    new_member_ids: tuple[str, ...],
    principal: _auth.Principal,
) -> _tenant_registry_store.DynamicTenantRecord:
    """Persist updated member_ids on a dynamic BYOC tenant without mutating other fields."""
    return registry_store.upsert_tenant(
        game_id=record.game_id,
        display_name=record.display_name,
        gcp_project_id=record.gcp_project_id,
        bq_location=record.bq_location,
        base_currency=record.base_currency,
        timezone=record.timezone,
        focus_stages=record.focus_stages,
        alert_thresholds=record.alert_thresholds,
        appstore_watchlist_keywords=record.appstore_watchlist_keywords,
        allow_external_llm_fallback=record.allow_external_llm_fallback,
        enable_bqml=bool(getattr(record, "enable_bqml", True)),
        enabled=record.enabled,
        owner_id=record.owner_id,
        member_ids=new_member_ids,
        principal_id=principal.principal_id,
        is_admin=principal.is_admin,
        enforce_ownership=True,
    )


def _render_game_member_section(
    *,
    access_store: _access_control_store.AccessControlStore,
    registry_store: _tenant_registry_store.TenantRegistryStore,
    principal: _auth.Principal,
    static_access_mode: str | None = None,
    on_members_changed: Callable[[], None] | None = None,
) -> None:
    """Render unified read-only member management across built-in and dynamic BYOC games."""
    static_member_map = access_store.get_static_member_map()
    available = _tenant_config.list_available_tenants(
        registry_store=registry_store,
        project_root=getattr(registry_store, "_project_root", None),
        include_disabled_static=False,
        principal_id=principal.principal_id,
        is_admin=principal.is_admin,
        enforce_ownership=True,
        static_access_mode=static_access_mode,
        static_member_map=static_member_map,
    )
    entry_by_id = {str(item["game_id"]): item for item in available}
    game_ids = list(entry_by_id.keys())
    display_hints = access_store.get_display_hints()

    with st.container(border=True):
        st.subheader(
            "ゲーム別メンバー管理（全ゲーム対応 · 閲覧のみ）",
            icon=":material/group_add:",
            anchor=False,
        )
        st.caption(
            "組み込みゲームおよび BYOC ゲームへ閲覧専用メンバーを追加・削除できます。"
            "メールアドレスはハッシュ化 ID（`uid_...`）とマスク表記のみを即時保存します。"
        )

        if not game_ids:
            st.info(
                "現在管理対象の有効なゲームがありません。",
                icon=":material/sports_esports:",
            )
            return

        if st.session_state.get("access_target_game_id") not in entry_by_id:
            st.session_state["access_target_game_id"] = game_ids[0]

        target_gid = st.selectbox(
            "対象ゲームを選択",
            options=game_ids,
            format_func=lambda gid: (
                f"{entry_by_id[gid]['display_name']} ({gid}) "
                f"({'BYOC' if entry_by_id[gid].get('is_dynamic') else '組込'})"
            ),
            key="access_target_game_id",
        )
        selected_entry: dict[str, Any] = entry_by_id[target_gid]
        target_name = str(selected_entry["display_name"])
        is_dynamic = bool(selected_entry.get("is_dynamic"))

        dyn_record: _tenant_registry_store.DynamicTenantRecord | None = None
        if is_dynamic:
            dyn_record = registry_store.get_tenant(
                target_gid,
                principal_id=principal.principal_id,
                is_admin=principal.is_admin,
                enforce_ownership=True,
            )

        if st.session_state.pop("access_clear_member_email", False):
            st.session_state["access_new_member_email"] = ""

        in_col, btn_col = st.columns([3, 1], vertical_alignment="bottom")
        with in_col:
            new_member_email = st.text_input(
                "追加するメンバーのメールアドレス",
                placeholder="例: member@example.com",
                key="access_new_member_email",
            )
        with btn_col:
            add_member_clicked = st.button(
                "メンバー追加",
                key="access_add_member_btn",
                type="primary",
                icon=":material/person_add:",
                width="stretch",
            )

        if add_member_clicked:
            try:
                normalized = _auth.normalize_email(new_member_email)
                member_uid = _auth.derive_principal_id(normalized)
                masked = _auth.mask_email_for_display(normalized)
                if not is_dynamic:
                    access_store.add_static_tenant_member(
                        target_gid,
                        member_uid,
                        masked_email=masked,
                        actor_id=principal.principal_id,
                        actor_is_admin=principal.is_admin,
                    )
                else:
                    if dyn_record is None:
                        raise ValueError("対象の BYOC ゲーム情報が見つかりませんでした。")
                    if dyn_record.owner_id and member_uid == dyn_record.owner_id:
                        raise ValueError(
                            "このアカウントは既にこのゲームのオーナーとして登録されています。"
                        )
                    if member_uid in dyn_record.member_ids:
                        raise ValueError("このアカウントは既に共有メンバーに含まれています。")
                    if (
                        len(dyn_record.member_ids)
                        >= _tenant_registry_store.MAX_MEMBER_IDS_PER_TENANT
                    ):
                        raise ValueError(
                            "共有メンバーは最大 "
                            f"{_tenant_registry_store.MAX_MEMBER_IDS_PER_TENANT} 名まで"
                            "登録できます。"
                        )
                    _update_dynamic_tenant_members(
                        registry_store,
                        dyn_record,
                        new_member_ids=(*dyn_record.member_ids, member_uid),
                        principal=principal,
                    )
                    access_store.record_display_hint(member_uid, masked)

                st.session_state["access_clear_member_email"] = True
                st.session_state["access_notice"] = (
                    f"「{target_name}」にメンバー {masked}（`{member_uid}`）を"
                    "閲覧専用として追加しました。"
                )
                if on_members_changed is not None:
                    on_members_changed()
                st.rerun()
            except (ValueError, PermissionError) as exc:
                st.session_state["access_error"] = str(exc)
                st.rerun()

        if is_dynamic and dyn_record is not None and dyn_record.owner_id:
            owner_hint = display_hints.get(dyn_record.owner_id, "")
            st.caption(
                f"オーナー: {_format_member_label(dyn_record.owner_id, owner_hint)}（変更不可）"
            )

        if not is_dynamic:
            static_members = access_store.list_static_tenant_members(target_gid)
            if not static_members:
                st.caption(
                    "個別登録された閲覧メンバーはまだありません"
                    "（既定モードでは管理者のみアクセス可能）。"
                )
            else:
                cap = _access_control_store.MAX_STATIC_MEMBERS_PER_TENANT
                st.caption(f"閲覧専用メンバー ({len(static_members)} / {cap} 名):")
                for item in static_members:
                    mid = item["principal_id"]
                    masked_label = item.get("masked_email", "") or display_hints.get(mid, "")
                    row_info, row_btn = st.columns([4, 1], vertical_alignment="center")
                    with row_info:
                        with st.container(horizontal=True, vertical_alignment="center"):
                            st.markdown(_format_member_label(mid, masked_label))
                            st.badge("閲覧のみ", icon=":material/visibility:", color="gray")
                    with row_btn:
                        if st.button(
                            "削除",
                            key=f"access_rm_member_{target_gid}_{mid}",
                            icon=":material/person_remove:",
                            width="stretch",
                        ):
                            try:
                                access_store.remove_static_tenant_member(
                                    target_gid,
                                    mid,
                                    actor_id=principal.principal_id,
                                    actor_is_admin=principal.is_admin,
                                )
                                st.session_state["access_notice"] = (
                                    f"「{target_name}」からメンバー `{mid}` を削除しました。"
                                )
                                if on_members_changed is not None:
                                    on_members_changed()
                                st.rerun()
                            except (ValueError, PermissionError) as exc:
                                st.session_state["access_error"] = str(exc)
                                st.rerun()
        else:
            member_ids = list(dyn_record.member_ids) if dyn_record is not None else []
            if not member_ids:
                st.caption("共有メンバーは登録されていません（オーナーと管理者のみアクセス可能）。")
            else:
                cap = _tenant_registry_store.MAX_MEMBER_IDS_PER_TENANT
                st.caption(f"共有メンバー ({len(member_ids)} / {cap} 名):")
                for mid in member_ids:
                    hint = display_hints.get(mid, "")
                    row_info, row_btn = st.columns([4, 1], vertical_alignment="center")
                    with row_info:
                        with st.container(horizontal=True, vertical_alignment="center"):
                            st.markdown(_format_member_label(mid, hint))
                            st.badge("閲覧のみ", icon=":material/visibility:", color="gray")
                    with row_btn:
                        if st.button(
                            "削除",
                            key=f"access_rm_member_{target_gid}_{mid}",
                            icon=":material/person_remove:",
                            width="stretch",
                        ):
                            try:
                                if dyn_record is None:
                                    raise ValueError("対象の BYOC ゲーム情報が見つかりません。")
                                remaining = tuple(x for x in dyn_record.member_ids if x != mid)
                                _update_dynamic_tenant_members(
                                    registry_store,
                                    dyn_record,
                                    new_member_ids=remaining,
                                    principal=principal,
                                )
                                st.session_state["access_notice"] = (
                                    f"「{target_name}」から共有メンバー `{mid}` を削除しました。"
                                )
                                if on_members_changed is not None:
                                    on_members_changed()
                                st.rerun()
                            except (ValueError, PermissionError) as exc:
                                st.session_state["access_error"] = str(exc)
                                st.rerun()


def _render_admin_management_section(
    *,
    access_store: _access_control_store.AccessControlStore,
    principal: _auth.Principal,
) -> None:
    """Render administrator listing and root-admin-only grant/revoke controls."""
    root_emails = _auth.get_root_admin_emails()
    env_admin_only_emails = _auth.get_admin_emails() - root_emails
    protected_root_ids = {_auth.derive_principal_id(email) for email in root_emails}
    protected_env_ids = protected_root_ids | {
        _auth.derive_principal_id(email) for email in env_admin_only_emails
    }
    dynamic_admins = access_store.list_dynamic_admins()

    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader(
                "管理者アカウント管理（ルート管理者専用）",
                icon=":material/admin_panel_settings:",
                anchor=False,
            )
            with st.container(
                horizontal=True,
                horizontal_alignment="right",
                width="content",
                vertical_alignment="center",
            ):
                if principal.is_root:
                    st.badge(
                        "現在の権限: ルート管理者",
                        icon=":material/verified_user:",
                        color="violet",
                    )
                else:
                    st.badge(
                        "現在の権限: 管理者",
                        icon=":material/admin_panel_settings:",
                        color="blue",
                    )

        st.caption(
            "管理者アカウントの追加・権限解除はルート管理者のみ実行できます。"
            "環境変数で定義された管理者は UI から解除できません。"
        )

        if principal.is_root:
            if st.session_state.pop("access_clear_admin_email", False):
                st.session_state["access_new_admin_email"] = ""

            in_col, btn_col = st.columns([3, 1], vertical_alignment="bottom")
            with in_col:
                new_admin_email = st.text_input(
                    "追加する管理者のメールアドレス",
                    placeholder="例: admin@example.com",
                    key="access_new_admin_email",
                )
            with btn_col:
                add_admin_clicked = st.button(
                    "管理者を追加",
                    key="access_add_admin_btn",
                    type="primary",
                    icon=":material/admin_panel_settings:",
                    width="stretch",
                )

            if add_admin_clicked:
                try:
                    normalized = _auth.normalize_email(new_admin_email)
                    if normalized in (root_emails | env_admin_only_emails):
                        raise ValueError(
                            "このアカウントは既に環境変数で管理者として設定されています。"
                        )
                    target_uid = _auth.derive_principal_id(normalized)
                    masked = _auth.mask_email_for_display(normalized)
                    access_store.add_dynamic_admin(
                        target_uid,
                        masked_email=masked,
                        actor_id=principal.principal_id,
                        actor_is_root=principal.is_root,
                    )
                    st.session_state["access_clear_admin_email"] = True
                    st.session_state["access_notice"] = (
                        f"管理者 {masked}（`{target_uid}`）を追加しました。"
                    )
                    st.rerun()
                except (ValueError, PermissionError) as exc:
                    st.session_state["access_error"] = str(exc)
                    st.rerun()
        else:
            st.info(
                "管理者の追加・解除はルート管理者のみ実行できます。",
                icon=":material/info:",
            )

        st.markdown("**登録済み管理者一覧**")
        if not root_emails and not env_admin_only_emails and not dynamic_admins:
            st.caption("管理者アカウントは登録されていません。")

        for email in sorted(root_emails):
            uid = _auth.derive_principal_id(email)
            masked = _auth.mask_email_for_display(email)
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(_format_member_label(uid, masked))
                st.badge(
                    "環境変数ルート管理者 · 解除不可",
                    icon=":material/lock:",
                    color="violet",
                )

        for email in sorted(env_admin_only_emails):
            uid = _auth.derive_principal_id(email)
            masked = _auth.mask_email_for_display(email)
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(_format_member_label(uid, masked))
                st.badge(
                    "環境変数管理者 · 解除不可",
                    icon=":material/lock:",
                    color="gray",
                )

        for entry in dynamic_admins:
            uid = entry["principal_id"]
            if uid in protected_env_ids:
                continue
            masked = entry.get("masked_email", "")
            if principal.is_root:
                row_info, row_btn = st.columns([4, 1], vertical_alignment="center")
                with row_info:
                    with st.container(horizontal=True, vertical_alignment="center"):
                        st.markdown(_format_member_label(uid, masked))
                        st.badge(
                            "管理者",
                            icon=":material/admin_panel_settings:",
                            color="blue",
                        )
                with row_btn:
                    if st.button(
                        "権限解除",
                        key=f"access_rm_admin_{uid}",
                        icon=":material/person_remove:",
                        width="stretch",
                    ):
                        try:
                            access_store.remove_dynamic_admin(
                                uid,
                                actor_id=principal.principal_id,
                                actor_is_root=principal.is_root,
                                protected_root_ids=protected_env_ids,
                            )
                            st.session_state["access_notice"] = (
                                f"管理者 `{uid}` の権限を解除しました。"
                            )
                            st.rerun()
                        except (ValueError, PermissionError) as exc:
                            st.session_state["access_error"] = str(exc)
                            st.rerun()
            else:
                with st.container(horizontal=True, vertical_alignment="center"):
                    st.markdown(_format_member_label(uid, masked))
                    st.badge(
                        "管理者",
                        icon=":material/admin_panel_settings:",
                        color="blue",
                    )


def render_access_control_panel(
    *,
    access_store: _access_control_store.AccessControlStore,
    registry_store: _tenant_registry_store.TenantRegistryStore,
    principal: _auth.Principal,
    static_access_mode: str | None = None,
    on_members_changed: Callable[[], None] | None = None,
) -> None:
    """Render unified member management and root-admin account management UI."""
    if not principal.is_admin:
        st.error(
            "この画面は管理者のみ利用できます。",
            title="アクセス権限エラー",
            icon=":material/lock:",
        )
        return

    notice_msg = str(st.session_state.pop("access_notice", "") or "")
    if notice_msg:
        st.success(notice_msg, title="更新完了", icon=":material/check_circle:")

    error_msg = str(st.session_state.pop("access_error", "") or "")
    if error_msg:
        st.error(error_msg, title="入力または権限エラー", icon=":material/error:")

    _render_game_member_section(
        access_store=access_store,
        registry_store=registry_store,
        principal=principal,
        static_access_mode=static_access_mode,
        on_members_changed=on_members_changed,
    )
    _render_admin_management_section(
        access_store=access_store,
        principal=principal,
    )


__all__ = [
    "render_access_control_panel",
    "reset_access_control_state",
]
