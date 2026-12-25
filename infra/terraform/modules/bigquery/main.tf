locals {
  common_labels = merge(
    var.labels,
    {
      managed_by = "terraform"
    }
  )

  table_iam_members = flatten([
    for table_id, cfg in var.tables : [
      for item in cfg.iam_members : {
        table_id = table_id
        role     = item.role
        member   = item.member
      }
    ]
  ])
}

resource "google_bigquery_dataset" "this" {
  project                     = var.project_id
  dataset_id                  = var.dataset_id
  friendly_name               = var.friendly_name
  description                 = var.description
  location                    = var.location
  default_table_expiration_ms = var.default_table_expiration_ms
  delete_contents_on_destroy  = var.delete_contents_on_destroy
  labels                      = local.common_labels

  dynamic "default_encryption_configuration" {
    for_each = var.kms_key_name != null ? [var.kms_key_name] : []
    content {
      kms_key_name = default_encryption_configuration.value
    }
  }
}

resource "google_bigquery_dataset_iam_binding" "this" {
  for_each   = var.dataset_iam.bindings != null ? var.dataset_iam.bindings : {}
  project    = var.project_id
  dataset_id = google_bigquery_dataset.this.dataset_id
  role       = each.key
  members    = each.value
}

resource "google_bigquery_dataset_iam_member" "this" {
  for_each = {
    for item in(var.dataset_iam.members != null ? var.dataset_iam.members : []) :
    "${item.role}|${item.member}" => item
  }
  project    = var.project_id
  dataset_id = google_bigquery_dataset.this.dataset_id
  role       = each.value.role
  member     = each.value.member
}

resource "google_bigquery_table" "tables" {
  for_each            = var.tables
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.this.dataset_id
  table_id            = each.key
  description         = each.value.description
  deletion_protection = each.value.deletion_protection
  schema              = each.value.schema
  clustering          = length(each.value.clustering) > 0 ? each.value.clustering : null
  expiration_time     = each.value.expiration_time
  labels              = merge(local.common_labels, each.value.labels)

  dynamic "time_partitioning" {
    for_each = each.value.time_partitioning != null ? [each.value.time_partitioning] : []
    content {
      type                     = time_partitioning.value.type
      field                    = time_partitioning.value.field
      expiration_ms            = time_partitioning.value.expiration_ms
      require_partition_filter = time_partitioning.value.require_partition_filter
    }
  }
}

resource "google_bigquery_table_iam_member" "table_members" {
  for_each = {
    for item in local.table_iam_members :
    "${item.table_id}|${item.role}|${item.member}" => item
  }
  project    = var.project_id
  dataset_id = google_bigquery_dataset.this.dataset_id
  table_id   = google_bigquery_table.tables[each.value.table_id].table_id
  role       = each.value.role
  member     = each.value.member
}
