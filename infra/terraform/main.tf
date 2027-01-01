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
    "iam.googleapis.com",
    "dns.googleapis.com",
  ])

  raw_bucket_name           = "${var.project_id}-ap-raw-invoices-${var.environment}"
  batch_staging_bucket_name = "${var.project_id}-ap-docai-staging-${var.environment}"
  retraining_bucket_name    = "${var.project_id}-ap-hitl-retraining-${var.environment}"
  dlq_archive_bucket_name   = "${var.project_id}-ap-dlq-archive-${var.environment}"

  ingestion_topic_name = "invoice-ingestion-${var.environment}"
  dlq_topic_name       = "invoice-ingestion-dlq-${var.environment}"
  verified_topic_name  = "verified-invoices-${var.environment}"
  hitl_topic_name      = "hitl-events-${var.environment}"
  subnet_name          = "ap-invoice-subnet-${var.environment}"

  repo_root = abspath("${path.module}/../..")
  image_source_files = sort([
    for f in concat(
      tolist(fileset(local.repo_root, "shared/**")),
      tolist(fileset(local.repo_root, "services/**")),
      ["scripts/build_and_push.sh"],
    ) : f if !can(regex("(^|/)__pycache__/|\\.pyc$", f))
  ])
  image_source_hash = sha256(join(",", [
    for f in local.image_source_files : "${f}:${filesha256("${local.repo_root}/${f}")}"
  ]))
  effective_repo_id = coalesce(
    var.artifact_registry_repo_id != "" ? var.artifact_registry_repo_id : null,
    try(element(split("/", var.processor_image), 2), null),
    "ap-pipeline",
  )
  effective_image_tag = coalesce(
    var.image_tag != "" ? var.image_tag : null,
    try(split(":", element(split("/", var.processor_image), length(split("/", var.processor_image)) - 1))[1], "latest"),
  )
}

resource "google_project_service" "apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

module "artifact_registry" {
  count         = var.create_artifact_registry ? 1 : 0
  source        = "./modules/artifact-registry"
  project_id    = var.project_id
  location      = var.region
  repository_id = local.effective_repo_id
  artifact_type = "DOCKER"
  description   = "Container images for AP Invoice Pipeline services"

  depends_on = [google_project_service.apis]
}

resource "terraform_data" "build_and_push_images" {
  count = var.auto_build_images ? 1 : 0

  triggers_replace = [
    var.project_id,
    var.region,
    local.effective_repo_id,
    local.effective_image_tag,
    local.image_source_hash,
  ]

  provisioner "local-exec" {
    working_dir = local.repo_root
    command     = "bash scripts/build_and_push.sh ${var.project_id} ${var.region} ${local.effective_repo_id} ${local.effective_image_tag}"
  }

  depends_on = [
    google_project_service.apis,
    module.artifact_registry,
  ]
}

module "vpc" {
  source                  = "./modules/vpc"
  vpc_name                = "ap-invoice-vpc-${var.environment}"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"

  subnets = [
    {
      name                     = local.subnet_name
      ip_cidr_range            = var.vpc_cidr
      region                   = var.region
      private_ip_google_access = true

      log_config = {
        aggregation_interval = "INTERVAL_5_MIN"
        flow_sampling        = 0.25
        metadata             = "INCLUDE_ALL_METADATA"
      }
    }
  ]

  firewall_data = [
    {
      name               = "ap-deny-external-egress-${var.environment}"
      direction          = "EGRESS"
      priority           = 65000
      destination_ranges = ["0.0.0.0/0"]
      deny_list = [
        {
          protocol = "all"
        }
      ]
    },
    {
      name      = "ap-allow-private-google-egress-${var.environment}"
      direction = "EGRESS"
      priority  = 1000
      destination_ranges = [
        "199.36.153.8/30", # restricted.googleapis.com VIPs
        "199.36.153.4/30", # private.googleapis.com VIPs
        "10.254.0.0/16",   # PSC internal range
      ]
      allow_list = [
        {
          protocol = "tcp"
          ports    = ["443"]
        }
      ]
    }
  ]

  depends_on = [google_project_service.apis]
}

module "cloud_nat" {
  count                              = var.enable_cloud_nat ? 1 : 0
  source                             = "./modules/cloud-nat"
  project_id                         = var.project_id
  region                             = var.region
  name                               = "ap-invoice-nat-${var.environment}"
  create_router                      = true
  router                             = "ap-invoice-router-${var.environment}"
  network                            = module.vpc.vpc_id
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}

# Private Service Connect endpoint for Google APIs (keeps Document AI / GCS / BQ traffic off public internet)
resource "google_compute_global_address" "psc_google_apis" {
  count        = var.enable_psc_egress ? 1 : 0
  name         = "ap-psc-google-apis-${var.environment}"
  purpose      = "PRIVATE_SERVICE_CONNECT"
  address_type = "INTERNAL"
  network      = module.vpc.vpc_id
  address      = "10.254.0.10"
}

resource "google_compute_global_forwarding_rule" "psc_google_apis" {
  count                 = var.enable_psc_egress ? 1 : 0
  name                  = "appscgoogleapis${var.environment}"
  target                = "all-apis"
  network               = module.vpc.vpc_id
  ip_address            = google_compute_global_address.psc_google_apis[0].id
  load_balancing_scheme = ""
}

resource "google_dns_managed_zone" "googleapis_psc" {
  count       = var.enable_psc_egress ? 1 : 0
  project     = var.project_id
  name        = "ap-googleapis-psc-${var.environment}"
  dns_name    = "googleapis.com."
  description = "Route *.googleapis.com to Private Service Connect endpoint"
  visibility  = "private"

  private_visibility_config {
    networks {
      network_url = module.vpc.vpc_id
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_dns_record_set" "googleapis_psc_wildcard" {
  count        = var.enable_psc_egress ? 1 : 0
  project      = var.project_id
  managed_zone = google_dns_managed_zone.googleapis_psc[0].name
  name         = "*.googleapis.com."
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.psc_google_apis[0].address]
}

resource "google_dns_record_set" "googleapis_psc_apex" {
  count        = var.enable_psc_egress ? 1 : 0
  project      = var.project_id
  managed_zone = google_dns_managed_zone.googleapis_psc[0].name
  name         = "googleapis.com."
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.psc_google_apis[0].address]
}

module "bigquery" {
  source                     = "./modules/bigquery"
  project_id                 = var.project_id
  dataset_id                 = "ap_invoices_${var.environment}"
  location                   = var.region
  description                = "Accounts Payable normalized invoices, audit trail, and retraining manifests"
  delete_contents_on_destroy = var.environment != "prod"

  tables = {
    verified_invoices = {
      deletion_protection = false
      schema              = file("${path.module}/schemas/verified_invoices.json")
      clustering          = ["supplier_name", "currency", "invoice_id"]
      time_partitioning = {
        type  = "DAY"
        field = "processed_at"
      }
      iam_members = [
        for member in var.pii_authorized_members : {
          role   = "roles/bigquery.dataViewer"
          member = member
        }
      ]
    }

    processing_audit_log = {
      deletion_protection = false
      schema              = file("${path.module}/schemas/processing_audit_log.json")
      clustering          = ["status", "doc_hash"]
      time_partitioning = {
        type  = "DAY"
        field = "recorded_at"
      }
    }

    retraining_exports = {
      deletion_protection = false
      schema              = file("${path.module}/schemas/retraining_exports.json")
      time_partitioning = {
        type  = "DAY"
        field = "created_at"
      }
    }
  }

  depends_on = [google_project_service.apis]
}

module "firestore" {
  source                  = "./modules/firestore"
  create_database         = var.create_firestore_database
  project_id              = var.project_id
  database_id             = var.firestore_database_id
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = var.environment == "prod" ? "DELETE_PROTECTION_ENABLED" : "DELETE_PROTECTION_DISABLED"
  deletion_policy         = var.environment == "prod" ? "ABANDON" : "DELETE"

  indexes = [
    {
      collection = "hitl_reviews"
      fields = [
        {
          field_path = "status"
          order      = "ASCENDING"
        },
        {
          field_path = "created_at"
          order      = "DESCENDING"
        },
      ]
    }
  ]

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

# Dedicated Pub/Sub OIDC Push Invoker Service Account (zero static keys)
resource "google_service_account" "pubsub_invoker_sa" {
  account_id   = "ap-pubsub-invoker-${var.environment}"
  display_name = "Pub/Sub OIDC Push Invoker SA (${var.environment})"

  depends_on = [google_project_service.apis]
}

# Cloud Run v2: Invoice Processor
module "invoice_processor" {
  source                           = "./modules/cloud-run"
  type                             = "SERVICE"
  name                             = "ap-invoice-processor-${var.environment}"
  location                         = var.region
  project_id                       = var.project_id
  deletion_protection              = false
  ingress                          = "INGRESS_TRAFFIC_ALL"
  service_account                  = null
  create_service_account           = true
  service_account_id               = "ap-invoice-processor-${var.environment}"
  max_instance_request_concurrency = 10
  timeout                          = "300s"
  min_instance_count               = var.environment == "prod" ? 1 : 0
  max_instance_count               = 10

  labels = {
    environment = var.environment
    pipeline    = "ap-invoice"
    source_hash = var.auto_build_images ? substr(local.image_source_hash, 0, 12) : "external"
  }

  service_account_roles = [
    "roles/documentai.apiUser",
    "roles/datastore.user",
    "roles/bigquery.dataEditor",
  ]

  vpc_access = {
    egress = var.enable_psc_egress ? "ALL_TRAFFIC" : "PRIVATE_RANGES_ONLY"
    network_interfaces = [
      {
        network    = module.vpc.vpc_name
        subnetwork = module.vpc.subnets[local.subnet_name].name
      }
    ]
  }

  containers = [
    {
      image    = var.processor_image
      cpu_idle = true
      limits = {
        cpu    = "2"
        memory = "1Gi"
      }

      env = [
        { name = "AP_ENVIRONMENT", value = var.environment },
        { name = "AP_PROJECT_ID", value = var.project_id },
        { name = "AP_REGION", value = var.region },
        { name = "AP_RAW_BUCKET", value = local.raw_bucket_name },
        { name = "AP_BATCH_STAGING_BUCKET", value = local.batch_staging_bucket_name },
        { name = "AP_RETRAINING_BUCKET", value = local.retraining_bucket_name },
        { name = "AP_DLQ_ARCHIVE_BUCKET", value = local.dlq_archive_bucket_name },
        { name = "AP_INGESTION_TOPIC", value = local.ingestion_topic_name },
        { name = "AP_INGESTION_DLQ_TOPIC", value = local.dlq_topic_name },
        { name = "AP_VERIFIED_INVOICE_TOPIC", value = local.verified_topic_name },
        { name = "AP_HITL_EVENTS_TOPIC", value = local.hitl_topic_name },
        { name = "AP_DOCAI_LOCATION", value = var.docai_location },
        { name = "AP_DOCAI_PROCESSOR_ID", value = module.document_ai.processor_id },
        { name = "AP_DOCAI_PROCESSOR_VERSION_ID", value = module.document_ai.active_processor_version_id },
        { name = "AP_BQ_DATASET", value = module.bigquery.dataset_id },
        { name = "AP_FIRESTORE_DATABASE", value = module.firestore.database_name },
        { name = "AP_MAX_FILE_SIZE_BYTES", value = tostring(var.max_file_size_bytes) },
        { name = "AP_MAX_PAGE_LIMIT", value = tostring(var.max_page_limit) },
        { name = "AP_MIN_GLOBAL_CONFIDENCE", value = tostring(var.min_global_confidence) },
        { name = "AP_BACKEND_MODE", value = "gcp" },
      ]

      startup_probe = [
        {
          initial_delay_seconds = 5
          period_seconds        = 10
          http_get              = [{ path = "/healthz" }]
        }
      ]

      liveness_probe = [
        {
          period_seconds = 30
          http_get       = [{ path = "/healthz" }]
        }
      ]
    }
  ]

  depends_on = [terraform_data.build_and_push_images]
}

resource "google_cloud_run_v2_service_iam_member" "pubsub_push_invoker" {
  project  = var.project_id
  location = var.region
  name     = module.invoice_processor.service_name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_invoker_sa.email}"
}

# Cloud Run v2: HITL Review UI
module "hitl_review_ui" {
  source                 = "./modules/cloud-run"
  type                   = "SERVICE"
  name                   = "ap-hitl-review-ui-${var.environment}"
  location               = var.region
  project_id             = var.project_id
  deletion_protection    = false
  ingress                = "INGRESS_TRAFFIC_ALL"
  service_account        = null
  create_service_account = true
  service_account_id     = "ap-hitl-ui-${var.environment}"
  min_instance_count     = 0
  max_instance_count     = 5

  labels = {
    environment = var.environment
    pipeline    = "ap-invoice"
    source_hash = var.auto_build_images ? substr(local.image_source_hash, 0, 12) : "external"
  }

  service_account_roles = [
    "roles/datastore.user",
    "roles/bigquery.dataEditor",
  ]

  iam_members = [
    for member in var.hitl_reviewer_members : {
      role   = "roles/run.invoker"
      member = member
    }
  ]

  vpc_access = {
    egress = var.enable_psc_egress ? "ALL_TRAFFIC" : "PRIVATE_RANGES_ONLY"
    network_interfaces = [
      {
        network    = module.vpc.vpc_name
        subnetwork = module.vpc.subnets[local.subnet_name].name
      }
    ]
  }

  containers = [
    {
      image = var.hitl_ui_image
      limits = {
        cpu    = "1"
        memory = "512Mi"
      }

      env = [
        { name = "AP_ENVIRONMENT", value = var.environment },
        { name = "AP_PROJECT_ID", value = var.project_id },
        { name = "AP_REGION", value = var.region },
        { name = "AP_RAW_BUCKET", value = local.raw_bucket_name },
        { name = "AP_RETRAINING_BUCKET", value = local.retraining_bucket_name },
        { name = "AP_VERIFIED_INVOICE_TOPIC", value = local.verified_topic_name },
        { name = "AP_BQ_DATASET", value = module.bigquery.dataset_id },
        { name = "AP_FIRESTORE_DATABASE", value = module.firestore.database_name },
        { name = "AP_BACKEND_MODE", value = "gcp" },
      ]

      startup_probe = [
        {
          http_get = [{ path = "/healthz" }]
        }
      ]
    }
  ]

  depends_on = [terraform_data.build_and_push_images]
}

# Cloud Run v2 Job: Periodic Document AI Retraining in QA
module "retraining_job" {
  source                 = "./modules/cloud-run"
  type                   = "JOB"
  name                   = "ap-docai-retraining-${var.environment}"
  location               = var.region
  project_id             = var.project_id
  deletion_protection    = false
  service_account        = null
  create_service_account = true
  service_account_id     = "ap-retraining-job-${var.environment}"
  timeout                = "3600s"

  labels = {
    environment = var.environment
    pipeline    = "ap-invoice"
    source_hash = var.auto_build_images ? substr(local.image_source_hash, 0, 12) : "external"
  }

  service_account_roles = [
    "roles/documentai.editor",
    "roles/bigquery.dataViewer",
  ]

  vpc_access = {
    egress = var.enable_psc_egress ? "ALL_TRAFFIC" : "PRIVATE_RANGES_ONLY"
    network_interfaces = [
      {
        network    = module.vpc.vpc_name
        subnetwork = module.vpc.subnets[local.subnet_name].name
      }
    ]
  }

  containers = [
    {
      image = var.retraining_image
      limits = {
        cpu    = "2"
        memory = "2Gi"
      }

      env = [
        { name = "AP_ENVIRONMENT", value = var.environment },
        { name = "AP_PROJECT_ID", value = var.project_id },
        { name = "AP_DOCAI_LOCATION", value = var.docai_location },
        { name = "AP_DOCAI_PROCESSOR_ID", value = module.document_ai.processor_id },
        { name = "AP_RETRAINING_BUCKET", value = local.retraining_bucket_name },
        { name = "AP_BACKEND_MODE", value = "gcp" },
      ]
    }
  ]

  depends_on = [terraform_data.build_and_push_images]
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_retraining_runner" {
  project  = var.project_id
  location = var.region
  name     = module.retraining_job.job_name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${module.retraining_job.service_account_email}"
}

module "weekly_retraining_scheduler" {
  source      = "./modules/scheduler"
  project     = var.project_id
  name        = "ap-weekly-docai-retrain-${var.environment}"
  description = "Weekly export & QA retraining trigger for HITL-corrected invoices"
  schedule    = "0 2 * * 0"
  time_zone   = "UTC"
  region      = var.region
  paused      = var.retraining_schedule_paused != null ? var.retraining_schedule_paused : (var.environment == "dev")

  http_target = {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${var.project_id}/jobs/${module.retraining_job.job_name}:run"

    oauth_token = {
      service_account_email = module.retraining_job.service_account_email
    }
  }
}

data "google_project" "current" {
  project_id = var.project_id
}

resource "google_project_service_identity" "pubsub_sa" {
  provider = google-beta
  project  = var.project_id
  service  = "pubsub.googleapis.com"

  depends_on = [google_project_service.apis]
}

module "pubsub_invoice_ingestion_dlq" {
  source     = "./modules/pubsub"
  project_id = var.project_id
  topic_name = local.dlq_topic_name

  topic_iam = {
    bindings = {
      "roles/pubsub.publisher" = [
        "serviceAccount:${google_project_service_identity.pubsub_sa.email}",
        "serviceAccount:${module.invoice_processor.service_account_email}",
      ]
    }
  }

  subscriptions = {
    dlq_inspection = {
      subscription_name          = "invoice-ingestion-dlq-sub-${var.environment}"
      ack_deadline_seconds       = 60
      message_retention_duration = "1209600s" # 14 days
    }
  }
}

module "pubsub_invoice_ingestion" {
  source     = "./modules/pubsub"
  project_id = var.project_id
  topic_name = local.ingestion_topic_name

  subscriptions = {
    push = {
      subscription_name          = "invoice-ingestion-push-${var.environment}"
      ack_deadline_seconds       = 300
      message_retention_duration = "604800s" # 7 days
      minimum_backoff            = "10s"
      maximum_backoff            = "600s"
      dead_letter_topic          = module.pubsub_invoice_ingestion_dlq.topic_id
      max_delivery_attempts      = 5

      push_config = {
        push_endpoint = "${module.invoice_processor.service_uri}/pubsub/push"
        oidc_token = {
          service_account_email = google_service_account.pubsub_invoker_sa.email
          audience              = module.invoice_processor.service_uri
        }
      }

      iam = {
        bindings = {
          "roles/pubsub.subscriber" = [
            "serviceAccount:${google_project_service_identity.pubsub_sa.email}",
          ]
        }
      }
    }
  }

  depends_on = [module.pubsub_invoice_ingestion_dlq]
}

module "pubsub_verified_invoices" {
  source     = "./modules/pubsub"
  project_id = var.project_id
  topic_name = local.verified_topic_name

  topic_iam = {
    bindings = {
      "roles/pubsub.publisher" = [
        "serviceAccount:${module.invoice_processor.service_account_email}",
        "serviceAccount:${module.hitl_review_ui.service_account_email}",
      ]
    }
  }

  subscriptions = {
    erp = {
      subscription_name    = "verified-invoices-erp-sub-${var.environment}"
      ack_deadline_seconds = 60
    }
  }
}

module "pubsub_hitl_events" {
  source     = "./modules/pubsub"
  project_id = var.project_id
  topic_name = local.hitl_topic_name

  topic_iam = {
    bindings = {
      "roles/pubsub.publisher" = [
        "serviceAccount:${module.invoice_processor.service_account_email}",
      ]
    }
  }
}

data "google_storage_project_service_account" "gcs_sa" {
  project = var.project_id

  depends_on = [google_project_service.apis]
}

resource "google_pubsub_topic_iam_member" "gcs_publisher" {
  topic  = module.pubsub_invoice_ingestion.topic_id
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
      topic_id       = module.pubsub_invoice_ingestion.topic_id
      payload_format = "JSON_API_V1"
      event_types    = ["OBJECT_FINALIZE"]
    }
  ]

  set_viewer_roles = true
  viewers = [
    "serviceAccount:${module.invoice_processor.service_account_email}",
    "serviceAccount:${module.hitl_review_ui.service_account_email}",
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
    "serviceAccount:${module.invoice_processor.service_account_email}",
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
    "serviceAccount:${module.hitl_review_ui.service_account_email}",
    "serviceAccount:${module.retraining_job.service_account_email}",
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

  depends_on = [google_project_service.apis]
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

  depends_on = [google_project_service.apis]
}

module "metric_hitl_fallback_count" {
  source       = "./modules/observability/metrics"
  name         = "ap_invoice_hitl_fallback_count_${var.environment}"
  display_name = "AP Invoice HITL Fallback Count (${var.environment})"
  filter       = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"hitl_fallback_count\""
  metric_kind  = "DELTA"
  value_type   = "INT64"

  depends_on = [google_project_service.apis]
}

module "metric_docai_error_count" {
  source       = "./modules/observability/metrics"
  name         = "ap_invoice_docai_errors_${var.environment}"
  display_name = "AP Document AI Error Count (${var.environment})"
  filter       = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"docai_error_count\""
  metric_kind  = "DELTA"
  value_type   = "INT64"

  depends_on = [google_project_service.apis]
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

  depends_on = [google_project_service.apis]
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
      filter          = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${module.pubsub_invoice_ingestion_dlq.subscription_names["dlq_inspection"]}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations = {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  ]

  depends_on = [google_project_service.apis]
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

  depends_on = [google_project_service.apis]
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

  depends_on = [google_project_service.apis]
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
                    filter = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${module.pubsub_invoice_ingestion_dlq.subscription_names["dlq_inspection"]}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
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

  depends_on = [google_project_service.apis]
}