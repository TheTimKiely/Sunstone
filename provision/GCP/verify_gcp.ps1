
# verify-gcp.ps1
# Run from the Terraform working directory.

$ErrorActionPreference = 'Stop'

$labJson = terraform output -json lab
if ($LASTEXITCODE -ne 0 -or -not $labJson) {
    throw "Cannot read Terraform output 'lab'."
}

$lab = $labJson | ConvertFrom-Json
$project = [string]$lab.gcp_project

Write-Host "Validating project: $project"

function Assert-Resource {
    param(
        [string]$Label,
        [string]$Tool,
        [string[]]$Arguments
    )

    & $Tool @Arguments | Out-Null

    if ($LASTEXITCODE -ne 0) {
        throw "FAIL: $Label (missing or inaccessible)"
    }
    Write-Host "PASS: $Label"
}

# 1. Required APIs
$enabled = @(gcloud services list --enabled `
    "--project=$project" `
    '--format=value(config.name)')

if ($LASTEXITCODE -ne 0) {
    throw "Unable to list enabled APIs."
}

foreach ($api in @(
    'compute.googleapis.com',
    'storage.googleapis.com',
    'bigquery.googleapis.com',
    'pubsub.googleapis.com'
)) {
    if ($enabled -notcontains $api) {
        throw "FAIL: API not enabled: $api"
    }
    Write-Host "PASS: API $api"
}

# 2. Storage, BigQuery, Pub/Sub
Assert-Resource "Cloud Storage bucket" "gcloud" @(
    "storage", "buckets", "describe",
    "gs://$($lab.gcp_bucket)",
    "--project=$project"
)

Assert-Resource "BigQuery dataset" "bq" @(
    "show", "--format=prettyjson",
    "${project}:$($lab.gcp_billing_dataset)"
)

Assert-Resource "Pub/Sub topic" "gcloud" @(
    "pubsub", "topics", "describe",
    $lab.gcp_topic, "--project=$project"
)

# 3. Optional VPC, subnet, and VM
if ($lab.gcp_vm) {
    $name = [string]$lab.gcp_vm

    Assert-Resource "VPC network" "gcloud" @(
        "compute", "networks", "describe",
        $name, "--project=$project"
    )

    $subnetJson = gcloud compute networks subnets describe `
        $name --region=us-central1 `
        "--project=$project" --format=json

    if ($LASTEXITCODE -ne 0) {
        throw "FAIL: subnet not found"
    }

    $subnet = $subnetJson | ConvertFrom-Json
    if ($subnet.ipCidrRange -ne '10.80.0.0/24' -or
        -not $subnet.privateIpGoogleAccess) {
        throw "FAIL: subnet configuration mismatch"
    }
    Write-Host "PASS: subnet CIDR and private Google access"

    $vmJson = gcloud compute instances describe `
        $name --zone=us-central1-a `
        "--project=$project" --format=json

    if ($LASTEXITCODE -ne 0) {
        throw "FAIL: VM not found"
    }

    $vm = $vmJson | ConvertFrom-Json

    if (($vm.machineType -split '/')[-1] -ne 'e2-micro') {
        throw "FAIL: unexpected machine type"
    }

    if ($vm.networkInterfaces[0].accessConfigs) {
        throw "FAIL: unexpected external IP configuration"
    }

    Write-Host "PASS: VM configuration"
    Write-Host "VM runtime status: $($vm.status)"

    if ($vm.status -ne 'RUNNING') {
        Write-Warning "VM exists but is not running."
    }
}

Write-Host "`nAll infrastructure configuration checks passed."
