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
