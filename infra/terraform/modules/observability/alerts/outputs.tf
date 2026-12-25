output "id" {
  description = "The resource ID of the alert policy."
  value       = google_monitoring_alert_policy.alert_policy.id
}

output "name" {
  description = "The resource name of the alert policy."
  value       = google_monitoring_alert_policy.alert_policy.name
}
