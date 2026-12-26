"""Offline structural, security, and workflow validation tests for PR-4B Cloud Run IaC."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TERRAFORM_ROOT = PROJECT_ROOT / "infra" / "terraform"
MODULE_DIR = TERRAFORM_ROOT / "modules" / "game_project"
GAME_ROOTS: tuple[Path, ...] = (
    TERRAFORM_ROOT / "games" / "chrono_quest",
    TERRAFORM_ROOT / "games" / "aether_chronicle",
)
DEPLOY_WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "deploy_cloud_run.yml"

CREDENTIAL_SIGNATURES: tuple[str, ...] = (
    "AIza",
    "sk-",
    "-----BEGIN",
    "ghp_",
    "github_pat_",
)

CLOUD_RUN_VARIABLES: tuple[str, ...] = (
    "enable_cloud_run",
    "cloud_run_image",
    "cloud_run_min_instances",
    "cloud_run_max_instances",
    "mcp_server_ingress",
    "enable_iap",
    "iap_access_members",
    "enable_oidc_login",
    "admin_emails",
    "static_tenant_access_mode",
    "app_edition",
    "daily_user_query_limit",
    "daily_platform_llm_budget_usd",
    "tenant_project_overrides",
)

CLOUD_RUN_OUTPUTS: tuple[str, ...] = (
    "artifact_registry_url",
    "mcp_server_url",
    "agent_ui_url",
    "cloud_run_deployer_service_account_email",
    "agent_ui_iap_enabled",
    "agent_ui_oidc_login_enabled",
    "streamlit_secrets_secret_id",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _extract_hcl_block(content: str, header_pattern: str) -> str:
    """Extract a balanced brace-delimited HCL block starting at header_pattern."""
    match = re.search(header_pattern, content, re.MULTILINE)
    assert match is not None, f"HCL block not found for pattern: {header_pattern}"
    start_idx = content.find("{", match.start())
    assert start_idx != -1, f"Opening brace not found for pattern: {header_pattern}"

    depth = 0
    in_string = False
    escaped = False
    for idx in range(start_idx, len(content)):
        ch = content[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_string:
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return content[match.start() : idx + 1]

    raise AssertionError(f"Unbalanced braces for HCL block: {header_pattern}")


def _extract_resolve_tenant_python(workflow: dict) -> str:
    steps = workflow["jobs"]["resolve-tenant"]["steps"]
    validate_step = next(s for s in steps if s.get("id") == "validate")
    run_script = validate_step["run"]
    match = re.search(r"<<\s*'EOF'\n(.*?)\n\s*EOF", run_script, re.DOTALL)
    assert match is not None, "Expected inline Python EOF heredoc in resolve-tenant validate step"
    return textwrap.dedent(match.group(1))


# ---------------------------------------------------------------------------
# 1. Variables & Root Pass-through Defaults (Zero-impact rollout)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tf_dir",
    [MODULE_DIR, *GAME_ROOTS],
    ids=["module_game_project", "root_chrono_quest", "root_aether_chronicle"],
)
def test_cloud_run_variables_defaults_validations_and_length(tf_dir: Path) -> None:
    """Verify safe defaults (enable_cloud_run=false, min=0, max=2), validations, and lengths."""
    vars_tf = _read(tf_dir / "variables.tf")

    for var_name in CLOUD_RUN_VARIABLES:
        assert len(var_name) <= 39, f"Variable name {var_name!r} exceeds 39-char alignment cap"
        block = _extract_hcl_block(vars_tf, rf'variable\s+"{re.escape(var_name)}"\s*\{{')
        assert "description" in block, f"{var_name} missing description in {tf_dir}"
        assert "validation" in block, f"{var_name} missing validation block in {tf_dir}"

    enable_block = _extract_hcl_block(vars_tf, r'variable\s+"enable_cloud_run"\s*\{')
    assert re.search(r"type\s*=\s*bool\b", enable_block)
    assert re.search(r"default\s*=\s*false\b", enable_block)

    image_block = _extract_hcl_block(vars_tf, r'variable\s+"cloud_run_image"\s*\{')
    assert re.search(r"type\s*=\s*string\b", image_block)
    assert 'default     = "us-docker.pkg.dev/cloudrun/container/hello"' in image_block
    assert "length(trimspace(var.cloud_run_image)) > 0" in image_block

    min_block = _extract_hcl_block(vars_tf, r'variable\s+"cloud_run_min_instances"\s*\{')
    assert re.search(r"type\s*=\s*number\b", min_block)
    assert re.search(r"default\s*=\s*0\b", min_block)
    assert "var.cloud_run_min_instances >= 0" in min_block

    max_block = _extract_hcl_block(vars_tf, r'variable\s+"cloud_run_max_instances"\s*\{')
    assert re.search(r"type\s*=\s*number\b", max_block)
    assert re.search(r"default\s*=\s*2\b", max_block)
    assert "var.cloud_run_max_instances >= 1 && var.cloud_run_max_instances <= 20" in max_block

    ingress_block = _extract_hcl_block(vars_tf, r'variable\s+"mcp_server_ingress"\s*\{')
    assert re.search(r"type\s*=\s*string\b", ingress_block)
    assert 'default     = "INGRESS_TRAFFIC_ALL"' in ingress_block
    assert re.search(r"nullable\s*=\s*false\b", ingress_block)
    assert '"INGRESS_TRAFFIC_ALL"' in ingress_block
    assert '"INGRESS_TRAFFIC_INTERNAL_ONLY"' in ingress_block
    assert "contains(" in ingress_block
    assert "ai-agent-reader" in ingress_block
    assert "Direct VPC Egress" in ingress_block
    assert "Private Google Access" in ingress_block

    iap_block = _extract_hcl_block(vars_tf, r'variable\s+"enable_iap"\s*\{')
    assert re.search(r"type\s*=\s*bool\b", iap_block)
    assert re.search(r"default\s*=\s*false\b", iap_block)

    members_block = _extract_hcl_block(vars_tf, r'variable\s+"iap_access_members"\s*\{')
    assert "type        = list(string)" in members_block
    assert "default     = []" in members_block
    assert "user|group|domain|serviceAccount" in members_block

    oidc_block = _extract_hcl_block(vars_tf, r'variable\s+"enable_oidc_login"\s*\{')
    assert re.search(r"type\s*=\s*bool\b", oidc_block)
    assert re.search(r"default\s*=\s*false\b", oidc_block)

    admin_block = _extract_hcl_block(vars_tf, r'variable\s+"admin_emails"\s*\{')
    assert re.search(r"type\s*=\s*string\b", admin_block)
    assert 'default     = ""' in admin_block

    mode_block = _extract_hcl_block(vars_tf, r'variable\s+"static_tenant_access_mode"\s*\{')
    assert re.search(r"type\s*=\s*string\b", mode_block)
    assert 'default     = "admin_only"' in mode_block
    assert '"admin_only"' in mode_block
    assert '"all_readonly"' in mode_block

    edition_block = _extract_hcl_block(vars_tf, r'variable\s+"app_edition"\s*\{')
    assert re.search(r"type\s*=\s*string\b", edition_block)
    assert 'default     = "auto"' in edition_block
    assert re.search(r"nullable\s*=\s*false\b", edition_block)
    assert 'contains(["auto", "user", "developer"], var.app_edition)' in edition_block

    query_limit_block = _extract_hcl_block(vars_tf, r'variable\s+"daily_user_query_limit"\s*\{')
    assert re.search(r"type\s*=\s*number\b", query_limit_block)
    assert re.search(r"default\s*=\s*0\b", query_limit_block)
    assert re.search(r"nullable\s*=\s*false\b", query_limit_block)
    assert (
        "var.daily_user_query_limit >= 0 && floor(var.daily_user_query_limit) == "
        "var.daily_user_query_limit" in query_limit_block
    )

    budget_block = _extract_hcl_block(vars_tf, r'variable\s+"daily_platform_llm_budget_usd"\s*\{')
    assert re.search(r"type\s*=\s*number\b", budget_block)
    assert re.search(r"default\s*=\s*0\b", budget_block)
    assert re.search(r"nullable\s*=\s*false\b", budget_block)
    assert "var.daily_platform_llm_budget_usd >= 0" in budget_block

    overrides_block = _extract_hcl_block(vars_tf, r'variable\s+"tenant_project_overrides"\s*\{')
    assert re.search(r"type\s*=\s*map\(string\)", overrides_block)
    assert re.search(r"default\s*=\s*\{\}", overrides_block)
    assert re.search(r"nullable\s*=\s*false\b", overrides_block)
    assert "var.tenant_project_overrides" in overrides_block
    assert "^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$" in overrides_block
    assert "^[a-z][a-z0-9-]{4,28}[a-z0-9]$" in overrides_block
    assert "TENANT_PROJECT_OVERRIDES" in overrides_block


@pytest.mark.parametrize(
    "root_dir",
    GAME_ROOTS,
    ids=["chrono_quest", "aether_chronicle"],
)
def test_game_roots_passthrough_cloud_run_variables_and_outputs(root_dir: Path) -> None:
    """Verify both game roots pass all 4 Cloud Run variables and expose all 4 outputs."""
    main_tf = _read(root_dir / "main.tf")
    for var_name in CLOUD_RUN_VARIABLES:
        assert re.search(
            rf"^\s*{re.escape(var_name)}\s*=\s*var\.{re.escape(var_name)}\s*$",
            main_tf,
            re.MULTILINE,
        ), f"{root_dir}/main.tf must pass {var_name} = var.{var_name}"

    outputs_tf = _read(root_dir / "outputs.tf")
    for out_name in CLOUD_RUN_OUTPUTS:
        block = _extract_hcl_block(outputs_tf, rf'output\s+"{re.escape(out_name)}"\s*\{{')
        assert "description" in block
        assert f"value       = module.game_project.{out_name}" in block


def test_module_outputs_conditional_on_cloud_run() -> None:
    """Verify module outputs return null when Cloud Run is disabled."""
    outputs_tf = _read(MODULE_DIR / "outputs.tf")
    for out_name in CLOUD_RUN_OUTPUTS:
        block = _extract_hcl_block(outputs_tf, rf'output\s+"{re.escape(out_name)}"\s*\{{')
        assert "description" in block
        if out_name not in ("agent_ui_iap_enabled", "agent_ui_oidc_login_enabled"):
            assert ": null" in block, f"Output {out_name} must evaluate to null when disabled"

    iap_out_block = _extract_hcl_block(outputs_tf, r'output\s+"agent_ui_iap_enabled"\s*\{')
    assert "var.enable_cloud_run && var.enable_iap" in iap_out_block

    oidc_out_block = _extract_hcl_block(outputs_tf, r'output\s+"agent_ui_oidc_login_enabled"\s*\{')
    assert "var.enable_cloud_run && var.enable_oidc_login" in oidc_out_block

    sec_out_block = _extract_hcl_block(outputs_tf, r'output\s+"streamlit_secrets_secret_id"\s*\{')
    assert "google_secret_manager_secret.streamlit_secrets_toml[0].secret_id" in sec_out_block

    ar_block = _extract_hcl_block(outputs_tf, r'output\s+"artifact_registry_url"\s*\{')
    assert (
        '"${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.liveops_images[0].repository_id}"'
        in ar_block
    )

    mcp_block = _extract_hcl_block(outputs_tf, r'output\s+"mcp_server_url"\s*\{')
    assert "google_cloud_run_v2_service.mcp_server[0].uri" in mcp_block

    ui_block = _extract_hcl_block(outputs_tf, r'output\s+"agent_ui_url"\s*\{')
    assert "google_cloud_run_v2_service.agent_ui[0].uri" in ui_block

    deployer_block = _extract_hcl_block(
        outputs_tf, r'output\s+"cloud_run_deployer_service_account_email"\s*\{'
    )
    assert "google_service_account.cloud_run_deployer[0].email" in deployer_block


# ---------------------------------------------------------------------------
# 2. Module APIs, Artifact Registry, Secret Manager & Cloud Run v2 Services
# ---------------------------------------------------------------------------


def test_module_apis_isolated_and_existing_required_apis_untouched() -> None:
    """Ensure local.required_apis is unchanged and Cloud Run APIs are strictly conditional."""
    main_tf = _read(MODULE_DIR / "main.tf")

    required_match = re.search(r"required_apis\s*=\s*toset\(\[(.*?)\]\)", main_tf, re.DOTALL)
    assert required_match is not None
    required_apis_block = required_match.group(1)
    for api in (
        "run.googleapis.com",
        "artifactregistry.googleapis.com",
        "secretmanager.googleapis.com",
    ):
        assert api not in required_apis_block, (
            f"{api} must NOT be in local.required_apis (zero-impact on enable_cloud_run=false)"
        )

    cloud_run_match = re.search(r"cloud_run_apis\s*=\s*toset\(\[(.*?)\]\)", main_tf, re.DOTALL)
    assert cloud_run_match is not None
    cloud_run_apis_block = cloud_run_match.group(1)
    for api in (
        "run.googleapis.com",
        "artifactregistry.googleapis.com",
        "secretmanager.googleapis.com",
    ):
        assert f'"{api}"' in cloud_run_apis_block

    apis_res = _extract_hcl_block(
        main_tf, r'resource\s+"google_project_service"\s+"cloud_run_apis"\s*\{'
    )
    assert "var.enable_apis && var.enable_cloud_run ? local.cloud_run_apis : toset([])" in apis_res
    assert "disable_on_destroy = false" in apis_res


def test_artifact_registry_and_secret_manager_security_baselines() -> None:
    """Verify Artifact Registry and Secret Manager enforce JP residency and zero secrets."""
    main_tf = _read(MODULE_DIR / "main.tf")

    ar_block = _extract_hcl_block(
        main_tf, r'resource\s+"google_artifact_registry_repository"\s+"liveops_images"\s*\{'
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in ar_block
    assert "location      = var.region" in ar_block
    assert 'repository_id = "${local.game_slug}-liveops"' in ar_block
    assert 'format        = "DOCKER"' in ar_block
    assert "#checkov:skip=CKV_GCP_84:" in ar_block

    for secret_res, secret_suffix in (
        ("gemini_api_key", "gemini-api-key"),
        ("deepseek_api_key", "deepseek-api-key"),
    ):
        sec_block = _extract_hcl_block(
            main_tf, rf'resource\s+"google_secret_manager_secret"\s+"{secret_res}"\s*\{{'
        )
        assert "count = var.enable_cloud_run ? 1 : 0" in sec_block
        assert f'secret_id = "${{local.game_slug}}-{secret_suffix}"' in sec_block
        repl_block = _extract_hcl_block(sec_block, r"replication\s*\{")
        assert "user_managed" in repl_block
        assert "replicas" in repl_block
        assert "location = var.region" in repl_block
        assert not re.search(r"\bauto\s*\{", repl_block), (
            "Secret replication must lock to var.region"
        )

    for iam_res, secret_res in (
        ("ai_agent_gemini_secret_accessor", "gemini_api_key"),
        ("ai_agent_deepseek_secret_accessor", "deepseek_api_key"),
    ):
        iam_block = _extract_hcl_block(
            main_tf, rf'resource\s+"google_secret_manager_secret_iam_member"\s+"{iam_res}"\s*\{{'
        )
        assert "count = var.enable_cloud_run ? 1 : 0" in iam_block
        assert f"google_secret_manager_secret.{secret_res}[0].secret_id" in iam_block
        assert 'role      = "roles/secretmanager.secretAccessor"' in iam_block
        assert (
            'member    = "serviceAccount:${google_service_account.ai_agent_reader.email}"'
            in iam_block
        )

    # Secret versions or literal secrets must NEVER appear in Terraform files
    for tf_file in list(TERRAFORM_ROOT.rglob("*.tf")) + list(
        TERRAFORM_ROOT.rglob("*.tfvars.example")
    ):
        content = _read(tf_file)
        assert "google_secret_manager_secret_version" not in content, (
            f"Secret Manager version resource is forbidden in IaC: {tf_file}"
        )
        assert "secret_data" not in content, f"Secret data literal forbidden in IaC: {tf_file}"
        for sig in CREDENTIAL_SIGNATURES:
            assert sig not in content, f"Forbidden credential signature {sig!r} in {tf_file}"


def test_cloud_run_services_ingress_iam_and_env_configuration() -> None:
    """Verify mcp_server configurable ingress, agent_ui IAM auth, and zero public access."""
    main_tf = _read(MODULE_DIR / "main.tf")

    # Zero public access anywhere in infra/terraform
    for tf_file in TERRAFORM_ROOT.rglob("*.tf"):
        content = _read(tf_file)
        assert "allUsers" not in content, f"Forbidden public member allUsers in {tf_file}"
        assert "allAuthenticatedUsers" not in content, (
            f"Forbidden public member allAuthenticatedUsers in {tf_file}"
        )
        assert not re.search(r"invoker_iam_disabled\s*=\s*true", content), (
            f"invoker_iam_disabled = true is forbidden in {tf_file}"
        )

    mcp_block = _extract_hcl_block(
        main_tf, r'resource\s+"google_cloud_run_v2_service"\s+"mcp_server"\s*\{'
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in mcp_block
    assert 'name                = "liveops-mcp-server"' in mcp_block
    assert "location            = var.region" in mcp_block
    assert "ingress             = var.mcp_server_ingress" in mcp_block
    assert "deletion_protection = false" in mcp_block
    assert "service_account = google_service_account.ai_agent_reader.email" in mcp_block
    assert "min_instance_count = var.cloud_run_min_instances" in mcp_block
    assert "max_instance_count = var.cloud_run_max_instances" in mcp_block
    assert 'command = ["python", "-m", "mcp_server"]' in mcp_block
    assert (
        'args    = ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8090"]'
        in mcp_block
    )
    assert "container_port = 8090" in mcp_block
    for env_name in ("GAME_ID", "GCP_PROJECT_ID", "BQ_LOCATION"):
        assert f'name  = "{env_name}"' in mcp_block
    assert "TENANT_PROJECT_OVERRIDES" not in mcp_block
    mcp_lifecycle = _extract_hcl_block(mcp_block, r"lifecycle\s*\{")
    assert "ignore_changes" in mcp_lifecycle
    assert "template[0].containers[0].image" in mcp_lifecycle

    invoker_block = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_cloud_run_v2_service_iam_member"\s+"ai_agent_mcp_invoker"\s*\{',
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in invoker_block
    assert "google_cloud_run_v2_service.mcp_server[0].name" in invoker_block
    assert 'role     = "roles/run.invoker"' in invoker_block
    assert (
        'member   = "serviceAccount:${google_service_account.ai_agent_reader.email}"'
        in invoker_block
    )

    ui_block = _extract_hcl_block(
        main_tf, r'resource\s+"google_cloud_run_v2_service"\s+"agent_ui"\s*\{'
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in ui_block
    assert 'name     = "liveops-agent-ui"' in ui_block
    assert "location = var.region" in ui_block
    assert 'ingress             = "INGRESS_TRAFFIC_ALL"' in ui_block
    assert "deletion_protection = false" in ui_block
    assert "service_account = google_service_account.ai_agent_reader.email" in ui_block
    ui_template_block = _extract_hcl_block(ui_block, r"template\s*\{")
    assert re.search(r"^\s*session_affinity\s*=\s*true\s*$", ui_template_block, re.MULTILINE), (
        "agent_ui template must enable session_affinity = true for background Copilot polling"
    )
    assert "min_instance_count = var.cloud_run_min_instances" in ui_block
    assert "max_instance_count = var.cloud_run_max_instances" in ui_block
    assert "container_port = 8080" in ui_block
    assert 'name  = "TOOL_BACKEND"' in ui_block
    assert 'value = "mcp"' in ui_block
    assert 'name  = "MCP_SERVER_URL"' in ui_block
    assert 'value = "${google_cloud_run_v2_service.mcp_server[0].uri}/mcp"' in ui_block
    assert 'name  = "AI_WORKSPACE_BUCKET"' in ui_block
    assert "value = google_storage_bucket.ai_workspace.name" in ui_block
    assert 'name  = "APP_EDITION"' in ui_block
    assert "value = var.app_edition" in ui_block
    assert "APP_EDITION" not in mcp_block
    assert "var.daily_user_query_limit > 0 ? [1] : []" in ui_block
    assert 'name  = "DAILY_USER_QUERY_LIMIT"' in ui_block
    assert "value = tostring(var.daily_user_query_limit)" in ui_block
    assert "DAILY_USER_QUERY_LIMIT" not in mcp_block
    assert "var.daily_platform_llm_budget_usd > 0 ? [1] : []" in ui_block
    assert 'name  = "DAILY_PLATFORM_LLM_BUDGET_USD"' in ui_block
    assert "value = tostring(var.daily_platform_llm_budget_usd)" in ui_block
    assert "DAILY_PLATFORM_LLM_BUDGET_USD" not in mcp_block
    assert "length(var.tenant_project_overrides) > 0 ? [1] : []" in ui_block
    assert 'name  = "TENANT_PROJECT_OVERRIDES"' in ui_block
    assert "value = jsonencode(var.tenant_project_overrides)" in ui_block
    ui_lifecycle = _extract_hcl_block(ui_block, r"lifecycle\s*\{")
    assert "ignore_changes" in ui_lifecycle
    assert "template[0].containers[0].image" in ui_lifecycle
    assert "google_secret_manager_secret.gemini_api_key[0].secret_id" in ui_block
    assert "google_secret_manager_secret.deepseek_api_key[0].secret_id" in ui_block
    assert 'version = "latest"' in ui_block
    assert "google_secret_manager_secret_iam_member.ai_agent_gemini_secret_accessor" in ui_block
    assert "google_secret_manager_secret_iam_member.ai_agent_deepseek_secret_accessor" in ui_block
    assert "iap_enabled         = var.enable_iap" in ui_block
    assert 'name  = "REQUIRE_AUTH_HEADER"' in ui_block
    assert 'name  = "TRUST_IAP_HEADERS"' in ui_block
    assert 'value = "true"' in ui_block

    iap_api_block = _extract_hcl_block(
        main_tf, r'resource\s+"google_project_service"\s+"iap_api"\s*\{'
    )
    assert "var.enable_apis && var.enable_cloud_run && var.enable_iap ? 1 : 0" in iap_api_block
    assert 'service            = "iap.googleapis.com"' in iap_api_block

    iap_invoker_block = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_cloud_run_v2_service_iam_member"\s+"iap_agent_ui_invoker"\s*\{',
    )
    assert "count = var.enable_cloud_run && var.enable_iap ? 1 : 0" in iap_invoker_block
    assert "@gcp-sa-iap.iam.gserviceaccount.com" in iap_invoker_block
    assert 'role     = "roles/run.invoker"' in iap_invoker_block

    iap_accessors_block = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_iap_web_cloud_run_service_iam_member"\s+"agent_ui_iap_accessors"\s*\{',
    )
    assert "var.enable_cloud_run && var.enable_iap ? toset(var.iap_access_members) : toset([])" in (
        iap_accessors_block
    )
    assert 'role                   = "roles/iap.httpsResourceAccessor"' in iap_accessors_block

    # Verify optional OIDC secret container, IAM accessor, /etc/liveops mount, & env vars
    oidc_sec = _extract_hcl_block(
        main_tf, r'resource\s+"google_secret_manager_secret"\s+"streamlit_secrets_toml"\s*\{'
    )
    assert "count = var.enable_cloud_run && var.enable_oidc_login ? 1 : 0" in oidc_sec
    assert 'secret_id = "${local.game_slug}-streamlit-secrets-toml"' in oidc_sec
    assert "location = var.region" in oidc_sec

    oidc_iam = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_secret_manager_secret_iam_member"\s+"ai_agent_streamlit_secrets_accessor"\s*\{',
    )
    assert "count = var.enable_cloud_run && var.enable_oidc_login ? 1 : 0" in oidc_iam
    assert "google_secret_manager_secret.streamlit_secrets_toml[0].secret_id" in oidc_iam
    assert 'role      = "roles/secretmanager.secretAccessor"' in oidc_iam
    assert (
        'member    = "serviceAccount:${google_service_account.ai_agent_reader.email}"' in oidc_iam
    )

    assert "var.enable_oidc_login ? [1] : []" in ui_block
    assert 'path    = "secrets.toml"' in ui_block
    assert 'mount_path = "/etc/liveops"' in ui_block
    assert 'mount_path = "/root/.streamlit"' not in ui_block
    assert 'mount_path = "/app/.streamlit"' not in ui_block
    assert "streamlit-secrets" not in mcp_block
    assert "secrets.toml" not in mcp_block
    assert 'name  = "ENABLE_OIDC_LOGIN"' in ui_block
    assert 'name  = "ADMIN_EMAILS"' in ui_block
    assert 'name  = "STATIC_TENANT_ACCESS_MODE"' in ui_block
    assert 'name  = "STREAMLIT_SECRETS_FILES"' in ui_block
    assert 'value = "/etc/liveops/secrets.toml"' in ui_block
    assert "google_secret_manager_secret_iam_member.ai_agent_streamlit_secrets_accessor" in ui_block


def test_cloud_run_deployer_least_privilege_and_wif_binding() -> None:
    """Verify cloud-run-deployer SA has strict least-privilege IAM and WIF repository scoping."""
    main_tf = _read(MODULE_DIR / "main.tf")

    sa_block = _extract_hcl_block(
        main_tf, r'resource\s+"google_service_account"\s+"cloud_run_deployer"\s*\{'
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in sa_block
    assert 'account_id   = "cloud-run-deployer"' in sa_block

    ar_writer = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_artifact_registry_repository_iam_member"\s+"cloud_run_deployer_ar_writer"\s*\{',
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in ar_writer
    assert 'role       = "roles/artifactregistry.writer"' in ar_writer
    assert (
        'member     = "serviceAccount:${google_service_account.cloud_run_deployer[0].email}"'
        in ar_writer
    )

    run_dev = _extract_hcl_block(
        main_tf, r'resource\s+"google_project_iam_member"\s+"cloud_run_deployer_run_developer"\s*\{'
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in run_dev
    assert 'role    = "roles/run.developer"' in run_dev
    assert (
        'member  = "serviceAccount:${google_service_account.cloud_run_deployer[0].email}"'
        in run_dev
    )

    act_as = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_service_account_iam_member"\s+"cloud_run_deployer_act_as_reader"\s*\{',
    )
    assert "count = var.enable_cloud_run ? 1 : 0" in act_as
    assert "service_account_id = google_service_account.ai_agent_reader.name" in act_as
    assert 'role               = "roles/iam.serviceAccountUser"' in act_as
    assert (
        'member             = "serviceAccount:'
        '${google_service_account.cloud_run_deployer[0].email}"' in act_as
    )

    wif_block = _extract_hcl_block(
        main_tf,
        r'resource\s+"google_service_account_iam_member"\s+"cloud_run_deployer_wif_user"\s*\{',
    )
    assert "count = var.enable_cloud_run && local.enable_github_wif ? 1 : 0" in wif_block
    assert "service_account_id = google_service_account.cloud_run_deployer[0].name" in wif_block
    assert 'role               = "roles/iam.workloadIdentityUser"' in wif_block
    assert (
        "attribute.workflow_ref/${local.github_repository}"
        '/.github/workflows/deploy_cloud_run.yml@refs/heads/main"' in wif_block
    )
    assert "attribute.repository/" not in wif_block

    # Ensure cloud_run_deployer is never granted overbroad roles
    deployer_section = main_tf.split(
        'resource "google_service_account" "cloud_run_deployer"', maxsplit=1
    )[1]
    for forbidden_role in (
        "roles/owner",
        "roles/editor",
        "roles/run.admin",
        "roles/bigquery.",
        "roles/storage.",
        "roles/secretmanager.",
    ):
        assert forbidden_role not in deployer_section


# ---------------------------------------------------------------------------
# 3. GitHub Actions Cloud Run Deployment Workflow Validation
# ---------------------------------------------------------------------------


def test_deploy_cloud_run_workflow_structure_and_security() -> None:
    """Verify deploy_cloud_run.yml uses manual trigger, minimal perms, OIDC WIF, and IAM auth."""
    assert DEPLOY_WORKFLOW_PATH.is_file(), "Missing .github/workflows/deploy_cloud_run.yml"
    raw_text = _read(DEPLOY_WORKFLOW_PATH)
    workflow = yaml.safe_load(raw_text)

    triggers = workflow.get("on") or workflow.get(True)
    assert isinstance(triggers, dict)
    assert set(triggers.keys()) == {"workflow_dispatch"}

    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["game_id"]["default"] == "chrono_quest"
    assert inputs["image_tag"]["default"] == ""

    assert workflow["permissions"] == {"contents": "read"}

    resolve_job = workflow["jobs"]["resolve-tenant"]
    assert resolve_job["permissions"] == {"contents": "read"}
    for output_key in (
        "game_id",
        "display_name",
        "region",
        "github_environment",
        "game_slug",
        "resolved_tag",
    ):
        assert output_key in resolve_job["outputs"]

    deploy_job = workflow["jobs"]["deploy-cloud-run"]
    assert deploy_job["needs"] == "resolve-tenant"
    assert deploy_job["environment"] == "${{ needs.resolve-tenant.outputs.github_environment }}"
    assert deploy_job["permissions"] == {"contents": "read", "id-token": "write"}

    steps = deploy_job["steps"]
    auth_step = next(
        s for s in steps if str(s.get("uses", "")).startswith("google-github-actions/auth@")
    )
    assert auth_step["uses"] == "google-github-actions/auth@v2"
    assert auth_step["with"]["workload_identity_provider"] == "${{ secrets.GCP_WIF_PROVIDER }}"
    assert auth_step["with"]["service_account"] == "${{ secrets.GCP_DEPLOY_SERVICE_ACCOUNT }}"

    gcloud_step = next(
        s for s in steps if str(s.get("uses", "")).startswith("google-github-actions/setup-gcloud@")
    )
    assert gcloud_step["uses"] == "google-github-actions/setup-gcloud@v2"

    assert (
        "asia-northeast1-docker.pkg.dev/${GCP_PROJECT_ID}/${GAME_SLUG}-liveops/liveops-agent:${IMAGE_TAG}"
        in raw_text
    )
    assert "gcloud run services update liveops-mcp-server" in raw_text
    assert "gcloud run services update liveops-agent-ui" in raw_text
    assert "--region asia-northeast1" in raw_text

    update_step = next(
        s for s in steps if s.get("name") == "Update Cloud Run services (IAM-authenticated)"
    )
    update_env = update_step["env"]
    assert update_env["GCP_PROJECT_ID"] == "${{ secrets.GCP_PROJECT_ID }}"
    assert update_env["GAME_ID"] == "${{ needs.resolve-tenant.outputs.game_id }}"

    update_run = update_step["run"]
    assert 'RUNTIME_SA="ai-agent-reader@${GCP_PROJECT_ID}.iam.gserviceaccount.com"' in update_run
    assert "--service-account" in update_run

    describe_idx = update_run.index("gcloud run services describe")
    mcp_update_idx = update_run.index("gcloud run services update liveops-mcp-server")
    ui_update_idx = update_run.index("gcloud run services update liveops-agent-ui")
    assert describe_idx < mcp_update_idx < ui_update_idx
    assert "liveops-mcp-server" in update_run[:mcp_update_idx]
    assert "liveops-agent-ui" in update_run[:mcp_update_idx]
    assert '--project "${GCP_PROJECT_ID}" --region asia-northeast1' in update_run[:mcp_update_idx]
    assert "enable_cloud_run = true" in update_run
    assert "terraform apply" in update_run
    assert "infra/terraform/games/" in update_run

    for svc in ("liveops-mcp-server", "liveops-agent-ui"):
        svc_update_match = re.search(
            rf"gcloud run services update {re.escape(svc)}\b.*?--quiet",
            update_run,
            re.DOTALL,
        )
        assert svc_update_match is not None, f"Missing update command for {svc}"
        assert '--service-account "${RUNTIME_SA}"' in svc_update_match.group(0)

    # Strict security prohibitions
    assert "compute@developer.gserviceaccount.com" not in raw_text
    assert "--allow-unauthenticated" not in raw_text
    assert "allUsers" not in raw_text
    assert "allAuthenticatedUsers" not in raw_text
    assert "${{ inputs." not in resolve_job["steps"][-1]["run"], (
        "Workflow inputs must be passed via env, never interpolated directly into shell run scripts"
    )
    assert "${{ inputs." not in update_run
    assert "${{ needs." not in update_run
    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in raw_text


def test_resolve_tenant_script_validates_registry_and_blocks_injection(tmp_path: Path) -> None:
    """Execute the workflow's resolve-tenant Python validator offline across valid/invalid cases."""
    workflow = yaml.safe_load(_read(DEPLOY_WORKFLOW_PATH))
    script_src = _extract_resolve_tenant_python(workflow)

    def _run_validator(
        game_id: str,
        image_tag: str,
        sha: str = "abcdef1234567890",
        *,
        cwd: Path = PROJECT_ROOT,
    ) -> tuple[int, dict[str, str], str]:
        gh_out = tmp_path / "github_output.txt"
        gh_out.write_text("", encoding="utf-8")
        env = os.environ.copy()
        env["INPUT_GAME_ID"] = game_id
        env["INPUT_IMAGE_TAG"] = image_tag
        env["GITHUB_SHA"] = sha
        env["GITHUB_OUTPUT"] = str(gh_out)
        proc = subprocess.run(
            [sys.executable, "-c", script_src],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        parsed_outputs: dict[str, str] = {}
        for line in gh_out.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", maxsplit=1)
                parsed_outputs[k] = v
        return proc.returncode, parsed_outputs, proc.stderr

    # 1. Valid enabled tenant with empty image_tag falls back to 7-char commit SHA
    rc, outputs, stderr = _run_validator("chrono_quest", "", sha="1a2b3c4d5e6f7890")
    assert rc == 0, stderr
    assert outputs == {
        "game_id": "chrono_quest",
        "display_name": "Chrono Quest",
        "region": "asia-northeast1",
        "github_environment": "chrono_quest",
        "game_slug": "chrono-quest",
        "resolved_tag": "1a2b3c4",
    }

    # 2. Valid enabled tenant with explicit safe image_tag (including aether_chronicle)
    rc, outputs, stderr = _run_validator("chrono_quest", "v1.4.0-rc_2")
    assert rc == 0, stderr
    assert outputs["resolved_tag"] == "v1.4.0-rc_2"

    rc, outputs, stderr = _run_validator("aether_chronicle", "v1.0.0")
    assert rc == 0, stderr
    assert outputs == {
        "game_id": "aether_chronicle",
        "display_name": "Aether Chronicle",
        "region": "asia-northeast1",
        "github_environment": "aether_chronicle",
        "game_slug": "aether-chronicle",
        "resolved_tag": "v1.0.0",
    }

    # 3. Disabled tenant in registry must be rejected (verified via isolated tmp_path registry)
    disabled_ws = tmp_path / "disabled_registry_ws"
    (disabled_ws / "games").mkdir(parents=True, exist_ok=True)
    (disabled_ws / "games" / "registry.yaml").write_text(
        yaml.safe_dump(
            {
                "games": [
                    {
                        "game_id": "staging_preview_game",
                        "display_name": "Staging Preview Game",
                        "region": "asia-northeast1",
                        "enabled": False,
                        "github_environment": "staging_preview_game",
                    }
                ]
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    rc, _, stderr = _run_validator("staging_preview_game", "v1.0.0", cwd=disabled_ws)
    assert rc != 0
    assert "disabled" in stderr.lower()

    # 4. Unregistered tenant must be rejected
    rc, _, stderr = _run_validator("unknown_game", "v1.0.0")
    assert rc != 0
    assert "not registered" in stderr.lower()

    # 5. Shell injection or malformed game_id / image_tag must be rejected
    for bad_game_id in ("chrono-quest", "../chrono_quest", "chrono_quest;id"):
        rc, _, _ = _run_validator(bad_game_id, "v1.0.0")
        assert rc != 0, f"Malformed game_id {bad_game_id!r} should fail validation"

    for bad_tag in ("v1;whoami", "$(id)", "v1 && rm -rf /", "bad tag", ".leadingdot", "a/b"):
        rc, _, _ = _run_validator("chrono_quest", bad_tag)
        assert rc != 0, f"Unsafe image_tag {bad_tag!r} should fail validation"


@pytest.mark.parametrize(
    ("root_dir", "self_placeholder", "peer_game", "peer_placeholder"),
    [
        (
            TERRAFORM_ROOT / "games" / "chrono_quest",
            "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>",
            "aether_chronicle",
            "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>",
        ),
        (
            TERRAFORM_ROOT / "games" / "aether_chronicle",
            "<YOUR_AETHER_CHRONICLE_GCP_PROJECT_ID>",
            "chrono_quest",
            "<YOUR_CHRONO_QUEST_GCP_PROJECT_ID>",
        ),
    ],
    ids=["chrono_quest", "aether_chronicle"],
)
def test_tfvars_examples_include_drift_protection_without_real_secrets(
    root_dir: Path,
    self_placeholder: str,
    peer_game: str,
    peer_placeholder: str,
) -> None:
    """Verify terraform.tfvars.example templates document V2 drift vars using placeholders only."""
    content = _read(root_dir / "terraform.tfvars.example")
    assert f'project_id        = "{self_placeholder}"' in content
    assert '# app_edition                   = "auto"' in content
    assert "# daily_user_query_limit        = 30" in content
    assert "# daily_platform_llm_budget_usd = 5.0" in content
    assert f'# tenant_project_overrides      = {{ {peer_game} = "{peer_placeholder}" }}' in content

    for sig in CREDENTIAL_SIGNATURES:
        assert sig not in content, f"Forbidden credential signature {sig!r} in {root_dir}"
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", content), (
        f"Real email address must not appear in {root_dir / 'terraform.tfvars.example'}"
    )
