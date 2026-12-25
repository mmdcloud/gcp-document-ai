variable "name" {
  type    = string
  default = ""
}

variable "filter" {
  type    = string
  default = ""
}

variable "metric_kind" {
  type    = string
  default = ""
}

variable "value_type" {
  type    = string
  default = ""
}

variable "display_name" {
  type    = string
  default = ""
}

variable "label_extractors" {
  type    = map(string)
  default = {}
}

variable "unit" {
  type    = string
  default = null
}

variable "value_extractor" {
  type    = string
  default = null
}

variable "bucket_options" {
  type = object({
    exponential_buckets = optional(object({
      num_finite_buckets = number
      growth_factor      = number
      scale              = number
    }))
    linear_buckets = optional(object({
      num_finite_buckets = number
      width              = number
      offset             = number
    }))
  })
  default = null
}