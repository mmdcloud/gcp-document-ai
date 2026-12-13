variable "project_id" { type = string }
variable "region" { type = string }
variable "environment" { type = string }
variable "pii_authorized_members" { type = list(string) }
variable "create_firestore_database" {
  type    = bool
  default = true
}
variable "firestore_database_id" {
  type    = string
  default = "(default)"
}

resource "google_bigquery_dataset" "ap_invoices" {
  dataset_id  = "ap_invoices_${var.environment}"
  location    = var.region
  description = "Accounts Payable normalized invoices, audit trail, and retraining manifests"

  delete_contents_on_destroy = var.environment != "prod"
}

resource "google_bigquery_table" "verified_invoices" {
  dataset_id          = google_bigquery_dataset.ap_invoices.dataset_id
  table_id            = "verified_invoices"
  deletion_protection = var.environment == "prod"
  schema              = file("${path.module}/schemas/verified_invoices.json")

  time_partitioning {
    type  = "DAY"
    field = "processed_at"
  }

  clustering = ["supplier_name", "currency", "invoice_id"]
}

resource "google_bigquery_table" "processing_audit_log" {
  dataset_id          = google_bigquery_dataset.ap_invoices.dataset_id
  table_id            = "processing_audit_log"
  deletion_protection = var.environment == "prod"
  schema              = file("${path.module}/schemas/processing_audit_log.json")

  time_partitioning {
    type  = "DAY"
    field = "recorded_at"
  }

  clustering = ["status", "doc_hash"]
}

resource "google_bigquery_table" "retraining_exports" {
  dataset_id          = google_bigquery_dataset.ap_invoices.dataset_id
  table_id            = "retraining_exports"
  deletion_protection = var.environment == "prod"
  schema              = file("${path.module}/schemas/retraining_exports.json")

  time_partitioning {
    type  = "DAY"
    field = "created_at"
  }
}

# Restrict PII-bearing verified_invoices table to explicitly authorized members
resource "google_bigquery_table_iam_member" "pii_table_readers" {
  for_each   = toset(var.pii_authorized_members)
  project    = var.project_id
  dataset_id = google_bigquery_dataset.ap_invoices.dataset_id
  table_id   = google_bigquery_table.verified_invoices.table_id
  role       = "roles/bigquery.dataViewer"
  member     = each.value
}

resource "google_firestore_database" "default" {
  count                   = var.create_firestore_database ? 1 : 0
  project                 = var.project_id
  name                    = var.firestore_database_id
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = var.environment == "prod" ? "DELETE_PROTECTION_ENABLED" : "DELETE_PROTECTION_DISABLED"
  deletion_policy         = var.environment == "prod" ? "ABANDON" : "DELETE"
}

output "dataset_id" { value = google_bigquery_dataset.ap_invoices.dataset_id }
output "verified_table_id" { value = google_bigquery_table.verified_invoices.table_id }
output "audit_table_id" { value = google_bigquery_table.processing_audit_log.table_id }
output "retraining_table_id" { value = google_bigquery_table.retraining_exports.table_id }
output "firestore_database_name" {
  value = var.create_firestore_database ? google_firestore_database.default[0].name : var.firestore_database_id
}
