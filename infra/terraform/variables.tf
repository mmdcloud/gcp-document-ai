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

variable "enable_cloud_nat" {
  description = "Provision Cloud Router and Cloud NAT (disabled by default to avoid hourly idle charges when PSC or serverless egress is used)"
  type        = bool
  default     = false
}

variable "retraining_schedule_paused" {
  description = "Whether to pause the weekly Document AI retraining Cloud Scheduler job (defaults to true in dev, false in qa/prod)"
  type        = bool
  default     = null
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
  description = "Artifact Registry Docker repository ID (defaults to the repo parsed from processor_image, or ap-pipeline)"
  type        = string
  default     = ""
}

variable "create_artifact_registry" {
  description = "Whether Terraform should create the Artifact Registry Docker repository (keep false if created externally)"
  type        = bool
  default     = false
}

variable "auto_build_images" {
  description = "Whether Terraform should automatically build and push the 3 service container images via scripts/build_and_push.sh before deploying Cloud Run"
  type        = bool
  default     = true
}

variable "image_tag" {
  description = "Tag passed to scripts/build_and_push.sh when auto_build_images is true (defaults to the tag parsed from processor_image, or latest)"
  type        = string
  default     = ""
}
