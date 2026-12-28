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

resource "google_firestore_index" "this" {
  for_each = {
    for idx in var.indexes :
    "${idx.collection}:${join(",", [for f in idx.fields : "${f.field_path}=${coalesce(f.order, f.array_config, "")}"])}" => idx
  }

  project     = var.project_id
  database    = var.create_database ? google_firestore_database.this[0].name : var.database_id
  collection  = each.value.collection
  query_scope = each.value.query_scope

  dynamic "fields" {
    for_each = each.value.fields
    content {
      field_path   = fields.value.field_path
      order        = fields.value.order
      array_config = fields.value.array_config
    }
  }
}
