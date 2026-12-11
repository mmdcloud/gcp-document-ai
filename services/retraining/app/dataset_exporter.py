"""Export HITL-corrected invoices to Document AI ground-truth JSON & BigQuery."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List

from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings
from shared.models import ExtractedInvoice, HITLReviewItem, RetrainingSampleRecord, utc_now

_COMPARABLE_FIELDS = (
    "invoice_id",
    "invoice_date",
    "due_date",
    "supplier_name",
    "supplier_tax_id",
    "receiver_name",
    "currency",
    "subtotal",
    "tax_amount",
    "total_amount",
    "purchase_order",
    "payment_terms",
)


def compute_corrected_fields(
    original: ExtractedInvoice, corrected: ExtractedInvoice
) -> List[str]:
    """Identify which fields were modified by the human reviewer."""
    changed: List[str] = []
    for fname in _COMPARABLE_FIELDS:
        if getattr(original, fname) != getattr(corrected, fname):
            changed.append(fname)
    if original.line_items != corrected.line_items:
        changed.append("line_items")
    return changed


def build_docai_labeled_document(
    review: HITLReviewItem,
    corrected: ExtractedInvoice,
    reviewer_id: str,
) -> Dict[str, Any]:
    """Build a Document AI-compatible labeled Document JSON for custom/invoice retraining."""
    entities: List[Dict[str, Any]] = []

    field_to_docai_type = {
        "invoice_id": "invoice_id",
        "invoice_date": "invoice_date",
        "due_date": "due_date",
        "supplier_name": "supplier_name",
        "supplier_tax_id": "supplier_tax_id",
        "receiver_name": "receiver_name",
        "currency": "currency",
        "subtotal": "net_amount",
        "tax_amount": "total_tax_amount",
        "total_amount": "total_amount",
        "purchase_order": "purchase_order",
        "payment_terms": "payment_terms",
    }

    for model_field, docai_type in field_to_docai_type.items():
        value = getattr(corrected, model_field)
        if value is None:
            continue
        text_val = value.isoformat() if hasattr(value, "isoformat") else str(value)
        entities.append(
            {
                "type": docai_type,
                "mentionText": text_val,
                "normalizedValue": {"text": text_val},
                "confidence": 1.0,
                "provenance": {
                    "type": "HUMAN_VERIFIED",
                    "reviewer_id": reviewer_id,
                },
            }
        )

    for li in corrected.line_items:
        props: List[Dict[str, Any]] = []
        if li.description is not None:
            props.append({"type": "line_item/description", "mentionText": li.description, "confidence": 1.0})
        if li.quantity is not None:
            props.append({"type": "line_item/quantity", "mentionText": str(li.quantity), "confidence": 1.0})
        if li.unit_price is not None:
            props.append({"type": "line_item/unit_price", "mentionText": str(li.unit_price), "confidence": 1.0})
        if li.amount is not None:
            props.append({"type": "line_item/amount", "mentionText": str(li.amount), "confidence": 1.0})
        if li.product_code is not None:
            props.append({"type": "line_item/product_code", "mentionText": li.product_code, "confidence": 1.0})
        entities.append(
            {
                "type": "line_item",
                "mentionText": li.description or "",
                "confidence": 1.0,
                "properties": props,
            }
        )

    return {
        "uri": review.gcs_uri,
        "mimeType": review.mime_type,
        "entities": entities,
        "metadata": {
            "document_id": review.document_id,
            "doc_hash": review.doc_hash,
            "review_id": review.review_id,
            "reviewer_id": reviewer_id,
            "exported_at": utc_now().isoformat(),
        },
    }


def export_corrected_sample(
    review: HITLReviewItem,
    corrected: ExtractedInvoice,
    reviewer_id: str,
    settings: Settings,
    adapters: AdapterBundle,
) -> RetrainingSampleRecord:
    """Persist labeled ground-truth JSON to retraining GCS bucket and BigQuery."""
    sample_id = f"ret-{review.doc_hash[:16]}-{uuid.uuid4().hex[:6]}"
    corrected_fields = compute_corrected_fields(review.extracted_invoice, corrected)

    labeled_doc = build_docai_labeled_document(review, corrected, reviewer_id)
    labeled_blob = f"labeled_documents/{review.doc_hash}.json"
    labeled_uri = adapters.storage.upload_bytes(
        settings.retraining_bucket,
        labeled_blob,
        json.dumps(labeled_doc, indent=2, default=str).encode("utf-8"),
        content_type="application/json",
        metadata={
            "doc_hash": review.doc_hash,
            "reviewer_id": reviewer_id,
            "source_uri": review.gcs_uri,
        },
    )

    record = RetrainingSampleRecord(
        sample_id=sample_id,
        document_id=review.document_id,
        doc_hash=review.doc_hash,
        source_gcs_uri=review.gcs_uri,
        labeled_json_gcs_uri=labeled_uri,
        reviewer_id=reviewer_id,
        corrected_fields=corrected_fields,
    )

    manifest_blob = f"manifests/{review.doc_hash}.json"
    adapters.storage.upload_bytes(
        settings.retraining_bucket,
        manifest_blob,
        record.model_dump_json(indent=2).encode("utf-8"),
        content_type="application/json",
    )
    adapters.bigquery.insert_retraining_export(record)
    return record
