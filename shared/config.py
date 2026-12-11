"""Environment-driven settings for the Accounts Payable Invoice Pipeline."""

from __future__ import annotations

from functools import lru_cache
from typing import Dict, List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables (Workload Identity compatible)."""

    model_config = SettingsConfigDict(
        env_prefix="AP_",
        env_file=".env",
        extra="ignore",
    )

    # Environment & GCP identity
    environment: str = "dev"
    project_id: str = "ap-invoice-pipeline-dev"
    region: str = "us-central1"
    service_name: str = "invoice-processor"

    # GCS Buckets
    raw_bucket: str = "ap-raw-invoices-dev"
    batch_staging_bucket: str = "ap-docai-batch-staging-dev"
    retraining_bucket: str = "ap-hitl-retraining-dev"
    dlq_archive_bucket: str = "ap-dlq-archive-dev"

    # Pub/Sub Topics
    ingestion_topic: str = "invoice-ingestion"
    ingestion_dlq_topic: str = "invoice-ingestion-dlq"
    verified_invoice_topic: str = "verified-invoices"
    hitl_events_topic: str = "hitl-events"

    # Document AI
    docai_location: str = "us"
    docai_processor_id: str = "invoice-parser-processor"
    docai_processor_version_id: str = ""  # Empty uses default; set explicitly for safe promotion
    docai_batch_timeout_seconds: int = 180
    docai_sync_max_pages: int = 1
    docai_cost_per_1k_pages_usd: float = 10.0  # Invoice Parser standard tier reference

    # Firestore collections
    firestore_database: str = "(default)"
    idempotency_collection: str = "invoice_idempotency"
    hitl_collection: str = "hitl_reviews"
    vendor_invoice_index_collection: str = "vendor_invoice_index"

    # BigQuery
    bq_dataset: str = "ap_invoices"
    bq_verified_table: str = "verified_invoices"
    bq_audit_table: str = "processing_audit_log"
    bq_retraining_table: str = "retraining_exports"

    # Cost & Ingestion Guardrails
    max_file_size_bytes: int = 20 * 1024 * 1024  # 20 MB
    max_page_limit: int = 25
    allowed_mime_types: List[str] = Field(
        default_factory=lambda: [
            "application/pdf",
            "image/png",
            "image/jpeg",
            "image/tiff",
        ]
    )

    # Confidence & Validation Thresholds
    min_global_confidence: float = 0.80
    min_field_confidence: Dict[str, float] = Field(
        default_factory=lambda: {
            "invoice_id": 0.85,
            "invoice_date": 0.85,
            "supplier_name": 0.80,
            "total_amount": 0.90,
            "net_amount": 0.82,
            "total_tax_amount": 0.80,
            "currency": 0.85,
            "supplier_tax_id": 0.80,
        }
    )
    min_line_item_confidence: float = 0.75
    amount_tolerance: float = 0.02
    max_invoice_age_days: int = 365 * 3
    allowed_currencies: List[str] = Field(
        default_factory=lambda: [
            "USD",
            "EUR",
            "GBP",
            "INR",
            "CAD",
            "AUD",
            "SGD",
            "JPY",
        ]
    )

    # Retraining / Promotion Gates
    retraining_min_samples: int = 20
    retraining_train_split: float = 0.8
    qa_min_f1_score: float = 0.90

    # Adapter backend selector ("gcp" or "memory")
    backend_mode: str = "gcp"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings()
