variable "project_id" { type = string }
variable "environment" { type = string }
variable "processor_service_name" { type = string }
variable "dlq_subscription_name" { type = string }
variable "notification_channels" { type = list(string) }

# Log-based metrics emitted by Shared StructuredLogger
resource "google_logging_metric" "processing_latency" {
  name   = "ap_invoice_processing_latency_ms_${var.environment}"
  filter = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"invoice_processing_latency_ms\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "ms"
  }

  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options {
    exponential_buckets {
      num_finite_buckets = 20
      growth_factor      = 2.0
      scale              = 50.0
    }
  }
}

resource "google_logging_metric" "confidence_distribution" {
  name   = "ap_invoice_confidence_score_${var.environment}"
  filter = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"invoice_average_confidence\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
  }

  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options {
    linear_buckets {
      num_finite_buckets = 20
      width              = 0.05
      offset             = 0.0
    }
  }
}

resource "google_logging_metric" "hitl_fallback_count" {
  name   = "ap_invoice_hitl_fallback_count_${var.environment}"
  filter = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"hitl_fallback_count\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_logging_metric" "docai_error_count" {
  name   = "ap_invoice_docai_errors_${var.environment}"
  filter = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"docai_error_count\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_logging_metric" "docai_estimated_cost" {
  name   = "ap_invoice_docai_cost_usd_${var.environment}"
  filter = "resource.type=\"cloud_run_revision\" AND jsonPayload.metric_type=\"docai_estimated_cost_usd\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "1"
  }

  value_extractor = "EXTRACT(jsonPayload.metric_value)"

  bucket_options {
    linear_buckets {
      num_finite_buckets = 20
      width              = 0.01
      offset             = 0.0
    }
  }
}

# Alert 1: Dead-Letter Queue Spike
resource "google_monitoring_alert_policy" "dlq_spike" {
  display_name          = "AP Invoice DLQ Depth Spike (${var.environment})"
  combiner              = "OR"
  notification_channels = var.notification_channels

  conditions {
    display_name = "Undelivered messages in DLQ > 0"
    condition_threshold {
      filter          = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${var.dlq_subscription_name}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  }
}

# Alert 2: Document AI Quota / Error Rate Spike
resource "google_monitoring_alert_policy" "docai_error_spike" {
  display_name          = "AP Document AI Error Rate Spike (${var.environment})"
  combiner              = "OR"
  notification_channels = var.notification_channels

  conditions {
    display_name = "Document AI errors > 5 in 5 minutes"
    condition_threshold {
      filter          = "resource.type=\"cloud_run_revision\" AND metric.type=\"logging.googleapis.com/user/${google_logging_metric.docai_error_count.name}\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# Alert 3: HITL Fallback Surge
resource "google_monitoring_alert_policy" "hitl_fallback_surge" {
  display_name          = "AP HITL Fallback Surge (${var.environment})"
  combiner              = "OR"
  notification_channels = var.notification_channels

  conditions {
    display_name = "HITL fallbacks > 25 in 15 minutes"
    condition_threshold {
      filter          = "resource.type=\"cloud_run_revision\" AND metric.type=\"logging.googleapis.com/user/${google_logging_metric.hitl_fallback_count.name}\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 25

      aggregations {
        alignment_period   = "900s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# Cloud Monitoring Dashboard
resource "google_monitoring_dashboard" "ap_pipeline_dashboard" {
  dashboard_json = jsonencode({
    displayName = "AP Fraud-Gated Invoice Pipeline (${var.environment})"
    mosaicLayout = {
      columns = 12
      tiles = [
        {
          width  = 6
          height = 4
          widget = {
            title = "Processing Latency Distribution (ms)"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.processing_latency.name}\""
                  }
                }
              }]
            }
          }
        },
        {
          xPos   = 6
          width  = 6
          height = 4
          widget = {
            title = "DLQ Depth (Undelivered Messages)"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "resource.type=\"pubsub_subscription\" AND resource.labels.subscription_id=\"${var.dlq_subscription_name}\" AND metric.type=\"pubsub.googleapis.com/subscription/num_undelivered_messages\""
                  }
                }
              }]
            }
          }
        },
        {
          yPos   = 4
          width  = 6
          height = 4
          widget = {
            title = "HITL Fallbacks & Document AI Errors"
            xyChart = {
              dataSets = [
                {
                  timeSeriesQuery = {
                    timeSeriesFilter = {
                      filter = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.hitl_fallback_count.name}\""
                    }
                  }
                },
                {
                  timeSeriesQuery = {
                    timeSeriesFilter = {
                      filter = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.docai_error_count.name}\""
                    }
                  }
                }
              ]
            }
          }
        },
        {
          xPos   = 6
          yPos   = 4
          width  = 6
          height = 4
          widget = {
            title = "Document AI Confidence Score Heatmap"
            xyChart = {
              dataSets = [{
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.confidence_distribution.name}\""
                  }
                }
              }]
            }
          }
        }
      ]
    }
  })
}
