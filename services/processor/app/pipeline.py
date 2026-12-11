"""End-to-end invoice orchestration pipeline with idempotency, gating, and DLQ handling."""

from __future__ import annotations

import time
import uuid
from typing import Optional

from services.processor.app.docai_parser import parse_docai_document
from services.processor.app.validation import validate_invoice
from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings
from shared.models import (
    ExecutionMode,
    GCSNotification,
    HITLReviewItem,
    IdempotencyRecord,
    ProcessingOutcome,
    ProcessingStatus,
    VerifiedInvoiceEvent,
)
from shared.observability import StructuredLogger, extract_trace_id
from shared.pdf_utils import DocumentPrecheckError, inspect_document


class InvoiceProcessorPipeline:
    """Coordinates ingestion validation, idempotency, Document AI, gating, and routing."""

    def __init__(self, settings: Settings, adapters: AdapterBundle) -> None:
        self.settings = settings
        self.adapters = adapters
        self.logger = StructuredLogger("invoice-processor", settings.project_id)

    def _estimate_cost(self, page_count: int) -> float:
        return round((page_count / 1000.0) * self.settings.docai_cost_per_1k_pages_usd, 6)

    def process_gcs_notification(self, notification: GCSNotification) -> ProcessingOutcome:
        """Process a single GCS object notification through the full AP pipeline."""
        start = time.perf_counter()
        trace_id = extract_trace_id(notification.trace_id, self.settings.project_id)
        gcs_uri = f"gs://{notification.bucket}/{notification.name}"
        document_id = f"{notification.bucket}/{notification.name}"
        if notification.generation:
            document_id = f"{document_id}#{notification.generation}"

        self.logger.info(
            "Received invoice ingestion event",
            trace_id=trace_id,
            document_id=document_id,
            extra={"gcs_uri": gcs_uri},
        )

        # 1. Download bytes from raw GCS bucket
        content = self.adapters.storage.download_bytes(notification.bucket, notification.name)

        # 2. Cost-control & poison-pill pre-checks BEFORE Document AI
        try:
            inspection = inspect_document(
                content,
                filename=notification.name,
                declared_mime=notification.content_type or "",
                max_file_size_bytes=self.settings.max_file_size_bytes,
                max_page_limit=self.settings.max_page_limit,
                allowed_mime_types=self.settings.allowed_mime_types,
            )
        except DocumentPrecheckError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            doc_hash = "precheck-failed"
            self.logger.error(
                f"Document rejected by ingestion precheck: {exc.message}",
                trace_id=trace_id,
                document_id=document_id,
                extra={"error_code": exc.code, "gcs_uri": gcs_uri},
            )
            self.adapters.pubsub.publish_dlq(
                {
                    "document_id": document_id,
                    "gcs_uri": gcs_uri,
                    "error_code": exc.code,
                    "message": exc.message,
                    "trace_id": trace_id,
                },
                reason=exc.code,
            )
            self.adapters.bigquery.insert_audit_log(
                document_id=document_id,
                doc_hash=doc_hash,
                gcs_uri=gcs_uri,
                status=ProcessingStatus.FAILED,
                execution_mode=None,
                page_count=0,
                average_confidence=None,
                failure_reasons=[f"{exc.code}: {exc.message}"],
                latency_ms=latency_ms,
                estimated_cost_usd=0.0,
                trace_id=trace_id,
            )
            self.logger.emit_metric(
                "dlq_routed_count",
                1.0,
                trace_id=trace_id,
                document_id=document_id,
                labels={"reason": exc.code},
            )
            return ProcessingOutcome(
                document_id=document_id,
                doc_hash=doc_hash,
                status=ProcessingStatus.FAILED,
                latency_ms=latency_ms,
                message=f"Rejected at precheck ({exc.code}): {exc.message}",
            )

        doc_hash = inspection.doc_hash

        # 3. Acquire Firestore idempotency lock keyed by SHA-256 doc_hash
        lock_record = IdempotencyRecord(
            doc_hash=doc_hash,
            document_id=document_id,
            gcs_uri=gcs_uri,
            status=ProcessingStatus.PROCESSING,
            page_count=inspection.page_count,
            trace_id=trace_id,
        )
        acquired, existing = self.adapters.idempotency.acquire_lock(lock_record)
        if not acquired:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self.logger.info(
                "Duplicate document skipped via idempotency lock",
                trace_id=trace_id,
                document_id=document_id,
                doc_hash=doc_hash,
                extra={"existing_status": existing.status.value},
            )
            return ProcessingOutcome(
                document_id=document_id,
                doc_hash=doc_hash,
                status=ProcessingStatus.SKIPPED_DUPLICATE,
                page_count=inspection.page_count,
                latency_ms=latency_ms,
                message=f"Already processed with status {existing.status.value}",
            )

        # 4. Route single-page -> sync Document AI; multi-page -> async batch Document AI
        execution_mode = (
            ExecutionMode.SYNC
            if inspection.page_count <= self.settings.docai_sync_max_pages
            else ExecutionMode.BATCH
        )
        estimated_cost = self._estimate_cost(inspection.page_count)

        try:
            if execution_mode == ExecutionMode.SYNC:
                doc_json, processor_version = self.adapters.docai.process_sync(
                    content,
                    inspection.mime_type,
                    processor_version_id=self.settings.docai_processor_version_id or None,
                )
            else:
                staging_prefix = f"batch-output/{doc_hash}/{uuid.uuid4().hex[:8]}"
                doc_json, processor_version = self.adapters.docai.process_batch(
                    gcs_input_uri=gcs_uri,
                    mime_type=inspection.mime_type,
                    staging_bucket=self.settings.batch_staging_bucket,
                    staging_prefix=staging_prefix,
                    processor_version_id=self.settings.docai_processor_version_id or None,
                )
        except Exception as exc:
            self.adapters.idempotency.update_status(
                doc_hash,
                ProcessingStatus.FAILED,
                error_message=str(exc),
            )
            self.logger.error(
                f"Document AI processing error: {exc}",
                trace_id=trace_id,
                document_id=document_id,
                doc_hash=doc_hash,
                extra={"execution_mode": execution_mode.value},
            )
            self.logger.emit_metric(
                "docai_error_count",
                1.0,
                trace_id=trace_id,
                document_id=document_id,
                labels={"execution_mode": execution_mode.value},
            )
            raise

        # 5. Normalize Document AI entities & evaluate confidence + business rules
        extracted = parse_docai_document(doc_json)
        validation = validate_invoice(
            extracted,
            self.settings,
            is_duplicate_vendor_invoice=lambda supplier, inv_id: (
                self.adapters.idempotency.is_vendor_invoice_duplicate(
                    supplier, inv_id, doc_hash
                )
            ),
        )

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        self.logger.emit_metric(
            "invoice_processing_latency_ms",
            latency_ms,
            trace_id=trace_id,
            document_id=document_id,
            labels={"execution_mode": execution_mode.value},
        )
        self.logger.emit_metric(
            "invoice_average_confidence",
            extracted.average_confidence,
            trace_id=trace_id,
            document_id=document_id,
        )
        self.logger.emit_metric(
            "docai_estimated_cost_usd",
            estimated_cost,
            trace_id=trace_id,
            document_id=document_id,
            labels={"execution_mode": execution_mode.value},
        )

        # 6A. Happy Path -> BigQuery + verified_invoice Pub/Sub event
        if validation.passed:
            if extracted.supplier_name and extracted.invoice_id:
                self.adapters.idempotency.register_vendor_invoice(
                    extracted.supplier_name, extracted.invoice_id, doc_hash
                )

            self.adapters.bigquery.insert_verified_invoice(
                document_id=document_id,
                doc_hash=doc_hash,
                gcs_uri=gcs_uri,
                source_channel="automated",
                invoice=extracted,
                processor_version=processor_version,
                trace_id=trace_id,
            )

            event = VerifiedInvoiceEvent(
                event_id=f"evt-{uuid.uuid4().hex}",
                document_id=document_id,
                doc_hash=doc_hash,
                gcs_uri=gcs_uri,
                source_channel="automated",
                invoice=extracted,
                processor_version=processor_version,
                trace_id=trace_id,
            )
            self.adapters.pubsub.publish_verified_invoice(event)

            self.adapters.idempotency.update_status(
                doc_hash,
                ProcessingStatus.VERIFIED,
                processor_version=processor_version,
            )
            self.adapters.bigquery.insert_audit_log(
                document_id=document_id,
                doc_hash=doc_hash,
                gcs_uri=gcs_uri,
                status=ProcessingStatus.VERIFIED,
                execution_mode=execution_mode.value,
                page_count=inspection.page_count,
                average_confidence=extracted.average_confidence,
                failure_reasons=[],
                latency_ms=latency_ms,
                estimated_cost_usd=estimated_cost,
                trace_id=trace_id,
            )
            self.logger.info(
                "Invoice verified automatically and published to ERP topic",
                trace_id=trace_id,
                document_id=document_id,
                doc_hash=doc_hash,
                extra={
                    "execution_mode": execution_mode.value,
                    "average_confidence": extracted.average_confidence,
                    "latency_ms": latency_ms,
                },
            )
            return ProcessingOutcome(
                document_id=document_id,
                doc_hash=doc_hash,
                status=ProcessingStatus.VERIFIED,
                execution_mode=execution_mode,
                page_count=inspection.page_count,
                estimated_cost_usd=estimated_cost,
                verified_event_id=event.event_id,
                latency_ms=latency_ms,
                message="Invoice verified and routed to BigQuery & downstream ERP topic",
            )

        # 6B. Gating Failure -> Route to HITL review queue without blocking healthy traffic
        review_id = f"rev-{doc_hash[:16]}"
        review_item = HITLReviewItem(
            review_id=review_id,
            document_id=document_id,
            doc_hash=doc_hash,
            gcs_uri=gcs_uri,
            mime_type=inspection.mime_type,
            page_count=inspection.page_count,
            status=ProcessingStatus.HITL_PENDING,
            extracted_invoice=extracted,
            validation_result=validation,
            processor_version=processor_version,
            execution_mode=execution_mode,
            trace_id=trace_id,
        )
        self.adapters.hitl_store.upsert_review(review_item)
        self.adapters.pubsub.publish_hitl_event(
            {
                "review_id": review_id,
                "gcs_uri": gcs_uri,
                "failure_reasons": validation.failure_reasons,
                "average_confidence": extracted.average_confidence,
                "trace_id": trace_id,
            },
            document_id=document_id,
        )
        self.adapters.idempotency.update_status(
            doc_hash,
            ProcessingStatus.HITL_PENDING,
            processor_version=processor_version,
        )
        self.adapters.bigquery.insert_audit_log(
            document_id=document_id,
            doc_hash=doc_hash,
            gcs_uri=gcs_uri,
            status=ProcessingStatus.HITL_PENDING,
            execution_mode=execution_mode.value,
            page_count=inspection.page_count,
            average_confidence=extracted.average_confidence,
            failure_reasons=validation.failure_reasons,
            latency_ms=latency_ms,
            estimated_cost_usd=estimated_cost,
            trace_id=trace_id,
        )
        self.logger.emit_metric(
            "hitl_fallback_count",
            1.0,
            trace_id=trace_id,
            document_id=document_id,
            labels={"confidence_passed": str(validation.confidence_passed).lower()},
        )
        self.logger.warning(
            "Invoice flagged by gating rules and routed to HITL queue",
            trace_id=trace_id,
            document_id=document_id,
            doc_hash=doc_hash,
            extra={
                "review_id": review_id,
                "failure_reasons": validation.failure_reasons,
            },
        )
        return ProcessingOutcome(
            document_id=document_id,
            doc_hash=doc_hash,
            status=ProcessingStatus.HITL_PENDING,
            execution_mode=execution_mode,
            page_count=inspection.page_count,
            estimated_cost_usd=estimated_cost,
            review_id=review_id,
            validation_issues=validation.issues,
            latency_ms=latency_ms,
            message="Invoice routed to HITL review queue",
        )
