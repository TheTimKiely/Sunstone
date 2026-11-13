MULTICLOUD FINOPS LAB
Prepared November 12, 2026

PURPOSE
One main.tf manages AWS, Google Cloud and Azure using three separate providers.
Resources are not portable between clouds: each provider has its own blocks.
This is a small real-usage lab, not a guarantee of free billing or rich invoices.
No resources have been deployed by the author.

WHAT IS CREATED
AWS: two DynamoDB Standard provisioned tables (1 RCU + 1 WCU each), an SQS
standard queue, and optional private S3 storage.
GCP: one e2-micro VM in us-central1-a with a 10 GB standard persistent boot disk
and no external IP; one private regional Standard bucket; a Pub/Sub topic;
a US BigQuery dataset ready for billing export. The VM runs ten minutes of CPU
activity on startup. VM capacity continues running afterward until destruction.
Azure: a resource group and, by default, one explicitly free-tier Cosmos DB
account with a single-region 400 RU/s shared database and one container.
Optional Standard LRS Hot Blob storage adds real upload/read operations.
Cosmos public data access is disabled; its provisioned capacity is metered, but
the usage generator deliberately does not write Cosmos documents.
Tags/labels identify project, environment, owner, cost_center and team where
supported. Two AWS tables illustrate team allocation without large usage.

COST MODEL AND CONDITIONS
There is no universal Terraform switch that imposes a hard $0 spending cap.
Free allowances are shared with your other resources, sometimes across projects,
regions or linked accounts. Use dedicated lab accounts/subscriptions/projects,
check eligibility in each portal, and do not create extra accounts to renew trials.

AWS: new-account Free plans are credit-based, ending after six months or credit
exhaustion, whichever comes first. DynamoDB's recurring allowance includes 25
RCUs, 25 WCUs and 25 GB Standard storage; these tables use only 2 RCUs/2 WCUs.
SQS includes one million monthly requests. Optional S3 and export storage can
consume trial credits; do not assume the old 12-month S3 offer applies to a new
account. Remain on the Free plan if you need its no-charge trial protection.

GCP: use an active Free Trial or eligible billing account. The selected VM,
region and pd-standard disk are within the documented e2-micro and 30 GB-month
allowances if unused elsewhere. No external IPv4, NAT gateway or load balancer
is created. Storage's eligible regional allowance is 5 GB-months, 5,000 Class A
and 50,000 Class B operations/month. BigQuery includes 10 GiB storage and 1 TiB
query processing/month. Export storage and all other project usage count too.
Only one lab VM should run; setting enable_gcp_vm=false removes it and its disk.

Azure: Cosmos free tier must be enabled at creation and only one account per
subscription may use it. Its allowance is 1,000 RU/s and 25 GB; this lab uses
400 RU/s with no autoscale or extra regions. If your free slot is occupied, set
enable_azure_cosmos=false. Do not bypass a rejection by disabling free_tier_enabled.
Optional Blob storage requires an active applicable free-service allowance or
trial credits. Check the portal's exact storage/operation allowance. Keep the
trial spending limit in place. A credit-backed trial is time limited.

Start with enable_trial_storage=false. Set it true only after verifying BOTH
AWS and Azure trial/storage eligibility. This adds better storage usage variety,
but is explicitly credit/eligibility-dependent rather than always-free.
Budget alerts notify; they do not cap charges. Configure small actual-cost AND
forecast alerts in each billing console and monitor credits separately.

PREREQUISITES AND LOGIN (POWERSHELL 7)
Install Terraform >=1.9, AWS CLI v2, Azure CLI and Google Cloud CLI (including bq).
If tools/terraform.exe is present, use it in place of terraform below.
Use an AWS profile authenticated with short-lived credentials; avoid root keys.
  aws configure sso
  aws sso login --profile YOUR_PROFILE
  $env:AWS_PROFILE = 'YOUR_PROFILE'
  aws sts get-caller-identity
  az login
  az account set --subscription YOUR_SUBSCRIPTION_ID
  gcloud auth login
  gcloud auth application-default login
  gcloud config set project YOUR_PROJECT_ID
  gcloud auth application-default set-quota-project YOUR_PROJECT_ID

The GCP project must already exist with billing linked. The provisioning identity
needs permission to enable its service APIs and create the listed resources.
The Azure identity needs resource creation and provider registration permissions.
Billing export setup requires separate billing access, not just resource access.
For optional Azure usage uploads, grant your signed-in user Storage Blob Data
Contributor on the lab storage account; subscription Contributor alone does not
grant data-plane access. Allow role assignments time to propagate.
All three providers need working credentials, even if optional resources are off.

DEPLOY
  Copy-Item terraform.tfvars.example terraform.tfvars
Edit the three IDs, owner, and eligibility switches in terraform.tfvars.
  terraform init
  terraform fmt -check
  terraform validate
  terraform plan -out=lab.tfplan
Review the resource list and selected accounts, then:
  terraform apply lab.tfplan
  terraform output lab
Terraform is not transactional across clouds. If an apply fails, fix it and
rerun plan/apply or destroy the partial deployment. Do not delete the state.
Keep .terraform.lock.hcl for reproducible provider versions.
State can contain credentials returned by cloud APIs, including storage/database
keys. Keep state private; this folder is under OneDrive, so review sync access.

ENABLE EXPORTS BEFORE GENERATING ACTIVITY
Exports are a manual billing-admin setup step, NOT enabled by main.tf. The GCP
dataset alone does not start an export. Prefer keeping exported billing files
in separate destinations outside this disposable lab.

AWS: Billing and Cost Management > Data Exports > Create > Standard export.
Choose CUR 2.0, include resource IDs and tags, use daily/hourly granularity as
available, and choose CSV/GZIP for easy inspection or Parquet for analysis.
Let the console configure a dedicated private destination bucket and policy.
Activate project/environment/owner/cost_center/team as cost-allocation tags in
Billing. Tag activation/availability is delayed. Avoid the QuickSight dashboard
option for this lab. Export delivery may take 24 hours. S3 storage/requests have
standard charges, potentially covered by credits. If the Free plan does not
offer the export, use its available billing/usage downloads; do not upgrade
solely to enable an export without accepting paid-plan exposure.

GCP: Billing > Billing export > BigQuery export > Detailed usage cost > Enable.
Select your project and the finops_billing_* dataset printed by Terraform.
This is billing-account-wide data, not just this project's resources. Keep this
in mind for access and volume. Also use native labels in analyses. Exported
tables can take hours to appear and initial backfill can take several days.
Use a maximum-bytes-billed cap when querying real billing tables.

Azure: Cost Management + Billing > select your subscription > Exports > Create.
Use daily actual-cost details, or FOCUS cost and usage if supported for your
offer. Choose a separate private storage destination and allow the export's
identity the required storage role. If unavailable, download usage details
from Cost analysis/the subscription billing interface. Do not upgrade your
trial just to expose an unsupported export feature. Destination storage counts
toward usage. Check the exact dataset and scope supported by your offer.

For cross-cloud comparison, FOCUS exports are useful when offered. Provider
native exports retain useful provider-specific fields. Match FOCUS versions
before combining them, and retain the original native files.

GENERATE USAGE
  ./generate-usage.ps1 -Count 5
Run manually once per day for 3-7 days. Try counts 2, 5, 10, 5, 2 for variation.
The script writes two tiny DynamoDB records, sends one SQS message, uploads and
reads one 64 KiB GCP object and publishes one Pub/Sub message per sample. With
optional storage enabled it also uploads/inspects one S3 object and Azure blob.
It makes one tiny capped BigQuery query per run. The topic has no subscription;
messages need not be retained to meter publish requests. No ongoing consumers,
polling jobs, schedule, public endpoint or internet traffic generator is added.
Count is limited to 20 per invocation. It does not enforce a global monthly
budget: do not loop or schedule it at high frequency. Object and record keys
are reused, retaining at most 20 objects per storage service (about 1.25 MiB).
At 20 samples/day for 31 days: 620 uploads per storage service, 1,240 DynamoDB
writes, 620 queue sends, 620 topic publishes and 31 tiny queries, plus provider
control-plane/export traffic. SQS messages expire after one day.
These are intentionally small amounts; not every operation appears as a billing
row and some free SKUs may be omitted. Resource metrics are not billing exports.

WHAT TO EXPECT AND ANALYZE
Billing is delayed; wait 24-48 hours and check again. A monthly invoice is a
financial document, not a per-request log, and trial accounts may not issue an
invoice. Credits, zero-cost services, and free allowances can yield sparse data.
Use usage quantity/unit, SKU, region, resource, team, gross/list/effective cost,
credits and net cost where available. Do not infer per-request detail from an
aggregated row. Your own request counts help validate usage, not invoice timing.
For anomaly detection or rich chargeback dashboards, supplement these genuine
exports with clearly marked synthetic data in a separate dataset; tiny free-tier
workloads alone are not a representative enterprise bill. No synthetic invoice
or fabricated provider export is included here.

CLEANUP
After 3-7 days, download your exports and stop the workload. Disable manual
exports to lab destinations before deleting those destinations.
S3 and GCP buckets deliberately refuse destruction when nonempty. Inspect and
remove only lab sample objects after saving anything you need. Preserve billing
files elsewhere first. The GCP billing dataset refuses deletion while it has
tables: export/archive them, then delete its tables through BigQuery if you want
to remove the dataset. Azure lab data is deleted along with its resources.
  terraform plan -destroy
  terraform destroy
Destroy removes cloud resources INCLUDING test records, Cosmos data and the VM
disk. It does not remove the existing GCP project/subscription/account, disable
GCP APIs, or delete any manually created export jobs, storage or role assignments.
Review those separately. Confirm in all three portals that cleanup succeeded.
Do not delete your state until this is complete. Download data before trials end.

PRIMARY SOURCES (rules checked while preparing this lab)
AWS Free Tier: https://aws.amazon.com/free/free-tier-faqs/
DynamoDB: https://aws.amazon.com/dynamodb/pricing/
SQS: https://aws.amazon.com/sqs/pricing/
AWS exports: https://docs.aws.amazon.com/cur/latest/userguide/dataexports-create.html
GCP allowances: https://docs.cloud.google.com/free/docs/free-cloud-features
GCP exports: https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-setup
Azure free services: https://learn.microsoft.com/en-us/azure/cost-management-billing/manage/create-free-services
Cosmos: https://learn.microsoft.com/en-us/azure/cosmos-db/free-tier
Azure exports: https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-improved-exports

VALIDATION
See VALIDATION.txt for checks actually completed. Cloud deployment and billing
results require your own authenticated accounts and are not verified here.
