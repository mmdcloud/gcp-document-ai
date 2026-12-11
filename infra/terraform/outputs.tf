output "raw_bucket_name" {
  description = "Versioned CMEK GCS bucket where vendors upload raw invoices"
  value       = module.storage.raw_bucket_name
}

output "retraining_bucket_name" {
  description = "CMEK GCS bucket storing HITL-corrected labeled documents for retraining"
  value       = module.storage.retraining_bucket_name
}

output "processor_url" {
  description = "Internal Cloud Run URL for the invoice-processor service"
  value       = module.compute.processor_url
}

output "hitl_ui_url" {
  description = "Cloud Run URL for the Human-in-the-Loop Review Console"
  value       = module.compute.hitl_ui_url
}

output "docai_processor_id" {
  description = "Provisioned Document AI processor ID"
  value       = module.document_ai.processor_id
}

output "bigquery_dataset_id" {
  description = "CMEK BigQuery dataset holding verified_invoices, processing_audit_log, and retraining_exports"
  value       = module.data.dataset_id
}

output "verified_invoices_topic" {
  description = "Pub/Sub topic emitting verified_invoice events for ERP/payment systems"
  value       = module.messaging.verified_topic_name
}

output "ingestion_dlq_topic" {
  description = "Dead-letter Pub/Sub topic for poison pills and failed ingestion messages"
  value       = module.messaging.dlq_topic_name
}
