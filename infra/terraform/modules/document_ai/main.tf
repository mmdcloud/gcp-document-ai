variable "project_id" { type = string }
variable "docai_location" { type = string }
variable "environment" { type = string }
variable "processor_type" { type = string }
variable "active_processor_version_id" {
  type        = string
  description = "Explicitly pinned processor version ID; promoted separately after QA verification"
  default     = ""
}

# Processor resource kept decoupled from active version switching so default traffic is only updated
# after QA evaluation passes via promote_processor.py or an explicit active_processor_version_id bump.
resource "google_document_ai_processor" "invoice_processor" {
  location     = var.docai_location
  display_name = "ap-invoice-processor-${var.environment}"
  type         = var.processor_type

  lifecycle {
    prevent_destroy = false
    ignore_changes  = [display_name]
  }
}

output "processor_id" {
  value = basename(google_document_ai_processor.invoice_processor.id)
}

output "processor_name" {
  value = google_document_ai_processor.invoice_processor.name
}

output "active_processor_version_id" {
  value = var.active_processor_version_id
}
