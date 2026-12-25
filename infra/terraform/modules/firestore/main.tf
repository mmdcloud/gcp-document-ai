resource "google_firestore_database" "this" {
  count                             = var.create_database ? 1 : 0
  project                           = var.project_id
  name                              = var.database_id
  location_id                       = var.location_id
  type                              = var.type
  concurrency_mode                  = var.concurrency_mode
  app_engine_integration_mode       = var.app_engine_integration_mode
  point_in_time_recovery_enablement = var.point_in_time_recovery_enablement
  delete_protection_state           = var.delete_protection_state
  deletion_policy                   = var.deletion_policy
}
