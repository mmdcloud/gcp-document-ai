variable "project_id" { type = string }
variable "environment" { type = string }
variable "pubsub_key_id" { type = string }
variable "kms_dependency" { type = any }
variable "processor_push_endpoint" { type = string }
variable "pubsub_invoker_sa_email" { type = string }
variable "processor_sa_email" { type = string }
variable "hitl_ui_sa_email" { type = string }

data "google_project" "current" {
  project_id = var.project_id
}

resource "google_pubsub_topic" "invoice_ingestion" {
  name         = "invoice-ingestion-${var.environment}"
  kms_key_name = var.pubsub_key_id
  depends_on   = [var.kms_dependency]
}

resource "google_pubsub_topic" "invoice_ingestion_dlq" {
  name         = "invoice-ingestion-dlq-${var.environment}"
  kms_key_name = var.pubsub_key_id
  depends_on   = [var.kms_dependency]
}

resource "google_pubsub_topic" "verified_invoices" {
  name         = "verified-invoices-${var.environment}"
  kms_key_name = var.pubsub_key_id
  depends_on   = [var.kms_dependency]
}

resource "google_pubsub_topic" "hitl_events" {
  name         = "hitl-events-${var.environment}"
  kms_key_name = var.pubsub_key_id
  depends_on   = [var.kms_dependency]
}

# Grant Pub/Sub service agent permission to forward poisoned messages to DLQ & ack original subscription
resource "google_pubsub_topic_iam_member" "dlq_publisher" {
  topic  = google_pubsub_topic.invoice_ingestion_dlq.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_subscription" "invoice_ingestion_push" {
  name  = "invoice-ingestion-push-${var.environment}"
  topic = google_pubsub_topic.invoice_ingestion.id

  ack_deadline_seconds       = 300
  message_retention_duration = "604800s" # 7 days

  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "600s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.invoice_ingestion_dlq.id
    max_delivery_attempts = 5
  }

  push_config {
    push_endpoint = var.processor_push_endpoint

    oidc_token {
      service_account_email = var.pubsub_invoker_sa_email
      audience              = replace(var.processor_push_endpoint, "/pubsub/push", "")
    }
  }

  depends_on = [google_pubsub_topic_iam_member.dlq_publisher]
}

resource "google_pubsub_subscription_iam_member" "dlq_subscriber" {
  subscription = google_pubsub_subscription.invoice_ingestion_push.id
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_subscription" "dlq_inspection" {
  name                       = "invoice-ingestion-dlq-sub-${var.environment}"
  topic                      = google_pubsub_topic.invoice_ingestion_dlq.id
  ack_deadline_seconds       = 60
  message_retention_duration = "1209600s" # 14 days
}

resource "google_pubsub_subscription" "verified_invoices_erp" {
  name                 = "verified-invoices-erp-sub-${var.environment}"
  topic                = google_pubsub_topic.verified_invoices.id
  ack_deadline_seconds = 60
}

# Topic-scoped least-privilege Pub/Sub publisher bindings
resource "google_pubsub_topic_iam_member" "processor_verified_pub" {
  topic  = google_pubsub_topic.verified_invoices.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${var.processor_sa_email}"
}

resource "google_pubsub_topic_iam_member" "processor_hitl_pub" {
  topic  = google_pubsub_topic.hitl_events.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${var.processor_sa_email}"
}

resource "google_pubsub_topic_iam_member" "processor_dlq_pub" {
  topic  = google_pubsub_topic.invoice_ingestion_dlq.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${var.processor_sa_email}"
}

resource "google_pubsub_topic_iam_member" "hitl_verified_pub" {
  topic  = google_pubsub_topic.verified_invoices.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${var.hitl_ui_sa_email}"
}

output "ingestion_topic_id" { value = google_pubsub_topic.invoice_ingestion.id }
output "ingestion_topic_name" { value = google_pubsub_topic.invoice_ingestion.name }
output "dlq_topic_name" { value = google_pubsub_topic.invoice_ingestion_dlq.name }
output "dlq_subscription_name" { value = google_pubsub_subscription.dlq_inspection.name }
output "verified_topic_name" { value = google_pubsub_topic.verified_invoices.name }
output "hitl_topic_name" { value = google_pubsub_topic.hitl_events.name }
