"""Canonical Pydantic schemas for extraction, validation, HITL, BigQuery, and Pub/Sub events."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class ProcessingStatus(str, Enum):
    """Lifecycle states stored in the Firestore idempotency ledger."""

    PROCESSING = "PROCESSING"
    VERIFIED = "VERIFIED"
    HITL_PENDING = "HITL_PENDING"
    HITL_APPROVED = "HITL_APPROVED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    SKIPPED_DUPLICATE = "SKIPPED_DUPLICATE"


class ExecutionMode(str, Enum):
    """Document AI invocation mode."""

    SYNC = "SYNC"
    BATCH = "BATCH"


class ValidationSeverity(str, Enum):
    """Severity of a confidence or business rule check."""

    ERROR = "ERROR"
    WARNING = "WARNING"


class GCSNotification(BaseModel):
    """Parsed GCS -> Pub/Sub notification or Eventarc Storage object payload."""

    bucket: str
    name: str
    generation: Optional[str] = None
    content_type: Optional[str] = None
    size: Optional[int] = None
    md5_hash: Optional[str] = None
    time_created: Optional[str] = None
    trace_id: Optional[str] = None


class InvoiceLineItem(BaseModel):
    """Normalized invoice line item."""

    description: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit_price: Optional[Decimal] = None
    amount: Optional[Decimal] = None
    product_code: Optional[str] = None
    confidence: float = 0.0


class ExtractedInvoice(BaseModel):
    """Normalized invoice fields extracted from Document AI or corrected by HITL."""

    invoice_id: Optional[str] = None
    invoice_date: Optional[date] = None
    due_date: Optional[date] = None
    supplier_name: Optional[str] = None
    supplier_tax_id: Optional[str] = None
    supplier_address: Optional[str] = None
    receiver_name: Optional[str] = None
    currency: Optional[str] = None
    subtotal: Optional[Decimal] = None
    tax_amount: Optional[Decimal] = None
    total_amount: Optional[Decimal] = None
    purchase_order: Optional[str] = None
    payment_terms: Optional[str] = None
    line_items: List[InvoiceLineItem] = Field(default_factory=list)
    field_confidences: Dict[str, float] = Field(default_factory=dict)
    average_confidence: float = 0.0
    raw_entities: List[Dict[str, Any]] = Field(default_factory=list)


class ValidationIssue(BaseModel):
    """Individual confidence or rule validation failure."""

    code: str
    field: str
    message: str
    severity: ValidationSeverity = ValidationSeverity.ERROR
    actual_value: Optional[str] = None
    expected_value: Optional[str] = None


class ValidationResult(BaseModel):
    """Aggregate gating decision."""

    passed: bool
    confidence_passed: bool
    rules_passed: bool
    issues: List[ValidationIssue] = Field(default_factory=list)
    failure_reasons: List[str] = Field(default_factory=list)


class IdempotencyRecord(BaseModel):
    """Firestore idempotency lock/ledger record keyed by SHA-256 doc_hash."""

    doc_hash: str
    document_id: str
    gcs_uri: str
    status: ProcessingStatus
    attempt_count: int = 1
    processor_version: Optional[str] = None
    execution_mode: Optional[ExecutionMode] = None
    page_count: int = 0
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    error_message: Optional[str] = None
    trace_id: Optional[str] = None


class HITLReviewItem(BaseModel):
    """Flagged invoice waiting in the Human-in-the-Loop review queue."""

    review_id: str
    document_id: str
    doc_hash: str
    gcs_uri: str
    mime_type: str
    page_count: int
    status: ProcessingStatus = ProcessingStatus.HITL_PENDING
    extracted_invoice: ExtractedInvoice
    validation_result: ValidationResult
    processor_version: Optional[str] = None
    execution_mode: ExecutionMode = ExecutionMode.SYNC
    trace_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    reviewer_id: Optional[str] = None
    reviewer_notes: Optional[str] = None
    corrected_invoice: Optional[ExtractedInvoice] = None


class HITLDecisionRequest(BaseModel):
    """Payload submitted by a human reviewer to approve (with edits) or reject."""

    action: str = Field(..., pattern="^(approve|reject)$")
    reviewer_id: str = Field(..., min_length=1)
    reviewer_notes: Optional[str] = None
    corrected_invoice: Optional[ExtractedInvoice] = None
    override_validation_warnings: bool = False


class HITLDecisionResponse(BaseModel):
    """Result of applying a human review decision."""

    review_id: str
    document_id: str
    status: ProcessingStatus
    verified_event_id: Optional[str] = None
    retraining_label_uri: Optional[str] = None
    validation_result: Optional[ValidationResult] = None


class VerifiedInvoiceEvent(BaseModel):
    """Pub/Sub event emitted downstream for ERP / payment execution."""

    event_id: str
    event_type: str = "verified_invoice"
    document_id: str
    doc_hash: str
    gcs_uri: str
    source_channel: str  # "automated" or "hitl_corrected"
    invoice: ExtractedInvoice
    processor_version: str
    verified_at: datetime = Field(default_factory=utc_now)
    trace_id: Optional[str] = None


class ProcessingOutcome(BaseModel):
    """Structured API response from the processor pipeline."""

    document_id: str
    doc_hash: str
    status: ProcessingStatus
    execution_mode: Optional[ExecutionMode] = None
    page_count: int = 0
    estimated_cost_usd: float = 0.0
    review_id: Optional[str] = None
    verified_event_id: Optional[str] = None
    validation_issues: List[ValidationIssue] = Field(default_factory=list)
    latency_ms: float = 0.0
    message: str = ""


class RetrainingSampleRecord(BaseModel):
    """Metadata stored in BigQuery and GCS manifest for Document AI retraining."""

    sample_id: str
    document_id: str
    doc_hash: str
    source_gcs_uri: str
    labeled_json_gcs_uri: str
    reviewer_id: str
    corrected_fields: List[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
