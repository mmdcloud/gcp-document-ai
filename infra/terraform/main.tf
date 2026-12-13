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

module "storage" {
  source              = "./modules/storage"
  project_id          = var.project_id
  region              = var.region
  environment         = var.environment
  ingestion_topic_id  = module.messaging.ingestion_topic_id
  processor_sa_email  = module.compute.processor_sa_email
  hitl_ui_sa_email    = module.compute.hitl_ui_sa_email
  retraining_sa_email = module.compute.retraining_sa_email
}

module "observability" {
  source                 = "./modules/observability"
  project_id             = var.project_id
  environment            = var.environment
  processor_service_name = module.compute.processor_service_name
  dlq_subscription_name  = module.messaging.dlq_subscription_name
  notification_channels  = var.alert_notification_channels
}
