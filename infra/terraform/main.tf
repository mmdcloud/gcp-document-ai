locals {
  required_apis = toset([
    "run.googleapis.com",
    "documentai.googleapis.com",
    "pubsub.googleapis.com",
    "storage.googleapis.com",
    "bigquery.googleapis.com",
    "firestore.googleapis.com",
    "compute.googleapis.com",
    "cloudscheduler.googleapis.com",
    "monitoring.googleapis.com",
    "logging.googleapis.com",
    "artifactregistry.googleapis.com",
  ])

  raw_bucket_name           = "${var.project_id}-ap-raw-invoices-${var.environment}"
  batch_staging_bucket_name = "${var.project_id}-ap-docai-staging-${var.environment}"
  retraining_bucket_name    = "${var.project_id}-ap-hitl-retraining-${var.environment}"
  dlq_archive_bucket_name   = "${var.project_id}-ap-dlq-archive-${var.environment}"

  ingestion_topic_name = "invoice-ingestion-${var.environment}"
  dlq_topic_name       = "invoice-ingestion-dlq-${var.environment}"
  verified_topic_name  = "verified-invoices-${var.environment}"
  hitl_topic_name      = "hitl-events-${var.environment}"
}

resource "google_project_service" "apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "ap_pipeline" {
  count         = var.create_artifact_registry ? 1 : 0
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_registry_repo_id
  format        = "DOCKER"
  description   = "Container images for AP Invoice Pipeline services"

  depends_on = [google_project_service.apis]
}

module "networking" {
  source            = "./modules/networking"
  project_id        = var.project_id
  region            = var.region
  environment       = var.environment
  vpc_cidr          = var.vpc_cidr
  enable_psc_egress = var.enable_psc_egress

  depends_on = [google_project_service.apis]
}

module "data" {
  source                    = "./modules/data"
  project_id                = var.project_id
  region                    = var.region
  environment               = var.environment
  pii_authorized_members    = var.pii_authorized_members
  create_firestore_database = var.create_firestore_database
  firestore_database_id     = var.firestore_database_id

  depends_on = [google_project_service.apis]
}

module "document_ai" {
  source                      = "./modules/document_ai"
  project_id                  = var.project_id
  docai_location              = var.docai_location
  environment                 = var.environment
  processor_type              = var.docai_processor_type
  active_processor_version_id = var.active_processor_version_id

  depends_on = [google_project_service.apis]
}

module "compute" {
  source                      = "./modules/compute"
  project_id                  = var.project_id
  region                      = var.region
  docai_location              = var.docai_location
  environment                 = var.environment
  network_name                = module.networking.network_name
  subnetwork_name             = module.networking.subnetwork_name
  processor_image             = var.processor_image
  hitl_ui_image               = var.hitl_ui_image
  retraining_image            = var.retraining_image
  docai_processor_id          = module.document_ai.processor_id
  active_processor_version_id = module.document_ai.active_processor_version_id
  bq_dataset_id               = module.data.dataset_id
  firestore_database_name     = module.data.firestore_database_name
  raw_bucket_name             = local.raw_bucket_name
  batch_staging_bucket_name   = local.batch_staging_bucket_name
  retraining_bucket_name      = local.retraining_bucket_name
  dlq_archive_bucket_name     = local.dlq_archive_bucket_name
  ingestion_topic_name        = local.ingestion_topic_name
  dlq_topic_name              = local.dlq_topic_name
  verified_topic_name         = local.verified_topic_name
  hitl_topic_name             = local.hitl_topic_name
  max_file_size_bytes         = var.max_file_size_bytes
  max_page_limit              = var.max_page_limit
  min_global_confidence       = var.min_global_confidence
  hitl_reviewer_members       = var.hitl_reviewer_members
}

module "messaging" {
  source                  = "./modules/messaging"
  project_id              = var.project_id
  environment             = var.environment
  processor_push_endpoint = module.compute.processor_push_endpoint
  pubsub_invoker_sa_email = module.compute.pubsub_invoker_sa_email
  processor_sa_email      = module.compute.processor_sa_email
  hitl_ui_sa_email        = module.compute.hitl_ui_sa_email
}

data "google_storage_project_service_account" "gcs_sa" {
  project = var.project_id
}

resource "google_pubsub_topic_iam_member" "gcs_publisher" {
  topic  = module.messaging.ingestion_topic_id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${data.google_storage_project_service_account.gcs_sa.email_address}"
}

module "raw_invoices_bucket" {
  source                      = "./modules/gcs"
  project_id                  = var.project_id
  name                        = local.raw_bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"
  versioning                  = true

  lifecycle_rules = [
    {
      condition = {
        days_since_noncurrent_time = 90
      }
      action = {
        type = "Delete"
      }
    },
    {
      condition = {
        age = 365
      }
      action = {
        type          = "SetStorageClass"
        storage_class = "NEARLINE"
      }
    }
  ]

  notifications = [
    {
      topic_id       = module.messaging.ingestion_topic_id
      payload_format = "JSON_API_V1"
      event_types    = ["OBJECT_FINALIZE"]
    }
  ]

  set_viewer_roles = true
  viewers = [
    "serviceAccount:${module.compute.processor_sa_email}",
    "serviceAccount:${module.compute.hitl_ui_sa_email}",
  ]

  depends_on = [google_pubsub_topic_iam_member.gcs_publisher]
}

module "batch_staging_bucket" {
  source                      = "./modules/gcs"
  project_id                  = var.project_id
  name                        = local.batch_staging_bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true
  versioning                  = false

  lifecycle_rules = [
    {
      condition = {
        age = 30
      }
      action = {
        type = "Delete"
      }
    }
  ]

  set_admin_roles = true
  admins = [
    "serviceAccount:${module.compute.processor_sa_email}",
  ]
}

module "retraining_dataset_bucket" {
  source                      = "./modules/gcs"
  project_id                  = var.project_id
  name                        = local.retraining_bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"
  versioning                  = true

  set_admin_roles = true
  admins = [
    "serviceAccount:${module.compute.hitl_ui_sa_email}",
    "serviceAccount:${module.compute.retraining_sa_email}",
  ]
}

module "dlq_archive_bucket" {
  source                      = "./modules/gcs"
  project_id                  = var.project_id
  name                        = local.dlq_archive_bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.environment != "prod"
  versioning                  = false

  lifecycle_rules = [
    {
      condition = {
        age = 180
      }
      action = {
        type = "Delete"
      }
    }
  ]
}

# Log-based metrics emitted by Shared StructuredLogger
module "metric_processing_latency" {
  source          = "./modules/observability/metrics"
  name            = "ap_invoice_processing_latency_ms_${var.environment}"
  display_name    = "AP Invoice Processing Latency (${var.environment})"
  filter          = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"invoice_processing_latency_ms\""
  metric_kind     = "DELTA"
  value_type      = "DISTRIBUTION"
  unit            = "ms"
  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options = {
    exponential_buckets = {
      num_finite_buckets = 20
      growth_factor      = 2.0
      scale              = 50.0
    }
  }
}

module "metric_confidence_distribution" {
  source          = "./modules/observability/metrics"
  name            = "ap_invoice_confidence_score_${var.environment}"
  display_name    = "AP Invoice Confidence Score (${var.environment})"
  filter          = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"invoice_average_confidence\""
  metric_kind     = "DELTA"
  value_type      = "DISTRIBUTION"
  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options = {
    linear_buckets = {
      num_finite_buckets = 20
      width              = 0.05
      offset             = 0.0
    }
  }
}

module "metric_hitl_fallback_count" {
  source       = "./modules/observability/metrics"
  name         = "ap_invoice_hitl_fallback_count_${var.environment}"
  display_name = "AP Invoice HITL Fallback Count (${var.environment})"
  filter       = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"hitl_fallback_count\""
  metric_kind  = "DELTA"
  value_type   = "INT64"
}

module "metric_docai_error_count" {
  source       = "./modules/observability/metrics"
  name         = "ap_invoice_docai_errors_${var.environment}"
  display_name = "AP Document AI Error Count (${var.environment})"
  filter       = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"docai_error_count\""
  metric_kind  = "DELTA"
  value_type   = "INT64"
}

module "metric_docai_estimated_cost" {
  source          = "./modules/observability/metrics"
  name            = "ap_invoice_docai_cost_usd_${var.environment}"
  display_name    = "AP Document AI Estimated Cost USD (${var.environment})"
  filter          = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"docai_estimated_cost_usd\""
  metric_kind     = "DELTA"
  value_type      = "DISTRIBUTION"
  unit            = "1"
  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options = {
    linear_buckets = {
      num_finite_buckets = 20
      width              = 0.01
      offset             = 0.0
    }
  }
}

# Alert 1: Dead-Letter Queue Spike
module "alert_dlq_spike" {
  source                = "./modules/observability/alerts"
  display_name          = "AP Invoice DLQ Depth Spike (${var.environment})"
  combiner              = "OR"
  enabled               = true
  auto_close            = "604800s"
  notification_channels = var.alert_notification_channels

  conditions = [
    {
      display_name    = "Undelivered messages in DLQ > 0"
      filter          = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${module.messaging.dlq_subscription_name}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations = {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  ]
}

# Alert 2: Document AI Quota / Error Rate Spike
module "alert_docai_error_spike" {
  source                = "./modules/observability/alerts"
  display_name          = "AP Document AI Error Rate Spike (${var.environment})"
  combiner              = "OR"
  enabled               = true
  auto_close            = "604800s"
  notification_channels = var.alert_notification_channels

  conditions = [
    {
      display_name    = "Document AI errors > 5 in 5 minutes"
      filter          = "resource.type=\"cloud_run_revision\" AND metric.type=\"logging.googleapis.com/user/${module.metric_docai_error_count.name}\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5

      aggregations = {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  ]
}

# Alert 3: HITL Fallback Surge
module "alert_hitl_fallback_surge" {
  source                = "./modules/observability/alerts"
  display_name          = "AP HITL Fallback Surge (${var.environment})"
  combiner              = "OR"
  enabled               = true
  auto_close            = "604800s"
  notification_channels = var.alert_notification_channels

  conditions = [
    {
      display_name    = "HITL fallbacks > 25 in 15 minutes"
      filter          = "resource.type=\"cloud_run_revision\" AND metric.type=\"logging.googleapis.com/user/${module.metric_hitl_fallback_count.name}\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 25

      aggregations = {
        alignment_period   = "900s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  ]
}

# Cloud Monitoring Dashboard
module "ap_pipeline_dashboard" {
  source     = "./modules/observability/dashboard"
  project_id = var.project_id

  dashboard_json = jsonencode({
    displayName = "AP Fraud-Gated Invoice Pipeline (${var.environment})"
    mosaicLayout = {
      columns = 12
      tiles = [
        {
          width  = 6
          height = 4
          widget = {
            title = "Processing Latency Distribution (ms)"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/${module.metric_processing_latency.name}\""
                  }
                }
              }]
            }
          }
        },
        {
          xPos   = 6
          width  = 6
          height = 4
          widget = {
            title = "DLQ Depth (Undelivered Messages)"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${module.messaging.dlq_subscription_name}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
                  }
                }
              }]
            }
          }
        },
        {
          yPos   = 4
          width  = 6
          height = 4
          widget = {
            title = "HITL Fallbacks & Document AI Errors"
            xyChart = {
              dataSets = [
                {
                  timeSeriesQuery = {
                    timeSeriesFilter = {
                      filter = "metric.type=\"logging.googleapis.com/user/${module.metric_hitl_fallback_count.name}\""
                    }
                  }
                },
                {
                  timeSeriesQuery = {
                    timeSeriesFilter = {
                      filter = "metric.type=\"logging.googleapis.com/user/${module.metric_docai_error_count.name}\""
                    }
                  }
                }
              ]
            }
          }
        },
        {
          xPos   = 6
          yPos   = 4
          width  = 6
          height = 4
          widget = {
            title = "Document AI Confidence Score Heatmap"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/${module.metric_confidence_distribution.name}\""
                  }
                }
              }]
            }
          }
        }
      ]
    }
  })
}