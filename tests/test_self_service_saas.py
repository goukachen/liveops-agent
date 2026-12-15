"""Comprehensive unit, security, isolation, and AppTest E2E tests for self-service BYOC SaaS."""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import streamlit as st
from google.api_core.exceptions import Forbidden, NotFound
from google.auth.exceptions import DefaultCredentialsError
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import dashboard_view as plain_dashboard_view  # noqa: E402
import memory_store as plain_memory_store  # noqa: E402
import onboarding_view as plain_onboarding_view  # noqa: E402
import react_liveops_agent as plain_react_liveops_agent  # noqa: E402
import text_to_sql_demo as plain_text_to_sql_demo  # noqa: E402

import ai_demo.app as app  # noqa: E402
import ai_demo.dashboard_data as dashboard_data  # noqa: E402
import ai_demo.dashboard_view as dashboard_view  # noqa: E402
import ai_demo.memory_store as memory_store  # noqa: E402
import ai_demo.observability as observability  # noqa: E402
import ai_demo.onboarding_view as onboarding_view  # noqa: E402
import ai_demo.react_liveops_agent as react_liveops_agent  # noqa: E402
import ai_demo.tenant_config as tenant_config  # noqa: E402
import ai_demo.tenant_registry_store as tenant_registry_store  # noqa: E402
import ai_demo.text_to_sql_demo as text_to_sql_demo  # noqa: E402


class _FakeBlob:
    """Minimal in-memory GCS Blob mock for TenantRegistryStore tests."""

    def __init__(self, store_map: dict[str, str], name: str) -> None:
        self._store_map = store_map
        self.name = name
        self.size = len(store_map.get(name, "").encode("utf-8"))

    def exists(self) -> bool:
        return self.name in self._store_map

    def download_as_text(self, encoding: str = "utf-8") -> str:
        if self.name not in self._store_map:
            raise FileNotFoundError(self.name)
        return self._store_map[self.name]

    def upload_from_string(self, data: str, content_type: str | None = None) -> None:
        self._store_map[self.name] = str(data)
        self.size = len(str(data).encode("utf-8"))

    def delete(self) -> None:
        self._store_map.pop(self.name, None)


class _FakeBucket:
    """Minimal in-memory GCS Bucket mock."""

    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    def blob(self, name: str) -> _FakeBlob:
        return _FakeBlob(self.objects, name)

    def list_blobs(self, prefix: str = "") -> list[_FakeBlob]:
        return [
            _FakeBlob(self.objects, key)
            for key in sorted(self.objects.keys())
            if key.startswith(prefix)
        ]


class _FakeStorageClient:
    """Minimal in-memory google.cloud.storage.Client mock."""

    def __init__(self) -> None:
        self.buckets: dict[str, _FakeBucket] = {}

    def bucket(self, name: str) -> _FakeBucket:
        if name not in self.buckets:
            self.buckets[name] = _FakeBucket()
        return self.buckets[name]


@dataclass
class _FakeUploadedFile:
    """Mimic Streamlit UploadedFile for _ingest_uploaded_kb_files tests."""

    name: str
    payload: bytes

    def getvalue(self) -> bytes:
        return self.payload


def _write_minimal_static_registry(root: Path, static_ids: list[str] | None = None) -> None:
    """Create a minimal games/registry.yaml and game config files inside tmp_path."""
    ids = static_ids or ["chrono_quest"]
    games_dir = root / "games"
    games_dir.mkdir(parents=True, exist_ok=True)
    lines = ["games:"]
    for gid in ids:
        lines.extend(
            [
                f"  - game_id: {gid}",
                f"    display_name: {gid.replace('_', ' ').title()}",
                "    enabled: true",
                f"    config_path: games/{gid}/config.yaml",
            ]
        )
        gdir = games_dir / gid
        kb_dir = gdir / "knowledge_base"
        kb_dir.mkdir(parents=True, exist_ok=True)
        (gdir / "config.yaml").write_text(
            "\n".join(
                [
                    f"game_id: {gid}",
                    f"display_name: {gid.replace('_', ' ').title()}",
                    "base_currency: JPY",
                    "timezone: Asia/Tokyo",
                    "focus_stages:",
                    "  - STAGE_01",
                    "knowledge_base:",
                    "  allow_external_llm_fallback: true",
                ]
            ),
            encoding="utf-8",
        )
        (kb_dir / "static_doc.md").write_text(
            f"# {gid} static secret note\nONLY_FOR_{gid.upper()}\n",
            encoding="utf-8",
        )
    (games_dir / "registry.yaml").write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. TenantRegistryStore CRUD & Backends (Local + Mock GCS + Thread Safety)
# ---------------------------------------------------------------------------


def test_registry_store_local_crud_and_atomic_persistence(tmp_path: Path) -> None:
    """Verify TenantRegistryStore creates, updates, lists, and deletes local JSON configs."""
    _write_minimal_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    assert store.backend_name == "local"
    assert store.list_tenants() == []

    created = store.upsert_tenant(
        game_id="astral_knights",
        display_name="Astral Knights",
        gcp_project_id="eval-dummy-project",
        bq_location="US",
        base_currency="USD",
        timezone="UTC",
        focus_stages=("STAGE_10", "BOSS_3", "STAGE_10"),
        alert_thresholds={"dau_drop_pct": 25.0},
        allow_external_llm_fallback=False,
    )
    assert created.game_id == "astral_knights"
    assert created.focus_stages == ("STAGE_10", "BOSS_3")
    assert created.created_at_jst
    assert created.updated_at_jst

    cfg_file = tmp_path / "ws" / "tenants" / "astral_knights" / "config.json"
    assert cfg_file.is_file()
    raw_json = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert raw_json["gcp_project_id"] == "eval-dummy-project"
    assert raw_json["allow_external_llm_fallback"] is False

    updated = store.upsert_tenant(
        game_id="astral_knights",
        display_name="Astral Knights DX",
        gcp_project_id="",
        base_currency="EUR",
    )
    assert updated.created_at_jst == created.created_at_jst
    assert updated.display_name == "Astral Knights DX"
    assert updated.base_currency == "EUR"
    assert updated.gcp_project_id == ""

    tenants = store.list_tenants()
    assert [t.game_id for t in tenants] == ["astral_knights"]

    assert store.delete_tenant("astral_knights") is True
    assert store.delete_tenant("astral_knights") is False
    assert store.get_tenant("astral_knights") is None
    assert not (tmp_path / "ws" / "tenants" / "astral_knights").exists()


def test_registry_store_mock_gcs_backend_and_kb_crud(tmp_path: Path) -> None:
    """Verify TenantRegistryStore stores configs and KB files under tenants/<id>/ in GCS."""
    _write_minimal_static_registry(tmp_path)
    fake_storage = _FakeStorageClient()
    ws = memory_store.WorkspaceStore(
        bucket_name="mock-saas-workspace",
        storage_client=fake_storage,
    )
    store = tenant_registry_store.TenantRegistryStore(
        workspace_store=ws,
        project_root=tmp_path,
    )
    assert store.backend_name == "gcs"

    store.upsert_tenant(
        game_id="sky_chronicle",
        display_name="Sky Chronicle",
        gcp_project_id="ci-dummy-project",
        base_currency="GBP",
    )
    bucket_objs = fake_storage.buckets["mock-saas-workspace"].objects
    assert "tenants/sky_chronicle/config.json" in bucket_objs

    saved_kb = store.save_kb_file(
        "sky_chronicle",
        "boss_faq.md",
        "Contact vip@example.com or 090-1234-5678 for RAID_X.",
    )
    assert saved_kb["pii_masked_count"] == 2
    assert "tenants/sky_chronicle/knowledge_base/boss_faq.md" in bucket_objs
    assert "vip@example.com" not in bucket_objs["tenants/sky_chronicle/knowledge_base/boss_faq.md"]

    files = store.list_kb_files("sky_chronicle")
    assert [f["filename"] for f in files] == ["boss_faq.md"]
    docs = store.read_all_kb_docs("sky_chronicle")
    assert len(docs) == 1
    assert "[MASKED_EMAIL]" in docs[0]["content"]
    assert "[MASKED_PHONE]" in docs[0]["content"]

    assert store.delete_tenant("sky_chronicle") is True
    assert "tenants/sky_chronicle/config.json" not in bucket_objs
    assert "tenants/sky_chronicle/knowledge_base/boss_faq.md" not in bucket_objs


def test_registry_store_thread_safety(tmp_path: Path) -> None:
    """Concurrent upserts across threads must produce valid readable JSON configs."""
    _write_minimal_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )

    def _worker(idx: int) -> str:
        gid = f"game_unit_{idx}"
        store.upsert_tenant(
            game_id=gid,
            display_name=f"Game Unit {idx}",
            base_currency="JPY",
        )
        store.save_kb_file(gid, "notes.md", f"Note for {gid}")
        return gid

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(12)))

    assert len(results) == 12
    assert len(store.list_tenants()) == 12
    for idx in range(12):
        docs = store.read_all_kb_docs(f"game_unit_{idx}")
        assert len(docs) == 1


# ---------------------------------------------------------------------------
# 2. Input Validation, Path Traversal, Static Protection & PII Masking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_game_id",
    [
        "",
        "a",
        "1starts_with_digit",
        "UpperCase",
        "bad-hyphen",
        "../escape",
        "a/b",
        "too_long_" + ("x" * 30),
        "space game",
    ],
)
def test_validation_rejects_invalid_game_id(tmp_path: Path, bad_game_id: str) -> None:
    _write_minimal_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    with pytest.raises(ValueError):
        store.upsert_tenant(game_id=bad_game_id, display_name="Bad Game")


@pytest.mark.parametrize(
    "bad_project_id",
    [
        "short",
        "Upper-Project",
        "1starts-with-num",
        "trailing-dash-",
        "under_score_id",
        "../escape-proj",
        "a" * 35,
    ],
)
def test_validation_rejects_invalid_gcp_project_id(tmp_path: Path, bad_project_id: str) -> None:
    _write_minimal_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    with pytest.raises(ValueError):
        store.upsert_tenant(
            game_id="valid_game",
            display_name="Valid Game",
            gcp_project_id=bad_project_id,
        )


def test_static_builtin_tenants_cannot_be_overwritten_or_deleted(tmp_path: Path) -> None:
    """Built-in static tenants in games/registry.yaml must be strictly read-only."""
    _write_minimal_static_registry(tmp_path, static_ids=["chrono_quest", "aether_chronicle"])
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    for static_id in ("chrono_quest", "aether_chronicle"):
        with pytest.raises(ValueError):
            store.upsert_tenant(game_id=static_id, display_name="Hijacked")
        with pytest.raises(ValueError):
            store.delete_tenant(static_id)
        with pytest.raises(ValueError):
            store.save_kb_file(static_id, "inject.md", "bad")
        with pytest.raises(ValueError):
            store.delete_kb_file(static_id, "inject.md")


def test_kb_security_path_traversal_size_count_and_pii_masking(tmp_path: Path) -> None:
    """Verify KB uploads reject traversal/oversize/excess files and strip PII."""
    _write_minimal_static_registry(tmp_path)
    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    store.upsert_tenant(game_id="astral_knights", display_name="Astral Knights")

    for bad_name in ("../secret.md", "dir/doc.md", "dir\\doc.md", ".hidden.md", "a.py", "b.exe"):
        with pytest.raises(ValueError):
            store.save_kb_file("astral_knights", bad_name, "content")

    oversized = "x" * (tenant_registry_store.MAX_KB_FILE_BYTES + 1)
    with pytest.raises(ValueError):
        store.save_kb_file("astral_knights", "big.md", oversized)

    # Fill up to MAX_KB_FILES_PER_TENANT (20), verify 21st distinct name fails, update succeeds.
    for idx in range(tenant_registry_store.MAX_KB_FILES_PER_TENANT):
        store.save_kb_file("astral_knights", f"doc_{idx:02d}.txt", f"Doc body {idx}")

    with pytest.raises(ValueError):
        store.save_kb_file("astral_knights", "doc_extra.md", "Too many files")

    # Overwriting an existing filename stays allowed and masks all PII classes.
    res = store.save_kb_file(
        "astral_knights",
        "doc_00.txt",
        "Email alice@example.com | Phone 080-9999-8888",
    )
    assert res["pii_masked_count"] >= 2
    docs = {d["filename"]: d["content"] for d in store.read_all_kb_docs("astral_knights")}
    masked_doc = docs["doc_00.txt"]
    assert "alice@example.com" not in masked_doc
    assert "080-9999-8888" not in masked_doc
    assert "[MASKED_EMAIL]" in masked_doc
    assert "[MASKED_PHONE]" in masked_doc


# ---------------------------------------------------------------------------
# 3. Zero-Scan BigQuery Connectivity Check
# ---------------------------------------------------------------------------


def test_bq_connection_ready_via_list_tables_and_zero_query_calls() -> None:
    """test_bigquery_connection inspects metadata only without executing any query jobs."""
    fake_client = MagicMock()
    fake_client.list_tables.return_value = [
        type("_Tbl", (), {"table_id": tbl})() for tbl in tenant_registry_store.CORE_ANALYTICS_TABLES
    ]

    result = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project",
        bq_location="asia-northeast1",
        bq_client=fake_client,
    )
    assert result["ok"] is True
    assert result["status"] == "ready"
    assert result["ready_count"] == len(tenant_registry_store.CORE_ANALYTICS_TABLES)
    assert result["missing_tables"] == []
    fake_client.query.assert_not_called()


def test_bq_connection_ready_via_get_table_fallback() -> None:
    """When list_tables is unavailable, fall back to metadata get_table calls cleanly."""
    fake_client = MagicMock()
    fake_client.list_tables.side_effect = Forbidden("list denied")
    fake_client.get_table.return_value = MagicMock()

    result = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project",
        bq_client=fake_client,
    )
    assert result["ok"] is True
    assert result["status"] == "ready"
    assert fake_client.get_table.call_count == len(tenant_registry_store.CORE_ANALYTICS_TABLES)
    fake_client.query.assert_not_called()


def test_bq_connection_partial_403_404_auth_and_invalid_project() -> None:
    """Diagnose partial tables, 403 Forbidden, 404 NotFound, ADC auth error, and invalid IDs."""
    # Partial
    partial_client = MagicMock()
    partial_client.list_tables.return_value = [
        type("_Tbl", (), {"table_id": "fct_daily_kpi_summary"})(),
        type("_Tbl", (), {"table_id": "fct_game_events"})(),
    ]
    partial = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project", bq_client=partial_client
    )
    assert partial["ok"] is False
    assert partial["status"] == "partial"
    assert partial["ready_count"] == 2
    assert len(partial["missing_tables"]) == 4

    # 403 Forbidden on both list_tables & get_table
    forbidden_client = MagicMock()
    forbidden_client.list_tables.side_effect = Forbidden("permission denied")
    forbidden_client.get_table.side_effect = Forbidden("permission denied")
    forbidden = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project", bq_client=forbidden_client
    )
    assert forbidden["ok"] is False
    assert forbidden["status"] == "forbidden"
    assert "BigQuery Data Viewer" in forbidden["message"]

    # 404 NotFound
    not_found_client = MagicMock()
    not_found_client.list_tables.side_effect = NotFound("dataset missing")
    not_found = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project", bq_client=not_found_client
    )
    assert not_found["ok"] is False
    assert not_found["status"] == "not_found"

    # Auth error
    auth_client = MagicMock()
    auth_client.list_tables.side_effect = DefaultCredentialsError("no ADC")
    auth_res = tenant_registry_store.test_bigquery_connection(
        "eval-dummy-project", bq_client=auth_client
    )
    assert auth_res["ok"] is False
    assert auth_res["status"] == "auth_error"

    # Invalid project ID
    invalid_res = tenant_registry_store.test_bigquery_connection("Bad_Project!")
    assert invalid_res["ok"] is False
    assert invalid_res["status"] == "invalid_input"


# ---------------------------------------------------------------------------
# 4. Unified Config & Strict Dynamic Tenant KB Isolation
# ---------------------------------------------------------------------------


def test_unified_tenant_config_and_effective_project_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify unified config merges static + dynamic tenants and prioritizes BYOC project_id."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("BQ_LOCATION", "asia-northeast1")

    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    store.upsert_tenant(
        game_id="astral_knights",
        display_name="Astral Knights",
        gcp_project_id="eval-dummy-project",
        bq_location="us-central1",
        base_currency="USD",
        timezone="UTC",
        focus_stages=("RAID_OMEGA",),
    )
    store.save_kb_file("astral_knights", "omega.md", "RAID_OMEGA drop table details.")

    available = tenant_config.list_available_tenants(
        registry_store=store,
        project_root=tmp_path,
    )
    assert [entry["game_id"] for entry in available] == ["chrono_quest", "astral_knights"]

    static_cfg = tenant_config.load_unified_tenant_config(
        "chrono_quest",
        registry_store=store,
        project_root=tmp_path,
    )
    assert static_cfg.is_dynamic is False
    assert tenant_config.resolve_effective_project_id(static_cfg) == "ci-dummy-project"
    assert tenant_config.resolve_effective_bq_location(static_cfg) == "asia-northeast1"

    dyn_cfg = tenant_config.load_unified_tenant_config(
        "astral_knights",
        registry_store=store,
        project_root=tmp_path,
    )
    assert dyn_cfg.is_dynamic is True
    assert dyn_cfg.gcp_project_id == "eval-dummy-project"
    assert dyn_cfg.kb_docs_override == (("omega.md", "RAID_OMEGA drop table details."),)
    assert tenant_config.resolve_effective_project_id(dyn_cfg) == "eval-dummy-project"
    assert tenant_config.resolve_effective_bq_location(dyn_cfg) == "us-central1"


def test_list_available_tenants_filters_disabled_static_tenant_by_default(
    tmp_path: Path,
) -> None:
    """Disabled static tenants in registry.yaml must be filtered out unless opted in."""
    _write_minimal_static_registry(tmp_path, static_ids=["chrono_quest", "disabled_preview"])
    reg_path = tmp_path / "games" / "registry.yaml"
    reg_text = reg_path.read_text(encoding="utf-8").replace(
        "  - game_id: disabled_preview\n    display_name: Disabled Preview\n    enabled: true",
        "  - game_id: disabled_preview\n    display_name: Disabled Preview\n    enabled: false",
    )
    reg_path.write_text(reg_text, encoding="utf-8")

    default_list = tenant_config.list_available_tenants(
        project_root=tmp_path,
        include_disabled_static=False,
    )
    assert [entry["game_id"] for entry in default_list] == ["chrono_quest"]

    included_list = tenant_config.list_available_tenants(
        project_root=tmp_path,
        include_disabled_static=True,
    )
    assert [entry["game_id"] for entry in included_list] == ["chrono_quest", "disabled_preview"]


def test_dynamic_tenant_kb_strict_isolation_in_toolkit_and_react_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dynamic tenant search_internal_knowledge must NEVER leak other tenants or static KB."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)

    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    store.upsert_tenant(game_id="astral_knights", display_name="Astral Knights")
    store.save_kb_file(
        "astral_knights",
        "astral_guide.md",
        "# Astral Raid\nBOSS_OMEGA drops Starlight Shard at 5% rate.\n",
    )

    store.upsert_tenant(game_id="cyber_drift", display_name="Cyber Drift")
    store.save_kb_file(
        "cyber_drift",
        "drift_guide.md",
        "# Nitro Tuning\nNITRO_BOOST cooldown is 12 seconds.\n",
    )

    store.upsert_tenant(game_id="empty_kb_game", display_name="Empty KB Game")

    cfg_a = tenant_config.load_unified_tenant_config(
        "astral_knights", registry_store=store, project_root=tmp_path
    )
    cfg_b = tenant_config.load_unified_tenant_config(
        "cyber_drift", registry_store=store, project_root=tmp_path
    )
    cfg_empty = tenant_config.load_unified_tenant_config(
        "empty_kb_game", registry_store=store, project_root=tmp_path
    )

    toolkit_a = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id="eval-dummy-project",
        bq_location="asia-northeast1",
        game_id="astral_knights",
        tenant_config=cfg_a,
        dynamic_kb_docs=cfg_a.kb_docs_override,
    )
    hit_a = toolkit_a._search_internal_knowledge_raw("BOSS_OMEGA NITRO_BOOST ONLY_FOR_CHRONO_QUEST")
    assert "BOSS_OMEGA" in hit_a
    assert "NITRO_BOOST" not in hit_a
    assert "ONLY_FOR_CHRONO_QUEST" not in hit_a

    toolkit_b = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id="eval-dummy-project",
        bq_location="asia-northeast1",
        game_id="cyber_drift",
        tenant_config=cfg_b,
        dynamic_kb_docs=cfg_b.kb_docs_override,
    )
    hit_b = toolkit_b._search_internal_knowledge_raw("NITRO_BOOST BOSS_OMEGA ONLY_FOR_CHRONO_QUEST")
    assert "NITRO_BOOST" in hit_b
    assert "BOSS_OMEGA" not in hit_b
    assert "ONLY_FOR_CHRONO_QUEST" not in hit_b

    toolkit_empty = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id="eval-dummy-project",
        bq_location="asia-northeast1",
        game_id="empty_kb_game",
        tenant_config=cfg_empty,
        dynamic_kb_docs=cfg_empty.kb_docs_override,
    )
    hit_empty = toolkit_empty._search_internal_knowledge_raw("ONLY_FOR_CHRONO_QUEST BOSS_OMEGA")
    assert "ONLY_FOR_CHRONO_QUEST" not in hit_empty
    assert "BOSS_OMEGA" not in hit_empty
    assert "empty" in hit_empty.lower()


# ---------------------------------------------------------------------------
# 5. MCP Cross-Tenant Safe Auto-Fallback
# ---------------------------------------------------------------------------


def test_resolve_effective_tool_backend_mcp_cross_tenant_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TOOL_BACKEND=mcp keeps MCP only for matching startup tenant and falls back otherwise."""
    _write_minimal_static_registry(tmp_path, static_ids=["chrono_quest", "star_blade"])
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")

    static_match = tenant_config.load_tenant_config("chrono_quest", project_root=tmp_path)
    assert app._resolve_effective_tool_backend(static_match) == ("mcp", False)

    dynamic_record = tenant_registry_store.DynamicTenantRecord(
        game_id="astral_knights",
        display_name="Astral Knights",
        base_currency="USD",
        timezone="UTC",
        gcp_project_id="eval-dummy-project",
    )
    dynamic_cfg = tenant_config.build_dynamic_tenant_config(dynamic_record)
    assert app._resolve_effective_tool_backend(dynamic_cfg) == ("local", True)

    static_mismatch = tenant_config.load_tenant_config("star_blade", project_root=tmp_path)
    assert app._resolve_effective_tool_backend(static_mismatch) == ("local", True)

    project_mismatch = replace(static_match, gcp_project_id="eval-dummy-project")
    assert app._resolve_effective_tool_backend(project_mismatch) == ("local", True)


def test_react_agent_forces_local_when_dynamic_tenant_under_mcp_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_react_agent never dispatches dynamic tenant queries to single-tenant MCP adapter."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

    mcp_fail = MagicMock(side_effect=AssertionError("MCP adapter must not be called for BYOC"))
    monkeypatch.setattr(react_liveops_agent, "McpToolAdapter", mcp_fail)
    monkeypatch.setattr(plain_react_liveops_agent, "McpToolAdapter", mcp_fail)

    captured_observations: list[str] = []

    def _fake_step_gemini(
        system_prompt: str,
        gemini_contents: list[Any],
        timeout_seconds: float,
        allow_tools: bool,
        step_idx: int,
    ) -> react_liveops_agent._ModelTurnOutput:
        if step_idx == 1:
            return react_liveops_agent._ModelTurnOutput(
                text="",
                tool_calls=[
                    {
                        "call_id": "call_kb_byoc",
                        "name": "search_internal_knowledge",
                        "arguments": {"query": "BOSS_OMEGA"},
                    }
                ],
            )
        captured_observations.append(str(gemini_contents))
        return react_liveops_agent._ModelTurnOutput(
            text="BOSS_OMEGA の仕様を確認しました。",
            tool_calls=[],
        )

    monkeypatch.setattr(react_liveops_agent, "_step_gemini", _fake_step_gemini)

    dyn_record = tenant_registry_store.DynamicTenantRecord(
        game_id="astral_knights",
        display_name="Astral Knights",
        base_currency="USD",
        timezone="UTC",
        gcp_project_id="eval-dummy-project",
    )
    dyn_cfg = tenant_config.build_dynamic_tenant_config(
        dyn_record,
        kb_docs=[("boss.md", "BOSS_OMEGA spec: immune to stun")],
    )
    res = react_liveops_agent.run_react_agent(
        question="BOSS_OMEGA の仕様は？",
        provider="gemini",
        bq_client=MagicMock(),
        project_id="eval-dummy-project",
        bq_location="asia-northeast1",
        tool_backend="mcp",
        tenant_config=dyn_cfg,
        dynamic_kb_docs=dyn_cfg.kb_docs_override,
    )
    mcp_fail.assert_not_called()
    assert "BOSS_OMEGA" in res["answer"]
    assert any("BOSS_OMEGA spec" in obs for obs in captured_observations)


# ---------------------------------------------------------------------------
# 6. Pure Japanese UI, Zero Chinese, & Streamlit 1.68 Best-Practice Audit
# ---------------------------------------------------------------------------

_SIMPLIFIED_ONLY_CHARS = set(
    "据连游戏删编创读选输详态权领变对错题该实业计统汇价费资键"
    "码级类组构设启继换转复审签绝许仅从发线图库传载请话语说认证测验"
)

_CHINESE_GRAMMAR_CHARS = set("这们为与仅从对将已并无吗呢吧啊把被给让向从在个")


def _extract_string_literals(source: str) -> list[str]:
    tree = ast.parse(source)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_onboarding_and_saas_files_pure_japanese_and_streamlit_168_compliant() -> None:
    """Enforce zero Chinese, zero use_container_width, zero unsafe_allow_html, zero Chrono Quest."""
    target_files = [
        PROJECT_ROOT / "ai_demo" / "onboarding_view.py",
        PROJECT_ROOT / "ai_demo" / "tenant_registry_store.py",
        PROJECT_ROOT / "ai_demo" / "tenant_config.py",
        PROJECT_ROOT / "ai_demo" / "dashboard_view.py",
        PROJECT_ROOT / "ai_demo" / "app.py",
    ]
    for file_path in target_files:
        src = file_path.read_text(encoding="utf-8")
        assert "use_container_width" not in src, f"use_container_width found in {file_path}"
        assert "unsafe_allow_html" not in src, f"unsafe_allow_html found in {file_path}"
        assert "Chrono Quest" not in src, f"Hardcoded Chrono Quest found in {file_path}"

        # Check all string literals for any Simplified Chinese characters
        for literal in _extract_string_literals(src):
            bad_chars = set(literal) & _SIMPLIFIED_ONLY_CHARS
            assert not bad_chars, f"Simplified Chinese chars {bad_chars} in {file_path}: {literal}"

    # Strict full-file non-ASCII / Chinese punctuation guard on onboarding_view.py
    onb_src = (PROJECT_ROOT / "ai_demo" / "onboarding_view.py").read_text(encoding="utf-8")
    for bad in ("，", "；", "“", "”", "、删除", "连接", "切换至", "保存成功"):
        assert bad not in onb_src, f"Non-Japanese phrase '{bad}' found in onboarding_view.py"


def test_onboarding_helpers_iam_template_and_kb_ingestion() -> None:
    """Verify helper functions: parse_focus_stages, IAM template, and KB file ingestion."""
    assert onboarding_view.parse_focus_stages("stage_10, boss_3\nSTAGE_10、raid_ex") == (
        "STAGE_10",
        "BOSS_3",
        "RAID_EX",
    )

    iam_cmd = onboarding_view.build_iam_command_template("eval-dummy-project")
    assert "eval-dummy-project" in iam_cmd
    assert "roles/bigquery.dataViewer" in iam_cmd
    assert "roles/bigquery.jobUser" in iam_cmd

    fake_files = [
        _FakeUploadedFile("runbook.md", b"# Guide\nCheck error 503."),
        _FakeUploadedFile("../escape.md", b"bad"),
        _FakeUploadedFile("huge.md", b"a" * (tenant_registry_store.MAX_KB_FILE_BYTES + 10)),
    ]
    st.session_state["onb_processed_upload_tokens"] = []
    try:
        staged, errs = onboarding_view._ingest_uploaded_kb_files(fake_files, {})
        assert list(staged.keys()) == ["runbook.md"]
        assert len(errs) == 2
    finally:
        st.session_state.pop("onb_processed_upload_tokens", None)


# ---------------------------------------------------------------------------
# 7. Streamlit AppTest E2E Self-Service Onboarding, Switching, Edit & Delete
# ---------------------------------------------------------------------------


def test_streamlit_apptest_e2e_byoc_onboarding_switch_edit_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end AppTest covering + 新規ゲーム接続, BYOC test, save, switch, edit, and delete."""
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("TOOL_BACKEND", "mcp")
    monkeypatch.delenv("REQUIRE_AUTH_HEADER", raising=False)
    monkeypatch.delenv("IAP_TRUSTED_HEADERS", raising=False)

    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws")

    captured_bq_projects: list[str] = []

    class _MockQueryJob:
        total_bytes_billed = 0
        total_bytes_processed = 0

        def result(self, timeout: float = 15.0) -> list[Any]:
            return []

    def _fake_bq_client(*, project: str = "", location: str = "") -> MagicMock:
        captured_bq_projects.append(project)
        client = MagicMock()
        client.project = project
        client.location = location
        client.list_tables.return_value = [
            type("_Tbl", (), {"table_id": tbl})()
            for tbl in tenant_registry_store.CORE_ANALYTICS_TABLES
        ]
        client.query.return_value = _MockQueryJob()
        return client

    monkeypatch.setattr(dashboard_data.bigquery, "Client", _fake_bq_client)
    monkeypatch.setattr(
        onboarding_view,
        "test_bigquery_connection",
        lambda project_id, bq_location="asia-northeast1", bq_client=None: (
            tenant_registry_store.test_bigquery_connection(
                project_id=project_id,
                bq_location=bq_location,
                bq_client=_fake_bq_client(project=project_id, location=bq_location),
            )
        ),
    )
    monkeypatch.setattr(
        plain_onboarding_view,
        "test_bigquery_connection",
        onboarding_view.test_bigquery_connection,
    )

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        assert not at.exception
        assert not at.error
        assert any("Chrono Quest" in t.value for t in at.title)

        # Initially on Dashboard: dialog is closed and no BYOC controls render inline
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
        assert "onb_save_btn" not in {b.key for b in at.button}

        # Click sidebar 'ゲーム接続・管理' button -> opens BYOC modal dialog in-place
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert not at.exception
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert at.session_state["onboarding_dialog_open"] is True
        dialogs = at.get("dialog")
        assert len(dialogs) == 1
        assert dialogs[0].proto.dialog.is_open is True
        assert dialogs[0].proto.dialog.title == "ゲーム接続・テナント管理 (BYOC)"

        # Static built-in tenants must have neither edit nor delete buttons
        all_btn_keys = {b.key for b in at.button}
        assert "onb_edit_chrono_quest" not in all_btn_keys
        assert "onb_del_chrono_quest" not in all_btn_keys
        assert "onb_edit_aether_chronicle" not in all_btn_keys
        assert "onb_del_aether_chronicle" not in all_btn_keys

        # Fill Step 1 & Step 2
        at.text_input(key="onb_display_name").set_value("Astral Knights").run()
        at.text_input(key="onb_game_id").set_value("astral_knights").run()
        at.selectbox(key="onb_base_currency").set_value("USD").run()
        at.selectbox(key="onb_timezone").set_value("UTC").run()
        at.text_input(key="onb_focus_stages").set_value("STAGE_77, BOSS_X").run()
        at.number_input(key="onb_dau_drop_pct").set_value(30.0).run()
        at.text_input(key="onb_gcp_project_id").set_value("eval-dummy-project").run()
        at.selectbox(key="onb_bq_location").set_value("US").run()

        # Run BigQuery zero-scan connectivity test (dialog stays open)
        at.button(key="onb_bq_test_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(at.get("dialog")) == 1
        assert any("6/6" in s.value for s in at.success)

        # Stage a KB file (simulating upload) containing PII, then Save (dialog stays open)
        at.session_state["onb_staged_kb"] = {
            "boss_guide.md": "BOSS_X drop spec. Contact lead@example.com for hotfixes."
        }
        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        assert not at.error
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(at.get("dialog")) == 1

        # Verify persisted config + PII-masked KB file under local workspace
        saved_cfg_path = tmp_path / "ws" / "tenants" / "astral_knights" / "config.json"
        saved_kb_path = (
            tmp_path / "ws" / "tenants" / "astral_knights" / "knowledge_base" / "boss_guide.md"
        )
        assert saved_cfg_path.is_file()
        assert saved_kb_path.is_file()
        kb_disk_text = saved_kb_path.read_text(encoding="utf-8")
        assert "lead@example.com" not in kb_disk_text
        assert "[MASKED_EMAIL]" in kb_disk_text
        assert "BOSS_X" in kb_disk_text

        # Click one-click switch button -> switches active game to Astral Knights and closes dialog
        captured_bq_projects.clear()
        at.button(key="onb_switch_saved_btn").click().run()
        assert not at.exception
        assert at.session_state["active_game_id"] == "astral_knights"
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
        assert at.segmented_control(key="active_view").value == app.VIEW_DASHBOARD
        assert any("Astral Knights" in t.value for t in at.title)
        assert "eval-dummy-project" in captured_bq_projects

        # Under TOOL_BACKEND=mcp, dynamic tenant safely falls back to local backend
        sidebar_caps = "\n".join(c.value for c in at.sidebar.caption)
        assert "`astral_knights`" in sidebar_caps
        assert "**Tool Backend:** `local`" in sidebar_caps
        assert "eval-dummy-project" in sidebar_caps

        # Ops view has exactly 3 sections (no inline BYOC) and Security shows BYOC project
        at.segmented_control(key="active_view").set_value(app.VIEW_OPS).run()
        assert not at.exception
        assert len(at.segmented_control(key="ops_subtab").options) == 3
        assert "onb_save_btn" not in {b.key for b in at.button}
        at.segmented_control(key="ops_subtab").set_value(app.OPS_SECTION_SECURITY).run()
        assert not at.exception
        assert any("eval-dummy-project" in str(tbl.value) for tbl in at.table)

        # Switch back to Dashboard -> uses BYOC project after cache clear
        captured_bq_projects.clear()
        plain_dashboard_view.clear_dashboard_cache()
        dashboard_view.clear_dashboard_cache()
        at.segmented_control(key="active_view").set_value(app.VIEW_DASHBOARD).run()
        assert not at.exception
        assert "eval-dummy-project" in captured_bq_projects

        # Switch to AI Copilot -> quick prompts reflect Astral Knights & STAGE_77
        at.segmented_control(key="active_view").set_value(app.VIEW_COPILOT).run()
        assert not at.exception
        copilot_caps = "\n".join(c.value for c in at.main.caption)
        assert "Astral Knights" in copilot_caps

        # Open BYOC modal from AI Copilot -> stays on AI Copilot, then close via 閉じる
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert not at.exception
        assert at.segmented_control(key="active_view").value == app.VIEW_COPILOT
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(at.get("dialog")) == 1
        at.button(key="onb_close_dialog_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
        assert at.segmented_control(key="active_view").value == app.VIEW_COPILOT

        # Use sidebar menu_button to switch back to Chrono Quest, then edit & delete Astral Knights
        at.sidebar.get("menu_button")[0].click("chrono_quest").run()
        assert at.session_state["active_game_id"] == "chrono_quest"
        assert at.session_state["onboarding_dialog_open"] is False
        assert any("Chrono Quest" in t.value for t in at.title)

        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        at.button(key="onb_edit_astral_knights").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        assert at.text_input(key="onb_game_id").disabled is True
        at.text_input(key="onb_display_name").set_value("Astral Knights DX").run()
        at.button(key="onb_save_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        assert json.loads(saved_cfg_path.read_text(encoding="utf-8"))["display_name"] == (
            "Astral Knights DX"
        )

        at.button(key="onb_del_astral_knights").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        assert not saved_cfg_path.exists()

        at.button(key="onb_close_dialog_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is False
        assert len(at.get("dialog")) == 0
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


# ---------------------------------------------------------------------------
# 8. Fast Mode Tenant/KB Isolation, Fallback Policy & Cache Clear Verification
# ---------------------------------------------------------------------------


def test_fast_mode_dynamic_tenant_kb_isolation_and_empty_kb_no_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fast Mode prompt/summarizer strictly isolates dynamic tenant context & KB (even empty)."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)

    static_kb_spy = MagicMock(
        side_effect=AssertionError("Static load_knowledge_base() must NOT be called for BYOC")
    )
    monkeypatch.setattr(text_to_sql_demo, "load_knowledge_base", static_kb_spy)
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Dummy App** — Studio (`Games`)",
    )

    captured_prompts: list[str] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
        tenant_config: tenant_config.TenantConfig | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider, timeout_seconds, tenant_config
        captured_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="Fast mode summary.",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_call_llm_with_meta)

    store = tenant_registry_store.TenantRegistryStore(
        local_dir=tmp_path / "ws",
        project_root=tmp_path,
    )
    store.upsert_tenant(
        game_id="astral_knights",
        display_name="Astral Knights",
        gcp_project_id="eval-dummy-project",
        base_currency="USD",
        timezone="UTC",
        focus_stages=("STAGE_77",),
    )
    store.save_kb_file("astral_knights", "omega.md", "BOSS_OMEGA_FAST_SPEC: drop rate 5%")
    store.upsert_tenant(game_id="empty_fast_game", display_name="Empty Fast Game")

    dyn_cfg = tenant_config.load_unified_tenant_config(
        "astral_knights", registry_store=store, project_root=tmp_path
    )
    empty_cfg = tenant_config.load_unified_tenant_config(
        "empty_fast_game", registry_store=store, project_root=tmp_path
    )

    sql_prompt = text_to_sql_demo.build_text_to_sql_prompt(
        project_id="eval-dummy-project",
        schema_yml="models: []",
        question="Show DAU",
        tenant_config=dyn_cfg,
    )
    assert "Astral Knights" in sql_prompt
    assert "game_id=astral_knights" in sql_prompt
    assert "USD" in sql_prompt
    assert "STAGE_77" in sql_prompt

    text_to_sql_demo.summarize_answer_with_meta(
        question="Summarize BOSS_OMEGA drop rate",
        sql="SELECT 1",
        rows=[{"dau": 100}],
        tenant_config=dyn_cfg,
    )
    assert len(captured_prompts) == 1
    assert "Astral Knights" in captured_prompts[0]
    assert "BOSS_OMEGA_FAST_SPEC" in captured_prompts[0]
    assert "ONLY_FOR_CHRONO_QUEST" not in captured_prompts[0]
    static_kb_spy.assert_not_called()

    captured_prompts.clear()
    text_to_sql_demo.summarize_answer_with_meta(
        question="Summarize empty KB tenant",
        sql="SELECT 1",
        rows=[{"dau": 50}],
        tenant_config=empty_cfg,
    )
    assert len(captured_prompts) == 1
    assert "Empty Fast Game" in captured_prompts[0]
    assert "BOSS_OMEGA_FAST_SPEC" not in captured_prompts[0]
    assert "ONLY_FOR_CHRONO_QUEST" not in captured_prompts[0]
    static_kb_spy.assert_not_called()


def test_fast_mode_respects_dynamic_tenant_allow_external_llm_fallback_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """call_llm_with_meta / Fast Mode blocks DeepSeek fallback when tenant disables it."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-deepseek")

    monkeypatch.setattr(
        text_to_sql_demo,
        "_call_gemini",
        MagicMock(side_effect=TimeoutError("503 Unavailable")),
    )
    deepseek_fail = MagicMock(
        side_effect=AssertionError("DeepSeek fallback must not be called when disabled")
    )
    monkeypatch.setattr(text_to_sql_demo, "_call_deepseek", deepseek_fail)
    monkeypatch.setattr(
        text_to_sql_demo,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Dummy App** — Studio (`Games`)",
    )

    dyn_record = tenant_registry_store.DynamicTenantRecord(
        game_id="strict_tenant",
        display_name="Strict Tenant",
        allow_external_llm_fallback=False,
    )
    strict_cfg = tenant_config.build_dynamic_tenant_config(dyn_record)

    with pytest.raises(TimeoutError):
        text_to_sql_demo.generate_sql_with_meta(
            project_id="eval-dummy-project",
            schema_yml="models: []",
            question="Show KPI",
            provider="gemini",
            tenant_config=strict_cfg,
        )

    with pytest.raises(TimeoutError):
        text_to_sql_demo.summarize_answer_with_meta(
            question="Show KPI",
            sql="SELECT 1",
            rows=[{"dau": 100}],
            provider="gemini",
            tenant_config=strict_cfg,
        )

    deepseek_fail.assert_not_called()


def test_app_execute_fast_turn_forwards_dynamic_tenant_config_and_kb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MODE_FAST in app.py forwards dynamic TenantConfig, BYOC project_id, and isolated KB."""
    _write_minimal_static_registry(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

    class _StubSt:
        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}

        def spinner(self, *args: Any, **kwargs: Any) -> Any:
            return type("_Ctx", (), {"__enter__": lambda s: None, "__exit__": lambda *a: None})()

        def chat_message(self, *args: Any, **kwargs: Any) -> Any:
            return type("_Ctx", (), {"__enter__": lambda s: None, "__exit__": lambda *a: None})()

        def markdown(self, *args: Any, **kwargs: Any) -> None:
            pass

        def caption(self, *args: Any, **kwargs: Any) -> None:
            pass

        def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            raise AssertionError(f"Unexpected st.error: {msg}")

        def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            raise AssertionError(f"Unexpected st.warning: {msg}")

        def expander(self, *args: Any, **kwargs: Any) -> Any:
            return type("_Ctx", (), {"__enter__": lambda s: None, "__exit__": lambda *a: None})()

        def code(self, *args: Any, **kwargs: Any) -> None:
            pass

    monkeypatch.setattr(app, "st", _StubSt())
    monkeypatch.setattr(app, "_render_assistant_details", lambda *args, **kwargs: None)
    monkeypatch.setattr(app, "get_dbt_metadata", lambda: "models: []")

    captured_projects: list[str] = []
    monkeypatch.setattr(
        app,
        "get_bq_client",
        lambda project_id, location: captured_projects.append(project_id) or MagicMock(),
    )
    monkeypatch.setattr(
        app,
        "run_safe_query",
        lambda client, sql: ([{"metric_date_jst": "2026-12-10", "dau": 999}], 1024, 1024),
    )
    for mod in (text_to_sql_demo, plain_text_to_sql_demo):
        monkeypatch.setattr(
            mod,
            "fetch_jp_appstore_top_grossing_games",
            lambda limit=20: "1. **Dummy App** — Studio (`Games`)",
        )
        monkeypatch.setattr(
            mod,
            "load_knowledge_base",
            MagicMock(side_effect=AssertionError("Static KB must not leak in Fast Mode")),
        )

    llm_prompts: list[str] = []
    llm_tenant_cfgs: list[Any] = []

    def _fake_llm(
        prompt: str,
        temperature: float = 0.0,
        provider: str | None = None,
        timeout_seconds: float | None = None,
        tenant_config: tenant_config.TenantConfig | None = None,
    ) -> text_to_sql_demo.LLMResult:
        del temperature, provider, timeout_seconds
        llm_prompts.append(prompt)
        llm_tenant_cfgs.append(tenant_config)
        if len(llm_prompts) == 1:
            return text_to_sql_demo.LLMResult(
                text=(
                    "SELECT metric_date_jst, dau "
                    "FROM `eval-dummy-project.analytics_marts.fct_daily_kpi_summary` LIMIT 5"
                ),
                provider="gemini",
                model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
                used_fallback=False,
            )
        return text_to_sql_demo.LLMResult(
            text="Astral Knights の最新DAUは999人です。",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(text_to_sql_demo, "call_llm_with_meta", _fake_llm)
    monkeypatch.setattr(plain_text_to_sql_demo, "call_llm_with_meta", _fake_llm)

    dyn_record = tenant_registry_store.DynamicTenantRecord(
        game_id="astral_knights",
        display_name="Astral Knights",
        gcp_project_id="eval-dummy-project",
        base_currency="USD",
        timezone="UTC",
        focus_stages=("STAGE_99",),
    )
    dyn_cfg = tenant_config.build_dynamic_tenant_config(
        dyn_record,
        kb_docs=[("fast_kb.md", "ASTRAL_FAST_ONLY_TOKEN")],
    )

    ws = memory_store.WorkspaceStore(local_dir=tmp_path / "ws")
    t_store = observability.TelemetryStore(workspace_store=ws)

    ok = app._run_submitted_turn(
        question_text="Check DAU",
        raw_files=[],
        selected_provider="gemini",
        selected_mode=app.MODE_FAST,
        store=ws,
        actor_id="default_operator",
        current_session=app._create_empty_session("default_operator"),
        history_messages=[],
        telemetry_store=t_store,
        game_id=dyn_cfg.game_id,
        tenant_config=dyn_cfg,
    )
    assert ok is True
    assert captured_projects == ["eval-dummy-project"]
    assert len(llm_prompts) == 2
    assert "Astral Knights" in llm_prompts[0]
    assert "STAGE_99" in llm_prompts[0]
    assert "ASTRAL_FAST_ONLY_TOKEN" in llm_prompts[1]
    assert "ONLY_FOR_CHRONO_QUEST" not in llm_prompts[1]
    assert all(cfg is dyn_cfg for cfg in llm_tenant_cfgs)

    recorded = t_store.load_recent("astral_knights", limit=5)
    assert len(recorded) == 1
    assert recorded[0].tool_backend == "fast_mode"
    assert recorded[0].game_id == "astral_knights"


def test_switch_active_tenant_and_onboarding_save_delete_clear_dashboard_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching, saving, or deleting dynamic tenants calls clear_dashboard_cache cleanly."""
    # 1. Direct verification of app._switch_active_tenant without AttributeError
    clear_calls: list[str] = []
    real_clear = dashboard_view.clear_dashboard_cache

    def _spy_clear() -> None:
        clear_calls.append("pkg")
        real_clear()

    class _RerunSentinel(BaseException):
        pass

    class _FakeSt:
        session_state: dict[str, Any] = {
            "active_game_id": "chrono_quest",
            "current_session": {"session_id": "old", "messages": [{"role": "user"}]},
            "distill_candidates": ["x"],
            "onboarding_dialog_open": True,
        }

        @staticmethod
        def rerun() -> None:
            raise _RerunSentinel()

    monkeypatch.setattr(app, "st", _FakeSt())
    monkeypatch.setattr(app._dashboard_view, "clear_dashboard_cache", _spy_clear)

    with pytest.raises(_RerunSentinel):
        app._switch_active_tenant("astral_knights", actor_id="default_operator")

    assert _FakeSt.session_state["active_game_id"] == "astral_knights"
    assert _FakeSt.session_state["current_session"]["messages"] == []
    assert _FakeSt.session_state["onboarding_dialog_open"] is False
    assert clear_calls == ["pkg"]

    # 2. AppTest verification of clear_dashboard_cache on Save & Delete + stable KB delete key
    monkeypatch.setenv("AI_WORKSPACE_BUCKET", "")
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    monkeypatch.setenv("GAME_ID", "chrono_quest")
    monkeypatch.delenv("REQUIRE_AUTH_HEADER", raising=False)
    monkeypatch.delenv("IAP_TRUSTED_HEADERS", raising=False)
    monkeypatch.setattr(memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws2")
    monkeypatch.setattr(plain_memory_store, "DEFAULT_LOCAL_WORKSPACE_DIR", tmp_path / "ws2")
    monkeypatch.setattr(dashboard_data.bigquery, "Client", lambda **kwargs: MagicMock())

    app_clear_calls: list[str] = []
    real_plain_clear = plain_dashboard_view.clear_dashboard_cache

    def _spy_plain_clear() -> None:
        app_clear_calls.append("cleared")
        real_plain_clear()

    monkeypatch.setattr(plain_dashboard_view, "clear_dashboard_cache", _spy_plain_clear)
    monkeypatch.setattr(dashboard_view, "clear_dashboard_cache", _spy_plain_clear)

    st.cache_data.clear()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(Path(app.__file__)), default_timeout=15).run()
        at.sidebar.button(key="sidebar_new_game_btn").click().run()
        assert at.session_state["onboarding_dialog_open"] is True
        at.text_input(key="onb_display_name").set_value("Cache Test Game").run()
        at.text_input(key="onb_game_id").set_value("cache_test_game").run()
        at.session_state["onb_staged_kb"] = {"notes.md": "Cache KB doc"}
        at.button(key="onb_save_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(app_clear_calls) == 1

        # Verify filename-based stable KB delete button key & working delete
        expected_kb_key = f"onb_kb_del_{hashlib.sha256(b'notes.md').hexdigest()[:12]}"
        assert expected_kb_key in {b.key for b in at.button}
        at.button(key=expected_kb_key).click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        assert not (
            tmp_path / "ws2" / "tenants" / "cache_test_game" / "knowledge_base" / "notes.md"
        ).exists()

        app_clear_calls.clear()
        at.button(key="onb_del_cache_test_game").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is True
        assert len(app_clear_calls) == 1

        at.button(key="onb_close_dialog_btn").click().run()
        assert not at.exception
        assert at.session_state["onboarding_dialog_open"] is False
    finally:
        st.cache_data.clear()
        st.cache_resource.clear()


def test_validate_onboarding_inputs_and_kb_only_dashboard_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify validate_onboarding_inputs rules and render_dashboard KB-only short-circuit."""
    res_empty = onboarding_view.validate_onboarding_inputs(
        display_name="",
        game_id="",
        edit_game_id="",
        connection_mode=onboarding_view.CONNECTION_MODE_BQ,
        gcp_project_id="",
        require_gcp_project_id=True,
        static_game_ids=frozenset({"chrono_quest"}),
    )
    assert not res_empty.is_valid
    assert len(res_empty.missing_or_invalid_items) == 3

    res_static_dup = onboarding_view.validate_onboarding_inputs(
        display_name="Chrono",
        game_id="chrono_quest",
        edit_game_id="",
        connection_mode=onboarding_view.CONNECTION_MODE_KB_ONLY,
        gcp_project_id="",
        require_gcp_project_id=False,
        static_game_ids=frozenset({"chrono_quest"}),
    )
    assert not res_static_dup.is_valid
    assert "組み込みテナント名とは別の識別子を指定してください" in res_static_dup.game_id_error
    assert res_static_dup.gcp_project_id_error == ""

    res_kb_ok = onboarding_view.validate_onboarding_inputs(
        display_name="Astral KB",
        game_id="astral_kb",
        edit_game_id="",
        connection_mode=onboarding_view.CONNECTION_MODE_KB_ONLY,
        gcp_project_id="invalid",
        require_gcp_project_id=True,
        static_game_ids=frozenset({"chrono_quest"}),
    )
    assert res_kb_ok.is_valid

    monkeypatch.setenv("GCP_PROJECT_ID", "sensitive-host-project")
    load_fail = MagicMock(side_effect=AssertionError("load_dashboard_bundle_with_cache forbidden"))
    monkeypatch.setattr(dashboard_view, "load_dashboard_bundle_with_cache", load_fail)

    dyn_cfg = tenant_config.build_dynamic_tenant_config(
        tenant_registry_store.DynamicTenantRecord(
            game_id="kb_only_direct",
            display_name="KB Direct",
            gcp_project_id="",
        )
    )

    class _FakeCtx:
        def __enter__(self) -> _FakeCtx:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    badges: list[str] = []
    markdowns: list[str] = []
    fake_st = type(
        "_FakeSt",
        (),
        {
            "container": staticmethod(lambda *a, **kw: _FakeCtx()),
            "badge": staticmethod(lambda label, **kw: badges.append(str(label))),
            "caption": staticmethod(lambda *a, **kw: None),
            "markdown": staticmethod(lambda text, **kw: markdowns.append(str(text))),
        },
    )()
    monkeypatch.setattr(dashboard_view, "st", fake_st)

    dashboard_view.render_dashboard(
        dyn_cfg,
        allow_host_project_fallback=False,
    )
    load_fail.assert_not_called()
    assert "ナレッジベース専用モード" in badges
    assert any("BigQuery は未接続のため" in m for m in markdowns)
