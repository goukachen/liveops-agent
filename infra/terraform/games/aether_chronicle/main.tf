module "game_project" {
  source = "../../modules/game_project"

  project_id                              = var.project_id
  game_id                                 = "aether_chronicle"
  game_display_name                       = "Aether Chronicle"
  region                                  = "asia-northeast1"
  environment                             = var.environment
  github_repository                       = var.github_repository
  wif_pool_id                             = var.wif_pool_id
  wif_provider_id                         = var.wif_provider_id
  gcs_bucket_name                         = var.gcs_bucket_name
  ai_workspace_bucket_name                = var.ai_workspace_bucket_name
  dbt_artifacts_bucket_name               = var.dbt_artifacts_bucket_name
  gcs_storage_class                       = var.gcs_storage_class
  gcs_noncurrent_version_retention_days   = var.gcs_noncurrent_version_retention_days
  ai_workspace_session_retention_days     = var.ai_workspace_session_retention_days
  dbt_artifacts_noncurrent_retention_days = var.dbt_artifacts_noncurrent_retention_days
  gcs_force_destroy                       = var.gcs_force_destroy
  bq_delete_contents_on_destroy           = var.bq_delete_contents_on_destroy
  enable_apis                             = var.enable_apis
  enable_cloud_run                        = var.enable_cloud_run
  cloud_run_image                         = var.cloud_run_image
  cloud_run_min_instances                 = var.cloud_run_min_instances
  cloud_run_max_instances                 = var.cloud_run_max_instances
  mcp_server_ingress                      = var.mcp_server_ingress
  enable_iap                              = var.enable_iap
  iap_access_members                      = var.iap_access_members
  enable_oidc_login                       = var.enable_oidc_login
  admin_emails                            = var.admin_emails
  static_tenant_access_mode               = var.static_tenant_access_mode
  app_edition                             = var.app_edition
  daily_user_query_limit                  = var.daily_user_query_limit
  daily_platform_llm_budget_usd           = var.daily_platform_llm_budget_usd
  tenant_project_overrides                = var.tenant_project_overrides
}
