variable "project_id" { type = string }
variable "region" { type = string }
variable "docai_location" { type = string }
variable "environment" { type = string }

variable "network_name" { type = string }
variable "subnetwork_name" { type = string }

variable "processor_image" { type = string }
variable "hitl_ui_image" { type = string }
variable "retraining_image" { type = string }

variable "docai_processor_id" { type = string }
variable "active_processor_version_id" { type = string }
variable "bq_dataset_id" { type = string }
variable "firestore_database_name" { type = string }

variable "raw_bucket_name" { type = string }
variable "batch_staging_bucket_name" { type = string }
variable "retraining_bucket_name" { type = string }
variable "dlq_archive_bucket_name" { type = string }

variable "ingestion_topic_name" { type = string }
variable "dlq_topic_name" { type = string }
variable "verified_topic_name" { type = string }
variable "hitl_topic_name" { type = string }

variable "max_file_size_bytes" { type = number }
variable "max_page_limit" { type = number }
variable "min_global_confidence" { type = number }
variable "hitl_reviewer_members" { type = list(string) }

# Dedicated Workload Identity Service Accounts (zero static keys)
resource "google_service_account" "processor_sa" {
  account_id   = "ap-invoice-processor-${var.environment}"
  display_name = "AP Invoice Processor Cloud Run SA (${var.environment})"
}

resource "google_service_account" "hitl_ui_sa" {
  account_id   = "ap-hitl-ui-${var.environment}"
  display_name = "AP HITL Review UI Cloud Run SA (${var.environment})"
}

resource "google_service_account" "retraining_sa" {
  account_id   = "ap-retraining-job-${var.environment}"
  display_name = "AP Document AI Retraining Job SA (${var.environment})"
}

resource "google_service_account" "pubsub_invoker_sa" {
  account_id   = "ap-pubsub-invoker-${var.environment}"
  display_name = "Pub/Sub OIDC Push Invoker SA (${var.environment})"
}

# Project-scoped service permissions (Firestore, Document AI, BigQuery Job/Dataset)
resource "google_project_iam_member" "processor_docai" {
  project = var.project_id
  role    = "roles/documentai.apiUser"
  member  = "serviceAccount:${google_service_account.processor_sa.email}"
}

resource "google_project_iam_member" "processor_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.processor_sa.email}"
}

resource "google_project_iam_member" "processor_bq_writer" {
  project = var.project_id
  role    = "roles/bigquery.dataEditor"
  member  = "serviceAccount:${google_service_account.processor_sa.email}"
}

resource "google_project_iam_member" "hitl_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.hitl_ui_sa.email}"
}

resource "google_project_iam_member" "hitl_bq_writer" {
  project = var.project_id
  role    = "roles/bigquery.dataEditor"
  member  = "serviceAccount:${google_service_account.hitl_ui_sa.email}"
}

resource "google_project_iam_member" "retraining_docai_editor" {
  project = var.project_id
  role    = "roles/documentai.editor"
  member  = "serviceAccount:${google_service_account.retraining_sa.email}"
}

resource "google_project_iam_member" "retraining_bq_viewer" {
  project = var.project_id
  role    = "roles/bigquery.dataViewer"
  member  = "serviceAccount:${google_service_account.retraining_sa.email}"
}

# Cloud Run v2: Invoice Processor
resource "google_cloud_run_v2_service" "invoice_processor" {
  name                = "ap-invoice-processor-${var.environment}"
  location            = var.region
  deletion_protection = false
  # Pub/Sub OIDC push requires INGRESS_TRAFFIC_ALL (still strictly IAM-gated to pubsub_invoker_sa)
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = google_service_account.processor_sa.email
    max_instance_request_concurrency = 10
    timeout                          = "300s"

    scaling {
      min_instance_count = var.environment == "prod" ? 1 : 0
      max_instance_count = 10
    }

    vpc_access {
      network_interfaces {
        network    = var.network_name
        subnetwork = var.subnetwork_name
      }
      egress = "PRIVATE_RANGES_ONLY"
    }

    containers {
      image = var.processor_image

      resources {
        limits = {
          cpu    = "2"
          memory = "1Gi"
        }
        cpu_idle = true
      }

      env {
        name  = "AP_ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "AP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "AP_REGION"
        value = var.region
      }
      env {
        name  = "AP_RAW_BUCKET"
        value = var.raw_bucket_name
      }
      env {
        name  = "AP_BATCH_STAGING_BUCKET"
        value = var.batch_staging_bucket_name
      }
      env {
        name  = "AP_RETRAINING_BUCKET"
        value = var.retraining_bucket_name
      }
      env {
        name  = "AP_DLQ_ARCHIVE_BUCKET"
        value = var.dlq_archive_bucket_name
      }
      env {
        name  = "AP_INGESTION_TOPIC"
        value = var.ingestion_topic_name
      }
      env {
        name  = "AP_INGESTION_DLQ_TOPIC"
        value = var.dlq_topic_name
      }
      env {
        name  = "AP_VERIFIED_INVOICE_TOPIC"
        value = var.verified_topic_name
      }
      env {
        name  = "AP_HITL_EVENTS_TOPIC"
        value = var.hitl_topic_name
      }
      env {
        name  = "AP_DOCAI_LOCATION"
        value = var.docai_location
      }
      env {
        name  = "AP_DOCAI_PROCESSOR_ID"
        value = var.docai_processor_id
      }
      env {
        name  = "AP_DOCAI_PROCESSOR_VERSION_ID"
        value = var.active_processor_version_id
      }
      env {
        name  = "AP_BQ_DATASET"
        value = var.bq_dataset_id
      }
      env {
        name  = "AP_FIRESTORE_DATABASE"
        value = var.firestore_database_name
      }
      env {
        name  = "AP_MAX_FILE_SIZE_BYTES"
        value = tostring(var.max_file_size_bytes)
      }
      env {
        name  = "AP_MAX_PAGE_LIMIT"
        value = tostring(var.max_page_limit)
      }
      env {
        name  = "AP_MIN_GLOBAL_CONFIDENCE"
        value = tostring(var.min_global_confidence)
      }
      env {
        name  = "AP_BACKEND_MODE"
        value = "gcp"
      }

      startup_probe {
        http_get {
          path = "/healthz"
        }
        initial_delay_seconds = 5
        period_seconds        = 10
      }

      liveness_probe {
        http_get {
          path = "/healthz"
        }
        period_seconds = 30
      }
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "pubsub_push_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.invoice_processor.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_invoker_sa.email}"
}

# Cloud Run v2: HITL Review UI
resource "google_cloud_run_v2_service" "hitl_review_ui" {
  name                = "ap-hitl-review-ui-${var.environment}"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.hitl_ui_sa.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    vpc_access {
      network_interfaces {
        network    = var.network_name
        subnetwork = var.subnetwork_name
      }
      egress = "PRIVATE_RANGES_ONLY"
    }

    containers {
      image = var.hitl_ui_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      env {
        name  = "AP_ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "AP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "AP_REGION"
        value = var.region
      }
      env {
        name  = "AP_RAW_BUCKET"
        value = var.raw_bucket_name
      }
      env {
        name  = "AP_RETRAINING_BUCKET"
        value = var.retraining_bucket_name
      }
      env {
        name  = "AP_VERIFIED_INVOICE_TOPIC"
        value = var.verified_topic_name
      }
      env {
        name  = "AP_BQ_DATASET"
        value = var.bq_dataset_id
      }
      env {
        name  = "AP_FIRESTORE_DATABASE"
        value = var.firestore_database_name
      }
      env {
        name  = "AP_BACKEND_MODE"
        value = "gcp"
      }

      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "hitl_reviewers" {
  for_each = toset(var.hitl_reviewer_members)
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.hitl_review_ui.name
  role     = "roles/run.invoker"
  member   = each.value
}

# Cloud Run v2 Job: Periodic Document AI Retraining in QA
resource "google_cloud_run_v2_job" "retraining_job" {
  name                = "ap-docai-retraining-${var.environment}"
  location            = var.region
  deletion_protection = false

  template {
    template {
      service_account = google_service_account.retraining_sa.email
      timeout         = "3600s"

      vpc_access {
        network_interfaces {
          network    = var.network_name
          subnetwork = var.subnetwork_name
        }
        egress = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = var.retraining_image

        resources {
          limits = {
            cpu    = "2"
            memory = "2Gi"
          }
        }

        env {
          name  = "AP_ENVIRONMENT"
          value = var.environment
        }
        env {
          name  = "AP_PROJECT_ID"
          value = var.project_id
        }
        env {
          name  = "AP_DOCAI_LOCATION"
          value = var.docai_location
        }
        env {
          name  = "AP_DOCAI_PROCESSOR_ID"
          value = var.docai_processor_id
        }
        env {
          name  = "AP_RETRAINING_BUCKET"
          value = var.retraining_bucket_name
        }
        env {
          name  = "AP_BACKEND_MODE"
          value = "gcp"
        }
      }
    }
  }
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_retraining_runner" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_job.retraining_job.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.retraining_sa.email}"
}

resource "google_cloud_scheduler_job" "weekly_retraining" {
  name        = "ap-weekly-docai-retrain-${var.environment}"
  description = "Weekly export & QA retraining trigger for HITL-corrected invoices"
  schedule    = "0 2 * * 0"
  time_zone   = "UTC"
  region      = var.region

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${var.project_id}/jobs/${google_cloud_run_v2_job.retraining_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.retraining_sa.email
    }
  }
}

output "processor_service_name" { value = google_cloud_run_v2_service.invoice_processor.name }
output "processor_url" { value = google_cloud_run_v2_service.invoice_processor.uri }
output "processor_push_endpoint" { value = "${google_cloud_run_v2_service.invoice_processor.uri}/pubsub/push" }
output "hitl_ui_url" { value = google_cloud_run_v2_service.hitl_review_ui.uri }
output "processor_sa_email" { value = google_service_account.processor_sa.email }
output "hitl_ui_sa_email" { value = google_service_account.hitl_ui_sa.email }
output "retraining_sa_email" { value = google_service_account.retraining_sa.email }
output "pubsub_invoker_sa_email" { value = google_service_account.pubsub_invoker_sa.email }
