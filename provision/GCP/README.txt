GCP-ONLY FINOPS LAB

Run all commands in THIS folder, not the parent multicloud folder. Terraform
creates the infrastructure. The parent's Python script generates usage AFTER
deployment and currently expects all three clouds; do not run it for this lab.
This standalone folder has no AWS/Azure providers, variables or credentials.
It creates new resources with its own state; it does not migrate resources
already managed by the parent configuration. Avoid running both VM deployments
against the same free allowance.

BEFORE YOU START
Install Terraform >=1.9 and Google Cloud CLI on your computer. Check:
  terraform version
  gcloud version
Use Windows Command Prompt or Bash. No PowerShell or Python is needed to deploy.
In Google Cloud Console, create/select a dedicated project and link an active
billing account or trial. Copy the PROJECT ID, not its name or project number.
The selected login must be allowed to enable APIs and create Compute Engine,
Cloud Storage, BigQuery and Pub/Sub resources in that project. On an organization
project, ask its administrator for the corresponding permissions if needed.

SIGN IN (replace YOUR_PROJECT_ID in every command)
  gcloud auth login
  gcloud config set project YOUR_PROJECT_ID
  gcloud services enable serviceusage.googleapis.com --project=YOUR_PROJECT_ID
  gcloud auth application-default login
  gcloud auth application-default set-quota-project YOUR_PROJECT_ID
Use the same intended Google account for both browser login prompts. Terraform
uses application default credentials; the gcloud login alone is not enough.

CONFIGURE
Copy terraform.tfvars.example to terraform.tfvars with your file manager, or
in Windows Command Prompt:
  copy terraform.tfvars.example terraform.tfvars
In Bash: cp terraform.tfvars.example terraform.tfvars
Edit terraform.tfvars and set your actual project ID. Leave region and disk
defaults intact. Set enable_gcp_vm=false if your free VM allowance is already
being used elsewhere.

DEPLOY
  terraform init
  terraform fmt
  terraform validate
  terraform plan -out=gcp.tfplan
Review the project and resources, then actually create them:
  terraform apply gcp.tfplan
Applying a saved plan starts creation without another confirmation prompt.
  terraform output lab

CREATED RESOURCES
One e2-micro VM in us-central1-a, with a 10 GB pd-standard Debian boot disk and
no public IP; one VPC and subnet; one private regional Standard bucket; one
Pub/Sub topic; and one US BigQuery dataset for billing exports. Relevant service
APIs are enabled. The plan also includes four API-enablement resources and
a local random ID used to avoid naming collisions.
The VM runs ten minutes of local CPU activity on startup and stays running
afterward. It has no inbound firewall rule or internet NAT.

COLLECT BILLING DATA
Billing > Billing export > BigQuery export > enable Detailed usage cost.
Select the project and gcp_billing_dataset name from terraform output lab.
You need billing-account permissions for this separate step. Dataset creation
alone does not enable export. Export can take hours to appear, with initial
backfill taking longer. Small/free usage may yield sparse or zero-cost rows.

OPTIONAL SMALL GCP-ONLY ACTIVITY
Use the names from terraform output lab in these commands, replacing the
placeholders. Create a small sample.txt file using your text editor first.
  gcloud storage cp sample.txt gs://YOUR_BUCKET/samples/sample.txt --project=YOUR_PROJECT_ID
  gcloud storage cat gs://YOUR_BUCKET/samples/sample.txt --project=YOUR_PROJECT_ID
  gcloud pubsub topics publish YOUR_TOPIC --message=finops-sample --project=YOUR_PROJECT_ID
Run a few times manually over several days. The topic has no subscription;
publishing generates activity but messages are not retained for a consumer.

COST AND CLEANUP
This uses the same small resource settings as the multicloud lab, designed for
eligible, unused GCP free allowances. Terraform does not impose a $0 cap. Check
current eligibility and other billing-account usage before applying. Budgets
are alerts, not spending limits. Do not deploy a second lab VM if your allowance
is already occupied. The VM keeps running until removed.
After collecting and downloading your data:
  terraform plan -destroy
  terraform destroy
The bucket refuses deletion if nonempty, and the billing dataset refuses deletion
while it contains tables. Archive any billing data first, disable billing export
to that dataset, and remove only lab objects/tables before retrying destroy.
Destroy deletes the VM disk and lab resources, but leaves the existing project,
billing account and enabled APIs. Keep terraform.tfstate until cleanup completes.
State is independent of the parent lab and should remain private.

VALIDATION
Checked that this configuration includes only Google/random providers and GCP
variables/resources. Terraform provider validation and deployment have not been
run here because Terraform is unavailable. Run init/validate/plan as above.
No resources have been deployed on your behalf.

REFERENCES
https://docs.cloud.google.com/docs/terraform/authentication
https://docs.cloud.google.com/service-usage/docs/enable-disable
https://docs.cloud.google.com/free/docs/free-cloud-features
https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-setup
