output "dashboard_id" {
  description = "The resource ID of the Cloud Monitoring dashboard."
  value       = google_monitoring_dashboard.dashboard.id
}
