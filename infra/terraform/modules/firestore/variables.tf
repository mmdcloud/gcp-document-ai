variable "create_database" {
  description = "Whether to provision the Firestore database (set false when reusing an existing database)."
  type        = bool
  default     = true
}

variable "project_id" {
  description = "GCP project ID where the Firestore database resides."
  type        = string
}

variable "database_id" {
  description = "Firestore database ID (e.g. '(default)' or a named database ID)."
  type        = string
  default     = "(default)"
}

variable "location_id" {
  description = "Location of the Firestore database (e.g. us-central1, nam5)."
  type        = string
}

variable "type" {
  description = "Firestore database type: FIRESTORE_NATIVE or DATASTORE_MODE."
  type        = string
  default     = "FIRESTORE_NATIVE"
  validation {
    condition     = contains(["FIRESTORE_NATIVE", "DATASTORE_MODE"], var.type)
    error_message = "type must be FIRESTORE_NATIVE or DATASTORE_MODE."
  }
}

variable "concurrency_mode" {
  description = "Optional concurrency control mode (OPTIMISTIC, PESSIMISTIC, OPTIMISTIC_WITH_ENTITY_GROUPS)."
  type        = string
  default     = null
}

variable "app_engine_integration_mode" {
  description = "Optional App Engine integration mode (ENABLED or DISABLED)."
  type        = string
  default     = null
}

variable "point_in_time_recovery_enablement" {
  description = "Optional PITR setting (POINT_IN_TIME_RECOVERY_ENABLED or POINT_IN_TIME_RECOVERY_DISABLED)."
  type        = string
  default     = null
}

variable "delete_protection_state" {
  description = "Delete protection state (DELETE_PROTECTION_ENABLED or DELETE_PROTECTION_DISABLED)."
  type        = string
  default     = "DELETE_PROTECTION_DISABLED"
  validation {
    condition     = contains(["DELETE_PROTECTION_ENABLED", "DELETE_PROTECTION_DISABLED"], var.delete_protection_state)
    error_message = "delete_protection_state must be DELETE_PROTECTION_ENABLED or DELETE_PROTECTION_DISABLED."
  }
}

variable "deletion_policy" {
  description = "Terraform deletion policy for the Firestore database (DELETE or ABANDON)."
  type        = string
  default     = "DELETE"
  validation {
    condition     = contains(["DELETE", "ABANDON"], var.deletion_policy)
    error_message = "deletion_policy must be DELETE or ABANDON."
  }
}

variable "indexes" {
  description = "Composite indexes to create in the Firestore database."
  type = list(object({
    collection  = string
    query_scope = optional(string, "COLLECTION")
    fields = list(object({
      field_path   = string
      order        = optional(string)
      array_config = optional(string)
    }))
  }))
  default = []
}
