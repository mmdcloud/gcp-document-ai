resource "google_logging_metric" "metric" {
  name   = var.name
  filter = var.filter

  metric_descriptor {
    metric_kind  = var.metric_kind
    value_type   = var.value_type
    unit         = var.unit
    display_name = var.display_name != "" ? var.display_name : var.name

    # Each key in label_extractors needs a matching descriptor here
    dynamic "labels" {
      for_each = var.label_extractors
      content {
        key        = labels.key
        value_type = "STRING"
      }
    }
  }

  value_extractor  = var.value_extractor
  label_extractors = var.label_extractors

  dynamic "bucket_options" {
    for_each = var.bucket_options != null ? [var.bucket_options] : []
    content {
      dynamic "exponential_buckets" {
        for_each = bucket_options.value.exponential_buckets != null ? [bucket_options.value.exponential_buckets] : []
        content {
          num_finite_buckets = exponential_buckets.value.num_finite_buckets
          growth_factor      = exponential_buckets.value.growth_factor
          scale              = exponential_buckets.value.scale
        }
      }

      dynamic "linear_buckets" {
        for_each = bucket_options.value.linear_buckets != null ? [bucket_options.value.linear_buckets] : []
        content {
          num_finite_buckets = linear_buckets.value.num_finite_buckets
          width              = linear_buckets.value.width
          offset             = linear_buckets.value.offset
        }
      }
    }
  }
}
