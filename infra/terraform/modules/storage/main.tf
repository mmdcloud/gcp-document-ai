variable "project_id" { type = string }
variable "region" { type = string }
variable "environment" { type = string }
variable "gcs_key_id" { type = string }
variable "ingestion_topic_id" { type = string }
variable "kms_dependency" { type = any }
variable "processor_sa_email" { type = string }
variable "hitl_ui_sa_email" { type = string }
variable "retraining_sa_email" { type = string }

data "google_storage_project_service_account" "gcs_sa" {
  project = var.project_id
}

resource "google_storage_bucket" "raw_invoices" {
  name                        = "${var.project_id}-ap-raw-invoices-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"

  versioning {
    enabled = true
  }

  encryption {
    default_kms_key_name = var.gcs_key_id
  }

  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 90
    }
    action {
      type = "Delete"
    }
  }

  lifecycle_rule {
    condition {
      age = 365
    }
    action {
      type          = "SetStorageClass"
      storage_class = "NEARLINE"
    }
  }

  depends_on = [var.kms_dependency]
}

resource "google_storage_bucket" "batch_staging" {
  name                        = "${var.project_id}-ap-docai-staging-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  encryption {
    default_kms_key_name = var.gcs_key_id
  }

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [var.kms_dependency]
}

resource "google_storage_bucket" "retraining_dataset" {
  name                        = "${var.project_id}-ap-hitl-retraining-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"

  versioning {
    enabled = true
  }

  encryption {
    default_kms_key_name = var.gcs_key_id
  }

  depends_on = [var.kms_dependency]
}

resource "google_storage_bucket" "dlq_archive" {
  name                        = "${var.project_id}-ap-dlq-archive-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"

  encryption {
    default_kms_key_name = var.gcs_key_id
  }

  lifecycle_rule {
    condition {
      age = 180
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [var.kms_dependency]
}

resource "google_pubsub_topic_iam_member" "gcs_publisher" {
  topic  = var.ingestion_topic_id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${data.google_storage_project_service_account.gcs_sa.email_address}"
}

resource "google_storage_notification" "raw_invoice_notification" {
  bucket         = google_storage_bucket.raw_invoices.name
  payload_format = "JSON_API_V1"
  topic          = var.ingestion_topic_id
  event_types    = ["OBJECT_FINALIZE"]

  depends_on = [google_pubsub_topic_iam_member.gcs_publisher]
}

# Least-privilege bucket-scoped IAM bindings
resource "google_storage_bucket_iam_member" "processor_raw_reader" {
  bucket = google_storage_bucket.raw_invoices.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${var.processor_sa_email}"
}

resource "google_storage_bucket_iam_member" "processor_staging_admin" {
  bucket = google_storage_bucket.batch_staging.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${var.processor_sa_email}"
}

resource "google_storage_bucket_iam_member" "hitl_raw_reader" {
  bucket = google_storage_bucket.raw_invoices.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${var.hitl_ui_sa_email}"
}

resource "google_storage_bucket_iam_member" "hitl_retraining_writer" {
  bucket = google_storage_bucket.retraining_dataset.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${var.hitl_ui_sa_email}"
}

resource "google_storage_bucket_iam_member" "retraining_job_dataset_admin" {
  bucket = google_storage_bucket.retraining_dataset.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${var.retraining_sa_email}"
}

output "raw_bucket_name" { value = google_storage_bucket.raw_invoices.name }
output "batch_staging_bucket_name" { value = google_storage_bucket.batch_staging.name }
output "retraining_bucket_name" { value = google_storage_bucket.retraining_dataset.name }
output "dlq_archive_bucket_name" { value = google_storage_bucket.dlq_archive.name }
