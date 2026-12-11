"""Production GCP SDK adapter implementations (Workload Identity / ADC, no static keys)."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Dict, List, Optional

from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings
from shared.models import (
    ExtractedInvoice,
    HITLReviewItem,
    IdempotencyRecord,
    ProcessingStatus,
    RetrainingSampleRecord,
    VerifiedInvoiceEvent,
    utc_now,
)


def _safe_vendor_key(supplier_key: str, invoice_id: str) -> str:
    raw = f"{supplier_key.strip().lower()}::{invoice_id.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class GCPStorageAdapter:
    """Google Cloud Storage client using Workload Identity ADC."""

    def __init__(self) -> None:
        from google.cloud import storage

        self._client = storage.Client()

    def download_bytes(self, bucket: str, blob_name: str) -> bytes:
        return self._client.bucket(bucket).blob(blob_name).download_as_bytes()

    def upload_bytes(
        self,
        bucket: str,
        blob_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: Optional[Dict[str, str]] = None,
    ) -> str:
        blob = self._client.bucket(bucket).blob(blob_name)
        if metadata:
            blob.metadata = metadata
        blob.upload_from_string(data, content_type=content_type)
        return f"gs://{bucket}/{blob_name}"

    def list_blobs(self, bucket: str, prefix: str) -> List[str]:
        return [b.name for b in self._client.list_blobs(bucket, prefix=prefix)]

    def get_blob_metadata(self, bucket: str, blob_name: str) -> Dict[str, Any]:
        blob = self._client.bucket(bucket).get_blob(blob_name)
        if blob is None:
            return {}
        return {
            "name": blob.name,
            "size": blob.size,
            "content_type": blob.content_type,
            "md5_hash": blob.md5_hash,
            "generation": str(blob.generation) if blob.generation is not None else None,
        }


class GCPFirestoreAdapter:
    """Firestore adapter for atomic idempotency locking, duplicate checks, and HITL queue."""

    def __init__(self, settings: Settings) -> None:
        from google.cloud import firestore

        self._firestore = firestore
        self._client = firestore.Client(
            project=settings.project_id,
            database=settings.firestore_database,
        )
        self._idem_col = settings.idempotency_collection
        self._hitl_col = settings.hitl_collection
        self._vendor_col = settings.vendor_invoice_index_collection

    def acquire_lock(self, record: IdempotencyRecord) -> tuple[bool, IdempotencyRecord]:
        doc_ref = self._client.collection(self._idem_col).document(record.doc_hash)
        transaction = self._client.transaction()

        @self._firestore.transactional
        def _txn(txn):
            snapshot = doc_ref.get(transaction=txn)
            if snapshot.exists:
                existing = IdempotencyRecord.model_validate(snapshot.to_dict())
                if existing.status in {
                    ProcessingStatus.VERIFIED,
                    ProcessingStatus.HITL_PENDING,
                    ProcessingStatus.HITL_APPROVED,
                    ProcessingStatus.REJECTED,
                    ProcessingStatus.PROCESSING,
                }:
                    return False, existing
                # Allow retry if previous attempt FAILED
                updated = existing.model_copy(
                    update={
                        "status": ProcessingStatus.PROCESSING,
                        "attempt_count": existing.attempt_count + 1,
                        "updated_at": utc_now(),
                        "trace_id": record.trace_id,
                    }
                )
                txn.set(doc_ref, updated.model_dump(mode="json"))
                return True, updated

            txn.create(doc_ref, record.model_dump(mode="json"))
            return True, record

        return _txn(transaction)

    def update_status(
        self,
        doc_hash: str,
        status: ProcessingStatus,
        *,
        error_message: Optional[str] = None,
        processor_version: Optional[str] = None,
    ) -> None:
        patch: Dict[str, Any] = {
            "status": status.value,
            "updated_at": utc_now().isoformat(),
        }
        if error_message is not None:
            patch["error_message"] = error_message
        if processor_version is not None:
            patch["processor_version"] = processor_version
        self._client.collection(self._idem_col).document(doc_hash).set(patch, merge=True)

    def get_record(self, doc_hash: str) -> Optional[IdempotencyRecord]:
        snap = self._client.collection(self._idem_col).document(doc_hash).get()
        if not snap.exists:
            return None
        return IdempotencyRecord.model_validate(snap.to_dict())

    def is_vendor_invoice_duplicate(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> bool:
        key = _safe_vendor_key(supplier_key, invoice_id)
        snap = self._client.collection(self._vendor_col).document(key).get()
        if not snap.exists:
            return False
        data = snap.to_dict() or {}
        return data.get("doc_hash") != doc_hash

    def register_vendor_invoice(
        self, supplier_key: str, invoice_id: str, doc_hash: str
    ) -> None:
        key = _safe_vendor_key(supplier_key, invoice_id)
        self._client.collection(self._vendor_col).document(key).set(
            {
                "supplier_key": supplier_key,
                "invoice_id": invoice_id,
                "doc_hash": doc_hash,
                "registered_at": utc_now().isoformat(),
            },
            merge=True,
        )

    def upsert_review(self, item: HITLReviewItem) -> None:
        self._client.collection(self._hitl_col).document(item.review_id).set(
            item.model_dump(mode="json")
        )

    def get_review(self, review_id: str) -> Optional[HITLReviewItem]:
        snap = self._client.collection(self._hitl_col).document(review_id).get()
        if not snap.exists:
            return None
        return HITLReviewItem.model_validate(snap.to_dict())

    def list_reviews(
        self, status: Optional[ProcessingStatus] = None, limit: int = 100
    ) -> List[HITLReviewItem]:
        query = self._client.collection(self._hitl_col)
        if status is not None:
            query = query.where("status", "==", status.value)
        docs = query.order_by("created_at", direction="DESCENDING").limit(limit).stream()
        return [HITLReviewItem.model_validate(d.to_dict()) for d in docs]


class GCPDocumentAIAdapter:
    """Document AI adapter supporting both sync (online) and async (batch) processing."""

    def __init__(self, settings: Settings, storage: GCPStorageAdapter) -> None:
        from google.api_core.client_options import ClientOptions
        from google.cloud import documentai_v1 as documentai

        self._docai = documentai
        self._settings = settings
        self._storage = storage
        opts = ClientOptions(
            api_endpoint=f"{settings.docai_location}-documentai.googleapis.com"
        )
        self._client = documentai.DocumentProcessorServiceClient(client_options=opts)

    def _processor_name(self, processor_version_id: Optional[str]) -> tuple[str, str]:
        version = processor_version_id or self._settings.docai_processor_version_id
        if version:
            name = self._client.processor_version_path(
                self._settings.project_id,
                self._settings.docai_location,
                self._settings.docai_processor_id,
                version,
            )
            return name, version
        name = self._client.processor_path(
            self._settings.project_id,
            self._settings.docai_location,
            self._settings.docai_processor_id,
        )
        return name, "default"

    def process_sync(
        self,
        content: bytes,
        mime_type: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        name, version = self._processor_name(processor_version_id)
        request = self._docai.ProcessRequest(
            name=name,
            raw_document=self._docai.RawDocument(content=content, mime_type=mime_type),
        )
        result = self._client.process_document(request=request)
        doc_dict = json.loads(self._docai.Document.to_json(result.document))
        return doc_dict, version

    def process_batch(
        self,
        gcs_input_uri: str,
        mime_type: str,
        staging_bucket: str,
        staging_prefix: str,
        processor_version_id: Optional[str] = None,
    ) -> tuple[Dict[str, Any], str]:
        name, version = self._processor_name(processor_version_id)
        output_uri = f"gs://{staging_bucket}/{staging_prefix.rstrip('/')}/"

        input_config = self._docai.BatchDocumentsInputConfig(
            gcs_documents=self._docai.GcsDocuments(
                documents=[
                    self._docai.GcsDocument(gcs_uri=gcs_input_uri, mime_type=mime_type)
                ]
            )
        )
        output_config = self._docai.DocumentOutputConfig(
            gcs_output_config=self._docai.DocumentOutputConfig.GcsOutputConfig(
                gcs_uri=output_uri
            )
        )
        request = self._docai.BatchProcessRequest(
            name=name,
            input_documents=input_config,
            document_output_config=output_config,
        )
        operation = self._client.batch_process_documents(request=request)
        operation.result(timeout=self._settings.docai_batch_timeout_seconds)

        # Merge output JSON shards produced by Document AI batch processing
        shard_names = sorted(
            b
            for b in self._storage.list_blobs(staging_bucket, staging_prefix)
            if b.endswith(".json")
        )
        if not shard_names:
            raise RuntimeError(
                f"Document AI batch completed but produced no JSON shards under {output_uri}"
            )

        merged: Dict[str, Any] = {"text": "", "entities": [], "pages": []}
        for shard in shard_names:
            payload = json.loads(self._storage.download_bytes(staging_bucket, shard))
            if not merged["text"] and payload.get("text"):
                merged["text"] = payload["text"]
            merged["entities"].extend(payload.get("entities", []))
            merged["pages"].extend(payload.get("pages", []))
        return merged, version


class GCPBigQueryAdapter:
    """BigQuery streaming adapter with deterministic insertId deduplication."""

    def __init__(self, settings: Settings) -> None:
        from google.cloud import bigquery

        self._client = bigquery.Client(project=settings.project_id)
        self._settings = settings

    def _table_id(self, table_name: str) -> str:
        return f"{self._settings.project_id}.{self._settings.bq_dataset}.{table_name}"

    def _insert_row(self, table_name: str, row: Dict[str, Any], row_id: str) -> None:
        errors = self._client.insert_rows_json(
            self._table_id(table_name), [row], row_ids=[row_id]
        )
        if errors:
            raise RuntimeError(f"BigQuery insert_rows_json failed for {table_name}: {errors}")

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
        row = {
            "document_id": document_id,
            "doc_hash": doc_hash,
            "gcs_uri": gcs_uri,
            "source_channel": source_channel,
            "invoice_id": invoice.invoice_id,
            "invoice_date": invoice.invoice_date.isoformat() if invoice.invoice_date else None,
            "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
            "supplier_name": invoice.supplier_name,
            "supplier_tax_id": invoice.supplier_tax_id,
            "receiver_name": invoice.receiver_name,
            "currency": invoice.currency,
            "subtotal": float(invoice.subtotal) if invoice.subtotal is not None else None,
            "tax_amount": float(invoice.tax_amount) if invoice.tax_amount is not None else None,
            "total_amount": float(invoice.total_amount) if invoice.total_amount is not None else None,
            "purchase_order": invoice.purchase_order,
            "average_confidence": invoice.average_confidence,
            "processor_version": processor_version,
            "line_items": [
                {
                    "description": li.description,
                    "quantity": float(li.quantity) if li.quantity is not None else None,
                    "unit_price": float(li.unit_price) if li.unit_price is not None else None,
                    "amount": float(li.amount) if li.amount is not None else None,
                    "product_code": li.product_code,
                    "confidence": li.confidence,
                }
                for li in invoice.line_items
            ],
            "trace_id": trace_id,
            "processed_at": utc_now().isoformat(),
        }
        self._insert_row(self._settings.bq_verified_table, row, row_id=doc_hash)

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
        row_id = f"{doc_hash}:{status.value}:{uuid.uuid4().hex[:8]}"
        row = {
            "audit_id": row_id,
            "document_id": document_id,
            "doc_hash": doc_hash,
            "gcs_uri": gcs_uri,
            "status": status.value,
            "execution_mode": execution_mode,
            "page_count": page_count,
            "average_confidence": average_confidence,
            "failure_reasons": failure_reasons,
            "latency_ms": latency_ms,
            "estimated_cost_usd": estimated_cost_usd,
            "trace_id": trace_id,
            "recorded_at": utc_now().isoformat(),
        }
        self._insert_row(self._settings.bq_audit_table, row, row_id=row_id)

    def insert_retraining_export(self, record: RetrainingSampleRecord) -> None:
        row = {
            "sample_id": record.sample_id,
            "document_id": record.document_id,
            "doc_hash": record.doc_hash,
            "source_gcs_uri": record.source_gcs_uri,
            "labeled_json_gcs_uri": record.labeled_json_gcs_uri,
            "reviewer_id": record.reviewer_id,
            "corrected_fields": record.corrected_fields,
            "created_at": record.created_at.isoformat(),
        }
        self._insert_row(self._settings.bq_retraining_table, row, row_id=record.sample_id)


class GCPPubSubAdapter:
    """Pub/Sub publisher for downstream verified events, HITL notifications, and DLQ."""

    def __init__(self, settings: Settings) -> None:
        from google.cloud import pubsub_v1

        self._publisher = pubsub_v1.PublisherClient()
        self._settings = settings

    def _publish(self, topic_id: str, data: Dict[str, Any], **attrs: str) -> str:
        topic_path = self._publisher.topic_path(self._settings.project_id, topic_id)
        payload = json.dumps(data, default=str).encode("utf-8")
        future = self._publisher.publish(topic_path, payload, **attrs)
        return future.result(timeout=30)

    def publish_verified_invoice(self, event: VerifiedInvoiceEvent) -> str:
        return self._publish(
            self._settings.verified_invoice_topic,
            event.model_dump(mode="json"),
            event_type=event.event_type,
            document_id=event.document_id,
            doc_hash=event.doc_hash,
        )

    def publish_hitl_event(self, payload: Dict[str, Any], document_id: str) -> str:
        return self._publish(
            self._settings.hitl_events_topic,
            payload,
            event_type="hitl_review_queued",
            document_id=document_id,
        )

    def publish_dlq(self, payload: Dict[str, Any], reason: str) -> str:
        clean_reason = re.sub(r"[^a-zA-Z0-9_.:-]", "_", reason)[:128]
        return self._publish(
            self._settings.ingestion_dlq_topic,
            payload,
            dlq_reason=clean_reason,
        )


def build_gcp_adapters(settings: Settings) -> AdapterBundle:
    """Construct production GCP adapter bundle using Workload Identity."""
    storage = GCPStorageAdapter()
    firestore = GCPFirestoreAdapter(settings)
    docai = GCPDocumentAIAdapter(settings, storage)
    bigquery = GCPBigQueryAdapter(settings)
    pubsub = GCPPubSubAdapter(settings)
    return AdapterBundle(
        storage=storage,
        idempotency=firestore,
        docai=docai,
        bigquery=bigquery,
        pubsub=pubsub,
        hitl_store=firestore,
    )
