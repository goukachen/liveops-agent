"""Offline pytest suite for PR-1D multi-tenant config, KB migration, and isolation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

import ai_demo.daily_report_agent as daily_report_agent
import ai_demo.react_liveops_agent as react_liveops_agent
import ai_demo.tenant_config as tenant_config
import ai_demo.text_to_sql_demo as text_to_sql_demo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GAMES_DIR = PROJECT_ROOT / "games"
REGISTRY_PATH = GAMES_DIR / "registry.yaml"
CHRONO_CONFIG_PATH = GAMES_DIR / "chrono_quest" / "config.yaml"
CHRONO_KB_DIR = GAMES_DIR / "chrono_quest" / "knowledge_base"
LEGACY_KB_DIR = PROJECT_ROOT / "ai_demo" / "knowledge_base"

FORBIDDEN_KEY_SUBSTRINGS = (
    "project_id",
    "gcp_project",
    "api_key",
    "secret",
    "credentials",
    "service_account",
    "wif_provider",
    "private_key",
    "password",
    "access_token",
)
CREDENTIAL_SIGNATURES = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
    ".iam.gserviceaccount.com",
)
NON_SERVICE_NAME_SECRET_PATTERN = re.compile(r"secret(?!\s+manager\b)", re.IGNORECASE)


def _iter_yaml_keys_and_strings(node: Any) -> tuple[list[str], list[str]]:
    keys: list[str] = []
    strings: list[str] = []

    def _walk(item: Any) -> None:
        if isinstance(item, dict):
            for k, v in item.items():
                keys.append(str(k))
                _walk(v)
        elif isinstance(item, list):
            for el in item:
                _walk(el)
        elif isinstance(item, str):
            strings.append(item)

    _walk(node)
    return keys, strings


def _assert_yaml_non_sensitive(path: Path) -> dict[str, Any]:
    raw_text = path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    assert isinstance(parsed, dict)

    keys, values = _iter_yaml_keys_and_strings(parsed)
    for key in keys:
        lowered = key.lower()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            assert forbidden not in lowered, f"Forbidden key {forbidden!r} in {path}: {key!r}"

    for val in values:
        lowered = val.lower()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            assert forbidden not in lowered, f"Forbidden token {forbidden!r} in {path}: {val!r}"
        for sig in CREDENTIAL_SIGNATURES:
            assert sig not in val, f"Credential signature {sig!r} in {path}"

    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in raw_text, f"Credential signature {sig!r} in raw {path}"

    lowered_raw = raw_text.lower()
    for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
        if forbidden == "secret":
            assert not NON_SERVICE_NAME_SECRET_PATTERN.search(raw_text), (
                f"Forbidden 'secret' token in raw {path}"
            )
        else:
            assert forbidden not in lowered_raw, f"Forbidden token {forbidden!r} in raw {path}"

    return parsed


def test_chrono_quest_config_exists_valid_and_non_sensitive() -> None:
    """Validate games/chrono_quest/config.yaml structure, registry parity, and redlines."""
    assert CHRONO_CONFIG_PATH.is_file(), f"Missing tenant config: {CHRONO_CONFIG_PATH}"
    cfg = _assert_yaml_non_sensitive(CHRONO_CONFIG_PATH)
    registry = tenant_config.load_registry(REGISTRY_PATH)

    assert "chrono_quest" in registry
    reg_entry = registry["chrono_quest"]

    assert cfg["game_id"] == reg_entry["game_id"] == "chrono_quest"
    assert cfg["display_name"] == reg_entry["display_name"] == "Chrono Quest"
    assert cfg["base_currency"] == "JPY"
    assert cfg["timezone"] == "Asia/Tokyo"
    assert cfg["knowledge_base_dir"] == "knowledge_base"
    assert isinstance(cfg["focus_stages"], list) and len(cfg["focus_stages"]) >= 1
    assert isinstance(cfg["alert_thresholds"], dict)
    for threshold_key in (
        "dau_drop_pct",
        "revenue_drop_pct",
        "churn_critical_probability",
        "stage_fail_rate_warn",
    ):
        assert threshold_key in cfg["alert_thresholds"]
        assert isinstance(cfg["alert_thresholds"][threshold_key], (int, float))
    assert isinstance(cfg["appstore_watchlist_keywords"], list)
    assert len(cfg["appstore_watchlist_keywords"]) >= 1


def test_knowledge_base_migrated_and_legacy_dir_removed() -> None:
    """Verify all 5 KB docs live under games/chrono_quest/knowledge_base/ and legacy dir is gone."""
    assert not LEGACY_KB_DIR.exists(), f"Legacy KB directory still exists: {LEGACY_KB_DIR}"
    assert CHRONO_KB_DIR.is_dir(), f"Missing migrated KB directory: {CHRONO_KB_DIR}"

    expected_files = (
        CHRONO_KB_DIR / "game_ops_benchmarks.md",
        CHRONO_KB_DIR / "internal_docs" / "auto_insights_log.md",
        CHRONO_KB_DIR / "internal_docs" / "cs_vip_retention_sop.md",
        CHRONO_KB_DIR / "internal_docs" / "event_postmortem_limited_gacha.md",
        CHRONO_KB_DIR / "internal_docs" / "liveops_roadmap_next_month.md",
    )
    for doc_path in expected_files:
        assert doc_path.is_file(), f"Missing migrated KB document: {doc_path}"
        assert doc_path.read_text(encoding="utf-8").strip() != ""


def test_default_game_id_loads_chrono_quest_config_and_kb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When GAME_ID is unset or blank, resolve_game_id and loaders default to chrono_quest."""
    monkeypatch.delenv("GAME_ID", raising=False)
    assert tenant_config.resolve_game_id() == "chrono_quest"

    monkeypatch.setenv("GAME_ID", "   ")
    assert tenant_config.resolve_game_id() == "chrono_quest"

    cfg = tenant_config.load_tenant_config()
    assert cfg.game_id == "chrono_quest"
    assert cfg.display_name == "Chrono Quest"
    assert cfg.base_currency == "JPY"
    assert cfg.timezone == "Asia/Tokyo"
    assert cfg.knowledge_base_dir == CHRONO_KB_DIR.resolve()
    assert (
        cfg.auto_insights_log_path
        == (CHRONO_KB_DIR / "internal_docs" / "auto_insights_log.md").resolve()
    )
    assert cfg.auto_insights_log_relpath == (
        "games/chrono_quest/knowledge_base/internal_docs/auto_insights_log.md"
    )
    assert tenant_config.get_tenant_knowledge_base_dir() == cfg.knowledge_base_dir

    kb_text = text_to_sql_demo.load_knowledge_base()
    assert "--- [Benchmark Doc: game_ops_benchmarks.md] ---" in kb_text
    assert "--- [Internal Doc: cs_vip_retention_sop.md] ---" in kb_text
    assert "--- [Internal Doc: event_postmortem_limited_gacha.md] ---" in kb_text
    assert "--- [Internal Doc: liveops_roadmap_next_month.md] ---" in kb_text
    assert "--- [Internal Doc: auto_insights_log.md] ---" in kb_text
    assert "Chrono Quest" in kb_text


def _setup_two_tenant_workspace(root: Path) -> None:
    """Create isolated chrono_quest + virtual star_blade tenant hierarchy under root."""
    games_root = root / "games"
    games_root.mkdir(parents=True, exist_ok=True)
    (games_root / "registry.yaml").write_text(
        yaml.safe_dump(
            {
                "games": [
                    {
                        "game_id": "chrono_quest",
                        "display_name": "Chrono Quest",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "chrono_quest",
                    },
                    {
                        "game_id": "star_blade",
                        "display_name": "Star Blade",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "star_blade",
                    },
                ]
            },
            sort_keys=False,
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    # Tenant 1: chrono_quest
    cq_kb = games_root / "chrono_quest" / "knowledge_base"
    (cq_kb / "internal_docs").mkdir(parents=True, exist_ok=True)
    (games_root / "chrono_quest" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "game_id": "chrono_quest",
                "display_name": "Chrono Quest",
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "focus_stages": ["STG_08", "STG_12"],
                "alert_thresholds": {"dau_drop_pct": 15.0},
                "appstore_watchlist_keywords": ["Chrono Quest"],
                "knowledge_base_dir": "knowledge_base",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (cq_kb / "game_ops_benchmarks.md").write_text(
        "# Chrono Quest Benchmarks\nUNIQUE_CHRONO_BENCHMARK_MARKER\n",
        encoding="utf-8",
    )
    (cq_kb / "internal_docs" / "cs_vip_retention_sop.md").write_text(
        "# Chrono Quest VIP SOP\nUNIQUE_CHRONO_VIP_SOP\n",
        encoding="utf-8",
    )
    (cq_kb / "internal_docs" / "auto_insights_log.md").write_text(
        "# Chrono Quest Insights\n",
        encoding="utf-8",
    )

    # Tenant 2: star_blade
    sb_kb = games_root / "star_blade" / "knowledge_base"
    (sb_kb / "internal_docs").mkdir(parents=True, exist_ok=True)
    (games_root / "star_blade" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "game_id": "star_blade",
                "display_name": "Star Blade",
                "base_currency": "JPY",
                "timezone": "Asia/Tokyo",
                "focus_stages": ["RAID_99"],
                "alert_thresholds": {"dau_drop_pct": 12.0, "churn_critical_probability": 0.8},
                "appstore_watchlist_keywords": ["Star Blade", "Mecha RPG"],
                "knowledge_base_dir": "knowledge_base",
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (sb_kb / "game_ops_benchmarks.md").write_text(
        "# Star Blade JP Benchmarks\nUNIQUE_STAR_BLADE_BENCHMARK_MARKER\n",
        encoding="utf-8",
    )
    (sb_kb / "internal_docs" / "cs_vip_retention_sop.md").write_text(
        "# Star Blade VIP Retention SOP\nCompensate 500 Star Gems for VIP SLA breaches.\n",
        encoding="utf-8",
    )
    (sb_kb / "internal_docs" / "auto_insights_log.md").write_text(
        "# Star Blade Auto Insights\n",
        encoding="utf-8",
    )


def test_second_game_zero_code_isolation_via_game_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching GAME_ID=star_blade isolates config, KB, ReAct search, and HITL PR path."""
    _setup_two_tenant_workspace(tmp_path)
    monkeypatch.setattr(tenant_config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("GAME_ID", "star_blade")

    sb_cfg = tenant_config.load_tenant_config()
    assert sb_cfg.game_id == "star_blade"
    assert sb_cfg.display_name == "Star Blade"
    assert sb_cfg.focus_stages == ("RAID_99",)
    assert sb_cfg.alert_thresholds["dau_drop_pct"] == 12.0
    assert sb_cfg.appstore_watchlist_keywords == ("Star Blade", "Mecha RPG")
    assert sb_cfg.auto_insights_log_relpath == (
        "games/star_blade/knowledge_base/internal_docs/auto_insights_log.md"
    )

    # text_to_sql_demo.load_knowledge_base() reads ONLY star_blade docs
    sb_kb_text = text_to_sql_demo.load_knowledge_base()
    assert "UNIQUE_STAR_BLADE_BENCHMARK_MARKER" in sb_kb_text
    assert "Compensate 500 Star Gems" in sb_kb_text
    assert "UNIQUE_CHRONO_BENCHMARK_MARKER" not in sb_kb_text
    assert "UNIQUE_CHRONO_VIP_SOP" not in sb_kb_text

    # Explicit game_id overrides GAME_ID env var without leaking star_blade content
    cq_kb_text = text_to_sql_demo.load_knowledge_base(game_id="chrono_quest")
    assert "UNIQUE_CHRONO_BENCHMARK_MARKER" in cq_kb_text
    assert "UNIQUE_STAR_BLADE_BENCHMARK_MARKER" not in cq_kb_text

    # ReAct toolkit search_internal_knowledge picks up star_blade KB dynamically
    toolkit = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id="ci-dummy-project",
    )
    search_res = toolkit.search_internal_knowledge("Star Gems")
    assert "Compensate 500 Star Gems" in search_res
    assert "UNIQUE_CHRONO_VIP_SOP" not in search_res

    # daily_report_agent.generate_daily_report prompt receives star_blade KB only
    captured_prompts: list[str] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
    ) -> text_to_sql_demo.LLMResult:
        captured_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="# Star Blade Daily Report",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(daily_report_agent, "call_llm_with_meta", _fake_call_llm_with_meta)
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Star Blade** — Studio",
    )
    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-06",
        generated_at_jst="2026-12-06 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-06", "dau": 5000}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="Normal",
            executed=False,
        ),
    )
    assert len(captured_prompts) == 1
    assert "UNIQUE_STAR_BLADE_BENCHMARK_MARKER" in captured_prompts[0]
    assert "UNIQUE_CHRONO_BENCHMARK_MARKER" not in captured_prompts[0]

    # daily_report_agent.propose_kb_update writes to star_blade log and links star_blade relpath
    pr_body_path = tmp_path / "reports" / "kb_pr_body.md"
    proposed = daily_report_agent.propose_kb_update(
        insight={
            "should_update_kb": True,
            "confidence": 0.91,
            "title": "RAID_99 balance spike",
            "category": "anomaly_postmortem",
            "evidence_metrics": "DAU=5000, stage=RAID_99",
            "insight_markdown": "RAID_99 showed elevated fail rate; monitor DAU=5000 cohort.",
        },
        report_date_jst="2026-12-06",
        pr_body_path=pr_body_path,
        has_market_baseline=True,
    )
    assert proposed is True
    sb_log = (
        tmp_path
        / "games"
        / "star_blade"
        / "knowledge_base"
        / "internal_docs"
        / "auto_insights_log.md"
    ).read_text(encoding="utf-8")
    cq_log = (
        tmp_path
        / "games"
        / "chrono_quest"
        / "knowledge_base"
        / "internal_docs"
        / "auto_insights_log.md"
    ).read_text(encoding="utf-8")
    assert "RAID_99 balance spike" in sb_log
    assert "RAID_99 balance spike" not in cq_log

    pr_body = pr_body_path.read_text(encoding="utf-8")
    assert "games/star_blade/knowledge_base/internal_docs/auto_insights_log.md" in pr_body
    assert "ai_demo/knowledge_base" not in pr_body


def test_text_to_sql_demo_backward_compatible_module_path_monkeypatch(tmp_path: Path) -> None:
    """Preserve support if a test monkeypatches KNOWLEDGE_BASE_DIR/GAME_OPS_BENCHMARKS_PATH."""
    custom_kb = tmp_path / "custom_kb"
    custom_internal = custom_kb / "internal_docs"
    custom_internal.mkdir(parents=True)
    (custom_kb / "game_ops_benchmarks.md").write_text("CUSTOM_BENCH", encoding="utf-8")
    (custom_internal / "custom_sop.md").write_text("CUSTOM_SOP", encoding="utf-8")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(text_to_sql_demo, "KNOWLEDGE_BASE_DIR", custom_kb)
        loaded = text_to_sql_demo.load_knowledge_base()
        assert "CUSTOM_BENCH" in loaded
        assert "CUSTOM_SOP" in loaded


@pytest.mark.parametrize(
    "bad_game_id",
    [
        "../escape",
        "../../etc/passwd",
        "chrono/quest",
        "chrono-quest",
        "123_game",
        "unregistered_game",
    ],
)
def test_invalid_or_unregistered_game_id_rejected(
    bad_game_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject path-traversal, non-snake_case, and unregistered game_id values with ValueError."""
    with pytest.raises(ValueError):
        tenant_config.load_tenant_config(bad_game_id)

    monkeypatch.setenv("GAME_ID", bad_game_id)
    with pytest.raises(ValueError):
        tenant_config.load_tenant_config()


def test_tenant_config_rejects_kb_path_traversal_and_mismatched_config(tmp_path: Path) -> None:
    """Reject knowledge_base_dir escaping tenant dir, missing config.yaml, or game_id mismatch."""
    games_root = tmp_path / "games"
    games_root.mkdir(parents=True)
    (games_root / "registry.yaml").write_text(
        yaml.safe_dump(
            {
                "games": [
                    {
                        "game_id": "bad_kb_game",
                        "display_name": "Bad KB Game",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "bad_kb_game",
                    },
                    {
                        "game_id": "missing_cfg_game",
                        "display_name": "Missing Config",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "missing_cfg_game",
                    },
                    {
                        "game_id": "mismatch_game",
                        "display_name": "Mismatch",
                        "region": "asia-northeast1",
                        "enabled": True,
                        "github_environment": "mismatch_game",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    # 1. Path traversal in knowledge_base_dir
    bad_dir = games_root / "bad_kb_game"
    bad_dir.mkdir(parents=True)
    (bad_dir / "config.yaml").write_text(
        yaml.safe_dump({"game_id": "bad_kb_game", "knowledge_base_dir": "../../secret"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="escapes tenant directory"):
        tenant_config.load_tenant_config("bad_kb_game", project_root=tmp_path)

    # 2. Absolute path in knowledge_base_dir
    (bad_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "game_id": "bad_kb_game",
                "knowledge_base_dir": str((tmp_path / "abs_kb").resolve()),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="absolute paths are not allowed"):
        tenant_config.load_tenant_config("bad_kb_game", project_root=tmp_path)

    # 3. Missing config.yaml
    with pytest.raises(FileNotFoundError):
        tenant_config.load_tenant_config("missing_cfg_game", project_root=tmp_path)

    # 4. Mismatched game_id inside config.yaml
    mismatch_dir = games_root / "mismatch_game"
    mismatch_dir.mkdir(parents=True)
    (mismatch_dir / "config.yaml").write_text(
        yaml.safe_dump({"game_id": "other_game", "knowledge_base_dir": "knowledge_base"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="game_id mismatch"):
        tenant_config.load_tenant_config("mismatch_game", project_root=tmp_path)


def test_no_hardcoded_legacy_kb_paths_and_container_wiring() -> None:
    """Verify ai_demo/, workflows, and docs drop legacy KB paths and pass GAME_ID."""
    for py_path in sorted((PROJECT_ROOT / "ai_demo").glob("*.py")):
        content = py_path.read_text(encoding="utf-8")
        assert "ai_demo/knowledge_base" not in content, (
            f"Hardcoded legacy KB path found in {py_path}"
        )
        assert 'parent / "knowledge_base"' not in content, (
            f"Hardcoded local KB path found in {py_path}"
        )
        assert '_APP_DIR / "knowledge_base"' not in content, (
            f"Hardcoded _APP_DIR KB path found in {py_path}"
        )

    daily_wf = (PROJECT_ROOT / ".github" / "workflows" / "daily_liveops_report.yml").read_text(
        encoding="utf-8"
    )
    assert "ai_demo/knowledge_base" not in daily_wf
    assert (
        "games/${{ matrix.game_id }}/knowledge_base/internal_docs/auto_insights_log.md" in daily_wf
    )

    readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "ai_demo/knowledge_base" not in readme_text
    assert "games/chrono_quest/knowledge_base" in readme_text

    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY games/ ./games/" in dockerfile_text

    compose_data = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert (
        compose_data["services"]["agent-ui"]["environment"]["GAME_ID"] == "${GAME_ID:-chrono_quest}"
    )


def test_aether_chronicle_real_tenant_onboarding_zero_code_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real aether_chronicle config and KB load cleanly via GAME_ID with zero chrono_quest leak."""
    aether_dir = GAMES_DIR / "aether_chronicle"
    aether_config_path = aether_dir / "config.yaml"
    aether_kb_dir = aether_dir / "knowledge_base"

    assert aether_config_path.is_file(), f"Missing tenant config: {aether_config_path}"
    cfg_raw = _assert_yaml_non_sensitive(aether_config_path)

    registry = tenant_config.load_registry(REGISTRY_PATH)
    assert "aether_chronicle" in registry
    reg_entry = registry["aether_chronicle"]
    assert reg_entry["enabled"] is False
    assert reg_entry["region"] == "asia-northeast1"

    assert cfg_raw["game_id"] == "aether_chronicle"
    assert cfg_raw["display_name"] == reg_entry["display_name"] == "Aether Chronicle"
    assert cfg_raw["base_currency"] == "JPY"
    assert cfg_raw["timezone"] == "Asia/Tokyo"
    assert cfg_raw["focus_stages"] == ["RAID_03", "RAID_05", "ABYSS_07"]

    expected_kb_docs = (
        aether_kb_dir / "game_ops_benchmarks.md",
        aether_kb_dir / "internal_docs" / "cs_vip_retention_sop.md",
        aether_kb_dir / "internal_docs" / "auto_insights_log.md",
    )
    for doc_path in expected_kb_docs:
        assert doc_path.is_file(), f"Missing aether_chronicle KB doc: {doc_path}"
        assert doc_path.read_text(encoding="utf-8").strip() != ""

    monkeypatch.setenv("GAME_ID", "aether_chronicle")
    resolved_cfg = tenant_config.load_tenant_config()
    assert resolved_cfg.game_id == "aether_chronicle"
    assert resolved_cfg.display_name == "Aether Chronicle"
    assert resolved_cfg.focus_stages == ("RAID_03", "RAID_05", "ABYSS_07")
    assert resolved_cfg.alert_thresholds["dau_drop_pct"] == 12.0
    assert resolved_cfg.alert_thresholds["revenue_drop_pct"] == 18.0
    assert resolved_cfg.alert_thresholds["churn_critical_probability"] == 0.70
    assert resolved_cfg.alert_thresholds["stage_fail_rate_warn"] == 0.45
    assert resolved_cfg.auto_insights_log_relpath == (
        "games/aether_chronicle/knowledge_base/internal_docs/auto_insights_log.md"
    )

    kb_text = text_to_sql_demo.load_knowledge_base()
    for expected_marker in (
        "Aether Chronicle",
        "RAID_03",
        "ABYSS_07",
        "星晶石",
        "AETHER_VIP_TIER_S",
        "星晶石 5,000 上限",
        "2 小时 SLA",
    ):
        assert expected_marker in kb_text
    for forbidden_overlap in ("Chrono Quest", "chrono_quest", "STG_08", "STG_12", "クロノストーン"):
        assert forbidden_overlap not in kb_text

    toolkit = react_liveops_agent.LiveOpsToolkit(
        bq_client=MagicMock(),
        project_id="ci-dummy-project",
    )
    sop_hit = toolkit.search_internal_knowledge("AETHER_VIP_TIER_S")
    assert "AETHER_VIP_TIER_S" in sop_hit
    assert "星晶石 5,000 上限" in sop_hit
    assert "Chrono Quest" not in sop_hit

    captured_prompts: list[str] = []

    def _fake_call_llm_with_meta(
        prompt: str,
        temperature: float = 0.0,
    ) -> text_to_sql_demo.LLMResult:
        del temperature
        captured_prompts.append(prompt)
        return text_to_sql_demo.LLMResult(
            text="# Aether Chronicle Daily Report",
            provider="gemini",
            model=text_to_sql_demo.DEFAULT_GEMINI_MODEL,
            used_fallback=False,
        )

    monkeypatch.setattr(daily_report_agent, "call_llm_with_meta", _fake_call_llm_with_meta)
    monkeypatch.setattr(
        daily_report_agent,
        "fetch_jp_appstore_top_grossing_games",
        lambda limit=20: "1. **Aether Chronicle** — Studio",
    )
    daily_report_agent.generate_daily_report(
        report_date_jst="2026-12-08",
        generated_at_jst="2026-12-08 09:00 JST",
        kpi_rows=[{"metric_date_jst": "2026-12-08", "dau": 8000}],
        high_risk_rows=[],
        drilldown=daily_report_agent.DrilldownResult(
            needs_drilldown=False,
            reason="Normal",
            executed=False,
        ),
    )
    assert len(captured_prompts) == 1
    assert "Aether Chronicle" in captured_prompts[0]
    assert "RAID_03" in captured_prompts[0]
    assert "Chrono Quest" not in captured_prompts[0]
