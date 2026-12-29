"""Offline tests for dbt environment isolation, CI cleanup, and GitHub Actions workflows."""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import jinja2
import pytest
import yaml
from google.api_core.exceptions import GoogleAPIError
from google.cloud.bigquery.dataset import DatasetListItem

from scripts import cleanup_ci_datasets

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DBT_DIR = PROJECT_ROOT / "dbt_project"
DBT_PROJECT_YML_PATH = DBT_DIR / "dbt_project.yml"
PROFILES_PATH = DBT_DIR / "profiles" / "profiles.yml"
MACRO_PATH = DBT_DIR / "macros" / "generate_schema_name.sql"
SOURCES_PATH = DBT_DIR / "models" / "staging" / "sources.yml"
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _workflow_on_block(workflow: dict) -> dict:
    """Handle PyYAML parsing unquoted `on:` as boolean True."""
    on_block = workflow.get("on")
    if on_block is None:
        on_block = workflow.get(True)
    assert isinstance(on_block, dict), "Workflow must define an 'on' trigger block."
    return on_block


def _step_by_name(steps: list[dict], name_substring: str) -> dict:
    matches = [s for s in steps if name_substring in str(s.get("name", ""))]
    assert len(matches) == 1, f"Expected 1 step matching {name_substring!r}, got {len(matches)}."
    return matches[0]


# ---------------------------------------------------------------------------
# 1. dbt profiles & deprecated files
# ---------------------------------------------------------------------------


def test_deprecated_dbt_profile_files_removed() -> None:
    """Legacy profiles, old dbt CI workflow, and ai_sql_reviewer.py must be removed."""
    assert not (DBT_DIR / "ci_profiles").exists()
    assert not (DBT_DIR / "ci_profiles" / "profiles.yml").exists()
    assert not (DBT_DIR / "profiles.yml.example").exists()
    assert not (WORKFLOWS_DIR / "dbt_ci_and_ai_review.yml").exists()
    assert not (PROJECT_ROOT / ".github" / "scripts" / "ai_sql_reviewer.py").exists()


def test_dbt_profiles_env_isolation_and_cost_guardrails() -> None:
    """Verify dev/ci/prod outputs, env_var usage, and BigQuery maximum_bytes_billed limits."""
    assert PROFILES_PATH.is_file(), f"Missing profile file: {PROFILES_PATH}"
    raw_text = PROFILES_PATH.read_text(encoding="utf-8")
    parsed = _load_yaml(PROFILES_PATH)

    assert "chrono_quest" in parsed
    profile = parsed["chrono_quest"]
    assert profile["target"] == "dev"

    outputs = profile["outputs"]
    assert set(outputs.keys()) == {"dev", "ci", "prod"}

    for env_name, cfg in outputs.items():
        assert cfg["type"] == "bigquery", f"{env_name} must use bigquery adapter"
        assert cfg["method"] == "oauth", f"{env_name} must use oauth/ADC auth"
        assert cfg["project"] == "{{ env_var('GCP_PROJECT_ID') }}"
        assert cfg["location"] == "asia-northeast1"
        assert cfg["threads"] == 4
        assert cfg["timeout_seconds"] == 300
        assert cfg["priority"] == "interactive"
        assert "keyfile" not in cfg

    assert outputs["dev"]["dataset"] == "dev_{{ env_var('DBT_USER', 'local') }}"
    assert outputs["dev"]["maximum_bytes_billed"] == 5_368_709_120  # 5 GB

    assert outputs["ci"]["dataset"] == "ci_pr_{{ env_var('DBT_PR_NUMBER', '0') }}"
    assert outputs["ci"]["maximum_bytes_billed"] == 1_073_741_824  # 1 GB

    assert outputs["prod"]["dataset"] == "staging"

    # Ensure no hardcoded GCP project IDs or key tokens leak into profiles.yml
    for forbidden in ("AIza", "sk-", "-----BEGIN", ".iam.gserviceaccount.com"):
        assert forbidden not in raw_text


# ---------------------------------------------------------------------------
# 2. generate_schema_name macro & sources.yml
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target_name", "target_schema", "custom_schema", "expected"),
    [
        ("prod", "staging", "staging", "staging"),
        ("prod", "staging", "analytics_marts", "analytics_marts"),
        ("prod", "staging", "raw_game_ops", "raw_game_ops"),
        ("prod", "staging", " analytics_marts ", "analytics_marts"),
        ("prod", "staging", None, "staging"),
        ("dev", "dev_alice", "staging", "dev_alice_staging"),
        ("dev", "dev_alice", "analytics_marts", "dev_alice_analytics_marts"),
        ("dev", "dev_alice", None, "dev_alice"),
        ("ci", "ci_pr_42", "staging", "ci_pr_42_staging"),
        ("ci", "ci_pr_42", "analytics_marts", "ci_pr_42_analytics_marts"),
        ("ci", "ci_pr_42", None, "ci_pr_42"),
    ],
)
def test_generate_schema_name_macro_env_routing(
    target_name: str,
    target_schema: str,
    custom_schema: str | None,
    expected: str,
) -> None:
    """Render generate_schema_name macro with Jinja2 to verify prod vs dev/ci routing."""
    macro_src = MACRO_PATH.read_text(encoding="utf-8")
    env = jinja2.Environment()
    template = env.from_string(macro_src + "\n{{ generate_schema_name(custom_schema_name, none) }}")
    rendered = template.render(
        target=SimpleNamespace(name=target_name, schema=target_schema),
        custom_schema_name=custom_schema,
    )
    assert rendered.strip() == expected


def test_sources_yml_uses_schema_vars_with_defaults() -> None:
    """Ensure raw_market and raw_game_ops schemas are parameterized via dbt var()."""
    parsed = _load_yaml(SOURCES_PATH)
    sources_by_name = {entry["name"]: entry for entry in parsed["sources"]}

    assert sources_by_name["raw_market"]["schema"] == "{{ var('raw_market_schema', 'raw_market') }}"
    assert (
        sources_by_name["raw_game_ops"]["schema"]
        == "{{ var('raw_game_ops_schema', 'raw_game_ops') }}"
    )


def test_dbt_project_seed_tag_and_schema_layering() -> None:
    """Verify raw mock seeds and reference dimension seeds use isolated schemas and tags."""
    parsed = _load_yaml(DBT_PROJECT_YML_PATH)
    seeds_cfg = parsed["seeds"]["chrono_quest"]

    # Must not attach raw_mock_seed globally at seeds.chrono_quest where dbt appends list configs.
    assert "raw_mock_seed" not in (seeds_cfg.get("+tags") or [])

    raw_mock_seeds = ("raw_users", "raw_events", "raw_payments", "raw_cs_tickets")
    for seed_name in raw_mock_seeds:
        cfg = seeds_cfg[seed_name]
        assert cfg["+schema"] == "raw_game_ops"
        assert cfg["+tags"] == ["raw_mock_seed"]
        assert isinstance(cfg["+column_types"], dict)

    dim_games_cfg = seeds_cfg["dim_games_seed"]
    assert dim_games_cfg["+schema"] == "staging"
    assert dim_games_cfg["+tags"] == ["reference_seed"]
    assert dim_games_cfg["+column_types"] == {
        "game_id": "string",
        "display_name": "string",
        "region": "string",
        "enabled": "bool",
        "github_environment": "string",
        "base_currency": "string",
        "timezone": "string",
    }

    dim_fx_cfg = seeds_cfg["dim_fx_rates_seed"]
    assert dim_fx_cfg["+schema"] == "staging"
    assert dim_fx_cfg["+tags"] == ["reference_seed"]
    assert dim_fx_cfg["+column_types"] == {
        "rate_date_jst": "date",
        "currency": "string",
        "fx_rate_to_jpy": "numeric",
        "source_name": "string",
    }


# ---------------------------------------------------------------------------
# 3. scripts/cleanup_ci_datasets.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dataset_id", "expected_allowed"),
    [
        ("ci_pr_1_staging", True),
        ("ci_pr_42_analytics_marts", True),
        ("ci_pr_999_dbt_test__audit", True),
        ("ci_pr_0_raw_game_ops", True),
        ("staging", False),
        ("analytics_marts", False),
        ("raw_game_ops", False),
        ("raw_market", False),
        ("dev_alice_staging", False),
        ("dev_local_analytics_marts", False),
        ("ci_pr_42", False),
        ("ci_pr_abc_staging", False),
        ("ci_pr_42_Staging", False),
        ("prod_ci_pr_42_staging", False),
        ("", False),
    ],
)
def test_cleanup_allowlist_protects_prod_dev_and_malformed_datasets(
    dataset_id: str,
    expected_allowed: bool,
) -> None:
    """Strict allowlist must accept only ^ci_pr_[0-9]+_[a-z0-9_]+$ datasets."""
    assert cleanup_ci_datasets.is_safe_ci_dataset(dataset_id) is expected_allowed


def _make_dataset_list_item(project_id: str, dataset_id: str) -> DatasetListItem:
    return DatasetListItem(
        {
            "datasetReference": {
                "projectId": project_id,
                "datasetId": dataset_id,
            }
        }
    )


def test_cleanup_pr_number_mode_only_deletes_matching_pr_and_never_protected() -> None:
    """PR mode deletes only ci_pr_<N>_* matching the allowlist and protects prod/dev datasets."""
    project_id = "ci-dummy-project"
    client = MagicMock()
    client.list_datasets.return_value = [
        _make_dataset_list_item(project_id, "raw_game_ops"),
        _make_dataset_list_item(project_id, "raw_market"),
        _make_dataset_list_item(project_id, "staging"),
        _make_dataset_list_item(project_id, "analytics_marts"),
        _make_dataset_list_item(project_id, "dev_alice_staging"),
        _make_dataset_list_item(project_id, "ci_pr_42"),
        _make_dataset_list_item(project_id, "ci_pr_42_staging"),
        _make_dataset_list_item(project_id, "ci_pr_42_analytics_marts"),
        _make_dataset_list_item(project_id, "ci_pr_99_staging"),
    ]

    summary = cleanup_ci_datasets.cleanup_ci_datasets(client, project_id, pr_number=42)

    assert summary.targeted == ("ci_pr_42_analytics_marts", "ci_pr_42_staging")
    assert summary.deleted == ("ci_pr_42_analytics_marts", "ci_pr_42_staging")
    assert summary.failed == ()

    deleted_refs = [call.args[0] for call in client.delete_dataset.call_args_list]
    assert deleted_refs == [
        f"{project_id}.ci_pr_42_analytics_marts",
        f"{project_id}.ci_pr_42_staging",
    ]
    for call in client.delete_dataset.call_args_list:
        assert call.kwargs == {"delete_contents": True, "not_found_ok": True}

    for protected in (
        f"{project_id}.staging",
        f"{project_id}.analytics_marts",
        f"{project_id}.raw_game_ops",
        f"{project_id}.raw_market",
        f"{project_id}.dev_alice_staging",
        f"{project_id}.ci_pr_99_staging",
        f"{project_id}.ci_pr_42",
    ):
        assert protected not in deleted_refs


def test_cleanup_stale_hours_mode_filters_by_72h_and_uses_get_dataset() -> None:
    """Stale mode queries Dataset metadata for allowlisted CI datasets and enforces 72h cutoff."""
    project_id = "ci-dummy-project"
    now_utc = datetime.datetime(2026, 12, 5, 12, 0, 0, tzinfo=datetime.UTC)

    client = MagicMock()
    client.list_datasets.return_value = [
        _make_dataset_list_item(project_id, "staging"),
        _make_dataset_list_item(project_id, "analytics_marts"),
        _make_dataset_list_item(project_id, "raw_game_ops"),
        _make_dataset_list_item(project_id, "raw_market"),
        _make_dataset_list_item(project_id, "dev_alice_staging"),
        _make_dataset_list_item(project_id, "ci_pr_10_staging"),
        _make_dataset_list_item(project_id, "ci_pr_11_analytics_marts"),
        _make_dataset_list_item(project_id, "ci_pr_12_staging"),
        _make_dataset_list_item(project_id, "ci_pr_13_staging"),
    ]

    metadata_by_id = {
        "ci_pr_10_staging": SimpleNamespace(
            created=now_utc - datetime.timedelta(hours=73),
            modified=now_utc - datetime.timedelta(hours=73),
        ),
        "ci_pr_11_analytics_marts": SimpleNamespace(
            created=None,
            modified=now_utc - datetime.timedelta(hours=80),
        ),
        "ci_pr_12_staging": SimpleNamespace(
            created=now_utc - datetime.timedelta(hours=71),
            modified=now_utc - datetime.timedelta(hours=71),
        ),
        "ci_pr_13_staging": SimpleNamespace(created=None, modified=None),
    }
    client.get_dataset.side_effect = lambda ref: metadata_by_id[ref.dataset_id]

    summary = cleanup_ci_datasets.cleanup_ci_datasets(
        client,
        project_id,
        stale_hours=72,
        now_utc=now_utc,
    )

    # Protected/dev datasets must never even be inspected via get_dataset
    inspected_ids = {call.args[0].dataset_id for call in client.get_dataset.call_args_list}
    assert inspected_ids == {
        "ci_pr_10_staging",
        "ci_pr_11_analytics_marts",
        "ci_pr_12_staging",
        "ci_pr_13_staging",
    }

    assert summary.deleted == ("ci_pr_10_staging", "ci_pr_11_analytics_marts")
    deleted_refs = [call.args[0] for call in client.delete_dataset.call_args_list]
    assert deleted_refs == [
        f"{project_id}.ci_pr_10_staging",
        f"{project_id}.ci_pr_11_analytics_marts",
    ]


def test_cleanup_dry_run_makes_no_delete_calls() -> None:
    """Dry-run mode must list matched datasets without invoking delete_dataset."""
    project_id = "ci-dummy-project"
    client = MagicMock()
    client.list_datasets.return_value = [
        _make_dataset_list_item(project_id, "ci_pr_7_staging"),
        _make_dataset_list_item(project_id, "staging"),
    ]

    summary = cleanup_ci_datasets.cleanup_ci_datasets(
        client,
        project_id,
        pr_number=7,
        dry_run=True,
    )

    assert summary.targeted == ("ci_pr_7_staging",)
    assert summary.deleted == ()
    assert summary.dry_run is True
    client.delete_dataset.assert_not_called()


def test_cleanup_handles_delete_error_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deletion failures are caught, logged, do not halt other targets, and exit with code 1."""
    project_id = "ci-dummy-project"
    client = MagicMock()
    client.list_datasets.return_value = [
        _make_dataset_list_item(project_id, "ci_pr_5_analytics_marts"),
        _make_dataset_list_item(project_id, "ci_pr_5_staging"),
    ]
    client.delete_dataset.side_effect = [GoogleAPIError("transient failure"), None]

    monkeypatch.setattr(cleanup_ci_datasets.bigquery, "Client", lambda project: client)
    monkeypatch.setenv("GCP_PROJECT_ID", project_id)

    with pytest.raises(SystemExit) as exc_info:
        cleanup_ci_datasets.main(["--pr-number", "5"])

    assert exc_info.value.code == 1
    assert client.delete_dataset.call_count == 2


def test_cleanup_cli_requires_project_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI exits with status 1 when neither --project-id nor GCP_PROJECT_ID is set."""
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        cleanup_ci_datasets.main(["--stale-hours", "72"])
    assert exc_info.value.code == 1


@pytest.mark.parametrize("bad_args", [["--pr-number", "-1"], ["--stale-hours", "-5"]])
def test_cleanup_cli_rejects_negative_inputs(
    bad_args: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative --pr-number or --stale-hours must exit with code 1."""
    monkeypatch.setenv("GCP_PROJECT_ID", "ci-dummy-project")
    with pytest.raises(SystemExit) as exc_info:
        cleanup_ci_datasets.main(bad_args)
    assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# 4. GitHub Actions Workflows
# ---------------------------------------------------------------------------


def test_ci_dbt_slim_workflow_structure_and_slim_ci_logic() -> None:
    """Verify ci_dbt_slim.yml triggers, game discovery matrix, Slim CI --defer, and LLM review."""
    wf = _load_yaml(WORKFLOWS_DIR / "ci_dbt_slim.yml")
    on_block = _workflow_on_block(wf)

    assert on_block["pull_request"]["branches"] == ["main"]
    expected_paths = {
        "dbt_project/**",
        "games/registry.yaml",
        "AGENTS.md",
        ".github/workflows/ci_dbt_slim.yml",
        ".github/scripts/llm_sql_reviewer.py",
    }
    assert expected_paths.issubset(set(on_block["pull_request"]["paths"]))
    assert "workflow_dispatch" in on_block

    jobs = wf["jobs"]
    assert set(jobs.keys()) == {"discover-games", "dbt-slim-ci", "llm-sql-review"}

    discover = jobs["discover-games"]
    assert "matrix" in discover["outputs"]
    assert "has_games" in discover["outputs"]
    discover_step = _step_by_name(discover["steps"], "matrix")
    assert "games/registry.yaml" in discover_step["run"]
    assert "yaml.safe_load" in discover_step["run"]
    assert "enabled" in discover_step["run"]
    assert "game_slug" in discover_step["run"]

    slim = jobs["dbt-slim-ci"]
    assert slim["needs"] == "discover-games"
    assert slim["if"] == "needs.discover-games.outputs.has_games == 'true'"
    assert slim["strategy"]["fail-fast"] is False
    assert slim["strategy"]["matrix"]["include"] == (
        "${{ fromJson(needs.discover-games.outputs.matrix) }}"
    )
    assert slim["environment"] == "${{ matrix.github_environment }}"
    assert slim["permissions"] == {"contents": "read", "id-token": "write"}

    slim_steps = slim["steps"]
    auth_step = _step_by_name(slim_steps, "Authenticate to Google Cloud")
    assert auth_step["with"]["workload_identity_provider"] == "${{ secrets.GCP_WIF_PROVIDER }}"
    assert auth_step["with"]["service_account"] == "${{ secrets.GCP_CI_SERVICE_ACCOUNT }}"
    assert any(s.get("uses") == "google-github-actions/setup-gcloud@v2" for s in slim_steps)

    pull_step = _step_by_name(slim_steps, "Pull prod dbt manifest")
    assert (
        "gs://${GCP_PROJECT_ID}-${GAME_SLUG}-dbt-artifacts/prod/manifest.json" in pull_step["run"]
    )
    assert '"${GITHUB_WORKSPACE}/dbt_project/prod_artifacts/manifest.json"' in pull_step["run"]
    assert "has_manifest=true" in pull_step["run"]
    assert "has_manifest=false" in pull_step["run"]
    assert "首次无 prod manifest，自动退回全量构建" in pull_step["run"]

    defer_step = _step_by_name(slim_steps, "state:modified+")
    assert "has_manifest == 'true'" in defer_step["if"]
    assert defer_step["env"]["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"
    assert "DBT_PR_NUMBER" in defer_step["env"]
    assert defer_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    for token in (
        "--profiles-dir dbt_project/profiles",
        "--project-dir dbt_project",
        "--target ci",
        "--select state:modified+",
        "--defer",
        '--state "${GITHUB_WORKSPACE}/dbt_project/prod_artifacts"',
        "--exclude tag:raw_mock_seed",
        '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"',
    ):
        assert token in defer_step["run"]
    assert "--state dbt_project/prod_artifacts" not in defer_step["run"]
    assert "--exclude resource_type:seed" not in defer_step["run"]

    fallback_step = _step_by_name(slim_steps, "full build fallback")
    assert "has_manifest != 'true'" in fallback_step["if"]
    assert fallback_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "--profiles-dir dbt_project/profiles" in fallback_step["run"]
    assert "--project-dir dbt_project" in fallback_step["run"]
    assert "--target ci" in fallback_step["run"]
    assert "--exclude tag:raw_mock_seed" in fallback_step["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in fallback_step["run"]
    assert "--exclude resource_type:seed" not in fallback_step["run"]
    assert "--defer" not in fallback_step["run"]

    review = jobs["llm-sql-review"]
    assert review["name"] == "LLM SQL Governance Review"
    assert review["if"] == "github.event_name == 'pull_request'"
    assert review["permissions"] == {"contents": "read", "pull-requests": "write"}
    checkout_step = _step_by_name(review["steps"], "Checkout")
    assert checkout_step["with"]["fetch-depth"] == 0

    diff_step = _step_by_name(review["steps"], "Extract SQL and YAML diff")
    assert diff_step["env"]["BASE_REF"] == "${{ github.base_ref }}"
    assert "origin/${BASE_REF}...HEAD" in diff_step["run"]

    reviewer_step = _step_by_name(review["steps"], "Run LLM SQL Governance Reviewer")
    assert reviewer_step["env"]["LLM_PROVIDER"] == "${{ vars.LLM_PROVIDER || 'gemini' }}"
    assert reviewer_step["env"]["GEMINI_API_KEY"] == "${{ secrets.GEMINI_API_KEY }}"
    assert reviewer_step["env"]["DEEPSEEK_API_KEY"] == "${{ secrets.DEEPSEEK_API_KEY }}"
    assert ".github/scripts/llm_sql_reviewer.py" in reviewer_step["run"]
    assert any("gh pr comment" in s.get("run", "") for s in review["steps"])


def test_ci_dbt_cleanup_workflow_structure() -> None:
    """Verify ci_dbt_cleanup.yml triggers, matrix discovery, WIF auth, and cleanup invocation."""
    wf = _load_yaml(WORKFLOWS_DIR / "ci_dbt_cleanup.yml")
    on_block = _workflow_on_block(wf)

    assert on_block["pull_request"]["types"] == ["closed"]
    assert on_block["schedule"] == [{"cron": "0 18 * * *"}]
    assert "pr_number" in on_block["workflow_dispatch"]["inputs"]
    assert "stale_hours" in on_block["workflow_dispatch"]["inputs"]

    jobs = wf["jobs"]
    assert set(jobs.keys()) == {"discover-games", "cleanup-ci-datasets"}

    cleanup = jobs["cleanup-ci-datasets"]
    assert cleanup["needs"] == "discover-games"
    assert cleanup["if"] == "needs.discover-games.outputs.has_games == 'true'"
    assert cleanup["environment"] == "${{ matrix.github_environment }}"
    assert cleanup["permissions"] == {"contents": "read", "id-token": "write"}

    auth_step = _step_by_name(cleanup["steps"], "Authenticate to Google Cloud")
    assert auth_step["with"]["service_account"] == "${{ secrets.GCP_CI_SERVICE_ACCOUNT }}"

    run_step = _step_by_name(cleanup["steps"], "Clean up ephemeral BigQuery CI datasets")
    assert run_step["env"]["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"
    assert "scripts/cleanup_ci_datasets.py" in run_step["run"]
    assert "--pr-number" in run_step["run"]
    assert "--stale-hours" in run_step["run"]


def test_daily_liveops_report_workflow_matrix_prod_target_and_manifest_upload() -> None:
    """Verify daily_liveops_report.yml uses matrix discovery, prod target, and uploads manifest."""
    wf = _load_yaml(WORKFLOWS_DIR / "daily_liveops_report.yml")
    jobs = wf["jobs"]
    assert set(jobs.keys()) == {
        "discover-games",
        "simulate-game-data",
        "ingest-and-transform-market",
        "build-core-marts",
        "refresh-ml-forecasts",
        "daily-liveops-report",
    }
    assert wf["concurrency"] == {"group": "daily-liveops-report", "cancel-in-progress": False}

    ingest = jobs["ingest-and-transform-market"]
    assert ingest["needs"] == ["discover-games", "simulate-game-data"]
    # Failed synthetic data must not stop the real App Store ingest.
    assert ingest["if"] == (
        "${{ !cancelled() && needs.discover-games.outputs.has_games == 'true' }}"
    )
    assert ingest["strategy"]["matrix"]["include"] == (
        "${{ fromJson(needs.discover-games.outputs.matrix) }}"
    )
    assert ingest["environment"] == "${{ matrix.github_environment }}"

    ingest_steps = ingest["steps"]
    writer_auth = _step_by_name(ingest_steps, "Writer SA")
    assert writer_auth["with"]["service_account"] == "${{ secrets.GCP_WRITER_SERVICE_ACCOUNT }}"
    assert any(s.get("uses") == "google-github-actions/setup-gcloud@v2" for s in ingest_steps)

    freshness_step = _step_by_name(ingest_steps, "dbt source freshness")
    assert freshness_step["env"]["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"
    assert "--profiles-dir dbt_project/profiles" in freshness_step["run"]
    assert "--project-dir dbt_project" in freshness_step["run"]
    assert "--target prod" in freshness_step["run"]
    assert "::warning::" in freshness_step["run"]

    dbt_run_step = _step_by_name(ingest_steps, "Run dbt market models")
    assert dbt_run_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "--profiles-dir dbt_project/profiles" in dbt_run_step["run"]
    assert "--project-dir dbt_project" in dbt_run_step["run"]
    assert "--target prod" in dbt_run_step["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in dbt_run_step["run"]

    dbt_test_step = _step_by_name(ingest_steps, "Test dbt market models")
    assert dbt_test_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "--profiles-dir dbt_project/profiles" in dbt_test_step["run"]
    assert "--project-dir dbt_project" in dbt_test_step["run"]
    assert "--target prod" in dbt_test_step["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in dbt_test_step["run"]

    snapshot_step = _step_by_name(ingest_steps, "Run dbt snapshots")
    assert snapshot_step["env"]["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"
    assert snapshot_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "dbt snapshot" in snapshot_step["run"]
    assert "--profiles-dir dbt_project/profiles" in snapshot_step["run"]
    assert "--project-dir dbt_project" in snapshot_step["run"]
    assert "--target prod" in snapshot_step["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in snapshot_step["run"]

    core = jobs["build-core-marts"]
    assert core["needs"] == ["discover-games", "ingest-and-transform-market"]
    # A failed App Store ingest must not stop the game's own KPIs from refreshing.
    assert "!cancelled()" in core["if"]
    assert core["environment"] == "${{ matrix.github_environment }}"
    core_steps = core["steps"]
    core_auth = _step_by_name(core_steps, "Writer SA")
    assert core_auth["with"]["service_account"] == "${{ secrets.GCP_WRITER_SERVICE_ACCOUNT }}"
    core_build = _step_by_name(core_steps, "Build & test core dbt models")
    assert core_build["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "dbt build" in core_build["run"]
    assert "--target prod" in core_build["run"]
    assert "--select" not in core_build["run"]
    assert "tag:raw_mock_seed" in core_build["run"]
    assert "source:analytics_marts_ml+" in core_build["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in core_build["run"]

    # The Slim CI baseline may only be published once everything it describes was built.
    upload_step = _step_by_name(core_steps, "upload prod manifest")
    assert upload_step["if"] == (
        "success() && needs.ingest-and-transform-market.result == 'success'"
    )
    assert upload_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert "dbt compile" in upload_step["run"]
    assert "--target prod" in upload_step["run"]
    assert '--vars "{\\"game_id\\": \\"${GAME_ID}\\"}"' in upload_step["run"]
    assert "dbt_project/target/manifest.json" in upload_step["run"]
    assert (
        "gs://${GCP_PROJECT_ID}-${GAME_SLUG}-dbt-artifacts/prod/manifest.json" in upload_step["run"]
    )

    report = jobs["daily-liveops-report"]
    assert report["needs"] == [
        "discover-games",
        "ingest-and-transform-market",
        "build-core-marts",
        "refresh-ml-forecasts",
    ]
    assert "!cancelled()" in report["if"]
    assert report["strategy"]["matrix"]["include"] == (
        "${{ fromJson(needs.discover-games.outputs.matrix) }}"
    )
    assert report["environment"] == "${{ matrix.github_environment }}"

    reader_auth = _step_by_name(report["steps"], "Reader SA")
    assert reader_auth["with"]["service_account"] == "${{ secrets.GCP_READER_SERVICE_ACCOUNT }}"

    agent_step = _step_by_name(report["steps"], "Run Daily LiveOps Report Agent")
    assert agent_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert agent_step["env"]["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"

    check_kb_step = _step_by_name(report["steps"], "Check Knowledge Base Proposal")
    assert check_kb_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"
    assert (
        "games/${GAME_ID}/knowledge_base/internal_docs/auto_insights_log.md" in check_kb_step["run"]
    )
    assert "ai_demo/knowledge_base" not in check_kb_step["run"]

    pr_step = _step_by_name(report["steps"], "Create Knowledge Base Update PR")
    assert (
        pr_step["with"]["add-paths"]
        == "games/${{ matrix.game_id }}/knowledge_base/internal_docs/auto_insights_log.md"
    )
    assert "ai_demo/knowledge_base" not in (WORKFLOWS_DIR / "daily_liveops_report.yml").read_text(
        encoding="utf-8"
    )


def test_daily_workflow_simulates_data_first_and_refreshes_forecasts() -> None:
    """New jobs use the writer identity, run in order, and never block the daily report."""
    jobs = _load_yaml(WORKFLOWS_DIR / "daily_liveops_report.yml")["jobs"]
    simulate, forecasts = jobs["simulate-game-data"], jobs["refresh-ml-forecasts"]
    for job in (simulate, forecasts):
        auth = _step_by_name(job["steps"], "Writer SA")
        assert auth["with"]["service_account"] == "${{ secrets.GCP_WRITER_SERVICE_ACCOUNT }}"
        assert job["environment"] == "${{ matrix.github_environment }}"
        assert job["permissions"] == {"contents": "read", "id-token": "write"}
        assert job["strategy"]["fail-fast"] is False

    assert simulate["needs"] == "discover-games"
    simulate_step = _step_by_name(simulate["steps"], "Append missing days")
    assert "-m scripts.simulate_daily_game_data" in simulate_step["run"]
    assert simulate_step["env"]["GAME_ID"] == "${{ matrix.game_id }}"

    assert forecasts["needs"] == ["discover-games", "build-core-marts"]
    assert "needs.build-core-marts.result == 'success'" in forecasts["if"]
    train_step = _step_by_name(forecasts["steps"], "Train and score")
    assert "scripts/train_and_score_bqml.py" in train_step["run"]
    test_step = _step_by_name(forecasts["steps"], "Test ML output")
    assert "--select source:analytics_marts_ml+" in test_step["run"]
    assert "--target prod" in test_step["run"]


def test_daily_workflow_retrains_churn_model_only_on_manual_request() -> None:
    """Scheduled runs reuse the churn model; the manual checkbox forces retraining."""
    wf = _load_yaml(WORKFLOWS_DIR / "daily_liveops_report.yml")
    on_block = _workflow_on_block(wf)
    assert on_block["schedule"] == [{"cron": "0 0 * * *"}]
    retrain = on_block["workflow_dispatch"]["inputs"]["retrain_churn_model"]
    assert retrain["type"] == "boolean"
    assert retrain["default"] is False

    train_step = _step_by_name(wf["jobs"]["refresh-ml-forecasts"]["steps"], "Train and score")
    # `inputs` is empty on schedule, so the expression falls back to if-missing.
    assert train_step["env"]["CHURN_TRAINING"] == (
        "${{ inputs.retrain_churn_model && 'always' || 'if-missing' }}"
    )
    assert '--churn-training "${CHURN_TRAINING}"' in train_step["run"]


def test_dbt_parse_accepts_aether_chronicle_game_id_var(tmp_path: Path) -> None:
    """Verify credential-free dbt parse succeeds when --vars overrides game_id."""
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    shutil.copy2(PROFILES_PATH, profiles_dir / "profiles.yml")
    target_dir = tmp_path / "target"
    logs_dir = tmp_path / "logs"

    env = dict(os.environ)
    env["GCP_PROJECT_ID"] = "ci-dummy-project"
    env["DBT_PR_NUMBER"] = "101"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt.cli.main",
            "parse",
            "--profiles-dir",
            str(profiles_dir),
            "--project-dir",
            str(DBT_DIR),
            "--target-path",
            str(target_dir),
            "--log-path",
            str(logs_dir),
            "--target",
            "ci",
            "--vars",
            '{"game_id": "aether_chronicle"}',
            "--no-partial-parse",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"dbt parse failed:\n{result.stdout}\n{result.stderr}"

    manifest = json.loads((target_dir / "manifest.json").read_text(encoding="utf-8"))
    nodes = manifest["nodes"]
    assert "seed.chrono_quest.dim_games_seed" in nodes
    assert "model.chrono_quest.dim_games" in nodes
    assert "model.chrono_quest.stg_events" in nodes
