variable "project_id" { type = string }
variable "region" { type = string }
variable "environment" { type = string }
variable "vpc_cidr" { type = string }
variable "enable_psc_egress" { type = bool }

resource "google_compute_network" "ap_vpc" {
  name                    = "ap-invoice-vpc-${var.environment}"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "ap_subnet" {
  name                     = "ap-invoice-subnet-${var.environment}"
  ip_cidr_range            = var.vpc_cidr
  region                   = var.region
  network                  = google_compute_network.ap_vpc.id
  private_ip_google_access = true

  log_config {
    aggregation_interval = "INTERVAL_5_MIN"
    flow_sampling        = 0.25
    metadata             = "INCLUDE_ALL_METADATA"
  }
}

resource "google_compute_router" "ap_router" {
  name    = "ap-invoice-router-${var.environment}"
  region  = var.region
  network = google_compute_network.ap_vpc.id
}

resource "google_compute_router_nat" "ap_nat" {
  name                               = "ap-invoice-nat-${var.environment}"
  router                             = google_compute_router.ap_router.name
  region                             = var.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}

# Private Service Connect endpoint for Google APIs (keeps Document AI / GCS / BQ traffic off public internet)
resource "google_compute_global_address" "psc_google_apis" {
  count        = var.enable_psc_egress ? 1 : 0
  name         = "ap-psc-google-apis-${var.environment}"
  purpose      = "PRIVATE_SERVICE_CONNECT"
  address_type = "INTERNAL"
  network      = google_compute_network.ap_vpc.id
  address      = "10.254.0.10"
}

resource "google_compute_global_forwarding_rule" "psc_google_apis" {
  count                 = var.enable_psc_egress ? 1 : 0
  name                  = "appscgoogleapis${var.environment}"
  target                = "all-apis"
  network               = google_compute_network.ap_vpc.id
  ip_address            = google_compute_global_address.psc_google_apis[0].id
  load_balancing_scheme = ""
}

# Deny arbitrary external internet egress by default; allow internal/Private Google Access/PSC
resource "google_compute_firewall" "deny_unapproved_egress" {
  name      = "ap-deny-external-egress-${var.environment}"
  network   = google_compute_network.ap_vpc.id
  direction = "EGRESS"
  priority  = 65000

  deny {
    protocol = "all"
  }

  destination_ranges = ["0.0.0.0/0"]
}

resource "google_compute_firewall" "allow_google_apis_egress" {
  name      = "ap-allow-private-google-egress-${var.environment}"
  network   = google_compute_network.ap_vpc.id
  direction = "EGRESS"
  priority  = 1000

  allow {
    protocol = "tcp"
    ports    = ["443"]
  }

  destination_ranges = [
    "199.36.153.8/30", # restricted.googleapis.com VIPs
    "199.36.153.4/30", # private.googleapis.com VIPs
    "10.254.0.0/16",   # PSC internal range
  ]
}

output "network_id" {
  value = google_compute_network.ap_vpc.id
}

output "network_name" {
  value = google_compute_network.ap_vpc.name
}

output "subnetwork_id" {
  value = google_compute_subnetwork.ap_subnet.id
}

output "subnetwork_name" {
  value = google_compute_subnetwork.ap_subnet.name
}
