# One configuration, three provider-specific resource sets. See README.txt first.
terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    google  = { source = "hashicorp/google", version = "~> 7.0" }
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.0" }
    random  = { source = "hashicorp/random", version = "~> 3.7" }
  }
}

variable "gcp_project_id" {
  type        = string
  description = "Existing project with billing linked; use a dedicated lab project."
}
variable "azure_subscription_id" {
  type = string
}
variable "aws_account_id" {
  type        = string
  description = "Expected AWS account ID; prevents accidentally deploying to another account."
  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "Supply the 12-digit AWS account ID."
  }
}
variable "owner" {
  type    = string
  default = "tim"
  validation {
    condition     = can(regex("^[a-z][a-z0-9_-]{0,30}$", var.owner))
    error_message = "Use a short lowercase label, starting with a letter."
  }
}
variable "enable_gcp_vm" {
  type        = bool
  default     = true
  description = "One e2-micro, us-central1, 10 GB pd-standard, no external IP. Shared free allowance."
}
variable "enable_azure_cosmos" {
  type        = bool
  default     = true
  description = "Opt in ONLY if this subscription has no existing free-tier Cosmos account."
}
variable "enable_trial_storage" {
  type        = bool
  default     = false
  description = "Opt in to AWS S3 + Azure Blob only after verifying credits/free-service eligibility."
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [var.aws_account_id]
  default_tags { tags = local.tags }
}
provider "google" {
  project = var.gcp_project_id
  region  = "us-central1"
  zone    = "us-central1-a"
}
provider "azurerm" {
  subscription_id = var.azure_subscription_id
  features {}
}
resource "random_id" "suffix" { byte_length = 4 }
locals {
  name = "finops-${random_id.suffix.hex}"
  tags = { project = "finops-lab", environment = "sandbox", owner = var.owner, cost_center = "learning" }
  teams = toset(["analytics", "platform"])
}

# AWS: 2 x (1 RCU + 1 WCU), Standard class. No autoscaling, backups or streams.
resource "aws_dynamodb_table" "lab" {
  for_each       = local.teams
  name           = "${local.name}-${each.key}"
  billing_mode   = "PROVISIONED"
  read_capacity  = 1
  write_capacity = 1
  hash_key       = "id"
  attribute {
    name = "id"
    type = "S"
  }
  tags = { team = each.key }
}
resource "aws_sqs_queue" "lab" {
  name                      = local.name
  message_retention_seconds = 86400
  sqs_managed_sse_enabled    = true
  tags                      = { team = "platform" }
}
resource "aws_s3_bucket" "lab" {
  count         = var.enable_trial_storage ? 1 : 0
  bucket        = "${local.name}-aws"
  force_destroy = false
  tags          = { team = "analytics" }
}
resource "aws_s3_bucket_public_access_block" "lab" {
  count                   = var.enable_trial_storage ? 1 : 0
  bucket                  = aws_s3_bucket.lab[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# GCP: keep the region fixed because the free allowances are location-dependent.
resource "google_project_service" "apis" {
  for_each = toset([
    "compute.googleapis.com", "storage.googleapis.com",
    "bigquery.googleapis.com", "pubsub.googleapis.com"
  ])
  service            = each.key
  disable_on_destroy = false
}
resource "google_storage_bucket" "lab" {
  name                        = "${local.name}-gcp"
  location                    = "US-CENTRAL1"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  labels                      = merge(local.tags, { team = "analytics" })
  soft_delete_policy { retention_duration_seconds = 0 }
  depends_on = [google_project_service.apis]
}
resource "google_bigquery_dataset" "billing" {
  dataset_id                 = "finops_billing_${random_id.suffix.hex}"
  location                   = "US"
  delete_contents_on_destroy = false
  labels                     = merge(local.tags, { team = "analytics" })
  depends_on                 = [google_project_service.apis]
}
resource "google_pubsub_topic" "lab" {
  name       = local.name
  labels     = merge(local.tags, { team = "platform" })
  depends_on = [google_project_service.apis]
}
resource "google_compute_network" "lab" {
  count                   = var.enable_gcp_vm ? 1 : 0
  name                    = local.name
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}
resource "google_compute_subnetwork" "lab" {
  count                    = var.enable_gcp_vm ? 1 : 0
  name                     = local.name
  ip_cidr_range            = "10.80.0.0/24"
  network                  = google_compute_network.lab[0].id
  private_ip_google_access = true
}
resource "google_compute_instance" "lab" {
  count        = var.enable_gcp_vm ? 1 : 0
  name         = local.name
  machine_type = "e2-micro"
  labels       = merge(local.tags, { team = "platform" })
  boot_disk {
    auto_delete = true
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 10
      type  = "pd-standard"
    }
  }
  network_interface {
    subnetwork = google_compute_subnetwork.lab[0].id
    # Deliberately no access_config: no billable external IPv4 address.
  }
  metadata = { enable-oslogin = "TRUE", block-project-ssh-keys = "TRUE" }
  # Local CPU activity for ten minutes only. No packages, network downloads or agents.
  metadata_startup_script = <<-SCRIPT
    #!/bin/sh
    timeout 600 sh -c 'while :; do :; done' || true
  SCRIPT
}

# Azure: resource group is free. Cosmos and trial-only storage are explicit options.
resource "azurerm_resource_group" "lab" {
  name     = local.name
  location = "eastus"
  tags     = local.tags
}
resource "azurerm_cosmosdb_account" "lab" {
  count                = var.enable_azure_cosmos ? 1 : 0
  name                 = local.name
  location             = azurerm_resource_group.lab.location
  resource_group_name  = azurerm_resource_group.lab.name
  offer_type           = "Standard"
  kind                 = "GlobalDocumentDB"
  free_tier_enabled    = true
  public_network_access_enabled = false
  consistency_policy { consistency_level = "Session" }
  geo_location {
    location          = azurerm_resource_group.lab.location
    failover_priority = 0
  }
  tags = merge(local.tags, { team = "platform" })
}
resource "azurerm_cosmosdb_sql_database" "lab" {
  count               = var.enable_azure_cosmos ? 1 : 0
  name                = "finops"
  resource_group_name = azurerm_resource_group.lab.name
  account_name        = azurerm_cosmosdb_account.lab[0].name
  throughput          = 400
}
resource "azurerm_cosmosdb_sql_container" "lab" {
  count                 = var.enable_azure_cosmos ? 1 : 0
  name                  = "events"
  resource_group_name   = azurerm_resource_group.lab.name
  account_name          = azurerm_cosmosdb_account.lab[0].name
  database_name         = azurerm_cosmosdb_sql_database.lab[0].name
  partition_key_paths   = ["/team"]
  partition_key_version = 2
}
resource "azurerm_storage_account" "lab" {
  count                           = var.enable_trial_storage ? 1 : 0
  name                            = "finops${random_id.suffix.hex}"
  resource_group_name             = azurerm_resource_group.lab.name
  location                        = azurerm_resource_group.lab.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  access_tier                     = "Hot"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  tags                            = merge(local.tags, { team = "analytics" })
}
resource "azurerm_storage_container" "lab" {
  count                 = var.enable_trial_storage ? 1 : 0
  name                  = "lab"
  storage_account_id    = azurerm_storage_account.lab[0].id
  container_access_type = "private"
}

output "lab" {
  value = {
    aws_region            = "us-east-1"
    aws_tables            = { for k, v in aws_dynamodb_table.lab : k => v.name }
    aws_queue_url         = aws_sqs_queue.lab.url
    aws_bucket            = try(aws_s3_bucket.lab[0].id, null)
    gcp_project           = var.gcp_project_id
    gcp_bucket            = google_storage_bucket.lab.name
    gcp_topic             = google_pubsub_topic.lab.name
    gcp_billing_dataset   = google_bigquery_dataset.billing.dataset_id
    azure_subscription    = var.azure_subscription_id
    azure_resource_group  = azurerm_resource_group.lab.name
    azure_storage_account = try(azurerm_storage_account.lab[0].name, null)
  }
}
