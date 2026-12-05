<#
.SYNOPSIS
    Idempotently provisions a GCS Terraform remote state bucket in asia-northeast1.

.DESCRIPTION
    Creates <project_id>-tfstate (or a custom bucket name) with Uniform Bucket-Level Access,
    Public Access Prevention (enforced), 7-day soft delete, and object versioning enabled.
    Reads GCP_PROJECT_ID from -ProjectId parameter or $env:GCP_PROJECT_ID (never hardcoded).

.EXAMPLE
    $env:GCP_PROJECT_ID = "my-game-gcp-project"
    .\infra\scripts\bootstrap_state_bucket.ps1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$ProjectId = $env:GCP_PROJECT_ID,

    [Parameter(Mandatory = $false)]
    [string]$BucketName = ""
)

$ErrorActionPreference = "Stop"
$Region = "asia-northeast1"

if ([string]::IsNullOrWhiteSpace($ProjectId)) {
    Write-Error "GCP project ID is required. Pass -ProjectId <ID> or set `$env:GCP_PROJECT_ID."
    exit 1
}

$ProjectId = $ProjectId.Trim()
if ([string]::IsNullOrWhiteSpace($BucketName)) {
    $BucketName = "$ProjectId-tfstate"
} else {
    $BucketName = $BucketName.Trim()
}

if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) {
    Write-Error "gcloud CLI is not installed or not found in PATH."
    exit 1
}

$prevErrorAction = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& gcloud storage buckets describe "gs://$BucketName" --project="$ProjectId" *> $null
$bucketExists = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevErrorAction

if ($bucketExists) {
    Write-Host "State bucket gs://$BucketName already exists in project $ProjectId. Skipping creation."
} else {
    Write-Host "Creating Terraform state bucket gs://$BucketName in $Region..."
    & gcloud storage buckets create "gs://$BucketName" `
        --project="$ProjectId" `
        --location="$Region" `
        --uniform-bucket-level-access `
        --public-access-prevention=enforced `
        --soft-delete-duration=7d
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to create state bucket gs://$BucketName."
        exit $LASTEXITCODE
    }

    Write-Host "Enabling object versioning on gs://$BucketName..."
    & gcloud storage buckets update "gs://$BucketName" `
        --project="$ProjectId" `
        --versioning
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to enable versioning on gs://$BucketName."
        exit $LASTEXITCODE
    }
}

Write-Host ""
Write-Host "Next step - initialize Terraform backend:"
Write-Host "  terraform -chdir=infra/terraform/games/chrono_quest init ``"
Write-Host "    -backend-config=`"bucket=$BucketName`" ``"
Write-Host "    -backend-config=`"prefix=terraform/state`""
