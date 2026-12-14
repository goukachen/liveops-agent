output "gcs_bucket_name" {
  description = "Name of the versioned GCS raw data lake bucket."
  value       = google_storage_bucket.raw_data_lake.name
}

output "gcs_bucket_url" {
  description = "GCS URI of the raw data lake bucket."
  value       = google_storage_bucket.raw_data_lake.url
}

output "ai_workspace_bucket_name" {
  description = "Name of the GCS AI workspace bucket for agent chat sessions and distilled memories."
  value       = google_storage_bucket.ai_workspace.name
}

output "ai_workspace_bucket_url" {
  description = "GCS URI of the AI workspace bucket."
  value       = google_storage_bucket.ai_workspace.url
}

output "dbt_artifacts_bucket_name" {
  description = "Name of the versioned GCS bucket storing dbt production artifacts (e.g., manifest.json)."
  value       = google_storage_bucket.dbt_artifacts.name
}

output "dbt_artifacts_bucket_url" {
  description = "GCS URI of the dbt artifacts bucket."
  value       = google_storage_bucket.dbt_artifacts.url
}

output "bigquery_dataset_ids" {
  description = "Map of BigQuery dataset IDs created for raw, staging, and analytics marts layers."
  value = {
    for k, ds in google_bigquery_dataset.datasets : k => ds.dataset_id
  }
}

output "dbt_runner_service_account_email" {
  description = "Email of the dbt-runner service account."
  value       = google_service_account.dbt_runner.email
}

output "ai_agent_reader_service_account_email" {
  description = "Email of the ai-agent-reader service account."
  value       = google_service_account.ai_agent_reader.email
}

output "dbt_ci_service_account_email" {
  description = "Email of the dbt-ci service account for Slim CI PR validation."
  value       = google_service_account.dbt_ci.email
}

output "wif_pool_name" {
  description = "Full resource name of the GitHub Actions Workload Identity Pool when enabled."
  value       = length(google_iam_workload_identity_pool.github) > 0 ? google_iam_workload_identity_pool.github[0].name : null
}

output "wif_provider_name" {
  description = "Full resource name of the GitHub Actions OIDC Workload Identity Provider when enabled."
  value       = length(google_iam_workload_identity_pool_provider.github_oidc) > 0 ? google_iam_workload_identity_pool_provider.github_oidc[0].name : null
}

output "artifact_registry_url" {
  description = "Docker repository URL in Artifact Registry for Cloud Run images when Cloud Run is enabled."
  value       = length(google_artifact_registry_repository.liveops_images) > 0 ? "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.liveops_images[0].repository_id}" : null
}

output "mcp_server_url" {
  description = "Service URI of the IAM-authenticated liveops-mcp-server Cloud Run v2 service when Cloud Run is enabled."
  value       = length(google_cloud_run_v2_service.mcp_server) > 0 ? google_cloud_run_v2_service.mcp_server[0].uri : null
}

output "agent_ui_url" {
  description = "Service URI of the IAM-authenticated liveops-agent-ui Cloud Run v2 service when Cloud Run is enabled."
  value       = length(google_cloud_run_v2_service.agent_ui) > 0 ? google_cloud_run_v2_service.agent_ui[0].uri : null
}

output "cloud_run_deployer_service_account_email" {
  description = "Email of the least-privilege cloud-run-deployer service account when Cloud Run is enabled."
  value       = length(google_service_account.cloud_run_deployer) > 0 ? google_service_account.cloud_run_deployer[0].email : null
}

output "agent_ui_iap_enabled" {
  description = "Whether Cloud Run native Identity-Aware Proxy (IAP) is enabled on liveops-agent-ui."
  value       = var.enable_cloud_run && var.enable_iap
}

output "agent_ui_oidc_login_enabled" {
  description = "Whether Google OIDC login is enabled on liveops-agent-ui."
  value       = var.enable_cloud_run && var.enable_oidc_login
}

output "streamlit_secrets_secret_id" {
  description = "Secret Manager secret ID holding Streamlit OIDC secrets.toml when OIDC login is enabled."
  value       = length(google_secret_manager_secret.streamlit_secrets_toml) > 0 ? google_secret_manager_secret.streamlit_secrets_toml[0].secret_id : null
}
