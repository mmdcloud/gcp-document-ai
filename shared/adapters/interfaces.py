"""Abstract adapter interfaces for GCP services and local testing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

from shared.models import (
    ExtractedInvoice,
    HITLReviewItem,
    IdempotencyRecord,
    ProcessingStatus,
    RetrainingSampleRecord,
    VerifiedInvoiceEvent,
)


class StorageAdapter(Protocol):
    def download_bytes(self, bucket: str, blob_name: str) -> bytes: ...
    def upload_bytes(
        self,
        bucket: str,
        blob_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: Optional[Dict[str, str]] = None,
    ) -> str: ...
    def list_blobs(self, bucket: str, prefix: str) -> List[str]: ...
    def get_blob_metadata(self, bucket: str, blob_name: str) -> Dict[str, Any]: ...


class IdempotencyAdapter(Protocol):
    def acquire_lock(self, record: IdempotencyRecord) -> tuple[bool, IdempotencyRecord]:
        """Atomically insert record if absent or retryable. Returns (acquired, current_record)."""
        ...

    def update_status(
        self,
        doc_hash: str,
        status: ProcessingStatus,
        *,
        error_message: Optional[str] = None,
        processor_version: Optional[str] = None,
    ) -> None: ...

    def get_record(self, doc_hash: str) -> Optional[IdempotencyRecord]: ...

    def is_vendor_invoice_duplicate(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> bool: ...

    def register_vendor_invoice(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> None: ...


class DocumentAIAdapter(Protocol):
    def process_sync(
        self,
        content: bytes,
        mime_type: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        """Return (raw Document AI JSON dict, resolved processor_version)."""
        ...

    def process_batch(
        self,
        gcs_input_uri: str,
        mime_type: str,
        staging_bucket: str,
        staging_prefix: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        """Run async batch_process_documents and return merged Document JSON dict + version."""
        ...


class BigQueryAdapter(Protocol):
    def insert_verified_invoice(
        self,
        *,
        document_id: str,
        doc_hash: str,
        gcs_uri: str,
        source_channel: str,
        invoice: ExtractedInvoice,
        processor_version: str,
        trace_id: Optional[str],
    ) -> None: ...

    def insert_audit_log(
        self,
        *,
        document_id: str,
        doc_hash: str,
        gcs_uri: str,
        status: ProcessingStatus,
        execution_mode: Optional[str],
        page_count: int,
        average_confidence: Optional[float],
        failure_reasons: List[str],
        latency_ms: float,
        estimated_cost_usd: float,
        trace_id: Optional[str],
    ) -> None: ...

    def insert_retraining_export(self, record: RetrainingSampleRecord) -> None: ...


class PubSubAdapter(Protocol):
    def publish_verified_invoice(self, event: VerifiedInvoiceEvent) -> str: ...
    def publish_hitl_event(self, payload: Dict[str, Any], document_id: str) -> str: ...
    def publish_dlq(self, payload: Dict[str, Any], reason: str) -> str: ...


class HITLStoreAdapter(Protocol):
    def upsert_review(self, item: HITLReviewItem) -> None: ...
    def get_review(self, review_id: str) -> Optional[HITLReviewItem]: ...
    def list_reviews(
        self, status: Optional[ProcessingStatus] = None, limit: int = 100
    ) -> List[HITLReviewItem]: ...


@dataclass
class AdapterBundle:
    """Dependency injection container for all external service adapters."""

    storage: StorageAdapter
    idempotency: IdempotencyAdapter
    docai: DocumentAIAdapter
    bigquery: BigQueryAdapter
    pubsub: PubSubAdapter
    hitl_store: HITLStoreAdapter
