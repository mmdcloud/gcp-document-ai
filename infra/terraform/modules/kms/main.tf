variable "project_id" { type = string }
variable "region" { type = string }
variable "environment" { type = string }
variable "rotation_period" { type = string }

data "google_project" "current" {
  project_id = var.project_id
}

data "google_storage_project_service_account" "gcs_sa" {
  project = var.project_id
}

resource "google_project_service_identity" "bq_sa" {
  provider = google-beta
  project  = var.project_id
  service  = "bigquery.googleapis.com"
}

resource "google_project_service_identity" "pubsub_sa" {
  provider = google-beta
  project  = var.project_id
  service  = "pubsub.googleapis.com"
}

resource "google_kms_key_ring" "ap_keyring" {
  name     = "ap-invoice-keyring-${var.environment}"
  location = var.region
}

resource "google_kms_crypto_key" "gcs_key" {
  name            = "ap-gcs-cmek-${var.environment}"
  key_ring        = google_kms_key_ring.ap_keyring.id
  rotation_period = var.rotation_period
  purpose         = "ENCRYPT_DECRYPT"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_kms_crypto_key" "bigquery_key" {
  name            = "ap-bq-cmek-${var.environment}"
  key_ring        = google_kms_key_ring.ap_keyring.id
  rotation_period = var.rotation_period
  purpose         = "ENCRYPT_DECRYPT"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_kms_crypto_key" "pubsub_key" {
  name            = "ap-pubsub-cmek-${var.environment}"
  key_ring        = google_kms_key_ring.ap_keyring.id
  rotation_period = var.rotation_period
  purpose         = "ENCRYPT_DECRYPT"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_kms_crypto_key_iam_member" "gcs_cmek" {
  crypto_key_id = google_kms_crypto_key.gcs_key.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.gcs_sa.email_address}"
}

resource "google_kms_crypto_key_iam_member" "bq_cmek" {
  crypto_key_id = google_kms_crypto_key.bigquery_key.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:bq-${data.google_project.current.number}@bigquery-encryption.iam.gserviceaccount.com"
  depends_on    = [google_project_service_identity.bq_sa]
}

resource "google_kms_crypto_key_iam_member" "pubsub_cmek" {
  crypto_key_id = google_kms_crypto_key.pubsub_key.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
  depends_on    = [google_project_service_identity.pubsub_sa]
}

output "gcs_key_id" {
  value = google_kms_crypto_key.gcs_key.id
}

output "bigquery_key_id" {
  value = google_kms_crypto_key.bigquery_key.id
}

output "pubsub_key_id" {
  value = google_kms_crypto_key.pubsub_key.id
}
