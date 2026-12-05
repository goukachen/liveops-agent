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
