variable "project_id" {
  description = "Target GCP Project ID"
  type        = string
}

variable "region" {
  description = "Primary GCP region for Cloud Run, GCS, BigQuery, and Pub/Sub"
  type        = string
  default     = "us-central1"
}

variable "docai_location" {
  description = "Document AI multi-region location (us or eu)"
  type        = string
  default     = "us"
}

variable "environment" {
  description = "Deployment environment (dev, qa, prod)"
  type        = string
  validation {
    condition     = contains(["dev", "qa", "prod"], var.environment)
    error_message = "environment must be one of: dev, qa, prod"
  }
}

variable "processor_image" {
  description = "Container image URI for the invoice-processor Cloud Run service"
  type        = string
}

variable "hitl_ui_image" {
  description = "Container image URI for the hitl-review-ui Cloud Run service"
  type        = string
}

variable "retraining_image" {
  description = "Container image URI for the docai-retraining Cloud Run Job"
  type        = string
}

variable "docai_processor_type" {
  description = "Document AI processor type (INVOICE_PROCESSOR or CUSTOM_EXTRACTION_PROCESSOR)"
  type        = string
  default     = "INVOICE_PROCESSOR"
}

variable "active_processor_version_id" {
  description = "Pinned Document AI processor version ID. Leave empty to use default; promote separately after QA verification."
  type        = string
  default     = ""
}

variable "vpc_cidr" {
  description = "Primary subnet CIDR for Direct VPC egress"
  type        = string
  default     = "10.20.0.0/20"
}

variable "enable_psc_egress" {
  description = "Provision Private Service Connect endpoint for Google APIs"
  type        = bool
  default     = true
}

variable "max_file_size_bytes" {
  description = "Cost guardrail: maximum allowed invoice file size in bytes"
  type        = number
  default     = 20971520
}

variable "max_page_limit" {
  description = "Cost guardrail: maximum PDF page count before Document AI rejection"
  type        = number
  default     = 25
}

variable "min_global_confidence" {
  description = "Minimum average Document AI entity confidence required to bypass HITL"
  type        = number
  default     = 0.80
}

variable "hitl_reviewer_members" {
  description = "IAM members authorized to access the HITL Review Console (e.g. group:ap-reviewers@company.com)"
  type        = list(string)
  default     = []
}

variable "pii_authorized_members" {
  description = "IAM members permitted to query BigQuery verified_invoices containing supplier tax IDs"
  type        = list(string)
  default     = []
}

variable "alert_notification_channels" {
  description = "Cloud Monitoring notification channel resource names for alerts"
  type        = list(string)
  default     = []
}

variable "create_firestore_database" {
  description = "Whether Terraform should create the Firestore database (set false if reusing an existing database)"
  type        = bool
  default     = true
}

variable "firestore_database_id" {
  description = "Firestore Native database ID (use a dedicated name like ap-invoices-dev if (default) already exists)"
  type        = string
  default     = "(default)"
}

variable "artifact_registry_repo_id" {
  description = "Artifact Registry Docker repository ID to create for container images"
  type        = string
  default     = "ap-pipeline"
}

variable "create_artifact_registry" {
  description = "Whether Terraform should create the Artifact Registry Docker repository (keep false if created by scripts/build_and_push.sh)"
  type        = bool
  default     = false
}
