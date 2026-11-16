# Standalone GCP-only lab. Run Terraform from THIS directory.
terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 7.0" }
    random = { source = "hashicorp/random", version = "~> 3.7" }
  }
}
variable "gcp_project_id" {
  type        = string
  description = "Existing GCP project ID with billing linked."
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
  type    = bool
  default = true
}
provider "google" {
  project = var.gcp_project_id
  region  = "us-central1"
  zone    = "us-central1-a"
}
resource "random_id" "suffix" {
  byte_length = 4
}
locals {
  name = "finops-${random_id.suffix.hex}"
  tags = { project = "finops-lab", environment = "sandbox", owner = var.owner, cost_center = "learning" }
}

# GCP: keep the region fixed because the free allowances are location-dependent.
resource "google_project_service" "apis" {
  project = var.gcp_project_id

  for_each = toset([
    "compute.googleapis.com", "storage.googleapis.com",
    "bigquery.googleapis.com", "pubsub.googleapis.com",
    "aiplatform.googleapis.com"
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

output "lab" {
  value = {
    gcp_project         = var.gcp_project_id
    gcp_bucket          = google_storage_bucket.lab.name
    gcp_topic           = google_pubsub_topic.lab.name
    gcp_billing_dataset = google_bigquery_dataset.billing.dataset_id
    gcp_vm              = try(google_compute_instance.lab[0].name, null)
  }
}
