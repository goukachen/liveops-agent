locals {
  game_slug = replace(var.game_id, "_", "-")

  required_apis = toset([
    "bigquery.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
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
  #checkov:skip=CKV_GCP_125:Provider serves main, pull_request (dbt-ci), and environment workflows; trust is strictly restricted by assertion.repository == var.github_repository and IAM principalSet attribute.repository bindings.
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
  }

  attribute_condition = "assertion.repository == '${local.github_repository}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "dbt_runner_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.dbt_runner.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${local.github_repository}"
}

resource "google_service_account_iam_member" "ai_agent_reader_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.ai_agent_reader.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${local.github_repository}"
}

resource "google_service_account_iam_member" "dbt_ci_wif_user" {
  count = local.enable_github_wif ? 1 : 0

  service_account_id = google_service_account.dbt_ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github[0].name}/attribute.repository/${local.github_repository}"
}
