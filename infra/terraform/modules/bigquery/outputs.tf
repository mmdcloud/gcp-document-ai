output "dataset_id" {
  description = "The ID of the created BigQuery dataset."
  value       = google_bigquery_dataset.this.dataset_id
}

output "dataset_self_link" {
  description = "The self_link of the created BigQuery dataset."
  value       = google_bigquery_dataset.this.self_link
}

output "table_ids" {
  description = "Map of table key to created BigQuery table_id."
  value       = { for k, t in google_bigquery_table.tables : k => t.table_id }
}

output "table_self_links" {
  description = "Map of table key to BigQuery table self_link."
  value       = { for k, t in google_bigquery_table.tables : k => t.self_link }
}
