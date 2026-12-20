"""Unit, red-team RBAC, pure-Japanese UI, and AppTest E2E tests for Google OIDC & tenant RBAC."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import streamlit as st
from streamlit.errors import StreamlitAuthError
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import auth as plain_auth  # noqa: E402
import dashboard_view as plain_dashboard_view  # noqa: E402
import memory_store as plain_memory_store  # noqa: E402
import onboarding_view as plain_onboarding_view  # noqa: E402

import ai_demo.app as app  # noqa: E402
import ai_demo.auth as auth  # noqa: E402
import ai_demo.dashboard_data as dashboard_data  # noqa: E402
import ai_demo.dashboard_view as dashboard_view  # noqa: E402
import ai_demo.memory_store as memory_store  # noqa: E402
import ai_demo.onboarding_view as onboarding_view  # noqa: E402
import ai_demo.react_liveops_agent as react_liveops_agent  # noqa: E402
import ai_demo.tenant_config as tenant_config  # noqa: E402
import ai_demo.tenant_registry_store as tenant_registry_store  # noqa: E402
import ai_demo.text_to_sql_demo as text_to_sql_demo  # noqa: E402

_SIMPLIFIED_ONLY_CHARS = set(
    "据连游戏删编创读选输详态权领变对错题该实业计统汇价费资键"
    "码级类组构设启继换转复审签绝许仅从发线图库传载请话语说认证测验"
    "这们为对设历记显获请暂删仅关卡币汇营长氪劝个业东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)


def _write_static_registry(root: Path) -> None:
    games_dir = root / "games"
    games_dir.mkdir(parents=True, exist_ok=True)
    (games_dir / "registry.yaml").write_text(
        "\n".join(
            [
                "games:",
                "  - game_id: chrono_quest",
                '    display_name: "Chrono Quest"',
                "    region: asia-northeast1",
                "    enabled: true",
                "    github_environment: chrono_quest",
            ]
        ),
        encoding="utf-8",
    )
    cq_dir = games_dir / "chrono_quest"
    kb_dir = cq_dir / "knowledge_base"
    kb_dir.mkdir(parents=True, exist_ok=True)
    (cq_dir / "config.yaml").write_text(
        "\n".join(
            [
                "game_id: chrono_quest",
                'display_name: "Chrono Quest"',
                "base_currency: JPY",
                "timezone: Asia/Tokyo",
                "focus_stages:",
                "  - STG_08",
                "knowledge_base_dir: knowledge_base",
            ]
        ),
        encoding="utf-8",
    )
    (kb_dir / "game_ops_benchmarks.md").write_text(
        "# Chrono Quest Static Doc\nONLY_CHRONO_STATIC\n",
        encoding="utf-8",
    )


def _expected_uid(email: str) -> str:
    norm = email.strip().lower()
    return f"uid_{hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]}"


# ---------------------------------------------------------------------------
# 1. Auth Module Unit Tests (Hashing, Masking, Env Vars, st.user Claims)
# ---------------------------------------------------------------------------


def test_auth_env_flags_email_hashing_and_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ENABLE_OIDC_LOGIN, STATIC_TENANT_ACCESS_MODE, derive_principal_id, and masking."""
    monkeypatch.delenv("ENABLE_OIDC_LOGIN", raising=False)
    monkeypatch.delenv("STATIC_TENANT_ACCESS_MODE", raising=False)
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)

    assert auth.is_oidc_login_enabled() is False
    assert auth.get_static_tenant_access_mode() == "admin_only"

    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    assert auth.is_oidc_login_enabled() is True
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "1")
    assert auth.is_oidc_login_enabled() is True
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "unexpected")
    assert auth.is_oidc_login_enabled() is False

    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "all_readonly")
    assert auth.get_static_tenant_access_mode() == "all_readonly"
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "invalid_mode")
    assert auth.get_static_tenant_access_mode() == "admin_only"

    pid_lower = auth.derive_principal_id("alice@example.com")
    pid_upper = auth.derive_principal_id("  Alice@Example.COM ")
    assert pid_lower == pid_upper == _expected_uid("alice@example.com")
    assert auth.PRINCIPAL_ID_RE.fullmatch(pid_lower)

    for bad_email in ("", "   ", "not-an-email", "@example.com", "user@localhost", "a..b@x.com"):
        with pytest.raises(ValueError):
            auth.derive_principal_id(bad_email)

    assert auth.mask_email_for_display("User@Example.COM") == "u***@example.com"
    assert auth.mask_email_for_display("invalid") == "***"

    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com, Lead@Example.JP ")
    assert auth.is_admin_email("ADMIN@EXAMPLE.COM") is True
    assert auth.is_admin_email("lead@example.jp") is True
    assert auth.is_admin_email("user@example.com") is False


def test_resolve_oidc_principal_handles_unconfigured_logged_out_and_logged_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Safely resolve Principal across unconfigured AttributeError, mock dicts, and ADMIN_EMAILS."""

    class _AttrErrorUser:
        def __getattr__(self, name: str) -> Any:
            raise AttributeError(name)

    monkeypatch.setattr(auth, "st", SimpleNamespace(user=_AttrErrorUser()))
    assert auth.resolve_oidc_principal() is None

    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(user={"is_logged_in": False, "email": "alice@example.com"}),
    )
    assert auth.resolve_oidc_principal() is None

    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(user={"is_logged_in": True, "email": ""}),
    )
    assert auth.resolve_oidc_principal() is None

    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(
            user={
                "is_logged_in": True,
                "email": "Admin@Example.COM",
                "name": "admin@example.com",
            }
        ),
    )
    admin_p = auth.resolve_oidc_principal()
    assert admin_p is not None
    assert admin_p.principal_id == _expected_uid("admin@example.com")
    assert admin_p.masked_email == "a***@example.com"
    assert admin_p.display_name == "a***@example.com"
    assert admin_p.is_admin is True
    assert admin_p.auth_source == "oidc"

    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(
            user={
                "is_logged_in": True,
                "email": "bob@example.com",
                "name": "Bob Tanaka (bob@example.com)",
            }
        ),
    )
    bob_p = auth.resolve_oidc_principal()
    assert bob_p is not None
    assert bob_p.is_admin is False
    assert "bob@example.com" not in bob_p.display_name
    assert "[MASKED_EMAIL]" in bob_p.display_name


# ---------------------------------------------------------------------------
# 2. AppTest OIDC Login Gate & Zero Regression When Disabled
# ---------------------------------------------------------------------------


def test_apptest_oidc_login_gate_blocks_before_data_load_and_handles_login_logout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ENABLE_OIDC_LOGIN=true, unauthenticated users see ONLY the Japanese login gate."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.delenv("STATIC_TENANT_ACCESS_MODE", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")

    # Seed a legacy dynamic tenant to verify unauthenticated gate never leaks tenant names.
    seed_store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=PROJECT_ROOT,
    )
    seed_store.upsert_tenant(game_id="star_odyssey", display_name="Star Odyssey")

    bq_spy = MagicMock(side_effect=AssertionError("BigQuery must NOT run before OIDC login"))
    monkeypatch.setattr(dashboard_data.bigquery, "Client", bq_spy)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        # 1. Default AppTest.user lacks is_logged_in=True -> blocked at pure-Japanese login gate
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert not at.error
        bq_spy.assert_not_called()

        all_text = "\n".join(
            [t.value for t in at.title]
            + [m.value for m in at.markdown]
            + [i.value for i in at.info]
            + [b.label for b in at.button]
        )
        assert "Google アカウントでログイン" in all_text
        assert "Chrono Quest" not in all_text
        assert "Aether Chronicle" not in all_text
        assert "Star Odyssey" not in all_text
        assert "star_odyssey" not in all_text
        assert len(at.sidebar.button) == 0
        assert len(at.sidebar.selectbox) == 0

        # 2. Clicking login without secrets.toml shows clean Japanese error instead of crashing
        login_calls: list[str] = []
        monkeypatch.setattr(
            st,
            "login",
            MagicMock(side_effect=StreamlitAuthError("Missing secrets.toml")),
        )
        at.button(key="oidc_login_btn").click().run()
        assert not at.exception
        assert len(at.error) == 1
        assert "secrets.toml" in at.error[0].value

        # 3. Clicking login when st.login is configured calls st.login()
        monkeypatch.setattr(
            st,
            "login",
            lambda provider=None: login_calls.append(str(provider or "default")),
        )
        at.button(key="oidc_login_btn").click().run()
        assert not at.exception
        assert login_calls == ["default"]

        # 4. Authenticated user -> locks actor_id to hashed uid_..., renders logout button
        logout_calls: list[str] = []
        monkeypatch.setattr(st, "logout", lambda: logout_calls.append("logged_out"))

        at_auth = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_auth.user = {
            "is_logged_in": True,
            "email": "alice@example.com",
            "name": "Alice Sato",
        }
        at_auth.run()
        assert not at_auth.exception
        assert not at_auth.error
        bq_spy.assert_not_called()

        expected_pid = auth.derive_principal_id("alice@example.com")
        assert at_auth.session_state["active_actor_id"] == expected_pid
        assert len(at_auth.sidebar.selectbox) == 0
        sidebar_text = "\n".join(
            [c.value for c in at_auth.sidebar.caption] + [m.value for m in at_auth.sidebar.markdown]
        )
        assert "Alice Sato" in sidebar_text
        assert "a***@example.com" in sidebar_text
        assert "alice@example.com" not in sidebar_text
        assert expected_pid in sidebar_text

        at_auth.sidebar.button(key="oidc_logout_btn").click().run()
        assert not at_auth.exception
        assert logout_calls == ["logged_out"]
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 3. Account-Level Tenant RBAC Red-Team Tests (Store & Config Layers)
# ---------------------------------------------------------------------------


def test_dynamic_tenant_record_validation_and_backward_compatibility(tmp_path: Path) -> None:
    """Verify backward-compatible loading of legacy config.json and strict uid_ validation."""
    legacy_payload = {
        "game_id": "star_odyssey",
        "display_name": "Star Odyssey",
        "base_currency": "JPY",
        "timezone": "Asia/Tokyo",
    }
    rec = tenant_registry_store.DynamicTenantRecord.from_dict(legacy_payload)
    assert rec.owner_id == ""
    assert rec.member_ids == ()
    serialized = rec.to_dict()
    assert serialized["owner_id"] == ""
    assert serialized["member_ids"] == []

    # Plaintext email must NEVER be accepted in owner_id or member_ids
    with pytest.raises(ValueError):
        tenant_registry_store.DynamicTenantRecord(
            game_id="bad_owner",
            display_name="Bad Owner",
            owner_id="alice@example.com",
        )
    with pytest.raises(ValueError):
        tenant_registry_store.DynamicTenantRecord(
            game_id="bad_member",
            display_name="Bad Member",
            member_ids=("bob@example.com",),
        )

    # Max 20 members enforced + deduplicated
    uids = [f"uid_{idx:016x}" for idx in range(20)]
    ok_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="ok_members",
        display_name="OK Members",
        owner_id=auth.derive_principal_id("owner@example.com"),
        member_ids=uids + [uids[0]],
    )
    assert len(ok_rec.member_ids) == 20

    with pytest.raises(ValueError):
        tenant_registry_store.DynamicTenantRecord(
            game_id="too_many",
            display_name="Too Many",
            member_ids=[f"uid_{idx:016x}" for idx in range(21)],
        )


def test_rbac_red_team_isolation_collaborators_legacy_unowned_and_static_modes(
    tmp_path: Path,
) -> None:
    """Exhaustively test User A/B isolation, member read-only, legacy unowned, and static modes."""
    _write_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )

    uid_a = auth.derive_principal_id("user_a@example.com")
    uid_b = auth.derive_principal_id("user_b@example.com")
    uid_admin = auth.derive_principal_id("admin@example.com")

    # Seed legacy unowned dynamic tenant (owner_id == "")
    store.upsert_tenant(game_id="star_odyssey", display_name="Star Odyssey")
    store.save_kb_file("star_odyssey", "legacy.md", "LEGACY_STAR_ODYSSEY_SECRET")

    # User A creates game_a; User B creates game_b
    rec_a = store.upsert_tenant(
        game_id="game_a",
        display_name="Game Alpha",
        principal_id=uid_a,
        enforce_ownership=True,
    )
    assert rec_a.owner_id == uid_a
    store.save_kb_file(
        "game_a",
        "alpha.md",
        "ALPHA_ONLY_SPEC",
        principal_id=uid_a,
        enforce_ownership=True,
    )

    rec_b = store.upsert_tenant(
        game_id="game_b",
        display_name="Game Beta",
        principal_id=uid_b,
        enforce_ownership=True,
    )
    assert rec_b.owner_id == uid_b
    store.save_kb_file(
        "game_b",
        "beta.md",
        "BETA_ONLY_SPEC",
        principal_id=uid_b,
        enforce_ownership=True,
    )

    # 1. User A cannot see or touch User B's tenant or legacy unowned star_odyssey
    assert [r.game_id for r in store.list_tenants(principal_id=uid_a, enforce_ownership=True)] == [
        "game_a"
    ]
    assert [r.game_id for r in store.list_tenants(principal_id=uid_b, enforce_ownership=True)] == [
        "game_b"
    ]

    for forbidden_gid in ("game_b", "star_odyssey"):
        with pytest.raises(PermissionError):
            store.get_tenant(forbidden_gid, principal_id=uid_a, enforce_ownership=True)
        with pytest.raises(PermissionError):
            store.upsert_tenant(
                game_id=forbidden_gid,
                display_name="Hijack",
                principal_id=uid_a,
                enforce_ownership=True,
            )
        with pytest.raises(PermissionError):
            store.delete_tenant(forbidden_gid, principal_id=uid_a, enforce_ownership=True)
        with pytest.raises(PermissionError):
            store.list_kb_files(forbidden_gid, principal_id=uid_a, enforce_ownership=True)
        with pytest.raises(PermissionError):
            store.read_kb_file(forbidden_gid, "beta.md", principal_id=uid_a, enforce_ownership=True)
        with pytest.raises(PermissionError):
            store.read_all_kb_docs(forbidden_gid, principal_id=uid_a, enforce_ownership=True)
        with pytest.raises(PermissionError):
            store.save_kb_file(
                forbidden_gid,
                "evil.md",
                "bad",
                principal_id=uid_a,
                enforce_ownership=True,
            )
        with pytest.raises(PermissionError):
            store.delete_kb_file(
                forbidden_gid,
                "beta.md",
                principal_id=uid_a,
                enforce_ownership=True,
            )
        with pytest.raises(PermissionError):
            tenant_config.load_unified_tenant_config(
                forbidden_gid,
                registry_store=store,
                project_root=tmp_path,
                principal_id=uid_a,
                enforce_ownership=True,
            )

    # Non-admin cannot spoof or tamper with owner_id on create or edit
    with pytest.raises(PermissionError):
        store.upsert_tenant(
            game_id="spoof_game",
            display_name="Spoof",
            owner_id=uid_b,
            principal_id=uid_a,
            enforce_ownership=True,
        )
    with pytest.raises(PermissionError):
        store.upsert_tenant(
            game_id="game_a",
            display_name="Game Alpha",
            owner_id=uid_b,
            principal_id=uid_a,
            enforce_ownership=True,
        )

    # 2. Collaborator read-only access: User A adds User B to member_ids on game_a
    store.upsert_tenant(
        game_id="game_a",
        display_name="Game Alpha",
        member_ids=[uid_b],
        principal_id=uid_a,
        enforce_ownership=True,
    )
    assert [r.game_id for r in store.list_tenants(principal_id=uid_b, enforce_ownership=True)] == [
        "game_a",
        "game_b",
    ]
    assert store.get_tenant("game_a", principal_id=uid_b, enforce_ownership=True) is not None
    assert [
        f["filename"]
        for f in store.list_kb_files("game_a", principal_id=uid_b, enforce_ownership=True)
    ] == ["alpha.md"]
    assert (
        store.read_kb_file("game_a", "alpha.md", principal_id=uid_b, enforce_ownership=True)
        == "ALPHA_ONLY_SPEC"
    )
    assert (
        store.read_all_kb_docs("game_a", principal_id=uid_b, enforce_ownership=True)[0]["content"]
        == "ALPHA_ONLY_SPEC"
    )
    shared_cfg = tenant_config.load_unified_tenant_config(
        "game_a",
        registry_store=store,
        project_root=tmp_path,
        principal_id=uid_b,
        enforce_ownership=True,
    )
    assert shared_cfg.owner_id == uid_a
    assert shared_cfg.member_ids == (uid_b,)

    # Read-only collaborator User B CANNOT modify/delete tenant or write/delete KB
    with pytest.raises(PermissionError):
        store.upsert_tenant(
            game_id="game_a",
            display_name="Tampered",
            principal_id=uid_b,
            enforce_ownership=True,
        )
    with pytest.raises(PermissionError):
        store.delete_tenant("game_a", principal_id=uid_b, enforce_ownership=True)
    with pytest.raises(PermissionError):
        store.save_kb_file(
            "game_a",
            "alpha.md",
            "tampered",
            principal_id=uid_b,
            enforce_ownership=True,
        )
    with pytest.raises(PermissionError):
        store.delete_kb_file(
            "game_a",
            "alpha.md",
            principal_id=uid_b,
            enforce_ownership=True,
        )

    # 3. Static tenant access modes: admin_only vs all_readonly
    avail_admin_only = tenant_config.list_available_tenants(
        registry_store=store,
        project_root=tmp_path,
        principal_id=uid_a,
        is_admin=False,
        enforce_ownership=True,
        static_access_mode="admin_only",
    )
    assert [e["game_id"] for e in avail_admin_only] == ["game_a"]
    with pytest.raises(PermissionError):
        tenant_config.load_unified_tenant_config(
            "chrono_quest",
            registry_store=store,
            project_root=tmp_path,
            principal_id=uid_a,
            is_admin=False,
            enforce_ownership=True,
            static_access_mode="admin_only",
        )

    avail_all_ro = tenant_config.list_available_tenants(
        registry_store=store,
        project_root=tmp_path,
        principal_id=uid_a,
        is_admin=False,
        enforce_ownership=True,
        static_access_mode="all_readonly",
    )
    assert [e["game_id"] for e in avail_all_ro] == ["chrono_quest", "game_a"]
    cq_cfg = tenant_config.load_unified_tenant_config(
        "chrono_quest",
        registry_store=store,
        project_root=tmp_path,
        principal_id=uid_a,
        is_admin=False,
        enforce_ownership=True,
        static_access_mode="all_readonly",
    )
    assert cq_cfg.game_id == "chrono_quest"

    # 4. Admin sees everything including legacy unowned star_odyssey and can claim/reassign
    avail_admin = tenant_config.list_available_tenants(
        registry_store=store,
        project_root=tmp_path,
        principal_id=uid_admin,
        is_admin=True,
        enforce_ownership=True,
        static_access_mode="admin_only",
    )
    assert [e["game_id"] for e in avail_admin] == [
        "chrono_quest",
        "game_a",
        "game_b",
        "star_odyssey",
    ]

    # Admin reassigns star_odyssey to User A -> User A gains access, User B still blocked
    reassigned = store.upsert_tenant(
        game_id="star_odyssey",
        display_name="Star Odyssey",
        owner_id=uid_a,
        principal_id=uid_admin,
        is_admin=True,
        enforce_ownership=True,
    )
    assert reassigned.owner_id == uid_a
    assert store.get_tenant("star_odyssey", principal_id=uid_a, enforce_ownership=True) is not None
    with pytest.raises(PermissionError):
        store.get_tenant("star_odyssey", principal_id=uid_b, enforce_ownership=True)


def test_app_defense_in_depth_guards_block_unauthorized_tenant_execution() -> None:
    """Verify _assert_tenant_allowed, _execute_fast_turn, _execute_react_turn, and switch guard."""
    uid_b = auth.derive_principal_id("user_b@example.com")
    forbidden_cfg = tenant_config.build_dynamic_tenant_config(
        tenant_registry_store.DynamicTenantRecord(
            game_id="game_b",
            display_name="Game Beta",
            owner_id=uid_b,
        )
    )

    with pytest.raises(PermissionError):
        app._assert_tenant_allowed(forbidden_cfg, {"game_a"}, enforce_ownership=True)

    with pytest.raises(PermissionError):
        app._execute_fast_turn(
            question="Check DAU",
            selected_provider="gemini",
            project_id="ci-dummy-project",
            bq_location="asia-northeast1",
            attachments=[],
            tenant_config=forbidden_cfg,
            allowed_game_ids={"game_a"},
            enforce_ownership=True,
        )

    with pytest.raises(PermissionError):
        app._execute_react_turn(
            question="Check DAU",
            selected_provider="gemini",
            project_id="ci-dummy-project",
            bq_location="asia-northeast1",
            chat_history=[],
            attachments=[],
            store=MagicMock(),
            actor_id=auth.derive_principal_id("user_a@example.com"),
            tenant_config=forbidden_cfg,
            allowed_game_ids={"game_a"},
            enforce_ownership=True,
        )

    with pytest.raises(PermissionError):
        app._switch_active_tenant("game_b", allowed_game_ids={"game_a"})


# ---------------------------------------------------------------------------
# 4. AppTest E2E: Empty State Onboarding, Stale Session Guard, Collaborator, Admin Claim
# ---------------------------------------------------------------------------


def test_apptest_e2e_zero_tenant_empty_state_onboarding_and_stale_session_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User A with 0 games sees empty-state guide, creates game_a, and ignores User B state."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")

    uid_a = auth.derive_principal_id("user_a@example.com")
    uid_b = auth.derive_principal_id("user_b@example.com")

    seed_store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=PROJECT_ROOT,
    )
    seed_store.upsert_tenant(
        game_id="game_b",
        display_name="Secret Game B",
        owner_id=uid_b,
    )
    seed_store.upsert_tenant(
        game_id="star_odyssey",
        display_name="Legacy Star Odyssey",
    )

    bq_spy = MagicMock()
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: bq_spy)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "user_a@example.com",
            "name": "User A",
        }
        # Simulate stale session state pointing to User B's game!
        at.session_state["active_game_id"] = "game_b"
        at.run()

        assert not at.exception
        assert not at.error
        bq_spy.query.assert_not_called()

        all_main_text = "\n".join(
            [t.value for t in at.title]
            + [m.value for m in at.markdown]
            + [b.label for b in at.button]
        )
        assert "LiveOps Agent へようこそ" in all_main_text
        assert "最初のゲームを接続" in all_main_text
        assert "Secret Game B" not in all_main_text
        assert "Legacy Star Odyssey" not in all_main_text
        assert "Chrono Quest" not in all_main_text
        assert "Aether Chronicle" not in all_main_text

        # Create User A's first game via the inline onboarding wizard
        at.text_input(key="onb_display_name").set_value("Alpha Quest").run()
        at.text_input(key="onb_game_id").set_value("alpha_quest").run()
        at.text_input(key="onb_gcp_project_id").set_value("eval-dummy-project").run()
        at.text_input(key="onb_new_member_email").set_value("user_b@example.com").run()
        at.button(key="onb_add_member_btn").click().run()
        assert not at.exception

        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        assert not at.error

        cfg_file = tmp_path / "ws" / "tenants" / "alpha_quest" / "config.json"
        assert cfg_file.is_file()
        raw_cfg_text = cfg_file.read_text(encoding="utf-8")
        assert "user_a@example.com" not in raw_cfg_text
        assert "user_b@example.com" not in raw_cfg_text
        parsed_cfg = json.loads(raw_cfg_text)
        assert parsed_cfg["owner_id"] == uid_a
        assert parsed_cfg["member_ids"] == [uid_b]

        # Newly created game becomes active for User A and renders main workspace without modal
        assert at.session_state["active_game_id"] == "alpha_quest"
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
        assert any("Alpha Quest" in t.value for t in at.title)

        # Now User B logs in -> opens BYOC modal via sidebar without leaving Dashboard,
        # sees alpha_quest (read-only collaborator) & game_b (owner),
        # never star_odyssey or chrono_quest!
        at_b = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_b.user = {
            "is_logged_in": True,
            "email": "user_b@example.com",
            "name": "User B",
        }
        at_b.run()
        assert not at_b.exception
        at_b.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert not at_b.exception
        assert at_b.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at_b.session_state["onboarding_dialog_open"] is True
        assert len(at_b.get("dialog")) == 1

        btn_keys_b = {b.key for b in at_b.button}
        # User B can manage game_b, CANNOT edit/delete alpha_quest (read-only member)
        assert "onb_edit_game_b" in btn_keys_b
        assert "onb_del_game_b" in btn_keys_b
        assert "onb_edit_alpha_quest" not in btn_keys_b
        assert "onb_del_alpha_quest" not in btn_keys_b
        assert "onb_switch_alpha_quest" in btn_keys_b
        assert "onb_switch_star_odyssey" not in btn_keys_b
        assert "onb_switch_chrono_quest" not in btn_keys_b
        assert "onb_switch_aether_chronicle" not in btn_keys_b

        # Switching game from inside modal closes modal and switches active tenant
        assert at_b.session_state["active_game_id"] == "alpha_quest"
        assert at_b.button(key="onb_switch_alpha_quest").disabled is True
        at_b.button(key="onb_switch_game_b").click().run()
        assert not at_b.exception
        assert at_b.session_state["active_game_id"] == "game_b"
        assert at_b.session_state["onboarding_dialog_open"] is False
        assert len(at_b.get("dialog")) == 0
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_apptest_e2e_admin_claims_and_reassigns_legacy_unowned_tenant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admin sees legacy unowned star_odyssey, claims it, and reassigns via hashed email."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    admin_uid = auth.derive_principal_id("admin@example.com")
    new_owner_uid = auth.derive_principal_id("new.owner@example.com")

    seed_store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=PROJECT_ROOT,
    )
    seed_store.upsert_tenant(game_id="star_odyssey", display_name="Star Odyssey")

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "admin@example.com",
            "name": "Ops Admin",
        }
        at.run()
        assert not at.exception
        assert not at.error

        # Admin sees static + unowned tenants; opens BYOC modal -> edits star_odyssey
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert not at.exception
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at.session_state["onboarding_dialog_open"] is True
        assert "onb_edit_star_odyssey" in {b.key for b in at.button}

        at.button(key="onb_edit_star_odyssey").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        assert "onb_claim_owner_btn" in {b.key for b in at.button}
        assert "onb_reassign_owner_btn" in {b.key for b in at.button}

        # 1. Admin clicks 自分が引き継ぐ (modal stays open)
        at.button(key="onb_claim_owner_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        cfg_path = tmp_path / "ws" / "tenants" / "star_odyssey" / "config.json"
        raw_after_claim = cfg_path.read_text(encoding="utf-8")
        assert "admin@example.com" not in raw_after_claim
        assert json.loads(raw_after_claim)["owner_id"] == admin_uid

        # 2. Admin reassigns ownership via email input -> stores uid_<sha256[:16]> only
        at.text_input(key="onb_reassign_owner_email").set_value("new.owner@example.com").run()
        at.button(key="onb_reassign_owner_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        raw_after_reassign = cfg_path.read_text(encoding="utf-8")
        assert "new.owner@example.com" not in raw_after_reassign
        assert "admin@example.com" not in raw_after_reassign
        assert json.loads(raw_after_reassign)["owner_id"] == new_owner_uid

        at.button(key="onb_close_dialog_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 5. Pure Japanese, Secrets Hygiene, and Streamlit 1.68 Compliance
# ---------------------------------------------------------------------------


def test_oidc_modules_pure_japanese_secrets_hygiene_and_streamlit_168() -> None:
    """Verify zero Chinese, zero Chrono Quest, zero deprecated APIs, and secrets hygiene."""
    target_files = [
        PROJECT_ROOT / "ai_demo" / "auth.py",
        PROJECT_ROOT / "ai_demo" / "app.py",
        PROJECT_ROOT / "ai_demo" / "onboarding_view.py",
        PROJECT_ROOT / "ai_demo" / "tenant_config.py",
        PROJECT_ROOT / "ai_demo" / "tenant_registry_store.py",
    ]
    for path in target_files:
        src = path.read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"use_container_width found in {path}"
        assert "unsafe_allow_html" not in src, f"unsafe_allow_html found in {path}"
        assert "Chrono Quest" not in src, f"Hardcoded Chrono Quest found in {path}"

        bad_chars = _SIMPLIFIED_ONLY_CHARS.intersection(src)
        assert not bad_chars, f"Simplified Chinese chars {sorted(bad_chars)} in {path}"

        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                bad_lit = _SIMPLIFIED_ONLY_CHARS.intersection(node.value)
                assert not bad_lit, f"Simplified Chinese chars {sorted(bad_lit)} in {path}"

    assert plain_auth.derive_principal_id("a@b.co") == auth.derive_principal_id("a@b.co")
    assert callable(plain_onboarding_view.render_onboarding_panel)
    assert callable(plain_dashboard_view.clear_dashboard_cache)

    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    dockerignore = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".streamlit/secrets.toml" in gitignore
    assert ".streamlit/secrets.toml" in dockerignore

    secrets_example = (PROJECT_ROOT / ".streamlit" / "secrets.toml.example").read_text(
        encoding="utf-8"
    )
    assert "[auth]" in secrets_example
    assert "redirect_uri" in secrets_example
    assert "accounts.google.com/.well-known/openid-configuration" in secrets_example

    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    for env_key in ("ENABLE_OIDC_LOGIN", "ADMIN_EMAILS", "STATIC_TENANT_ACCESS_MODE"):
        assert env_key in env_example


# ---------------------------------------------------------------------------
# 6. Cloud Run Container Bare-Import & Circular-Import Regression Tests
# ---------------------------------------------------------------------------


def test_resolve_static_tenant_access_mode_matches_auth_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify tenant_config.resolve_static_tenant_access_mode mirrors auth without importing it."""
    monkeypatch.delenv("STATIC_TENANT_ACCESS_MODE", raising=False)
    assert tenant_config.resolve_static_tenant_access_mode() == "admin_only"
    assert auth.get_static_tenant_access_mode() == "admin_only"

    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "ALL_READONLY")
    assert tenant_config.resolve_static_tenant_access_mode() == "all_readonly"
    assert auth.get_static_tenant_access_mode() == "all_readonly"

    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "invalid_mode")
    assert tenant_config.resolve_static_tenant_access_mode() == "admin_only"
    assert auth.get_static_tenant_access_mode() == "admin_only"

    assert tenant_config.resolve_static_tenant_access_mode("admin_only") == "admin_only"
    assert tenant_config.resolve_static_tenant_access_mode("all_readonly") == "all_readonly"
    with pytest.raises(ValueError):
        tenant_config.resolve_static_tenant_access_mode("invalid_mode")


def test_cloud_run_bare_imports_have_no_circular_import_and_tenant_config_is_lightweight(
    tmp_path: Path,
) -> None:
    """Simulate Cloud Run (`streamlit run ai_demo/app.py` with repo root absent from sys.path)."""
    ai_demo_dir = str((PROJECT_ROOT / "ai_demo").resolve())
    repo_root = str(PROJECT_ROOT.resolve())

    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    clean_env["GCP_PROJECT_ID"] = "ci-dummy-project"
    clean_env["STATIC_TENANT_ACCESS_MODE"] = "all_readonly"

    path_setup = (
        "import importlib.util, sys\n"
        f"ai_demo_dir = {ai_demo_dir!r}\n"
        f"repo_root = {repo_root!r}\n"
        "sys.path[:] = [\n"
        "    ai_demo_dir,\n"
        "    *[p for p in sys.path if p not in ('', '.', repo_root, ai_demo_dir)],\n"
        "]\n"
        "assert importlib.util.find_spec('ai_demo') is None\n"
    )

    # 1. Importing tenant_config standalone must NOT pull streamlit, auth, or security_guardrails
    standalone_script = (
        path_setup
        + "import tenant_config\n"
        + "assert 'streamlit' not in sys.modules\n"
        + "assert 'auth' not in sys.modules\n"
        + "assert 'security_guardrails' not in sys.modules\n"
        + "assert tenant_config.resolve_static_tenant_access_mode() == 'all_readonly'\n"
    )
    standalone_proc = subprocess.run(
        [sys.executable, "-c", standalone_script],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert standalone_proc.returncode == 0, (
        "tenant_config standalone import failed:\n"
        f"{standalone_proc.stdout}\n{standalone_proc.stderr}"
    )

    # 2. Simulate exact Cloud Run import sequence:
    #    security_guardrails -> tenant_config -> auth -> tenant_registry_store -> app
    cloud_run_script = (
        path_setup
        + "from types import SimpleNamespace\n"
        + "import security_guardrails\n"
        + "import tenant_config\n"
        + "import auth\n"
        + "import tenant_registry_store\n"
        + "import app\n"
        + "assert callable(security_guardrails.mask_pii_data)\n"
        + "assert callable(app.main)\n"
        + "assert tenant_config.resolve_static_tenant_access_mode() == 'all_readonly'\n"
        + "auth.st = SimpleNamespace(\n"
        + "    user={\n"
        + "        'is_logged_in': True,\n"
        + "        'email': 'bob@example.com',\n"
        + "        'name': 'Bob Tanaka (bob@example.com)',\n"
        + "    }\n"
        + ")\n"
        + "principal = auth.resolve_oidc_principal()\n"
        + "assert principal is not None\n"
        + "assert 'bob@example.com' not in principal.display_name\n"
        + "assert '[MASKED_EMAIL]' in principal.display_name\n"
    )
    cloud_run_proc = subprocess.run(
        [sys.executable, "-c", cloud_run_script],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert cloud_run_proc.returncode == 0, (
        f"Cloud Run bare import sequence failed:\n{cloud_run_proc.stdout}\n{cloud_run_proc.stderr}"
    )

    # 3. Also verify reverse import order (auth -> security_guardrails -> app)
    reverse_script = (
        path_setup
        + "import auth\n"
        + "import security_guardrails\n"
        + "import tenant_config\n"
        + "import tenant_registry_store\n"
        + "import app\n"
        + "assert callable(security_guardrails.mask_pii_data)\n"
        + "assert callable(app.main)\n"
    )
    reverse_proc = subprocess.run(
        [sys.executable, "-c", reverse_script],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert reverse_proc.returncode == 0, (
        f"Reverse bare import sequence failed:\n{reverse_proc.stdout}\n{reverse_proc.stderr}"
    )


# ---------------------------------------------------------------------------
# 7. Copilot Mid-Turn Persistence, Retry Flow, & Ops 3-Subtab / BYOC Modal UX Tests
# ---------------------------------------------------------------------------


def test_run_submitted_turn_persists_user_msg_before_llm_and_retries_without_duplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User message must persist before LLM runs; failure/retry never loses or duplicates it."""
    import react_liveops_agent as plain_react_liveops_agent

    import ai_demo.react_liveops_agent as pkg_react_liveops_agent

    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(app, "get_bq_client", lambda project_id, location: MagicMock())

    class _FakeCtx:
        def __enter__(self) -> _FakeCtx:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def caption(self, *args: Any, **kwargs: Any) -> None:
            return None

        def empty(self) -> None:
            return None

    class _FakeSt:
        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}
            self.errors: list[str] = []
            self.warnings: list[str] = []
            self.captions: list[str] = []

        def chat_message(self, *args: Any, **kwargs: Any) -> _FakeCtx:
            return _FakeCtx()

        def spinner(self, *args: Any, **kwargs: Any) -> _FakeCtx:
            return _FakeCtx()

        def empty(self) -> _FakeCtx:
            return _FakeCtx()

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            return None

        def caption(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            self.captions.append(str(msg))

        def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            self.errors.append(str(msg))

        def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            self.warnings.append(str(msg))

    fake_st = _FakeSt()
    monkeypatch.setattr(app, "st", fake_st)
    monkeypatch.setattr(app, "_render_assistant_details", lambda *args, **kwargs: None)

    ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws")
    actor_id = "default_operator"
    initial_session = app._create_empty_session(actor_id)

    # 1. Simulate LLM raising mid-execution -> user_msg MUST ALREADY be in session & store
    def _boom_execute_react(**kwargs: Any) -> dict[str, Any] | None:
        in_mem = fake_st.session_state.get("current_session") or {}
        assert len(in_mem.get("messages") or []) == 1
        assert in_mem["messages"][0]["role"] == "user"
        assert in_mem["messages"][0]["content"] == "重要KPIの急減原因を調査して"
        persisted = ws.load_session(actor_id, str(in_mem["session_id"]))
        assert persisted is not None
        assert len(persisted["messages"]) == 1
        raise RuntimeError("simulated mid-turn interruption")

    monkeypatch.setattr(app, "_execute_react_turn", _boom_execute_react)
    with pytest.raises(RuntimeError, match="simulated mid-turn interruption"):
        app._run_submitted_turn(
            question_text="重要KPIの急減原因を調査して",
            raw_files=[],
            selected_provider="gemini",
            selected_mode=app.MODE_REACT,
            store=ws,
            actor_id=actor_id,
            current_session=initial_session,
            history_messages=[],
        )

    saved_after_abort = fake_st.session_state["current_session"]
    sid = str(saved_after_abort["session_id"])
    assert len(saved_after_abort["messages"]) == 1
    assert saved_after_abort["messages"][0]["content"] == "重要KPIの急減原因を調査して"
    reloaded = ws.load_session(actor_id, sid)
    assert reloaded is not None
    assert len(reloaded["messages"]) == 1

    # 2. Retry the pending turn (retry_existing=True) -> NO duplicate user_msg!
    captured_histories: list[list[dict[str, Any]]] = []

    def _ok_execute_react(**kwargs: Any) -> dict[str, Any]:
        captured_histories.append(list(kwargs.get("chat_history") or []))
        return app._build_assistant_message(
            "原因を特定しました。STG_12 の離脱率上昇が主因です。",
            meta={"mode": app.MODE_REACT, "model_used": "gemini/test", "bytes_billed_total": 0},
        )

    monkeypatch.setattr(app, "_execute_react_turn", _ok_execute_react)
    ok_retry = app._run_submitted_turn(
        question_text="重要KPIの急減原因を調査して",
        raw_files=[],
        selected_provider="gemini",
        selected_mode=app.MODE_REACT,
        store=ws,
        actor_id=actor_id,
        current_session=saved_after_abort,
        history_messages=[],
        retry_existing=True,
    )
    assert ok_retry is True
    assert captured_histories == [[]]
    final_sess = fake_st.session_state["current_session"]
    assert final_sess["session_id"] == sid
    assert [m["role"] for m in final_sess["messages"]] == ["user", "assistant"]
    reloaded_after_retry = ws.load_session(actor_id, sid)
    assert reloaded_after_retry is not None
    assert [m["role"] for m in reloaded_after_retry["messages"]] == ["user", "assistant"]

    # 3. Fresh AppTest E2E: failure keeps question + shows retry button + retry succeeds cleanly
    monkeypatch.undo()
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_e2e")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_e2e")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    for mod in (pkg_react_liveops_agent, plain_react_liveops_agent):
        monkeypatch.setattr(
            mod,
            "run_react_agent",
            MagicMock(side_effect=RuntimeError("transient error")),
        )

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        at.chat_input(key="chat_input").set_value("昨日の離脱要因を確認して").run()
        assert not at.exception
        # User message persisted in session & on disk despite LLM error
        sess_msgs = at.session_state["current_session"]["messages"]
        assert [m["role"] for m in sess_msgs] == ["user"]
        assert sess_msgs[0]["content"] == "昨日の離脱要因を確認して"

        # Switch to Dashboard and back to Copilot -> question is still there + retry button shown
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        assert not at.exception
        assert len(at.chat_message) == 2
        assert "copilot_retry_btn" in {b.key for b in at.button}
        retry_btn = at.button(key="copilot_retry_btn")
        assert retry_btn.label == "直前の質問を再実行"
        assert not (_SIMPLIFIED_ONLY_CHARS & set(retry_btn.label))

        # Mock agent success and click '直前の質問を再実行'
        ok_res = {
            "answer": "離脱要因の調査を完了しました。",
            "model_used": "gemini/test",
            "fallback_triggered": False,
            "tool_trace": [],
            "bytes_billed_total": 0,
            "elapsed_seconds": 0.1,
        }
        for mod in (pkg_react_liveops_agent, plain_react_liveops_agent):
            monkeypatch.setattr(mod, "run_react_agent", lambda **kwargs: ok_res)

        at.button(key="copilot_retry_btn").click().run()
        assert not at.exception
        assert not at.error
        msgs_after_retry = at.session_state["current_session"]["messages"]
        assert [m["role"] for m in msgs_after_retry] == ["user", "assistant"]
        assert len(at.chat_message) == 2
        assert "copilot_retry_btn" not in {b.key for b in at.button}
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_ops_view_three_subtabs_stale_fallback_and_byoc_modal_dialog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 3 Ops subtabs (no BYOC), stale section fallback, and BYOC modal lifecycle."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "false")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_ops")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_ops")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    assert not hasattr(app, "OPS_SECTION_BYOC")
    expected_sections = (
        app.OPS_SECTION_FINOPS,
        app.OPS_SECTION_SECURITY,
        app.OPS_SECTION_MEMORY,
    )
    assert app.OPS_SECTIONS == expected_sections
    for label in expected_sections:
        assert not (_SIMPLIFIED_ONLY_CHARS & set(label)), f"Non-Japanese char in {label}"

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0

        # Clicking sidebar_new_game_btn on Dashboard opens modal without leaving Dashboard
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert not at.exception
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at.session_state["onboarding_dialog_open"] is True
        dialogs = at.get("dialog")
        assert len(dialogs) == 1
        assert dialogs[0].proto.dialog.is_open is True
        assert "onb_save_btn" in {b.key for b in at.button}
        assert "onb_close_dialog_btn" in {b.key for b in at.button}

        # Closing via 閉じる button resets onboarding_dialog_open and stays on Dashboard
        at.button(key="onb_close_dialog_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD

        # Switch to 運用・FinOps and verify exactly 3 sections and zero inline BYOC controls
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert not at.error

        ops_ctrl = at.segmented_control(key="ops_subtab")
        assert list(ops_ctrl.options) == [
            ":material/monitoring: コスト・稼働監視",
            ":material/verified_user: セキュリティ・指標辞書",
            ":material/psychology: 長期メモリ管理",
        ]
        assert ops_ctrl.value == app.OPS_SECTION_FINOPS
        assert at.session_state["ops_active_section"] == app.OPS_SECTION_FINOPS

        # Cycle through all 3 subtabs and verify pure-Japanese rendered text & zero BYOC widgets
        for section in (
            app.OPS_SECTION_SECURITY,
            app.OPS_SECTION_MEMORY,
            app.OPS_SECTION_FINOPS,
        ):
            at.segmented_control(key="ops_subtab").set_value(section).run()
            assert not at.exception
            assert not at.error
            assert at.session_state["ops_active_section"] == section
            btn_keys = {b.key for b in at.button}
            assert "onb_save_btn" not in btn_keys
            assert "onb_bq_test_btn" not in btn_keys
            assert "onb_display_name" not in {t.key for t in at.text_input}

            rendered_text = "\n".join(
                [el.value for el in at.main.caption]
                + [el.value for el in at.main.markdown]
                + [el.value for el in at.main.subheader]
                + [el.value for el in at.main.info]
            )
            bad_chars = _SIMPLIFIED_ONLY_CHARS & set(rendered_text)
            assert not bad_chars, f"Simplified Chinese chars {sorted(bad_chars)} in {section}"

        # Verify stale removed ops_active_section / ops_subtab falls back to OPS_SECTION_FINOPS
        at.session_state["ops_active_section"] = "ゲーム接続・管理 (BYOC)"
        at.session_state["ops_subtab"] = "ゲーム接続・管理 (BYOC)"
        at.run()
        assert not at.exception
        assert not at.error
        assert at.segmented_control(key="ops_subtab").value == app.OPS_SECTION_FINOPS
        assert at.session_state["ops_active_section"] == app.OPS_SECTION_FINOPS

        # Verify switching active game via sidebar menu closes open dialog cleanly
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        at.sidebar.get("menu_button")[0].click("aether_chronicle").run()
        assert not at.exception
        assert at.session_state["active_game_id"] == "aether_chronicle"
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_oidc_logout_clears_onboarding_dialog_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OIDC logout clears onboarding_dialog_open and closes the BYOC modal."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_logout")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_logout")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "admin@example.com",
            "name": "Ops Admin",
        }
        at.run()
        assert not at.exception

        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(at.get("dialog")) == 1

        at.sidebar.button(key="oidc_logout_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 8. Host Fallback Protection, KB-Only Mode, & High-Contrast Required Form UX
# ---------------------------------------------------------------------------


def test_host_project_fallback_guard_and_kb_only_red_team(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure non-admin OIDC KB-only dynamic tenant never touches host GCP_PROJECT_ID."""
    import background_jobs as plain_background_jobs
    import react_liveops_agent as plain_react_liveops_agent
    import text_to_sql_demo as plain_text_to_sql_demo

    monkeypatch.setenv("GCP_PROJECT_ID", "sensitive-host-project")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_kb")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_kb")

    # 1. Config-layer guard checks
    uid_user = auth.derive_principal_id("kb_user@example.com")
    kb_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="kb_only_quest",
        display_name="KB Only Quest",
        gcp_project_id="",
        owner_id=uid_user,
    )
    kb_cfg = tenant_config.build_dynamic_tenant_config(
        kb_rec,
        kb_docs=[("vip_sop.md", "KB_ONLY_SECRET_RULE: VIP SLA is 2 hours.")],
    )
    byoc_rec = tenant_registry_store.DynamicTenantRecord(
        game_id="byoc_quest",
        display_name="BYOC Quest",
        gcp_project_id="eval-dummy-project",
        owner_id=uid_user,
    )
    byoc_cfg = tenant_config.build_dynamic_tenant_config(byoc_rec)
    static_cfg = tenant_config.load_tenant_config("chrono_quest")

    assert (
        tenant_config.is_host_project_fallback_allowed(
            kb_cfg, is_admin=False, enforce_ownership=True
        )
        is False
    )
    assert (
        tenant_config.is_host_project_fallback_allowed(
            kb_cfg, is_admin=True, enforce_ownership=True
        )
        is True
    )
    assert (
        tenant_config.is_host_project_fallback_allowed(
            kb_cfg, is_admin=False, enforce_ownership=False
        )
        is True
    )
    assert (
        tenant_config.is_host_project_fallback_allowed(
            static_cfg, is_admin=False, enforce_ownership=True
        )
        is True
    )

    assert tenant_config.resolve_effective_project_id(kb_cfg, allow_host_fallback=False) == ""
    assert (
        tenant_config.resolve_effective_project_id(kb_cfg, allow_host_fallback=True)
        == "sensitive-host-project"
    )
    assert (
        tenant_config.resolve_effective_project_id(byoc_cfg, allow_host_fallback=False)
        == "eval-dummy-project"
    )
    assert tenant_config.is_kb_only_tenant(kb_cfg, is_admin=False, enforce_ownership=True) is True
    assert tenant_config.is_kb_only_tenant(kb_cfg, is_admin=True, enforce_ownership=True) is False
    assert (
        tenant_config.is_kb_only_tenant(byoc_cfg, is_admin=False, enforce_ownership=True) is False
    )

    # Seed tenant + isolated KB in local workspace
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws_kb",
        project_root=PROJECT_ROOT,
    )
    store.upsert_tenant(
        game_id="kb_only_quest",
        display_name="KB Only Quest",
        gcp_project_id="",
        principal_id=uid_user,
        enforce_ownership=True,
    )
    store.save_kb_file(
        "kb_only_quest",
        "vip_sop.md",
        "KB_ONLY_SECRET_RULE: VIP SLA is 2 hours.",
        principal_id=uid_user,
        enforce_ownership=True,
    )

    # BigQuery client / loader MUST NEVER be called in KB-only mode
    bq_fail = MagicMock(
        side_effect=AssertionError("BigQuery must NOT be invoked for KB-only non-admin tenant")
    )
    monkeypatch.setattr(dashboard_data.bigquery, "Client", bq_fail)
    monkeypatch.setattr(react_liveops_agent.bigquery, "Client", bq_fail)
    monkeypatch.setattr(plain_react_liveops_agent.bigquery, "Client", bq_fail)
    monkeypatch.setattr(app.bigquery, "Client", bq_fail)
    monkeypatch.setattr(
        dashboard_view,
        "load_dashboard_bundle_with_cache",
        MagicMock(
            side_effect=AssertionError("load_dashboard_bundle_with_cache must NOT run in KB-only")
        ),
    )
    monkeypatch.setattr(
        plain_dashboard_view,
        "load_dashboard_bundle_with_cache",
        MagicMock(
            side_effect=AssertionError("load_dashboard_bundle_with_cache must NOT run in KB-only")
        ),
    )

    # Also verify LiveOpsToolkit itself refuses BigQuery execution in KB-only mode
    kb_toolkit = react_liveops_agent.LiveOpsToolkit(
        bq_client=None,
        project_id="",
        tenant_config=kb_cfg,
        dynamic_kb_docs=kb_cfg.kb_docs_override,
        kb_only=True,
    )
    assert "Knowledge Base Only Mode" in kb_toolkit.execute_readonly_bigquery("SELECT 1")
    health_payload = json.loads(kb_toolkit.check_platform_health())
    assert health_payload["mode"] == "kb_only"
    assert health_payload["bigquery_connected"] is False
    assert "KB_ONLY_SECRET_RULE" in kb_toolkit.search_internal_knowledge("VIP SLA")

    # 2. AppTest: Dashboard + Ops + Sync ReAct Copilot + Sync Fast Mode in KB-only mode
    monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "false")
    captured_react_prompts: list[str] = []

    def _fake_kb_react_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> react_liveops_agent._ModelTurnOutput:
        del timeout_seconds, allow_tools
        captured_react_prompts.append(system_prompt)
        if step_idx == 1:
            return react_liveops_agent._ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "kb_1",
                        "name": "search_internal_knowledge",
                        "arguments": {"query": "VIP SLA"},
                    }
                ],
            )
        assert "KB_ONLY_SECRET_RULE" in str(gemini_contents)
        return react_liveops_agent._ModelTurnOutput(
            text="社内ナレッジベースに基づき、VIP SLA は 2 時間以内です（KB 専用モード）。",
            tool_calls=[],
        )

    for mod in (react_liveops_agent, plain_react_liveops_agent):
        monkeypatch.setattr(mod, "_step_gemini", _fake_kb_react_gemini)

    captured_fast_prompts: list[str] = []

    def _fake_kb_fast_llm(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
        tenant_config: tenant_config.TenantConfig | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider, timeout_seconds, tenant_config
        captured_fast_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="Fast モード（KB 専用）：VIP SLA は 2 時間以内です。",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    for mod in (text_to_sql_demo, plain_text_to_sql_demo):
        monkeypatch.setattr(mod, "call_llm_with_meta", _fake_kb_fast_llm)
        monkeypatch.setattr(
            mod,
            "generate_sql_with_meta",
            MagicMock(side_effect=AssertionError("SQL generation must NOT run in KB-only mode")),
        )

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "kb_user@example.com",
            "name": "KB User",
        }
        at.run()
        assert not at.exception
        assert not at.error
        bq_fail.assert_not_called()

        # Dashboard displays KB-only card without running BigQuery
        main_md = "\n".join(m.value for m in at.main.markdown)
        sidebar_md = "\n".join(m.value for m in at.sidebar.markdown)
        assert "BigQuery は未接続のため、KPI 集計や BigQuery スキャンは実行されません。" in main_md
        assert ":green-badge[:material/menu_book: KB 専用]" in main_md
        assert ":green-badge[:material/menu_book: KB 専用]" in sidebar_md
        assert ":blue-badge[:material/menu_book: ナレッジベース専用モード]" in main_md
        sidebar_caps = "\n".join(c.value for c in at.sidebar.caption)
        assert "sensitive-host-project" not in sidebar_caps
        assert "KB 専用" in sidebar_caps

        # Default APP_EDITION=auto places non-admin OIDC user in minimal user edition
        assert all(
            app.VIEW_OPS not in str(opt) for opt in at.segmented_control(key="active_view").options
        )
        assert "execution_mode_control" not in {s.key for s in at.sidebar.segmented_control}

        # Switch to developer edition solely to verify Ops security table & Fast Mode KB-only path
        monkeypatch.setenv("APP_EDITION", "developer")
        at.run()
        assert not at.exception

        # Ops -> Security view never exposes host project
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        at.segmented_control(key="ops_subtab").set_value(app.OPS_SECTION_SECURITY).run()
        assert not at.exception
        sec_table_text = "\n".join(str(tbl.value) for tbl in at.table)
        assert "sensitive-host-project" not in sec_table_text
        assert "ナレッジベース専用モード" in sec_table_text

        # Copilot ReAct mode works in KB-only mode without GCP_PROJECT_ID errors or BQ calls
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        assert not at.exception
        at.chat_input(key="chat_input").set_value("VIP の対応 SLA を教えて").run()
        assert not at.exception
        assert not at.error
        bq_fail.assert_not_called()
        assert captured_react_prompts
        assert all("sensitive-host-project" not in p for p in captured_react_prompts)
        assert any("ナレッジベース専用モード" in p for p in captured_react_prompts)
        assert any("VIP SLA は 2 時間以内" in md.value for md in at.chat_message[-1].markdown)

        # Copilot Fast mode works in KB-only mode without SQL or BQ calls
        at.sidebar.segmented_control(key="execution_mode_control").set_value(app.MODE_FAST).run()
        at.chat_input(key="chat_input").set_value("Fast モードでも VIP SLA を教えて").run()
        assert not at.exception
        assert not at.error
        bq_fail.assert_not_called()
        assert len(captured_fast_prompts) == 1
        assert "KB_ONLY_SECRET_RULE" in captured_fast_prompts[0]
        assert "sensitive-host-project" not in captured_fast_prompts[0]
        assert any("Fast モード（KB 専用）" in md.value for md in at.chat_message[-1].markdown)

        # 3. Background Copilot turn in KB-only mode never invokes get_bq_client or host project
        monkeypatch.setenv("ENABLE_BACKGROUND_COPILOT", "true")
        plain_background_jobs.reset_copilot_job_manager(wait=True)
        get_bq_fail = MagicMock(side_effect=AssertionError("get_bq_client must NOT run in KB-only"))
        monkeypatch.setattr(app, "get_bq_client", get_bq_fail)
        monkeypatch.setattr(
            app,
            "st",
            SimpleNamespace(
                session_state={},
                error=lambda msg: (_ for _ in ()).throw(AssertionError(f"Unexpected error: {msg}")),
                warning=lambda msg: (_ for _ in ()).throw(
                    AssertionError(f"Unexpected warning: {msg}")
                ),
            ),
        )
        ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws_kb_bg")
        sess = ws.save_session(uid_user, app._create_empty_session(uid_user))
        ok_bg = app._submit_background_turn(
            question_text="バックグラウンド KB 質問",
            raw_files=[],
            selected_provider="gemini",
            selected_mode=app.MODE_FAST,
            store=ws,
            actor_id=uid_user,
            current_session=sess,
            history_messages=[],
            game_id="kb_only_quest",
            tenant_config=kb_cfg,
            allowed_game_ids={"kb_only_quest"},
            enforce_ownership=True,
            allow_host_fallback=False,
            is_kb_only=True,
        )
        assert ok_bg is True
        mgr = plain_background_jobs.get_copilot_job_manager()
        jobs = mgr.list_jobs_for_actor(actor_id=uid_user, game_id="kb_only_quest")
        assert len(jobs) == 1
        done = mgr.wait_for_job(jobs[0].job_id, actor_id=uid_user, timeout=5.0)
        assert done is not None
        assert done.status == "completed"
        assert done.assistant_msg is not None
        assert done.assistant_msg["meta"]["kb_only"] is True
        assert done.assistant_msg["meta"]["bytes_billed_total"] == 0
        get_bq_fail.assert_not_called()
        bq_fail.assert_not_called()
    finally:
        plain_background_jobs.reset_copilot_job_manager(wait=True)
        st.cache_data.clear()
        st.cache_resource.clear()


def test_non_admin_oidc_bq_required_interception_kb_only_save_and_edit_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-admin OIDC: BQ mode requires project_id; KB-only mode saves '' and auto-restores."""
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "sensitive-host-project")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_onb")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_onb")

    bq_spy = MagicMock(side_effect=AssertionError("BigQuery must NOT run for empty project ID"))
    monkeypatch.setattr(dashboard_data.bigquery, "Client", bq_spy)
    monkeypatch.setattr(tenant_registry_store.bigquery, "Client", bq_spy)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "creator@example.com",
            "name": "Game Creator",
        }
        at.run()
        assert not at.exception
        assert not at.error

        # Default mode is BigQuery connection mode (required for non-admin)
        mode_ctrl = at.segmented_control(key="onb_connection_mode")
        assert mode_ctrl.value == onboarding_view.CONNECTION_MODE_BQ

        # Inline red reminders appear immediately for empty required fields & static game_id clash
        at.text_input(key="onb_display_name").set_value("My KB Game").run()
        at.text_input(key="onb_game_id").set_value("chrono_quest").run()
        inline_md = "\n".join(m.value for m in at.main.markdown)
        assert "組み込みテナント名とは別の識別子を指定してください" in inline_md
        assert "必須項目です：GCP Project ID を入力してください" in inline_md
        assert len(at.warning) >= 1

        # Fix game_id, keep BQ mode with empty gcp_project_id -> BQ test & Save MUST be blocked
        at.text_input(key="onb_game_id").set_value("my_kb_game").run()
        at.button(key="onb_bq_test_btn").click().run()
        assert not at.exception
        bq_spy.assert_not_called()
        assert any("フォールバックが禁止されています" in e.value for e in at.error)

        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        assert len(at.error) >= 1
        cfg_file = tmp_path / "ws_onb" / "tenants" / "my_kb_game" / "config.json"
        assert not cfg_file.exists()

        # Switch to KB-only mode -> GCP input hidden, green ready notice shown, save succeeds
        at.segmented_control(key="onb_connection_mode").set_value(
            onboarding_view.CONNECTION_MODE_KB_ONLY
        ).run()
        assert not at.exception
        assert "onb_gcp_project_id" not in {t.key for t in at.text_input}
        assert "onb_bq_test_btn" not in {b.key for b in at.button}
        info_texts = "\n".join(i.value for i in at.info)
        assert (
            "BigQuery への接続・クエリ実行は一切行わず、"
            "ステップ 3 のナレッジベースのみを使用します。" in info_texts
        )
        all_md = "\n".join(m.value for m in at.main.markdown)
        assert (
            ":green[:material/check_circle: 必須項目はすべて入力済みです。保存できます。]" in all_md
        )

        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        assert not at.error
        assert cfg_file.is_file()
        saved_payload = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert saved_payload["gcp_project_id"] == ""
        assert saved_payload["owner_id"] == auth.derive_principal_id("creator@example.com")

        # Open modal and click Edit on existing KB-only tenant -> auto-restores KB-only mode
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        at.button(key="onb_edit_my_kb_game").click().run()
        assert not at.exception
        assert (
            at.segmented_control(key="onb_connection_mode").value
            == onboarding_view.CONNECTION_MODE_KB_ONLY
        )
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_onboarding_high_contrast_red_required_markers_and_pure_japanese(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify high-contrast step badges, :red[*] labels, inline hints, and pure Japanese."""
    for rel_path in (
        "ai_demo/onboarding_view.py",
        "ai_demo/dashboard_view.py",
        "ai_demo/app.py",
        "ai_demo/tenant_config.py",
        "ai_demo/react_liveops_agent.py",
        "ai_demo/text_to_sql_demo.py",
    ):
        src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"use_container_width found in {rel_path}"
        assert "unsafe_allow_html" not in src, f"unsafe_allow_html found in {rel_path}"

    for rel_path in (
        "ai_demo/onboarding_view.py",
        "ai_demo/dashboard_view.py",
        "ai_demo/app.py",
        "ai_demo/tenant_config.py",
        "ai_demo/auth.py",
        "ai_demo/tenant_registry_store.py",
    ):
        src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        bad_chars = _SIMPLIFIED_ONLY_CHARS.intersection(src)
        assert not bad_chars, f"Simplified Chinese chars {sorted(bad_chars)} in {rel_path}"

    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_ui")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws_ui")

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at.user = {
            "is_logged_in": True,
            "email": "ui_user@example.com",
            "name": "UI User",
        }
        at.run()
        assert not at.exception

        # 1. Top required-field banner
        info_blob = "\n".join(i.value for i in at.info)
        assert "赤い :red[*] マークは必須入力項目です。" in info_blob

        # 2. High-contrast step badges (rendered via st.badge -> markdown syntax)
        md_empty = "\n".join(m.value for m in at.main.markdown)
        assert ":blue-badge[:material/tune: STEP 1 / 3 · 基本設定]" in md_empty
        assert ":orange-badge[:material/database: STEP 2 / 3 · データ接続]" in md_empty
        assert ":green-badge[:material/menu_book: STEP 3 / 3 · ナレッジベース]" in md_empty
        assert ":red-badge[:material/verified_user: BigQuery 接続（必須）]" in md_empty

        # 3. Required labels with :red[*]
        text_labels = {t.key: t.label for t in at.text_input}
        assert text_labels["onb_display_name"] == "ゲーム表示名 :red[*]"
        assert text_labels["onb_game_id"] == "ゲーム識別子 (game_id) :red[*]"
        assert text_labels["onb_gcp_project_id"] == "GCP Project ID :red[* 必須]"

        select_labels = {s.key: s.label for s in at.selectbox}
        assert select_labels["onb_base_currency"] == "基準通貨 :red[*]"
        assert select_labels["onb_timezone"] == "タイムゾーン :red[*]"

        # 4. Immediate inline red reminders on empty required inputs + invalid formats
        assert ":red[:material/error: 必須項目です：ゲーム表示名を入力してください。]" in md_empty
        assert (
            ":red[:material/error: 必須項目です：半角英小文字・数字・"
            "アンダースコア（2〜32文字）で入力してください。]" in md_empty
        )
        assert ":red[:material/error: 必須項目です：GCP Project ID を入力してください" in md_empty
        assert "**入力チェック状況**" in md_empty
        assert len(at.warning) >= 1

        at.text_input(key="onb_gcp_project_id").set_value("Invalid_Proj!").run()
        md_invalid_proj = "\n".join(m.value for m in at.main.markdown)
        assert (
            ":red[:material/error: 形式エラー：6〜30文字の小文字英数字と"
            "ハイフンのみ指定できます" in md_invalid_proj
        )

        # 5. Complete all required fields -> green completion message
        at.text_input(key="onb_display_name").set_value("Prism Saga").run()
        at.text_input(key="onb_game_id").set_value("prism_saga").run()
        at.text_input(key="onb_gcp_project_id").set_value("eval-dummy-project").run()
        md_valid = "\n".join(m.value for m in at.main.markdown)
        assert (
            ":green[:material/check_circle: 必須項目はすべて入力済みです。保存できます。]"
            in md_valid
        )
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()
