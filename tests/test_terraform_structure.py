"""Offline structural and security validation tests for modularized Terraform IaC."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TERRAFORM_ROOT = PROJECT_ROOT / "infra" / "terraform"
GAME_PROJECT_MODULE_DIR = TERRAFORM_ROOT / "modules" / "game_project"
CHRONO_QUEST_ROOT_DIR = TERRAFORM_ROOT / "games" / "chrono_quest"
AETHER_CHRONO_ROOT_DIR = TERRAFORM_ROOT / "games" / "aether_chronicle"
INFRA_SCRIPTS_DIR = PROJECT_ROOT / "infra" / "scripts"

CREDENTIAL_SIGNATURES = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_legacy_flat_root_files_removed() -> None:
    """Ensure legacy flat root Terraform files in infra/terraform/ were removed."""
    legacy_files = (
        "main.tf",
        "variables.tf",
        "outputs.tf",
        "versions.tf",
        ".terraform.lock.hcl",
    )
    for filename in legacy_files:
        assert not (TERRAFORM_ROOT / filename).exists(), (
            f"Legacy flat root file should be removed: infra/terraform/{filename}"
        )


def test_game_project_module_files_exist() -> None:
    """Ensure reusable game_project module contains all required files."""
    required = ("versions.tf", "variables.tf", "main.tf", "outputs.tf")
    for filename in required:
        assert (GAME_PROJECT_MODULE_DIR / filename).is_file(), (
            f"Missing module file: infra/terraform/modules/game_project/{filename}"
        )


def test_chrono_quest_root_files_exist_and_backend_gcs() -> None:
    """Ensure chrono_quest root directory has all required files and empty GCS backend."""
    required = (
        "backend.tf",
        "versions.tf",
        "variables.tf",
        "main.tf",
        "outputs.tf",
        "terraform.tfvars.example",
    )
    for filename in required:
        assert (CHRONO_QUEST_ROOT_DIR / filename).is_file(), (
            f"Missing root file: infra/terraform/games/chrono_quest/{filename}"
        )

    backend_tf = _read(CHRONO_QUEST_ROOT_DIR / "backend.tf")
    assert re.search(r'backend\s+"gcs"\s*\{\s*\}', backend_tf), (
        'chrono_quest/backend.tf must declare an empty backend "gcs" {} block'
    )

    main_tf = _read(CHRONO_QUEST_ROOT_DIR / "main.tf")
    assert 'source = "../../modules/game_project"' in main_tf
    assert 'game_id                                 = "chrono_quest"' in main_tf
    assert 'game_display_name                       = "Chrono Quest"' in main_tf
    assert 'region                                  = "asia-northeast1"' in main_tf


def test_module_variables_enforce_region_and_governance_validations() -> None:
    """Verify region restriction to asia-northeast1 and strict tenant variable validations."""
    vars_tf = _read(GAME_PROJECT_MODULE_DIR / "variables.tf")

    assert 'default     = "asia-northeast1"' in vars_tf
    assert 'var.region == "asia-northeast1"' in vars_tf
    assert "^[a-z][a-z0-9_]*$" in vars_tf
    assert 'contains(["dev", "stg", "prod"], var.environment)' in vars_tf
    assert 'default     = "goukachen/liveops-agent"' in vars_tf
    assert 'default     = "github-actions-pool"' in vars_tf
    assert 'default     = "github-oidc"' in vars_tf


def test_module_main_security_buckets_iam_and_wif() -> None:
    """Verify 3 GCS buckets, 4 BQ datasets, 3 least-privilege SAs, and GitHub WIF."""
    main_tf = _read(GAME_PROJECT_MODULE_DIR / "main.tf")

    for api in (
        "bigquery.googleapis.com",
        "storage.googleapis.com",
        "iam.googleapis.com",
        "iamcredentials.googleapis.com",
        "sts.googleapis.com",
    ):
        assert api in main_tf, f"Missing required API {api} in game_project/main.tf"

    for bucket_res in ("raw_data_lake", "ai_workspace", "dbt_artifacts"):
        assert f'resource "google_storage_bucket" "{bucket_res}"' in main_tf
    assert main_tf.count("uniform_bucket_level_access = true") == 3
    assert main_tf.count('public_access_prevention    = "enforced"') == 3
    assert main_tf.count('restriction_mode = "FullyRestricted"') == 3
    assert main_tf.count('type = "AbortIncompleteMultipartUpload"') == 3

    for dataset_id in ("raw_game_ops", "raw_market", "staging", "analytics_marts"):
        assert f"{dataset_id} = {{" in main_tf

    for sa_id in ("dbt-runner", "ai-agent-reader", "dbt-ci"):
        assert f'account_id   = "{sa_id}"' in main_tf

    assert 'resource "google_iam_workload_identity_pool" "github"' in main_tf
    assert 'resource "google_iam_workload_identity_pool_provider" "github_oidc"' in main_tf
    assert 'issuer_uri = "https://token.actions.githubusercontent.com"' in main_tf
    assert "assertion.repository == '${local.github_repository}'" in main_tf

    # Ensure dbt-ci only gets viewer on prod datasets and never dataEditor
    dbt_ci_section = main_tf.split("# IAM Bindings: dbt-ci", maxsplit=1)[1].split(
        "# Workload Identity Federation Pool", maxsplit=1
    )[0]
    assert "roles/bigquery.dataViewer" in dbt_ci_section
    assert "roles/bigquery.dataEditor" not in dbt_ci_section


def test_terraform_files_have_no_static_keys_or_hardcoded_secrets() -> None:
    """Ensure no static SA keys, real project IDs, or credential tokens appear in Terraform."""
    tf_files = list(TERRAFORM_ROOT.rglob("*.tf")) + list(TERRAFORM_ROOT.rglob("*.tfvars.example"))
    assert len(tf_files) >= 10

    for path in tf_files:
        content = _read(path)
        assert "google_service_account_key" not in content, (
            f"Static SA key resource is forbidden: {path}"
        )
        for sig in CREDENTIAL_SIGNATURES:
            assert sig not in content, f"Forbidden credential signature {sig!r} in {path}"

    tfvars_example = _read(CHRONO_QUEST_ROOT_DIR / "terraform.tfvars.example")
    assert "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>" in tfvars_example


def test_bootstrap_state_bucket_scripts() -> None:
    """Verify PowerShell and Bash bootstrap scripts exist with secure bucket flags."""
    ps1_path = INFRA_SCRIPTS_DIR / "bootstrap_state_bucket.ps1"
    sh_path = INFRA_SCRIPTS_DIR / "bootstrap_state_bucket.sh"

    assert ps1_path.is_file()
    assert sh_path.is_file()

    sh_raw_bytes = sh_path.read_bytes()
    assert b"\r\n" not in sh_raw_bytes, "bootstrap_state_bucket.sh must use LF line endings"

    for script_path in (ps1_path, sh_path):
        content = _read(script_path)
        assert "GCP_PROJECT_ID" in content
        assert "asia-northeast1" in content
        assert "-tfstate" in content
        assert "--uniform-bucket-level-access" in content
        assert "--public-access-prevention=enforced" in content
        assert "--soft-delete-duration=7d" in content
        assert "--versioning" in content
        assert "terraform -chdir=infra/terraform/games/chrono_quest init" in content
        for sig in CREDENTIAL_SIGNATURES:
            assert sig not in content


def test_ci_workflow_tflint_uses_cache_and_github_token() -> None:
    """Verify terraform-static-check caches TFLint plugins and authenticates tflint --init."""
    workflow_path = PROJECT_ROOT / ".github" / "workflows" / "ci_lint_and_unit.yml"
    workflow = yaml.safe_load(_read(workflow_path))
    steps = workflow["jobs"]["terraform-static-check"]["steps"]

    cache_steps = [s for s in steps if s.get("uses") == "actions/cache@v4"]
    assert len(cache_steps) == 1
    assert cache_steps[0]["with"]["path"] == "~/.tflint.d/plugins"
    assert (
        cache_steps[0]["with"]["key"] == "${{ runner.os }}-tflint-${{ hashFiles('.tflint.hcl') }}"
    )

    init_steps = [s for s in steps if s.get("name") == "Initialize TFLint plugins"]
    assert len(init_steps) == 1
    assert init_steps[0]["env"]["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"


def test_aether_chronicle_root_files_exist_and_reuse_module() -> None:
    """Ensure aether_chronicle root directory reuses game_project module cleanly."""
    required = (
        "backend.tf",
        "versions.tf",
        "variables.tf",
        "main.tf",
        "outputs.tf",
        "terraform.tfvars.example",
    )
    for filename in required:
        assert (AETHER_CHRONO_ROOT_DIR / filename).is_file(), (
            f"Missing root file: infra/terraform/games/aether_chronicle/{filename}"
        )

    backend_tf = _read(AETHER_CHRONO_ROOT_DIR / "backend.tf")
    assert re.search(r'backend\s+"gcs"\s*\{\s*\}', backend_tf)
    assert "terraform -chdir=infra/terraform/games/aether_chronicle init" in backend_tf

    versions_tf = _read(AETHER_CHRONO_ROOT_DIR / "versions.tf")
    assert 'game_id    = "aether_chronicle"' in versions_tf
    assert "chrono_quest" not in versions_tf

    main_tf = _read(AETHER_CHRONO_ROOT_DIR / "main.tf")
    assert 'source = "../../modules/game_project"' in main_tf
    assert 'game_id                                 = "aether_chronicle"' in main_tf
    assert 'game_display_name                       = "Aether Chronicle"' in main_tf
    assert 'region                                  = "asia-northeast1"' in main_tf

    tfvars_example = _read(AETHER_CHRONO_ROOT_DIR / "terraform.tfvars.example")
    assert "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>" in tfvars_example


def test_bootstrap_state_bucket_scripts_support_game_id() -> None:
    """Verify both bootstrap scripts accept GameId/GAME_ID with snake_case validation."""
    ps1_content = _read(INFRA_SCRIPTS_DIR / "bootstrap_state_bucket.ps1")
    assert "[string]$GameId = $env:GAME_ID" in ps1_content
    assert "chrono_quest" in ps1_content
    assert "-cnotmatch '^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$'" in ps1_content
    assert "terraform -chdir=infra/terraform/games/$GameId init" in ps1_content

    sh_content = _read(INFRA_SCRIPTS_DIR / "bootstrap_state_bucket.sh")
    assert "--game-id)" in sh_content
    assert 'GAME_ID="${GAME_ID:-}"' in sh_content
    assert 'GAME_ID="chrono_quest"' in sh_content
    assert "^[a-z][a-z0-9]*(_[a-z0-9]+)*$" in sh_content
    assert "terraform -chdir=infra/terraform/games/${GAME_ID} init" in sh_content


def test_ci_workflow_validates_all_game_terraform_roots() -> None:
    """Verify ci_lint_and_unit.yml loops over all infra/terraform/games/*/ roots."""
    workflow_path = PROJECT_ROOT / ".github" / "workflows" / "ci_lint_and_unit.yml"
    workflow = yaml.safe_load(_read(workflow_path))
    steps = workflow["jobs"]["terraform-static-check"]["steps"]

    validate_steps = [
        s for s in steps if "terraform init & validate" in str(s.get("name", "")).lower()
    ]
    tflint_steps = [s for s in steps if "run tflint" in str(s.get("name", "")).lower()]

    assert any("infra/terraform/games/*/" in str(s.get("run", "")) for s in validate_steps)
    assert any("infra/terraform/games/*/" in str(s.get("run", "")) for s in tflint_steps)


def test_prod_service_accounts_only_trust_their_own_workflow_on_main() -> None:
    """Each prod SA trusts one workflow file on main; only dbt-ci (PR validation) is repo-wide."""
    main_tf = (PROJECT_ROOT / "infra/terraform/modules/game_project/main.tf").read_text(
        encoding="utf-8"
    )
    bindings = {
        block.split('"', 1)[0]: block.split("\n}\n", 1)[0]
        for block in main_tf.split('resource "google_service_account_iam_member" "')[1:]
        if "roles/iam.workloadIdentityUser" in block.split("\n}\n", 1)[0]
    }
    assert set(bindings) == {
        "dbt_runner_wif_user",
        "ai_agent_reader_wif_user",
        "dbt_ci_wif_user",
        "cloud_run_deployer_wif_user",
    }
    trusted_workflows = {
        "dbt_runner_wif_user": "daily_liveops_report.yml",
        "ai_agent_reader_wif_user": "daily_liveops_report.yml",
        "cloud_run_deployer_wif_user": "deploy_cloud_run.yml",
    }
    assert "/attribute.repository/${local.github_repository}" in bindings["dbt_ci_wif_user"]
    for name, workflow in trusted_workflows.items():
        # Renaming a workflow file without updating its binding would break GCP login.
        assert (PROJECT_ROOT / ".github" / "workflows" / workflow).is_file(), workflow
        assert (
            "/attribute.workflow_ref/${local.github_repository}"
            f'/.github/workflows/{workflow}@refs/heads/main"' in bindings[name]
        ), name
        assert "attribute.repository/" not in bindings[name], name
        assert "attribute.ref/" not in bindings[name], name

    assert (
        "attribute_condition = \"assertion.repository == '${local.github_repository}'\"" in main_tf
    )
    assert '"attribute.ref"              = "assertion.ref"' in main_tf
    assert '"attribute.workflow_ref"     = "assertion.workflow_ref"' in main_tf
