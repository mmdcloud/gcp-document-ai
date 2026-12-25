variable "project_id" {
  description = "The GCP Project ID where the monitoring dashboard will be created."
  type        = string
  default     = null
}

variable "dashboard_json" {
  description = "JSON definition of the Cloud Monitoring dashboard."
  type        = string
}
