terraform {
  required_version = ">= 1.5.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = "asia-northeast1"

  # Authentication uses Application Default Credentials (ADC) or Workload Identity Federation.
  # Never hardcode project IDs or JSON service account keys.
  default_labels = {
    game_id    = "aether_chronicle"
    env        = var.environment
    managed_by = "terraform"
  }
}
