locals {
  game_slug = replace(var.game_id, "_", "-")

  required_apis = toset([
    "bigquery.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
  ])

  cloud_run_apis = toset([
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
  ])

  gcs_bucket_name = (
    var.gcs_bucket_name != null && trimspace(var.gcs_bucket_name) != ""
    ? trimspace(var.gcs_bucket_name)
    : "${var.project_id}-${local.game_slug}-raw-${var.environment}"
  )

  ai_workspace_bucket_name = (
    var.ai_workspace_bucket_name != null && trimspace(var.ai_workspace_bucket_name) != ""
    ? trimspace(var.ai_workspace_bucket_name)
    : "${var.project_id}-${local.game_slug}-ai-workspace-${var.environment}"
  )

  dbt_artifacts_bucket_name = (
    var.dbt_artifacts_bucket_name != null && trimspace(var.dbt_artifacts_bucket_name) != ""
    ? trimspace(var.dbt_artifacts_bucket_name)
    : "${var.project_id}-${local.game_slug}-dbt-artifacts"
  )

  bigquery_datasets = {
    raw_game_ops = {
      friendly_name = "${var.game_display_name} Raw Game Ops"
      description   = "Raw landing layer for game telemetry events, payment transactions, and customer support tickets."
      layer         = "raw"
      data_domain   = "game_ops"
    }
    raw_market = {
      friendly_name = "${var.game_display_name} Raw External Market"
      description   = "Raw landing layer for external market intelligence feeds (e.g., Apple JP App Store top grossing games)."
      layer         = "raw"
      data_domain   = "external_market"
    }
    staging = {
      friendly_name = "${var.game_display_name} Staging"
      description   = "1:1 cleaned and standardized models (stg_*): column renaming, JST timezone normalization, test account filtering, and currency conversion."
      layer         = "staging"
      data_domain   = "game_ops"
    }
    analytics_marts = {
      friendly_name = "${var.game_display_name} Analytics & AI Marts"
      description   = "Business-ready BI fact tables (fct_*) and PII-free semantic tables (mart_ai_*) for Text-to-SQL and RAG."
      layer         = "marts"
      data_domain   = "game_ops"
    }
  }

  ai_agent_project_roles = toset([
    "roles/bigquery.jobUser",
    "roles/bigquery.readSessionUser",
  ])

  dbt_ci_project_roles = toset([
    "roles/bigquery.user",
    "roles/bigquery.jobUser",
  ])

  enable_github_wif = var.github_repository != null && trimspace(var.github_repository) != ""
  github_repository = local.enable_github_wif ? trimspace(var.github_repository) : ""
}

# ------------------------------------------------------------------------------
# Required GCP APIs
# ------------------------------------------------------------------------------
resource "google_project_service" "required_apis" {
  for_each = var.enable_apis ? local.required_apis : toset([])

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# ------------------------------------------------------------------------------
# GCS Raw Data Lake Bucket (Versioning + Security Baseline)
# ------------------------------------------------------------------------------
resource "google_storage_bucket" "raw_data_lake" {
  name                        = local.gcs_bucket_name
  project                     = var.project_id
  location                    = var.region
  storage_class               = var.gcs_storage_class
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.gcs_force_destroy

  versioning {
    enabled = true
  }

  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days
  }

  encryption {
    customer_supplied_encryption_enforcement_config {
      restriction_mode = "FullyRestricted"
    }
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      days_since_noncurrent_time = var.gcs_noncurrent_version_retention_days
      num_newer_versions         = 3
      with_state                 = "ARCHIVED"
    }
  }

  lifecycle_rule {
    action {
      type = "AbortIncompleteMultipartUpload"
    }
    condition {
      age = 7
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "raw_landing"
    data_domain = "game_ops"
  }

  depends_on = [google_project_service.required_apis]
}

# ------------------------------------------------------------------------------
# GCS AI Workspace Bucket (Chat Sessions + Distilled Agent Memories)
# ------------------------------------------------------------------------------
resource "google_storage_bucket" "ai_workspace" {
  name                        = local.ai_workspace_bucket_name
  project                     = var.project_id
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.gcs_force_destroy

  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days
  }

  encryption {
    customer_supplied_encryption_enforcement_config {
      restriction_mode = "FullyRestricted"
    }
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age            = var.ai_workspace_session_retention_days
      matches_prefix = ["chat_sessions/"]
    }
  }

  lifecycle_rule {
    action {
      type = "AbortIncompleteMultipartUpload"
    }
    condition {
      age = 7
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "ai_workspace"
    data_domain = "agent_memory"
  }

  depends_on = [google_project_service.required_apis]
}

# ------------------------------------------------------------------------------
# GCS dbt Artifacts Bucket (Prod manifest.json for Slim CI --defer)
# ------------------------------------------------------------------------------
resource "google_storage_bucket" "dbt_artifacts" {
  name                        = local.dbt_artifacts_bucket_name
  project                     = var.project_id
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.gcs_force_destroy

  versioning {
    enabled = true
  }

  soft_delete_policy {
    retention_duration_seconds = 604800 # 7 days
  }

  encryption {
    customer_supplied_encryption_enforcement_config {
      restriction_mode = "FullyRestricted"
    }
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      days_since_noncurrent_time = var.dbt_artifacts_noncurrent_retention_days
      num_newer_versions         = 3
      with_state                 = "ARCHIVED"
    }
  }

  lifecycle_rule {
    action {
      type = "AbortIncompleteMultipartUpload"
    }
    condition {
      age = 7
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "dbt_artifacts"
    data_domain = "elt_metadata"
  }

  depends_on = [google_project_service.required_apis]
}

# ------------------------------------------------------------------------------
# BigQuery Layered Datasets (raw_game_ops, raw_market, staging, analytics_marts)
# ------------------------------------------------------------------------------
resource "google_bigquery_dataset" "datasets" {
  for_each = local.bigquery_datasets

  dataset_id                 = each.key
  project                    = var.project_id
  location                   = var.region
  friendly_name              = each.value.friendly_name
  description                = each.value.description
  delete_contents_on_destroy = var.bq_delete_contents_on_destroy

  labels = {
    game_id     = var.game_id
    layer       = each.value.layer
    data_domain = each.value.data_domain
  }

  depends_on = [google_project_service.required_apis]
}

# ------------------------------------------------------------------------------
# Least-Privilege Service Accounts (No static JSON keys created)
# ------------------------------------------------------------------------------
resource "google_service_account" "dbt_runner" {
  account_id   = "dbt-runner"
  project      = var.project_id
  display_name = "${var.game_display_name} dbt Runner"
  description  = "Service account for ingestion and dbt ELT pipelines with read/write access limited to raw_game_ops, raw_market, staging, and analytics_marts."

  depends_on = [google_project_service.required_apis]
}

resource "google_service_account" "ai_agent_reader" {
  account_id   = "ai-agent-reader"
  project      = var.project_id
  display_name = "${var.game_display_name} AI Agent Reader"
  description  = "Service account for generative AI / Text-to-SQL / RAG clients with read-only access strictly scoped to analytics_marts."

  depends_on = [google_project_service.required_apis]
}

resource "google_service_account" "dbt_ci" {
  account_id   = "dbt-ci"
  project      = var.project_id
  display_name = "${var.game_display_name} dbt Slim CI"
  description  = "Service account for dbt Slim CI PR validation with read-only prod dataset/artifact access and ephemeral ci_pr_* dataset management."

  depends_on = [google_project_service.required_apis]
}

# ------------------------------------------------------------------------------
# IAM Bindings: dbt-runner
# ------------------------------------------------------------------------------
resource "google_bigquery_dataset_iam_member" "dbt_runner_data_editor" {
  for_each = google_bigquery_dataset.datasets

  project    = var.project_id
  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dbt_runner.email}"
}

resource "google_project_iam_member" "dbt_runner_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.dbt_runner.email}"
}

resource "google_storage_bucket_iam_member" "dbt_runner_gcs_viewer" {
  bucket = google_storage_bucket.raw_data_lake.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.dbt_runner.email}"
}

resource "google_storage_bucket_iam_member" "dbt_runner_artifacts_object_user" {
  bucket = google_storage_bucket.dbt_artifacts.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.dbt_runner.email}"
}

# ------------------------------------------------------------------------------
# IAM Bindings: ai-agent-reader (analytics_marts read-only + query/read jobs)
# ------------------------------------------------------------------------------
resource "google_bigquery_dataset_iam_member" "ai_agent_marts_viewer" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.datasets["analytics_marts"].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

resource "google_project_iam_member" "ai_agent_project_roles" {
  for_each = local.ai_agent_project_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

resource "google_storage_bucket_iam_member" "ai_agent_workspace_object_user" {
  bucket = google_storage_bucket.ai_workspace.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

# ------------------------------------------------------------------------------
# IAM Bindings: dbt-ci (prod read-only + ephemeral ci_pr_* datasets)
# ------------------------------------------------------------------------------
resource "google_project_iam_member" "dbt_ci_project_roles" {
  for_each = local.dbt_ci_project_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.dbt_ci.email}"
}

resource "google_bigquery_dataset_iam_member" "dbt_ci_prod_data_viewer" {
  for_each = google_bigquery_dataset.datasets

  project    = var.project_id
  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.dbt_ci.email}"
}

resource "google_storage_bucket_iam_member" "dbt_ci_artifacts_viewer" {
  bucket = google_storage_bucket.dbt_artifacts.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.dbt_ci.email}"
}

# ------------------------------------------------------------------------------
# Workload Identity Federation Pool & GitHub OIDC Provider
# ------------------------------------------------------------------------------
resource "google_iam_workload_identity_pool" "github" {
  count = local.enable_github_wif ? 1 : 0

  project                   = var.project_id
  workload_identity_pool_id = trimspace(var.wif_pool_id)
  display_name              = "GitHub Actions Pool"
  description               = "Workload Identity Pool for GitHub Actions OIDC keyless authentication (${var.game_display_name})."

  depends_on = [google_project_service.required_apis]
}

resource "google_iam_workload_identity_pool_provider" "github_oidc" {
  #checkov:skip=CKV_GCP_125:Provider serves main, pull_request (dbt-ci), and environment workflows; trust is strictly restricted by assertion.repository == var.github_repository and IAM principalSet bindings (prod identities: attribute.workflow_ref on main; dbt-ci: attribute.repository).
  count = local.enable_github_wif ? 1 : 0

  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github[0].workload_identity_pool_id
  workload_identity_pool_provider_id = trimspace(var.wif_provider_id)
  display_name                       = "GitHub Actions OIDC"
  description                        = "GitHub Actions OIDC provider scoped strictly to ${local.github_repository}."

  attribute_mapping = {
    "google.subject"             = "assertion.sub"
    "attribute.actor"            = "assertion.actor"
    "attribute.repository"       = "assertion.repository"
    "attribute.repository_owner" = "assertion.repository_owner"
    "attribute.ref"              = "assertion.ref"
    "attribute.workflow_ref"     = "assertion.workflow_ref"
  }

  attribute_condition = "assertion.repository == '${local.github_repository}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# Each prod identity trusts a single workflow file on main: dbt-runner and ai-agent-reader trust
# daily_liveops_report.yml, cloud-run-deployer trusts deploy_cloud_run.yml. Renaming either file
# requires updating these bindings and re-applying in every game project first. dbt-ci stays
# repository-scoped because it validates pull requests (read-only on prod, ephemeral ci_pr_* datasets).
resource "google_service_account_iam_member" "dbt_runner_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.dbt_runner.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.workflow_ref/${local.github_repository}/.github/workflows/daily_liveops_report.yml@refs/heads/main"
}

resource "google_service_account_iam_member" "ai_agent_reader_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.ai_agent_reader.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.workflow_ref/${local.github_repository}/.github/workflows/daily_liveops_report.yml@refs/heads/main"
}

resource "google_service_account_iam_member" "dbt_ci_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.dbt_ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${local.github_repository}"
}

# ------------------------------------------------------------------------------
# Optional Cloud Run Hosting, Artifact Registry & Secret Manager (PR-4B)
# ------------------------------------------------------------------------------
resource "google_project_service" "cloud_run_apis" {
  for_each = var.enable_apis && var.enable_cloud_run ? local.cloud_run_apis : toset([])

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_project_service" "iap_api" {
  count = var.enable_apis && var.enable_cloud_run && var.enable_iap ? 1 : 0

  project            = var.project_id
  service            = "iap.googleapis.com"
  disable_on_destroy = false
}

data "google_project" "current" {
  count = var.enable_cloud_run && var.enable_iap ? 1 : 0

  project_id = var.project_id
}

resource "google_artifact_registry_repository" "liveops_images" {
  #checkov:skip=CKV_GCP_84:Artifact Registry uses Google-managed encryption keys (matching the project-wide no-CMEK trade-off documented for CKV_GCP_81).
  count = var.enable_cloud_run ? 1 : 0

  project       = var.project_id
  location      = var.region
  repository_id = "${local.game_slug}-liveops"
  format        = "DOCKER"
  description   = "Docker container repository for ${var.game_display_name} LiveOps Agent UI and MCP Server."

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  depends_on = [google_project_service.cloud_run_apis]
}

# Secret Manager containers only (never create secret_version or embed plaintext secrets in IaC)
resource "google_secret_manager_secret" "gemini_api_key" {
  count = var.enable_cloud_run ? 1 : 0

  project   = var.project_id
  secret_id = "${local.game_slug}-gemini-api-key"

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  depends_on = [google_project_service.cloud_run_apis]
}

resource "google_secret_manager_secret" "deepseek_api_key" {
  count = var.enable_cloud_run ? 1 : 0

  project   = var.project_id
  secret_id = "${local.game_slug}-deepseek-api-key"

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  depends_on = [google_project_service.cloud_run_apis]
}

resource "google_secret_manager_secret_iam_member" "ai_agent_gemini_secret_accessor" {
  count = var.enable_cloud_run ? 1 : 0

  project   = var.project_id
  secret_id = google_secret_manager_secret.gemini_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

resource "google_secret_manager_secret_iam_member" "ai_agent_deepseek_secret_accessor" {
  count = var.enable_cloud_run ? 1 : 0

  project   = var.project_id
  secret_id = google_secret_manager_secret.deepseek_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

resource "google_secret_manager_secret" "streamlit_secrets_toml" {
  count = var.enable_cloud_run && var.enable_oidc_login ? 1 : 0

  project   = var.project_id
  secret_id = "${local.game_slug}-streamlit-secrets-toml"

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  depends_on = [google_project_service.cloud_run_apis]
}

resource "google_secret_manager_secret_iam_member" "ai_agent_streamlit_secrets_accessor" {
  count = var.enable_cloud_run && var.enable_oidc_login ? 1 : 0

  project   = var.project_id
  secret_id = google_secret_manager_secret.streamlit_secrets_toml[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

# Default INGRESS_TRAFFIC_ALL still strictly enforces ai-agent-reader IAM OIDC invocation (no public unauthenticated access);
# set mcp_server_ingress = "INGRESS_TRAFFIC_INTERNAL_ONLY" only when agent_ui has Direct VPC Egress and subnet Private Google Access configured.
resource "google_cloud_run_v2_service" "mcp_server" {
  count = var.enable_cloud_run ? 1 : 0

  name                = "liveops-mcp-server"
  location            = var.region
  project             = var.project_id
  ingress             = var.mcp_server_ingress
  deletion_protection = false

  template {
    service_account = google_service_account.ai_agent_reader.email

    scaling {
      min_instance_count = var.cloud_run_min_instances
      max_instance_count = var.cloud_run_max_instances
    }

    containers {
      image   = var.cloud_run_image
      command = ["python", "-m", "mcp_server"]
      args    = ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8090"]

      ports {
        container_port = 8090
      }

      env {
        name  = "GAME_ID"
        value = var.game_id
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }

      env {
        name  = "BQ_LOCATION"
        value = var.region
      }
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
    ]
  }

  depends_on = [google_project_service.cloud_run_apis]
}

resource "google_cloud_run_v2_service_iam_member" "ai_agent_mcp_invoker" {
  count = var.enable_cloud_run ? 1 : 0

  project  = var.project_id
  location = google_cloud_run_v2_service.mcp_server[0].location
  name     = google_cloud_run_v2_service.mcp_server[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.ai_agent_reader.email}"
}

resource "google_cloud_run_v2_service" "agent_ui" {
  count = var.enable_cloud_run ? 1 : 0

  name     = "liveops-agent-ui"
  location = var.region
  project  = var.project_id
  # Accessed via IAM-authenticated `gcloud run services proxy` tunnel or Cloud Run native IAP (when enable_iap = true); invoker IAM / IAP access remains strictly enforced (no public unauthenticated bindings).
  ingress             = "INGRESS_TRAFFIC_ALL"
  iap_enabled         = var.enable_iap
  deletion_protection = false

  template {
    service_account = google_service_account.ai_agent_reader.email

    session_affinity = true

    scaling {
      min_instance_count = var.cloud_run_min_instances
      max_instance_count = var.cloud_run_max_instances
    }

    dynamic "volumes" {
      for_each = var.enable_oidc_login ? [1] : []
      content {
        name = "streamlit-secrets"
        secret {
          secret = google_secret_manager_secret.streamlit_secrets_toml[0].secret_id
          items {
            version = "latest"
            path    = "secrets.toml"
          }
        }
      }
    }

    containers {
      image = var.cloud_run_image

      ports {
        container_port = 8080
      }

      env {
        name  = "GAME_ID"
        value = var.game_id
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }

      env {
        name  = "BQ_LOCATION"
        value = var.region
      }

      env {
        name  = "TOOL_BACKEND"
        value = "mcp"
      }

      env {
        name  = "MCP_SERVER_URL"
        value = "${google_cloud_run_v2_service.mcp_server[0].uri}/mcp"
      }

      env {
        name  = "AI_WORKSPACE_BUCKET"
        value = google_storage_bucket.ai_workspace.name
      }

      env {
        name  = "APP_EDITION"
        value = var.app_edition
      }

      dynamic "env" {
        for_each = var.daily_user_query_limit > 0 ? [1] : []
        content {
          name  = "DAILY_USER_QUERY_LIMIT"
          value = tostring(var.daily_user_query_limit)
        }
      }

      dynamic "env" {
        for_each = var.daily_platform_llm_budget_usd > 0 ? [1] : []
        content {
          name  = "DAILY_PLATFORM_LLM_BUDGET_USD"
          value = tostring(var.daily_platform_llm_budget_usd)
        }
      }

      dynamic "env" {
        for_each = length(var.tenant_project_overrides) > 0 ? [1] : []
        content {
          name  = "TENANT_PROJECT_OVERRIDES"
          value = jsonencode(var.tenant_project_overrides)
        }
      }

      dynamic "env" {
        for_each = var.enable_iap ? [1] : []
        content {
          name  = "REQUIRE_AUTH_HEADER"
          value = "true"
        }
      }

      dynamic "env" {
        for_each = var.enable_iap ? [1] : []
        content {
          name  = "TRUST_IAP_HEADERS"
          value = "true"
        }
      }

      dynamic "env" {
        for_each = var.enable_oidc_login ? [1] : []
        content {
          name  = "ENABLE_OIDC_LOGIN"
          value = "true"
        }
      }

      dynamic "env" {
        for_each = var.enable_oidc_login ? [1] : []
        content {
          name  = "ADMIN_EMAILS"
          value = var.admin_emails
        }
      }

      dynamic "env" {
        for_each = var.enable_oidc_login ? [1] : []
        content {
          name  = "STATIC_TENANT_ACCESS_MODE"
          value = var.static_tenant_access_mode
        }
      }

      dynamic "env" {
        for_each = var.enable_oidc_login ? [1] : []
        content {
          name  = "STREAMLIT_SECRETS_FILES"
          value = "/etc/liveops/secrets.toml"
        }
      }

      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_api_key[0].secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "DEEPSEEK_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.deepseek_api_key[0].secret_id
            version = "latest"
          }
        }
      }

      # Mount OIDC secrets outside $HOME/.streamlit so Streamlit can still write
      # /root/.streamlit/machine_id_v4 on a writable layer while keeping /app/.streamlit/config.toml intact.
      dynamic "volume_mounts" {
        for_each = var.enable_oidc_login ? [1] : []
        content {
          name       = "streamlit-secrets"
          mount_path = "/etc/liveops"
        }
      }
    }
  }

  labels = {
    game_id     = var.game_id
    layer       = "serving"
    data_domain = "liveops_agent"
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
    ]
  }

  depends_on = [
    google_project_service.cloud_run_apis,
    google_project_service.iap_api,
    google_secret_manager_secret_iam_member.ai_agent_gemini_secret_accessor,
    google_secret_manager_secret_iam_member.ai_agent_deepseek_secret_accessor,
    google_secret_manager_secret_iam_member.ai_agent_streamlit_secrets_accessor,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "iap_agent_ui_invoker" {
  count = var.enable_cloud_run && var.enable_iap ? 1 : 0

  project  = var.project_id
  location = google_cloud_run_v2_service.agent_ui[0].location
  name     = google_cloud_run_v2_service.agent_ui[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:service-${data.google_project.current[0].number}@gcp-sa-iap.iam.gserviceaccount.com"

  depends_on = [google_project_service.iap_api]
}

resource "google_iap_web_cloud_run_service_iam_member" "agent_ui_iap_accessors" {
  for_each = var.enable_cloud_run && var.enable_iap ? toset(var.iap_access_members) : toset([])

  project                = var.project_id
  location               = google_cloud_run_v2_service.agent_ui[0].location
  cloud_run_service_name = google_cloud_run_v2_service.agent_ui[0].name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = each.value

  depends_on = [google_project_service.iap_api]
}

resource "google_service_account" "cloud_run_deployer" {
  count = var.enable_cloud_run ? 1 : 0

  account_id   = "cloud-run-deployer"
  project      = var.project_id
  display_name = "${var.game_display_name} Cloud Run Deployer"
  description  = "Least-privilege service account for CI/CD Docker pushes and Cloud Run service updates (${var.game_display_name})."

  depends_on = [
    google_project_service.required_apis,
    google_project_service.cloud_run_apis,
  ]
}

resource "google_artifact_registry_repository_iam_member" "cloud_run_deployer_ar_writer" {
  count = var.enable_cloud_run ? 1 : 0

  project    = var.project_id
  location   = google_artifact_registry_repository.liveops_images[0].location
  repository = google_artifact_registry_repository.liveops_images[0].name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.cloud_run_deployer[0].email}"
}

resource "google_project_iam_member" "cloud_run_deployer_run_developer" {
  count = var.enable_cloud_run ? 1 : 0

  project = var.project_id
  role    = "roles/run.developer"
  member  = "serviceAccount:${google_service_account.cloud_run_deployer[0].email}"
}

resource "google_service_account_iam_member" "cloud_run_deployer_act_as_reader" {
  count = var.enable_cloud_run ? 1 : 0

  service_account_id = google_service_account.ai_agent_reader.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.cloud_run_deployer[0].email}"
}

resource "google_service_account_iam_member" "cloud_run_deployer_wif_user" {
  count = var.enable_cloud_run && local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.cloud_run_deployer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.workflow_ref/${local.github_repository}/.github/workflows/deploy_cloud_run.yml@refs/heads/main"
}
