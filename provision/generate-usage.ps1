# Run from this directory after apply. Requires PowerShell 7 and cloud CLIs.
# One bounded batch; nothing scheduled. Reuses keys to bound retained test data.
param([ValidateRange(1,20)][int]$Count = 5)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed (exit $LASTEXITCODE). Stopping the batch." }
}
$terraform = if (Test-Path './tools/terraform.exe') { './tools/terraform.exe' } else { 'terraform' }
$raw = Invoke-Checked $terraform @('output', '-json', 'lab')
$lab = ($raw -join "`n") | ConvertFrom-Json
foreach ($cli in @('aws', 'gcloud', 'bq')) { Get-Command $cli -ErrorAction Stop | Out-Null }
if ($lab.azure_storage_account) { Get-Command az -ErrorAction Stop | Out-Null }
New-Item -ItemType Directory -Force -Path './usage-local' | Out-Null
$payload = Join-Path (Resolve-Path './usage-local') 'payload.txt'
[IO.File]::WriteAllText($payload, ('x' * 65536))
$itemPath = Join-Path (Resolve-Path './usage-local') 'item.json'
$env:AWS_PAGER = ''
for ($i = 1; $i -le $Count; $i++) {
    foreach ($team in @('analytics','platform')) {
        $item = @{ id = @{ S = "sample-$i" }; team = @{ S = $team }; value = @{ N = "$i" } }
        [IO.File]::WriteAllText($itemPath, ($item | ConvertTo-Json -Depth 5 -Compress))
        $table = $lab.aws_tables.$team
        Invoke-Checked aws @('dynamodb','put-item','--table-name',$table,'--item',"file://$itemPath",'--region',$lab.aws_region) | Out-Null
    }
    Invoke-Checked aws @('sqs','send-message','--queue-url',$lab.aws_queue_url,'--message-body',"finops-sample-$i",'--region',$lab.aws_region) | Out-Null
    Invoke-Checked gcloud @('storage','cp',$payload,"gs://$($lab.gcp_bucket)/samples/sample-$i.txt",'--project',$lab.gcp_project,'--quiet') | Out-Null
    Invoke-Checked gcloud @('storage','cat',"gs://$($lab.gcp_bucket)/samples/sample-$i.txt",'--project',$lab.gcp_project) | Out-Null
    Invoke-Checked gcloud @('pubsub','topics','publish',$lab.gcp_topic,'--message',"finops-sample-$i",'--project',$lab.gcp_project,'--quiet') | Out-Null
    if ($lab.aws_bucket) {
        Invoke-Checked aws @('s3','cp',$payload,"s3://$($lab.aws_bucket)/samples/sample-$i.txt",'--region',$lab.aws_region,'--only-show-errors') | Out-Null
        Invoke-Checked aws @('s3api','head-object','--bucket',$lab.aws_bucket,'--key',"samples/sample-$i.txt",'--region',$lab.aws_region) | Out-Null
    }
    if ($lab.azure_storage_account) {
        Invoke-Checked az @('storage','blob','upload','--account-name',$lab.azure_storage_account,'--container-name','lab','--name',"sample-$i.txt",'--file',$payload,'--overwrite','true','--auth-mode','login','--subscription',$lab.azure_subscription,'--only-show-errors','--output','none') | Out-Null
        Invoke-Checked az @('storage','blob','show','--account-name',$lab.azure_storage_account,'--container-name','lab','--name',"sample-$i.txt",'--auth-mode','login','--subscription',$lab.azure_subscription,'--only-show-errors','--output','none') | Out-Null
    }
    Start-Sleep -Seconds 1
}
# A tiny compute query, no stored table scan. Billing may record zero bytes billed.
Invoke-Checked bq @("--project_id=$($lab.gcp_project)",'--location=US','query','--use_legacy_sql=false','--maximum_bytes_billed=10000000','SELECT SUM(x) AS sample_total FROM UNNEST(GENERATE_ARRAY(1, 1000)) AS x') | Out-Null
Write-Host "Completed $Count samples. Billing exports are delayed; check again over the next 24-48 hours."
