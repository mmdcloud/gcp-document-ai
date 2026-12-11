"""In-memory adapter implementations for fast, deterministic local & CI testing."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from shared.adapters.interfaces import AdapterBundle
from shared.models import (
    ExtractedInvoice,
    HITLReviewItem,
    IdempotencyRecord,
    ProcessingStatus,
    RetrainingSampleRecord,
    VerifiedInvoiceEvent,
    utc_now,
)


def _vendor_key(supplier_key: str, invoice_id: str) -> str:
    raw = f"{supplier_key.strip().lower()}::{invoice_id.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class InMemoryStorageAdapter:
    """Thread-safe in-memory GCS replacement."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.buckets: Dict[str, Dict[str, bytes]] = {}
        self.metadata: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def download_bytes(self, bucket: str, blob_name: str) -> bytes:
        with self._lock:
            if bucket not in self.buckets or blob_name not in self.buckets[bucket]:
                raise FileNotFoundError(f"gs://{bucket}/{blob_name} not found")
            return self.buckets[bucket][blob_name]

    def upload_bytes(
        self,
        bucket: str,
        blob_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: Optional[Dict[str, str]] = None,
    ) -> str:
        with self._lock:
            self.buckets.setdefault(bucket, {})[blob_name] = data
            self.metadata.setdefault(bucket, {})[blob_name] = {
                "name": blob_name,
                "size": len(data),
                "content_type": content_type,
                "metadata": metadata or {},
            }
        return f"gs://{bucket}/{blob_name}"

    def list_blobs(self, bucket: str, prefix: str) -> List[str]:
        with self._lock:
            return sorted(
                name for name in self.buckets.get(bucket, {}) if name.startswith(prefix)
            )

    def get_blob_metadata(self, bucket: str, blob_name: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self.metadata.get(bucket, {}).get(blob_name, {}))


class InMemoryFirestoreAdapter:
    """In-memory Firestore replacement supporting atomic idempotency & HITL queue."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.idempotency: Dict[str, IdempotencyRecord] = {}
        self.hitl_reviews: Dict[str, HITLReviewItem] = {}
        self.vendor_index: Dict[str, str] = {}

    def acquire_lock(self, record: IdempotencyRecord) -> tuple[bool, IdempotencyRecord]:
        with self._lock:
            existing = self.idempotency.get(record.doc_hash)
            if existing is not None:
                if existing.status in {
                    ProcessingStatus.VERIFIED,
                    ProcessingStatus.HITL_PENDING,
                    ProcessingStatus.HITL_APPROVED,
                    ProcessingStatus.REJECTED,
                    ProcessingStatus.PROCESSING,
                }:
                    return False, existing
                updated = existing.model_copy(
                    update={
                        "status": ProcessingStatus.PROCESSING,
                        "attempt_count": existing.attempt_count + 1,
                        "updated_at": utc_now(),
                        "trace_id": record.trace_id,
                    }
                )
                self.idempotency[record.doc_hash] = updated
                return True, updated

            self.idempotency[record.doc_hash] = record
            return True, record

    def update_status(
        self,
        doc_hash: str,
        status: ProcessingStatus,
        *,
        error_message: Optional[str] = None,
        processor_version: Optional[str] = None,
    ) -> None:
        with self._lock:
            rec = self.idempotency.get(doc_hash)
            if rec is None:
                return
            patch: Dict[str, Any] = {"status": status, "updated_at": utc_now()}
            if error_message is not None:
                patch["error_message"] = error_message
            if processor_version is not None:
                patch["processor_version"] = processor_version
            self.idempotency[doc_hash] = rec.model_copy(update=patch)

    def get_record(self, doc_hash: str) -> Optional[IdempotencyRecord]:
        with self._lock:
            return self.idempotency.get(doc_hash)

    def is_vendor_invoice_duplicate(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> bool:
        with self._lock:
            existing_hash = self.vendor_index.get(_vendor_key(supplier_key, invoice_id))
            return existing_hash is not None and existing_hash != doc_hash

    def register_vendor_invoice(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> None:
        with self._lock:
            self.vendor_index[_vendor_key(supplier_key, invoice_id)] = doc_hash

    def upsert_review(self, item: HITLReviewItem) -> None:
        with self._lock:
            self.hitl_reviews[item.review_id] = item

    def get_review(self, review_id: str) -> Optional[HITLReviewItem]:
        with self._lock:
            return self.hitl_reviews.get(review_id)

    def list_reviews(
        self, status: Optional[ProcessingStatus] = None, limit: int = 100
    ) -> List[HITLReviewItem]:
        with self._lock:
            items = list(self.hitl_reviews.values())
            if status is not None:
                items = [item for item in items if item.status == status]
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items[:limit]


class InMemoryDocumentAIAdapter:
    """Configurable Document AI mock for sync and batch extraction tests."""

    def __init__(
        self,
        sync_handler: Optional[Callable[[bytes, str], Dict[str, Any]]] = None,
        batch_handler: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ) -> None:
        self.sync_handler = sync_handler
        self.batch_handler = batch_handler
        self.sync_calls: List[Dict[str, Any]] = []
        self.batch_calls: List[Dict[str, Any]] = []
        self.sync_responses_by_hash: Dict[str, Dict[str, Any]] = {}
        self.batch_responses_by_uri: Dict[str, Dict[str, Any]] = {}

    def process_sync(
        self,
        content: bytes,
        mime_type: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        doc_hash = hashlib.sha256(content).hexdigest()
        version = processor_version_id or "rc-v1"
        self.sync_calls.append(
            {"doc_hash": doc_hash, "mime_type": mime_type, "version": version}
        )
        if doc_hash in self.sync_responses_by_hash:
            return self.sync_responses_by_hash[doc_hash], version
        if self.sync_handler is not None:
            return self.sync_handler(content, mime_type), version
        raise RuntimeError(f"No mock sync Document AI response registered for {doc_hash}")

    def process_batch(
        self,
        gcs_input_uri: str,
        mime_type: str,
        staging_bucket: str,
        staging_prefix: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        version = processor_version_id or "rc-v1"
        self.batch_calls.append(
            {
                "gcs_input_uri": gcs_input_uri,
                "mime_type": mime_type,
                "staging_bucket": staging_bucket,
                "staging_prefix": staging_prefix,
                "version": version,
            }
        )
        if gcs_input_uri in self.batch_responses_by_uri:
            return self.batch_responses_by_uri[gcs_input_uri], version
        if self.batch_handler is not None:
            return self.batch_handler(gcs_input_uri, mime_type), version
        raise RuntimeError(f"No mock batch Document AI response registered for {gcs_input_uri}")


class InMemoryBigQueryAdapter:
    """In-memory BigQuery tables with row_id deduplication."""

    def __init__(self) -> None:
        self.verified_invoices: Dict[str, Dict[str, Any]] = {}
        self.audit_logs: List[Dict[str, Any]] = []
        self.retraining_exports: Dict[str, RetrainingSampleRecord] = {}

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
    ) -> None:
        if doc_hash in self.verified_invoices:
            return
        self.verified_invoices[doc_hash] = {
            "document_id": document_id,
            "doc_hash": doc_hash,
            "gcs_uri": gcs_uri,
            "source_channel": source_channel,
            "invoice": invoice.model_dump(mode="json"),
            "processor_version": processor_version,
            "trace_id": trace_id,
            "processed_at": utc_now().isoformat(),
        }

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
    ) -> None:
        self.audit_logs.append(
            {
                "audit_id": uuid.uuid4().hex,
                "document_id": document_id,
                "doc_hash": doc_hash,
                "gcs_uri": gcs_uri,
                "status": status.value,
                "execution_mode": execution_mode,
                "page_count": page_count,
                "average_confidence": average_confidence,
                "failure_reasons": list(failure_reasons),
                "latency_ms": latency_ms,
                "estimated_cost_usd": estimated_cost_usd,
                "trace_id": trace_id,
                "recorded_at": utc_now().isoformat(),
            }
        )

    def insert_retraining_export(self, record: RetrainingSampleRecord) -> None:
        self.retraining_exports[record.sample_id] = record


@dataclass
class InMemoryPubSubAdapter:
    """In-memory Pub/Sub event collector."""

    verified_events: List[VerifiedInvoiceEvent] = field(default_factory=list)
    hitl_events: List[Dict[str, Any]] = field(default_factory=list)
    dlq_events: List[Dict[str, Any]] = field(default_factory=list)

    def publish_verified_invoice(self, event: VerifiedInvoiceEvent) -> str:
        self.verified_events.append(event)
        return f"msg-verified-{len(self.verified_events)}"

    def publish_hitl_event(self, payload: Dict[str, Any], document_id: str) -> str:
        self.hitl_events.append({"document_id": document_id, **payload})
        return f"msg-hitl-{len(self.hitl_events)}"

    def publish_dlq(self, payload: Dict[str, Any], reason: str) -> str:
        self.dlq_events.append({"reason": reason, **payload})
        return f"msg-dlq-{len(self.dlq_events)}"


def build_memory_adapters() -> AdapterBundle:
    """Create a fresh isolated in-memory AdapterBundle for tests."""
    storage = InMemoryStorageAdapter()
    firestore = InMemoryFirestoreAdapter()
    docai = InMemoryDocumentAIAdapter()
    bigquery = InMemoryBigQueryAdapter()
    pubsub = InMemoryPubSubAdapter()
    return AdapterBundle(
        storage=storage,
        idempotency=firestore,
        docai=docai,
        bigquery=bigquery,
        pubsub=pubsub,
        hitl_store=firestore,
    )


def make_docai_entity(
    entity_type: str,
    mention_text: str,
    confidence: float,
    *,
    normalized_text: Optional[str] = None,
    properties: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Helper to construct realistic Document AI JSON entity objects for tests & fixtures."""
    entity: Dict[str, Any] = {
        "type": entity_type,
        "mentionText": mention_text,
        "confidence": confidence,
    }
    if normalized_text is not None:
        entity["normalizedValue"] = {"text": normalized_text}
    if properties:
        entity["properties"] = properties
    return entity
