variable "project_id" {
  type        = string
  description = "Target GCP project ID for this game tenant (supply via TF_VAR_project_id or local .tfvars; never hardcode)."

  validation {
    condition     = length(trimspace(var.project_id)) > 0
    error_message = "project_id must be a non-empty GCP project ID."
  }
}

variable "game_id" {
  type        = string
  description = "Lowercase snake_case identifier for the onboarded game tenant (e.g., chrono_quest)."

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]*$", var.game_id))
    error_message = "game_id must be lowercase snake_case matching ^[a-z][a-z0-9_]*$."
  }
}

variable "game_display_name" {
  type        = string
  description = "Human-readable display name for the game tenant (e.g., 'Chrono Quest')."

  validation {
    condition     = length(trimspace(var.game_display_name)) > 0
    error_message = "game_display_name must be a non-empty string."
  }
}

variable "region" {
  type        = string
  default     = "asia-northeast1"
  description = "GCP region for GCS and BigQuery resources. Strictly restricted to asia-northeast1 (Tokyo)."

  validation {
    condition     = var.region == "asia-northeast1"
    error_message = "region must be \"asia-northeast1\"."
  }
}

variable "environment" {
  type        = string
  default     = "prod"
  description = "Deployment environment identifier (dev, stg, or prod)."

  validation {
    condition     = contains(["dev", "stg", "prod"], var.environment)
    error_message = "environment must be one of: dev, stg, prod."
  }
}

variable "github_repository" {
  type        = string
  default     = "goukachen/liveops-agent"
  nullable    = true
  description = "GitHub repository allowed to impersonate service accounts via Workload Identity Federation in 'owner/repo' format (set to null to disable WIF)."

  validation {
    condition     = var.github_repository == null || trimspace(var.github_repository) == "" || can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", trimspace(var.github_repository)))
    error_message = "github_repository must be in 'owner/repo' format when provided."
  }
}

variable "wif_pool_id" {
  type        = string
  default     = "github-actions-pool"
  description = "GCP Workload Identity Pool ID created for GitHub Actions OIDC authentication."

  validation {
    condition     = length(trimspace(var.wif_pool_id)) > 0
    error_message = "wif_pool_id must be a non-empty string."
  }
}

variable "wif_provider_id" {
  type        = string
  default     = "github-oidc"
  description = "GCP Workload Identity Pool Provider ID created for GitHub Actions OIDC authentication."

  validation {
    condition     = length(trimspace(var.wif_provider_id)) > 0
    error_message = "wif_provider_id must be a non-empty string."
  }
}

variable "gcs_bucket_name" {
  type        = string
  default     = null
  nullable    = true
  description = "Optional globally unique GCS bucket name for raw data lake. Defaults to '<project_id>-<game_slug>-raw-<environment>' when null."
}

variable "ai_workspace_bucket_name" {
  type        = string
  default     = null
  nullable    = true
  description = "Optional globally unique GCS bucket name for AI agent chat sessions and distilled memories. Defaults to '<project_id>-<game_slug>-ai-workspace-<environment>' when null."
}

variable "dbt_artifacts_bucket_name" {
  type        = string
  default     = null
  nullable    = true
  description = "Optional globally unique GCS bucket name for dbt production artifacts (e.g., manifest.json for Slim CI --defer). Defaults to '<project_id>-<game_slug>-dbt-artifacts' when null."
}

variable "gcs_storage_class" {
  type        = string
  default     = "STANDARD"
  description = "Default storage class for the raw data lake GCS bucket."

  validation {
    condition     = contains(["STANDARD", "NEARLINE", "COLDLINE", "ARCHIVE"], var.gcs_storage_class)
    error_message = "gcs_storage_class must be one of: STANDARD, NEARLINE, COLDLINE, ARCHIVE."
  }
}

variable "gcs_noncurrent_version_retention_days" {
  type        = number
  default     = 30
  description = "Number of days to retain noncurrent object versions in raw_data_lake before lifecycle deletion."

  validation {
    condition     = var.gcs_noncurrent_version_retention_days >= 1
    error_message = "gcs_noncurrent_version_retention_days must be at least 1."
  }
}

variable "ai_workspace_session_retention_days" {
  type        = number
  default     = 90
  description = "Number of days to retain episodic chat session JSON files under chat_sessions/ before lifecycle deletion."

  validation {
    condition     = var.ai_workspace_session_retention_days >= 7
    error_message = "ai_workspace_session_retention_days must be at least 7."
  }
}

variable "dbt_artifacts_noncurrent_retention_days" {
  type        = number
  default     = 30
  description = "Number of days to retain noncurrent object versions in dbt_artifacts before lifecycle deletion."

  validation {
    condition     = var.dbt_artifacts_noncurrent_retention_days >= 1
    error_message = "dbt_artifacts_noncurrent_retention_days must be at least 1."
  }
}

variable "gcs_force_destroy" {
  type        = bool
  default     = false
  description = "Whether to force-delete all objects (including versions) when destroying GCS buckets."
}

variable "bq_delete_contents_on_destroy" {
  type        = bool
  default     = false
  description = "Whether to delete all tables when destroying BigQuery datasets."
}

variable "enable_apis" {
  type        = bool
  default     = true
  description = "Whether Terraform should enable required GCP APIs (BigQuery, Cloud Storage, IAM, IAM Credentials, STS)."
}

variable "enable_cloud_run" {
  type        = bool
  default     = false
  nullable    = false
  description = "Whether to provision Cloud Run v2 services, Artifact Registry repository, Secret Manager containers, and deployer IAM bindings."

  validation {
    condition     = contains([true, false], var.enable_cloud_run)
    error_message = "enable_cloud_run must be a boolean value."
  }
}

variable "cloud_run_image" {
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
  nullable    = false
  description = "Initial container image URI used when provisioning Cloud Run v2 services (subsequent deployments update images via CI/CD)."

  validation {
    condition     = length(trimspace(var.cloud_run_image)) > 0
    error_message = "cloud_run_image must be a non-empty container image URI."
  }
}

variable "cloud_run_min_instances" {
  type        = number
  default     = 0
  nullable    = false
  description = "Minimum instance count for Cloud Run v2 services (defaults to 0 for scale-to-zero)."

  validation {
    condition     = var.cloud_run_min_instances >= 0
    error_message = "cloud_run_min_instances must be at least 0."
  }
}

variable "cloud_run_max_instances" {
  type        = number
  default     = 2
  nullable    = false
  description = "Maximum instance count for Cloud Run v2 services (1 to 20)."

  validation {
    condition     = var.cloud_run_max_instances >= 1 && var.cloud_run_max_instances <= 20
    error_message = "cloud_run_max_instances must be between 1 and 20."
  }
}

variable "mcp_server_ingress" {
  type        = string
  default     = "INGRESS_TRAFFIC_ALL"
  nullable    = false
  description = "Ingress setting for liveops-mcp-server (INGRESS_TRAFFIC_ALL or INGRESS_TRAFFIC_INTERNAL_ONLY). INGRESS_TRAFFIC_ALL still strictly enforces IAM OIDC invocation limited to ai-agent-reader (no public unauthenticated access); enable INGRESS_TRAFFIC_INTERNAL_ONLY only when agent_ui has Direct VPC Egress and subnet Private Google Access configured."

  validation {
    condition     = contains(["INGRESS_TRAFFIC_ALL", "INGRESS_TRAFFIC_INTERNAL_ONLY"], var.mcp_server_ingress)
    error_message = "mcp_server_ingress must be either INGRESS_TRAFFIC_ALL or INGRESS_TRAFFIC_INTERNAL_ONLY."
  }
}

variable "enable_iap" {
  type        = bool
  default     = false
  nullable    = false
  description = "Whether to enable Cloud Run native Identity-Aware Proxy (IAP) on liveops-agent-ui (requires enable_cloud_run = true)."

  validation {
    condition     = contains([true, false], var.enable_iap)
    error_message = "enable_iap must be a boolean value."
  }
}

variable "iap_access_members" {
  type        = list(string)
  default     = []
  nullable    = false
  description = "IAM members granted roles/iap.httpsResourceAccessor on liveops-agent-ui when enable_iap is true (must start with user:, group:, domain:, or serviceAccount:)."

  validation {
    condition = alltrue([
      for member in var.iap_access_members :
      can(regex("^(user|group|domain|serviceAccount):\\S+$", trimspace(member)))
    ])
    error_message = "Each element in iap_access_members must start with user:, group:, domain:, or serviceAccount: followed by a non-empty principal."
  }
}

variable "enable_oidc_login" {
  type        = bool
  default     = false
  nullable    = false
  description = "Whether to enable Google OIDC login in liveops-agent-ui by mounting Secret Manager streamlit secrets.toml (requires enable_cloud_run = true)."

  validation {
    condition     = contains([true, false], var.enable_oidc_login)
    error_message = "enable_oidc_login must be a boolean value."
  }
}

variable "admin_emails" {
  type        = string
  default     = ""
  nullable    = false
  description = "Comma-separated administrator email allowlist injected as ADMIN_EMAILS into liveops-agent-ui when enable_oidc_login is true."

  validation {
    condition = trimspace(var.admin_emails) == "" || alltrue([
      for email in split(",", var.admin_emails) :
      can(regex("^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$", trimspace(email)))
    ])
    error_message = "admin_emails must be empty or a comma-separated list of valid email addresses."
  }
}

variable "static_tenant_access_mode" {
  type        = string
  default     = "admin_only"
  nullable    = false
  description = "Access mode for built-in static tenants when OIDC login is enabled (admin_only or all_readonly)."

  validation {
    condition     = contains(["admin_only", "all_readonly"], var.static_tenant_access_mode)
    error_message = "static_tenant_access_mode must be either admin_only or all_readonly."
  }
}

variable "app_edition" {
  type        = string
  default     = "auto"
  nullable    = false
  description = "UI edition mode injected as APP_EDITION into liveops-agent-ui (auto, user, or developer)."

  validation {
    condition     = contains(["auto", "user", "developer"], var.app_edition)
    error_message = "app_edition must be one of: auto, user, developer."
  }
}

variable "daily_user_query_limit" {
  type        = number
  default     = 0
  nullable    = false
  description = "Optional daily per-user query quota injected as DAILY_USER_QUERY_LIMIT into liveops-agent-ui when > 0 (0 disables limit)."

  validation {
    condition     = var.daily_user_query_limit >= 0 && floor(var.daily_user_query_limit) == var.daily_user_query_limit
    error_message = "daily_user_query_limit must be a non-negative integer."
  }
}

variable "daily_platform_llm_budget_usd" {
  type        = number
  default     = 0
  nullable    = false
  description = "Optional daily platform LLM USD budget cap injected as DAILY_PLATFORM_LLM_BUDGET_USD into liveops-agent-ui when > 0 (0 disables cap)."

  validation {
    condition     = var.daily_platform_llm_budget_usd >= 0
    error_message = "daily_platform_llm_budget_usd must be non-negative."
  }
}

variable "tenant_project_overrides" {
  type        = map(string)
  default     = {}
  nullable    = false
  description = "Optional mapping of built-in game_id to target GCP project ID injected as JSON env var TENANT_PROJECT_OVERRIDES into liveops-agent-ui for cross-project routing (never hardcode real project IDs in committed files)."

  validation {
    condition = alltrue([
      for game_id, project_id in var.tenant_project_overrides :
      can(regex("^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$", game_id)) && can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", project_id))
    ])
    error_message = "tenant_project_overrides keys must be lowercase snake_case game_ids and values must be valid GCP project IDs."
  }
}
