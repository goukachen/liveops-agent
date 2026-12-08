terraform {
  # Remote GCS state backend (pass bucket and prefix via -backend-config):
  #   terraform -chdir=infra/terraform/games/aether_chronicle init \
  #     -backend-config="bucket=<PROJECT_ID>-tfstate" \
  #     -backend-config="prefix=terraform/state"
  backend "gcs" {}
}
