variable "project_id" {
  description = "GCP project ID where the BigQuery dataset and tables reside."
  type        = string
}

variable "dataset_id" {
  description = "Unique BigQuery dataset ID."
  type        = string
}

variable "location" {
  description = "Geographic location of the BigQuery dataset (e.g. us-central1, US, EU)."
  type        = string
}

variable "friendly_name" {
  description = "Optional user-friendly name for the dataset."
  type        = string
  default     = null
}

variable "description" {
  description = "User-friendly description of the dataset."
  type        = string
  default     = null
}

variable "default_table_expiration_ms" {
  description = "Default lifetime of all tables in the dataset, in milliseconds."
  type        = number
  default     = null
}

variable "delete_contents_on_destroy" {
  description = "If true, delete all tables in the dataset when destroying the resource."
  type        = bool
  default     = false
}

variable "kms_key_name" {
  description = "Optional CMEK key resource name for default dataset encryption."
  type        = string
  default     = null
}

variable "labels" {
  description = "Labels to attach to the dataset and tables."
  type        = map(string)
  default     = {}
}

variable "dataset_iam" {
  description = "Dataset-level IAM bindings or additive members."
  type = object({
    bindings = optional(map(list(string)), {})
    members = optional(list(object({
      role   = string
      member = string
    })), [])
  })
  default = {}
}

variable "tables" {
  description = "Map of BigQuery tables (keyed by table_id) to create inside the dataset."
  type = map(object({
    description         = optional(string)
    deletion_protection = optional(bool, false)
    schema              = string
    clustering          = optional(list(string), [])
    labels              = optional(map(string), {})
    expiration_time     = optional(number)
    time_partitioning = optional(object({
      type                     = string
      field                    = optional(string)
      expiration_ms            = optional(number)
      require_partition_filter = optional(bool)
    }))
    iam_members = optional(list(object({
      role   = string
      member = string
    })), [])
  }))
  default = {}
}
