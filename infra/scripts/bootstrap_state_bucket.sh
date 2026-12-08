#!/usr/bin/env bash
set -euo pipefail

# Idempotently provisions a GCS Terraform remote state bucket in asia-northeast1.
# Usage:
#   GCP_PROJECT_ID=<project-id> ./infra/scripts/bootstrap_state_bucket.sh
#   GCP_PROJECT_ID=<project-id> GAME_ID=aether_chronicle ./infra/scripts/bootstrap_state_bucket.sh
#   ./infra/scripts/bootstrap_state_bucket.sh <project-id> [bucket-name]
#   ./infra/scripts/bootstrap_state_bucket.sh --project-id <project-id> [--bucket <bucket-name>] [--game-id <game-id>]
# Example:
#   terraform -chdir=infra/terraform/games/chrono_quest init -backend-config="bucket=<project-id>-tfstate" -backend-config="prefix=terraform/state"

REGION="asia-northeast1"
PROJECT_ID="${GCP_PROJECT_ID:-}"
BUCKET_NAME=""
GAME_ID="${GAME_ID:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --project-id)
      [[ $# -ge 2 ]] || { echo "Error: --project-id requires a value." >&2; exit 1; }
      PROJECT_ID="$2"
      shift 2
      ;;
    --bucket)
      [[ $# -ge 2 ]] || { echo "Error: --bucket requires a value." >&2; exit 1; }
      BUCKET_NAME="$2"
      shift 2
      ;;
    --game-id)
      [[ $# -ge 2 ]] || { echo "Error: --game-id requires a value." >&2; exit 1; }
      GAME_ID="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--project-id <id>] [--bucket <name>] [--game-id <id>] | [<project-id> [bucket-name]]"
      exit 0
      ;;
    -*)
      echo "Error: Unknown option: $1" >&2
      exit 1
      ;;
    *)
      if [[ -z "${PROJECT_ID// /}" ]]; then
        PROJECT_ID="$1"
      elif [[ -z "${BUCKET_NAME// /}" ]]; then
        BUCKET_NAME="$1"
      else
        echo "Error: Unexpected positional argument: $1" >&2
        exit 1
      fi
      shift
      ;;
  esac
done

if [[ -z "${PROJECT_ID// /}" ]]; then
  echo "Error: GCP project ID is required. Pass --project-id <id>, positional <id>, or set GCP_PROJECT_ID." >&2
  exit 1
fi

PROJECT_ID="$(printf '%s' "$PROJECT_ID" | xargs)"
if [[ -z "${BUCKET_NAME// /}" ]]; then
  BUCKET_NAME="${PROJECT_ID}-tfstate"
else
  BUCKET_NAME="$(printf '%s' "$BUCKET_NAME" | xargs)"
fi

GAME_ID="${GAME_ID#"${GAME_ID%%[![:space:]]*}"}"
GAME_ID="${GAME_ID%"${GAME_ID##*[![:space:]]}"}"
if [[ -z "${GAME_ID}" ]]; then
  GAME_ID="chrono_quest"
fi

if [[ "${GAME_ID}" == *$'\n'* ]] || ! (export LC_ALL=C; [[ "${GAME_ID}" =~ ^[a-z][a-z0-9]*(_[a-z0-9]+)*$ ]]); then
  echo "Error: Invalid GAME_ID '${GAME_ID}'. Must be lowercase snake_case (e.g., chrono_quest, aether_chronicle)." >&2
  exit 1
fi

if ! command -v gcloud >/dev/null 2>&1; then
  echo "Error: gcloud CLI is not installed or not found in PATH." >&2
  exit 1
fi

if gcloud storage buckets describe "gs://${BUCKET_NAME}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "State bucket gs://${BUCKET_NAME} already exists in project ${PROJECT_ID}. Skipping creation."
else
  echo "Creating Terraform state bucket gs://${BUCKET_NAME} in ${REGION}..."
  gcloud storage buckets create "gs://${BUCKET_NAME}" \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --uniform-bucket-level-access \
    --public-access-prevention=enforced \
    --soft-delete-duration=7d

  echo "Enabling object versioning on gs://${BUCKET_NAME}..."
  gcloud storage buckets update "gs://${BUCKET_NAME}" \
    --project="${PROJECT_ID}" \
    --versioning
fi

echo ""
echo "Next step - initialize Terraform backend:"
echo "  terraform -chdir=infra/terraform/games/${GAME_ID} init \\"
echo "    -backend-config=\"bucket=${BUCKET_NAME}\" \\"
echo "    -backend-config=\"prefix=terraform/state\""
