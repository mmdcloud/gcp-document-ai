output "id" {
  description = "The resource ID of the log-based metric."
  value       = google_logging_metric.metric.id
}

output "name" {
  description = "The name of the log-based metric."
  value       = google_logging_metric.metric.name
}
