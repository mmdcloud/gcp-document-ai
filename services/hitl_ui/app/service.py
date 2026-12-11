"""HITL review queue service: approve/correct/reject flagged invoices and export labels."""

from __future__ import annotations

import time
import uuid
from typing import List, Optional, Tuple

from services.processor.app.validation import validate_invoice
from services.retraining.app.dataset_exporter import export_corrected_sample
from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings
from shared.models import (
    HITLDecisionRequest,
    HITLDecisionResponse,
    HITLReviewItem,
    ProcessingStatus,
    VerifiedInvoiceEvent,
    utc_now,
)
from shared.observability import StructuredLogger


class HITLValidationError(ValueError):
    """Raised when human-submitted edits still fail AP business/fraud validation rules."""

    def __init__(self, message: str, failure_reasons: List[str]) -> None:
        super().__init__(message)
        self.failure_reasons = failure_reasons


class HITLReviewService:
    """Manages HITL queue queries, human corrections, BigQuery writes, and retraining exports."""

    def __init__(self, settings: Settings, adapters: AdapterBundle) -> None:
        self.settings = settings
        self.adapters = adapters
        self.logger = StructuredLogger("hitl-review-ui", settings.project_id)

    def list_reviews(
        self, status: Optional[ProcessingStatus] = None, limit: int = 100
    ) -> List[HITLReviewItem]:
        return self.adapters.hitl_store.list_reviews(status=status, limit=limit)

    def get_review(self, review_id: str) -> Optional[HITLReviewItem]:
        return self.adapters.hitl_store.get_review(review_id)

    def fetch_document_bytes(self, review: HITLReviewItem) -> Tuple[bytes, str]:
        """Download source invoice bytes from GCS without exposing public URLs."""
        if not review.gcs_uri.startswith("gs://"):
            raise ValueError(f"Invalid GCS URI: {review.gcs_uri}")
        path = review.gcs_uri[len("gs://") :]
        bucket, blob_name = path.split("/", 1)
        data = self.adapters.storage.download_bytes(bucket, blob_name)
        return data, review.mime_type

    def submit_decision(
        self, review_id: str, decision: HITLDecisionRequest
    ) -> HITLDecisionResponse:
        start = time.perf_counter()
        review = self.adapters.hitl_store.get_review(review_id)
        if review is None:
            raise KeyError(f"Review item '{review_id}' not found")

        if review.status != ProcessingStatus.HITL_PENDING:
            raise ValueError(
                f"Review '{review_id}' already finalized with status {review.status.value}"
            )

        if decision.action == "reject":
            updated = review.model_copy(
                update={
                    "status": ProcessingStatus.REJECTED,
                    "reviewer_id": decision.reviewer_id,
                    "reviewer_notes": decision.reviewer_notes,
                    "updated_at": utc_now(),
                }
            )
            self.adapters.hitl_store.upsert_review(updated)
            self.adapters.idempotency.update_status(
                review.doc_hash, ProcessingStatus.REJECTED
            )
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self.adapters.bigquery.insert_audit_log(
                document_id=review.document_id,
                doc_hash=review.doc_hash,
                gcs_uri=review.gcs_uri,
                status=ProcessingStatus.REJECTED,
                execution_mode=review.execution_mode.value,
                page_count=review.page_count,
                average_confidence=review.extracted_invoice.average_confidence,
                failure_reasons=review.validation_result.failure_reasons,
                latency_ms=latency_ms,
                estimated_cost_usd=0.0,
                trace_id=review.trace_id,
            )
            self.logger.info(
                "HITL reviewer rejected invoice",
                trace_id=review.trace_id,
                document_id=review.document_id,
                doc_hash=review.doc_hash,
                extra={"review_id": review_id, "reviewer_id": decision.reviewer_id},
            )
            return HITLDecisionResponse(
                review_id=review_id,
                document_id=review.document_id,
                status=ProcessingStatus.REJECTED,
            )

        # Approve with optional corrected fields
        final_invoice = decision.corrected_invoice or review.extracted_invoice
        revalidation = validate_invoice(
            final_invoice,
            self.settings,
            is_duplicate_vendor_invoice=lambda supplier, inv_id: (
                self.adapters.idempotency.is_vendor_invoice_duplicate(
                    supplier, inv_id, review.doc_hash
                )
            ),
            skip_confidence_checks=True,
        )
        if not revalidation.rules_passed:
            raise HITLValidationError(
                "Corrected invoice still fails AP business validation rules",
                revalidation.failure_reasons,
            )

        if final_invoice.supplier_name and final_invoice.invoice_id:
            self.adapters.idempotency.register_vendor_invoice(
                final_invoice.supplier_name, final_invoice.invoice_id, review.doc_hash
            )

        processor_version = review.processor_version or "hitl-verified"
        self.adapters.bigquery.insert_verified_invoice(
            document_id=review.document_id,
            doc_hash=review.doc_hash,
            gcs_uri=review.gcs_uri,
            source_channel="hitl_corrected",
            invoice=final_invoice,
            processor_version=processor_version,
            trace_id=review.trace_id,
        )

        event = VerifiedInvoiceEvent(
            event_id=f"evt-{uuid.uuid4().hex}",
            document_id=review.document_id,
            doc_hash=review.doc_hash,
            gcs_uri=review.gcs_uri,
            source_channel="hitl_corrected",
            invoice=final_invoice,
            processor_version=processor_version,
            trace_id=review.trace_id,
        )
        self.adapters.pubsub.publish_verified_invoice(event)

        # Export ground-truth label for periodic Document AI retraining
        export_record = export_corrected_sample(
            review=review,
            corrected=final_invoice,
            reviewer_id=decision.reviewer_id,
            settings=self.settings,
            adapters=self.adapters,
        )

        updated = review.model_copy(
            update={
                "status": ProcessingStatus.HITL_APPROVED,
                "reviewer_id": decision.reviewer_id,
                "reviewer_notes": decision.reviewer_notes,
                "corrected_invoice": final_invoice,
                "validation_result": revalidation,
                "updated_at": utc_now(),
            }
        )
        self.adapters.hitl_store.upsert_review(updated)
        self.adapters.idempotency.update_status(
            review.doc_hash, ProcessingStatus.HITL_APPROVED
        )

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        self.adapters.bigquery.insert_audit_log(
            document_id=review.document_id,
            doc_hash=review.doc_hash,
            gcs_uri=review.gcs_uri,
            status=ProcessingStatus.HITL_APPROVED,
            execution_mode=review.execution_mode.value,
            page_count=review.page_count,
            average_confidence=final_invoice.average_confidence,
            failure_reasons=[],
            latency_ms=latency_ms,
            estimated_cost_usd=0.0,
            trace_id=review.trace_id,
        )
        self.logger.info(
            "HITL reviewer approved invoice and exported retraining label",
            trace_id=review.trace_id,
            document_id=review.document_id,
            doc_hash=review.doc_hash,
            extra={
                "review_id": review_id,
                "reviewer_id": decision.reviewer_id,
                "retraining_label_uri": export_record.labeled_json_gcs_uri,
            },
        )
        return HITLDecisionResponse(
            review_id=review_id,
            document_id=review.document_id,
            status=ProcessingStatus.HITL_APPROVED,
            verified_event_id=event.event_id,
            retraining_label_uri=export_record.labeled_json_gcs_uri,
            validation_result=revalidation,
        )
