"""Unit, RBAC red-team, bare-import, pure-Japanese AST, and AppTest E2E tests for UI RBAC."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import memory_store as plain_memory_store  # noqa: E402

import ai_demo.access_control_store as access_control_store  # noqa: E402
import ai_demo.access_control_view as access_control_view  # noqa: E402
import ai_demo.app as app  # noqa: E402
import ai_demo.auth as auth  # noqa: E402
import ai_demo.dashboard_data as dashboard_data  # noqa: E402
import ai_demo.memory_store as memory_store  # noqa: E402
import ai_demo.tenant_config as tenant_config  # noqa: E402
import ai_demo.tenant_registry_store as tenant_registry_store  # noqa: E402

_SIMPLIFIED_ONLY_CHARS = set(
    "据连游戏删编创读选输详态权领变对错题该实业计统汇价费资键"
    "码级类组构设启继换转复审签绝许仅从发线图库传载请话语说认证测验"
    "这们为历记显获暂关卡币营长氪劝个东丝严两丧丰临举义乌乐习书买乱争于亏云亚产亲"
)


class _FakeBlob:
    def __init__(self, store_map: dict[str, str], name: str) -> None:
        self._store_map = store_map
        self.name = name

    def exists(self) -> bool:
        return self.name in self._store_map

    def download_as_text(self, encoding: str = "utf-8") -> str:
        return self._store_map[self.name]

    def upload_from_string(self, data: str, content_type: str | None = None) -> None:
        del content_type
        self._store_map[self.name] = str(data)


class _FakeBucket:
    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    def blob(self, name: str) -> _FakeBlob:
        return _FakeBlob(self.objects, name)


class _FakeStorageClient:
    def __init__(self) -> None:
        self.buckets: dict[str, _FakeBucket] = {}

    def bucket(self, name: str) -> _FakeBucket:
        return self.buckets.setdefault(name, _FakeBucket())


def _write_two_static_games(root: Path) -> None:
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
                "  - game_id: aether_chronicle",
                '    display_name: "Aether Chronicle"',
                "    region: asia-northeast1",
                "    enabled: true",
                "    github_environment: aether_chronicle",
            ]
        ),
        encoding="utf-8",
    )
    for gid, name in (
        ("chrono_quest", "Chrono Quest"),
        ("aether_chronicle", "Aether Chronicle"),
    ):
        gdir = games_dir / gid
        kb = gdir / "knowledge_base"
        kb.mkdir(parents=True, exist_ok=True)
        (gdir / "config.yaml").write_text(
            "\n".join(
                [
                    f"game_id: {gid}",
                    f'display_name: "{name}"',
                    "base_currency: JPY",
                    "timezone: Asia/Tokyo",
                    "focus_stages:",
                    "  - STG_01",
                    "knowledge_base_dir: knowledge_base",
                ]
            ),
            encoding="utf-8",
        )
        (kb / "game_ops_benchmarks.md").write_text(f"# {name}\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Auth ROOT_ADMIN_EMAILS Fallback, is_root, and apply_dynamic_admins Tests
# ---------------------------------------------------------------------------


def test_root_admin_fallback_env_union_and_apply_dynamic_admins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ROOT_ADMIN_EMAILS falls back to ADMIN_EMAILS; dynamic admins never gain is_root."""
    monkeypatch.delenv("ROOT_ADMIN_EMAILS", raising=False)
    monkeypatch.setenv("ADMIN_EMAILS", "legacy_root@example.com")

    assert auth.get_root_admin_emails() == frozenset({"legacy_root@example.com"})
    assert auth.get_admin_emails() == frozenset({"legacy_root@example.com"})
    assert auth.is_admin_email("legacy_root@example.com") is True

    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(
            user={"is_logged_in": True, "email": "legacy_root@example.com", "name": "Legacy Root"}
        ),
    )
    p_legacy = auth.resolve_oidc_principal()
    assert p_legacy is not None
    assert p_legacy.is_root is True
    assert p_legacy.is_admin is True

    # Blank ROOT_ADMIN_EMAILS also falls back to ADMIN_EMAILS
    monkeypatch.setenv("ROOT_ADMIN_EMAILS", "   ")
    assert auth.get_root_admin_emails() == frozenset({"legacy_root@example.com"})

    # Explicit ROOT_ADMIN_EMAILS separates root admins from env-only admins
    monkeypatch.setenv("ROOT_ADMIN_EMAILS", "Root@Example.com, bad-email")
    monkeypatch.setenv("ADMIN_EMAILS", "env_admin@example.com")
    assert auth.get_root_admin_emails() == frozenset({"root@example.com"})
    assert auth.get_admin_emails() == frozenset({"env_admin@example.com"})
    assert auth.is_admin_email("root@example.com") is True
    assert auth.is_admin_email("env_admin@example.com") is True
    assert auth.is_admin_email("ordinary@example.com") is False

    # Root user gets is_root=True, is_admin=True
    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(user={"is_logged_in": True, "email": "root@example.com", "name": "Root"}),
    )
    p_root = auth.resolve_oidc_principal()
    assert p_root is not None and p_root.is_root is True and p_root.is_admin is True

    # Env admin gets is_root=False, is_admin=True
    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(
            user={"is_logged_in": True, "email": "env_admin@example.com", "name": "Env Admin"}
        ),
    )
    p_env_admin = auth.resolve_oidc_principal()
    assert p_env_admin is not None and p_env_admin.is_root is False and p_env_admin.is_admin is True

    # Ordinary user promoted via extra_admin_ids / apply_dynamic_admins gets is_admin=True, NOT root
    dyn_uid = auth.derive_principal_id("dyn_admin@example.com")
    monkeypatch.setattr(
        auth,
        "st",
        SimpleNamespace(
            user={"is_logged_in": True, "email": "dyn_admin@example.com", "name": "Dyn Admin"}
        ),
    )
    p_dyn_via_resolve = auth.resolve_oidc_principal(extra_admin_ids={dyn_uid})
    assert p_dyn_via_resolve is not None
    assert p_dyn_via_resolve.is_admin is True
    assert p_dyn_via_resolve.is_root is False

    p_plain = auth.resolve_oidc_principal()
    assert p_plain is not None and p_plain.is_admin is False and p_plain.is_root is False
    p_promoted = auth.apply_dynamic_admins(p_plain, {dyn_uid})
    assert p_promoted is not None
    assert p_promoted.is_admin is True
    assert p_promoted.is_root is False
    assert auth.apply_dynamic_admins(None, {dyn_uid}) is None
    assert auth.apply_dynamic_admins(p_root, set()) is p_root


# ---------------------------------------------------------------------------
# 2. AccessControlStore Persistence, Zero Plaintext PII, & Defense-in-Depth
# ---------------------------------------------------------------------------


def test_access_control_store_zero_plaintext_pii_rbac_and_gcs(tmp_path: Path) -> None:
    """Verify RBAC enforcement, masked-only storage, limits, corruption fail-closed, and GCS."""
    root_uid = auth.derive_principal_id("root@example.com")
    admin_uid = auth.derive_principal_id("admin@example.com")
    member_uid = auth.derive_principal_id("member@example.com")
    other_uid = auth.derive_principal_id("other@example.com")

    store = access_control_store.AccessControlStore(local_dir=tmp_path / "ws")

    # 1. Privilege escalation defense: non-root CANNOT add/remove dynamic admins
    with pytest.raises(PermissionError):
        store.add_dynamic_admin(
            other_uid,
            masked_email="o***@example.com",
            actor_id=admin_uid,
            actor_is_root=False,
        )
    with pytest.raises(PermissionError):
        store.add_dynamic_admin(
            other_uid,
            masked_email="o***@example.com",
            actor_id=member_uid,
            actor_is_root=False,
        )

    # 2. Root adds dynamic admin (even passing plaintext email gets force-masked before disk write)
    created = store.add_dynamic_admin(
        admin_uid,
        masked_email="Admin@Example.com",
        actor_id=root_uid,
        actor_is_root=True,
    )
    assert created["masked_email"] == "a***@example.com"
    assert store.list_admin_ids() == frozenset({admin_uid})

    # Duplicate rejected
    with pytest.raises(ValueError):
        store.add_dynamic_admin(
            admin_uid,
            masked_email="a***@example.com",
            actor_id=root_uid,
            actor_is_root=True,
        )

    # Non-root cannot remove dynamic admin; root cannot remove protected env root admin
    with pytest.raises(PermissionError):
        store.remove_dynamic_admin(
            admin_uid,
            actor_id=admin_uid,
            actor_is_root=False,
        )
    with pytest.raises(PermissionError):
        store.remove_dynamic_admin(
            root_uid,
            actor_id=root_uid,
            actor_is_root=True,
            protected_root_ids={root_uid},
        )

    # Non-admin cannot add/remove static tenant members
    with pytest.raises(PermissionError):
        store.add_static_tenant_member(
            "chrono_quest",
            member_uid,
            masked_email="m***@example.com",
            actor_id=other_uid,
            actor_is_admin=False,
        )
    with pytest.raises(PermissionError):
        store.remove_static_tenant_member(
            "chrono_quest",
            member_uid,
            actor_id=other_uid,
            actor_is_admin=False,
        )

    # Admin adds static member (plaintext email sanitized) and records display hint
    store.add_static_tenant_member(
        "chrono_quest",
        member_uid,
        masked_email="member@example.com",
        actor_id=admin_uid,
        actor_is_admin=True,
    )
    store.record_display_hint(other_uid, "other@example.com")

    # Verify raw JSON on disk contains ZERO plaintext emails
    rbac_file = tmp_path / "ws" / "access_control" / "rbac.json"
    assert rbac_file.is_file()
    raw_text = rbac_file.read_text(encoding="utf-8")
    for leaked in ("root@example.com", "admin@example.com", "member@example.com", "other@example"):
        assert leaked not in raw_text.lower()
    assert "a***@example.com" in raw_text
    assert "m***@example.com" in raw_text
    assert "o***@example.com" in raw_text
    assert store.get_static_member_map() == {"chrono_quest": (member_uid,)}
    assert store.get_display_hints()[other_uid] == "o***@example.com"

    # Malformed input rejected
    with pytest.raises(ValueError):
        store.add_static_tenant_member(
            "../evil",
            member_uid,
            masked_email="m***@example.com",
            actor_id=admin_uid,
            actor_is_admin=True,
        )
    with pytest.raises(ValueError):
        store.add_static_tenant_member(
            "chrono_quest",
            "member@example.com",
            masked_email="m***@example.com",
            actor_id=admin_uid,
            actor_is_admin=True,
        )

    # Remove static member & dynamic admin
    assert (
        store.remove_static_tenant_member(
            "chrono_quest", member_uid, actor_id=admin_uid, actor_is_admin=True
        )
        is True
    )
    assert store.get_static_member_map() == {}
    assert store.remove_dynamic_admin(admin_uid, actor_id=root_uid, actor_is_root=True) is True
    assert store.list_admin_ids() == frozenset()

    # Corrupted JSON fails closed
    rbac_file.write_text("{corrupted-json", encoding="utf-8")
    assert store.list_admin_ids() == frozenset()
    assert store.get_static_member_map() == {}

    # Sanitize helper strips embedded emails / arbitrary strings
    assert access_control_store.sanitize_masked_email("note alice@example.com") == "***"
    assert access_control_store.sanitize_masked_email("m***@example.com") == "m***@example.com"
    assert access_control_store.sanitize_masked_email("Alice@Example.com") == "a***@example.com"

    # GCS backend persistence check
    fake_storage = _FakeStorageClient()
    gcs_ws = memory_store.WorkspaceStore(
        bucket_name="mock-rbac-bucket", storage_client=fake_storage
    )
    gcs_store = access_control_store.AccessControlStore(workspace_store=gcs_ws)
    assert gcs_store.backend_name == "gcs"
    gcs_store.add_dynamic_admin(
        admin_uid,
        masked_email="admin@example.com",
        actor_id=root_uid,
        actor_is_root=True,
    )
    raw_gcs = fake_storage.buckets["mock-rbac-bucket"].objects[access_control_store.RBAC_RELPATH]
    assert "admin@example.com" not in raw_gcs.lower()
    assert gcs_store.list_admin_ids() == frozenset({admin_uid})


def test_access_control_store_limits_enforced(tmp_path: Path) -> None:
    """MAX_DYNAMIC_ADMINS and MAX_STATIC_MEMBERS_PER_TENANT caps are enforced."""
    root_uid = auth.derive_principal_id("root@example.com")
    store = access_control_store.AccessControlStore(local_dir=tmp_path / "ws")

    for idx in range(access_control_store.MAX_DYNAMIC_ADMINS):
        store.add_dynamic_admin(
            f"uid_{idx:016x}",
            masked_email=f"u***@example{idx}.com",
            actor_id=root_uid,
            actor_is_root=True,
        )
    with pytest.raises(ValueError):
        store.add_dynamic_admin(
            f"uid_{999:016x}",
            masked_email="x***@example.com",
            actor_id=root_uid,
            actor_is_root=True,
        )

    for idx in range(access_control_store.MAX_STATIC_MEMBERS_PER_TENANT):
        store.add_static_tenant_member(
            "chrono_quest",
            f"uid_{idx:016x}",
            masked_email=f"m***@example{idx}.com",
            actor_id=root_uid,
            actor_is_admin=True,
        )
    with pytest.raises(ValueError):
        store.add_static_tenant_member(
            "chrono_quest",
            f"uid_{999:016x}",
            masked_email="z***@example.com",
            actor_id=root_uid,
            actor_is_admin=True,
        )


# ---------------------------------------------------------------------------
# 3. Per-Game Static Member Map Isolation in tenant_config
# ---------------------------------------------------------------------------


def test_static_member_map_grants_only_authorized_builtin_game(tmp_path: Path) -> None:
    """Member granted chrono_quest can access chrono_quest ONLY, denied on aether_chronicle."""
    _write_two_static_games(tmp_path)
    uid_m = auth.derive_principal_id("member@example.com")
    static_map = {"chrono_quest": (uid_m,)}

    avail = tenant_config.list_available_tenants(
        project_root=tmp_path,
        principal_id=uid_m,
        is_admin=False,
        enforce_ownership=True,
        static_access_mode="admin_only",
        static_member_map=static_map,
    )
    assert [entry["game_id"] for entry in avail] == ["chrono_quest"]
    assert avail[0]["member_ids"] == (uid_m,)

    cfg_ok = tenant_config.load_unified_tenant_config(
        "chrono_quest",
        project_root=tmp_path,
        principal_id=uid_m,
        is_admin=False,
        enforce_ownership=True,
        static_access_mode="admin_only",
        static_member_map=static_map,
    )
    assert cfg_ok.game_id == "chrono_quest"

    with pytest.raises(PermissionError):
        tenant_config.load_unified_tenant_config(
            "aether_chronicle",
            project_root=tmp_path,
            principal_id=uid_m,
            is_admin=False,
            enforce_ownership=True,
            static_access_mode="admin_only",
            static_member_map=static_map,
        )


# ---------------------------------------------------------------------------
# 4. Bare Import & Pure-Japanese AST Hygiene Tests
# ---------------------------------------------------------------------------


def test_bare_imports_no_circular_and_pure_japanese_ast(tmp_path: Path) -> None:
    """Verify bare imports without repo root, lightweight modules, and zero deprecated APIs."""
    for rel_path in (
        "ai_demo/access_control_store.py",
        "ai_demo/access_control_view.py",
        "ai_demo/auth.py",
        "ai_demo/tenant_config.py",
        "ai_demo/app.py",
    ):
        src = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"use_container_width in {rel_path}"
        assert "unsafe_allow_html" not in src, f"unsafe_allow_html in {rel_path}"
        assert "Chrono Quest" not in src, f"Chrono Quest hardcoded in {rel_path}"
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                bad = set(node.value) & _SIMPLIFIED_ONLY_CHARS
                assert not bad, f"Simplified Chinese {sorted(bad)} in {rel_path}: {node.value!r}"

    # Verify strict Japanese punctuation check on access_control_view.py
    view_src = (PROJECT_ROOT / "ai_demo" / "access_control_view.py").read_text(encoding="utf-8")
    for bad_phrase in ("，", "；", "“", "”", "管理员", "成员", "权限"):
        assert bad_phrase not in view_src, f"Non-Japanese phrase {bad_phrase!r} in view"

    ai_demo_dir = str((PROJECT_ROOT / "ai_demo").resolve())
    repo_root = str(PROJECT_ROOT.resolve())
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    clean_env["GCP_PROJECT_ID"] = "ci-dummy-project"

    script = (
        "import importlib.util, sys\n"
        f"ai_demo_dir = {ai_demo_dir!r}\n"
        f"repo_root = {repo_root!r}\n"
        "sys.path[:] = [\n"
        "    ai_demo_dir,\n"
        "    *[p for p in sys.path if p not in ('', '.', repo_root, ai_demo_dir)],\n"
        "]\n"
        "assert importlib.util.find_spec('ai_demo') is None\n"
        "import access_control_store, tenant_config\n"
        "assert 'streamlit' not in sys.modules\n"
        "assert 'auth' not in sys.modules\n"
        "import access_control_view, auth, app\n"
        "assert callable(access_control_view.render_access_control_panel)\n"
        "assert callable(auth.apply_dynamic_admins)\n"
        "assert callable(app._open_access_dialog)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"Bare import failed:\n{proc.stdout}\n{proc.stderr}"


# ---------------------------------------------------------------------------
# 5. Streamlit AppTest E2E: Root Admin, Dynamic Admin, Static & BYOC Members
# ---------------------------------------------------------------------------


def test_apptest_e2e_unified_member_and_root_admin_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full E2E: root grants static+BYOC member & dynamic admin; dyn admin cannot edit admins."""
    ws_dir = tmp_path / "ws_rbac"
    monkeypatch.setenv("ENABLE_OIDC_LOGIN", "true")
    monkeypatch.setenv("APP_EDITION", "auto")
    monkeypatch.setenv("ROOT_ADMIN_EMAILS", "root@example.com")
    monkeypatch.delenv("ADMIN_EMAILS", raising=False)
    monkeypatch.setenv("STATIC_TENANT_ACCESS_MODE", "admin_only")
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", ws_dir)
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    root_uid = auth.derive_principal_id("root@example.com")
    member_uid = auth.derive_principal_id("member@example.com")
    dyn_admin_uid = auth.derive_principal_id("dyn_admin@example.com")

    reg_store = tenant_registry_store.TenantRegistryStore(
        local_dir=ws_dir,
        project_root=PROJECT_ROOT,
    )
    reg_store.upsert_tenant(
        game_id="star_saga",
        display_name="Star Saga",
        gcp_project_id="eval-dummy-project",
        owner_id=root_uid,
    )

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        # 1. Root admin logs in -> sees ルート管理者 badge & メンバー・権限管理 button
        at_root = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_root.user = {"is_logged_in": True, "email": "root@example.com", "name": "Root Boss"}
        at_root.run()
        assert not at_root.exception
        assert not at_root.error
        assert "ルート管理者" in "\n".join(m.value for m in at_root.sidebar.markdown)
        assert "sidebar_access_mgmt_btn" in {b.key for b in at_root.sidebar.button}

        # Open dialog & confirm mutual exclusion with onboarding dialog
        at_root.sidebar.button(key="sidebar_access_mgmt_btn").click().run()
        assert not at_root.exception
        assert at_root.session_state["access_dialog_open"] is True
        assert at_root.session_state["onboarding_dialog_open"] is False
        assert len(at_root.get("dialog")) == 1

        # Add member@example.com to built-in chrono_quest (instant save)
        at_root.selectbox(key="access_target_game_id").set_value("chrono_quest").run()
        at_root.text_input(key="access_new_member_email").set_value("member@example.com").run()
        at_root.button(key="access_add_member_btn").click().run()
        assert not at_root.exception
        assert not at_root.error
        assert f"access_rm_member_chrono_quest_{member_uid}" in {b.key for b in at_root.button}

        # Add member@example.com to dynamic BYOC star_saga (instant save)
        at_root.selectbox(key="access_target_game_id").set_value("star_saga").run()
        at_root.text_input(key="access_new_member_email").set_value("member@example.com").run()
        at_root.button(key="access_add_member_btn").click().run()
        assert not at_root.exception
        assert not at_root.error
        assert f"access_rm_member_star_saga_{member_uid}" in {b.key for b in at_root.button}

        # Root promotes dyn_admin@example.com as dynamic administrator
        at_root.text_input(key="access_new_admin_email").set_value("dyn_admin@example.com").run()
        at_root.button(key="access_add_admin_btn").click().run()
        assert not at_root.exception
        assert not at_root.error
        assert f"access_rm_admin_{dyn_admin_uid}" in {b.key for b in at_root.button}

        # Verify ZERO plaintext emails persisted in rbac.json or star_saga/config.json
        rbac_raw = (ws_dir / "access_control" / "rbac.json").read_text(encoding="utf-8").lower()
        dyn_raw = (ws_dir / "tenants" / "star_saga" / "config.json").read_text(encoding="utf-8")
        for leaked in ("root@example.com", "member@example.com", "dyn_admin@example.com"):
            assert leaked not in rbac_raw
            assert leaked not in dyn_raw.lower()
        assert json.loads(dyn_raw)["member_ids"] == [member_uid]

        # Logout clears access_dialog_open cleanly
        at_root.sidebar.button(key="oidc_logout_btn").click().run()
        assert not at_root.exception
        assert at_root.session_state["access_dialog_open"] is False
        assert len(at_root.get("dialog")) == 0

        # 2. Dynamic admin logs in -> gets 管理者 (NOT ルート管理者), sees member mgmt,
        #    cannot add/remove admins
        at_dyn = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_dyn.user = {
            "is_logged_in": True,
            "email": "dyn_admin@example.com",
            "name": "Dynamic Admin",
        }
        at_dyn.run()
        assert not at_dyn.exception
        assert not at_dyn.error
        sidebar_md_dyn = "\n".join(m.value for m in at_dyn.sidebar.markdown)
        assert "ルート管理者" not in sidebar_md_dyn
        assert "管理者" in sidebar_md_dyn
        assert "sidebar_access_mgmt_btn" in {b.key for b in at_dyn.sidebar.button}

        # Dynamic admin opens modal -> sees read-only admin list & info banner, no admin buttons
        at_dyn.sidebar.button(key="sidebar_access_mgmt_btn").click().run()
        assert not at_dyn.exception
        assert "access_add_member_btn" in {b.key for b in at_dyn.button}
        assert "access_add_admin_btn" not in {b.key for b in at_dyn.button}
        assert f"access_rm_admin_{dyn_admin_uid}" not in {b.key for b in at_dyn.button}
        assert "access_new_admin_email" not in {t.key for t in at_dyn.text_input}
        assert any(
            "管理者の追加・解除はルート管理者のみ実行できます。" in i.value for i in at_dyn.info
        )

        # Verify pure Japanese rendered dialog text & Ops view still has strictly 3 sections
        dialog_text = "\n".join(
            [m.value for m in at_dyn.main.markdown]
            + [i.value for i in at_dyn.info]
            + [b.label for b in at_dyn.button]
        )
        assert not (set(dialog_text) & _SIMPLIFIED_ONLY_CHARS)
        assert len(app.OPS_SECTIONS) == 3

        # 3. Ordinary member logs in -> sees ONLY chrono_quest + star_saga (NOT aether_chronicle),
        #    and NO メンバー・権限管理 button
        at_member = AppTest.from_file(str(Path(app.__file__)), default_timeout=15)
        at_member.user = {"is_logged_in": True, "email": "member@example.com", "name": "Member"}
        at_member.run()
        assert not at_member.exception
        assert not at_member.error
        assert "sidebar_access_mgmt_btn" not in {b.key for b in at_member.sidebar.button}
        menu_opts = list(at_member.sidebar.get("menu_button")[0].proto.options)
        assert len(menu_opts) == 2
        menu_joined = " ".join(str(o) for o in menu_opts)
        assert "Aether Chronicle" not in menu_joined
        assert "Chrono Quest" in menu_joined
        assert "Star Saga" in menu_joined
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_access_control_view_blocks_non_admin_direct_call(tmp_path: Path) -> None:
    """Calling render_access_control_panel directly with non-admin principal shows error only."""
    errors: list[str] = []
    monkeypatch_st = SimpleNamespace(
        error=lambda msg, **kwargs: errors.append(str(msg)),
        session_state={},
    )
    orig_st = access_control_view.st
    access_control_view.st = monkeypatch_st  # type: ignore[assignment]
    try:
        access_control_view.render_access_control_panel(
            access_store=access_control_store.AccessControlStore(local_dir=tmp_path / "ws"),
            registry_store=tenant_registry_store.TenantRegistryStore(
                local_dir=tmp_path / "ws",
                project_root=PROJECT_ROOT,
            ),
            principal=auth.Principal(
                principal_id=auth.derive_principal_id("member@example.com"),
                masked_email="m***@example.com",
                display_name="Member",
                is_admin=False,
                auth_source="oidc",
                is_root=False,
            ),
        )
    finally:
        access_control_view.st = orig_st

    assert len(errors) == 1
    assert "管理者のみ" in errors[0]
