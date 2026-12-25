output "raw_bucket_name" {
  description = "Versioned GCS bucket where vendors upload raw invoices"
  value       = module.raw_invoices_bucket.bucket_name
}

output "retraining_bucket_name" {
  description = "GCS bucket storing HITL-corrected labeled documents for retraining"
  value       = module.retraining_dataset_bucket.bucket_name
}

output "processor_url" {
  description = "Internal Cloud Run URL for the invoice-processor service"
  value       = module.invoice_processor.service_uri
}

output "hitl_ui_url" {
  description = "Cloud Run URL for the Human-in-the-Loop Review Console"
  value       = module.hitl_review_ui.service_uri
}

output "docai_processor_id" {
  description = "Provisioned Document AI processor ID"
  value       = module.document_ai.processor_id
}

output "bigquery_dataset_id" {
  description = "BigQuery dataset holding verified_invoices, processing_audit_log, and retraining_exports"
  value       = module.bigquery.dataset_id
}

output "verified_invoices_topic" {
  description = "Pub/Sub topic emitting verified_invoice events for ERP/payment systems"
  value       = module.pubsub_verified_invoices.topic_name
}

output "ingestion_dlq_topic" {
  description = "Dead-letter Pub/Sub topic for poison pills and failed ingestion messages"
  value       = module.pubsub_invoice_ingestion_dlq.topic_name
}
