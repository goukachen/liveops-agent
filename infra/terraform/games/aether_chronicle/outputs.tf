output "gcs_bucket_name" {
  description = "Name of the versioned GCS raw data lake bucket."
  value       = module.game_project.gcs_bucket_name
}

output "gcs_bucket_url" {
  description = "GCS URI of the raw data lake bucket."
  value       = module.game_project.gcs_bucket_url
}

output "ai_workspace_bucket_name" {
  description = "Name of the GCS AI workspace bucket for agent chat sessions and distilled memories."
  value       = module.game_project.ai_workspace_bucket_name
}

output "ai_workspace_bucket_url" {
  description = "GCS URI of the AI workspace bucket."
  value       = module.game_project.ai_workspace_bucket_url
}

output "dbt_artifacts_bucket_name" {
  description = "Name of the versioned GCS bucket storing dbt production artifacts (e.g., manifest.json)."
  value       = module.game_project.dbt_artifacts_bucket_name
}

output "dbt_artifacts_bucket_url" {
  description = "GCS URI of the dbt artifacts bucket."
  value       = module.game_project.dbt_artifacts_bucket_url
}

output "bigquery_dataset_ids" {
  description = "Map of BigQuery dataset IDs created for raw, staging, and analytics marts layers."
  value       = module.game_project.bigquery_dataset_ids
}

output "dbt_runner_service_account_email" {
  description = "Email of the dbt-runner service account."
  value       = module.game_project.dbt_runner_service_account_email
}

output "ai_agent_reader_service_account_email" {
  description = "Email of the ai-agent-reader service account."
  value       = module.game_project.ai_agent_reader_service_account_email
}

output "dbt_ci_service_account_email" {
  description = "Email of the dbt-ci service account for Slim CI PR validation."
  value       = module.game_project.dbt_ci_service_account_email
}

output "wif_pool_name" {
  description = "Full resource name of the GitHub Actions Workload Identity Pool when enabled."
  value       = module.game_project.wif_pool_name
}

output "wif_provider_name" {
  description = "Full resource name of the GitHub Actions OIDC Workload Identity Provider when enabled."
  value       = module.game_project.wif_provider_name
}

output "artifact_registry_url" {
  description = "Docker repository URL in Artifact Registry for Cloud Run images when Cloud Run is enabled."
  value       = module.game_project.artifact_registry_url
}

output "mcp_server_url" {
  description = "Service URI of the IAM-authenticated liveops-mcp-server Cloud Run v2 service when Cloud Run is enabled."
  value       = module.game_project.mcp_server_url
}

output "agent_ui_url" {
  description = "Service URI of the IAM-authenticated liveops-agent-ui Cloud Run v2 service when Cloud Run is enabled."
  value       = module.game_project.agent_ui_url
}

output "cloud_run_deployer_service_account_email" {
  description = "Email of the least-privilege cloud-run-deployer service account when Cloud Run is enabled."
  value       = module.game_project.cloud_run_deployer_service_account_email
}

output "agent_ui_iap_enabled" {
  description = "Whether Cloud Run native Identity-Aware Proxy (IAP) is enabled on liveops-agent-ui."
  value       = module.game_project.agent_ui_iap_enabled
}

output "agent_ui_oidc_login_enabled" {
  description = "Whether Google OIDC login is enabled on liveops-agent-ui."
  value       = module.game_project.agent_ui_oidc_login_enabled
}

output "streamlit_secrets_secret_id" {
  description = "Secret Manager secret ID holding Streamlit OIDC secrets.toml when OIDC login is enabled."
  value       = module.game_project.streamlit_secrets_secret_id
}
