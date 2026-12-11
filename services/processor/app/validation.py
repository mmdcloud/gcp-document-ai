"""Confidence gating, arithmetic checks, tax/currency schema validation, and fraud checks."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable, List, Optional

from shared.config import Settings
from shared.models import ExtractedInvoice, ValidationIssue, ValidationResult, ValidationSeverity

# Tax ID formats across major jurisdictions
_GSTIN_PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1}$")
_US_EIN_PATTERN = re.compile(r"^\d{2}-\d{7}$")
_EU_UK_VAT_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{8,12}$")
_AU_ABN_PATTERN = re.compile(r"^\d{2}\s?\d{3}\s?\d{3}\s?\d{3}$")

_REQUIRED_FIELDS = ("invoice_id", "invoice_date", "supplier_name", "total_amount", "currency")


def is_valid_tax_id(tax_id: str) -> bool:
    """Validate GSTIN, US EIN, EU/UK VAT, or AU ABN format."""
    cleaned = tax_id.strip().upper()
    if not cleaned or cleaned in {"N/A", "NA", "NONE", "UNKNOWN", "000000000"}:
        return False
    return bool(
        _GSTIN_PATTERN.match(cleaned)
        or _US_EIN_PATTERN.match(cleaned)
        or _EU_UK_VAT_PATTERN.match(cleaned)
        or _AU_ABN_PATTERN.match(cleaned)
    )


def validate_invoice(
    invoice: ExtractedInvoice,
    settings: Settings,
    *,
    is_duplicate_vendor_invoice: Optional[Callable[[str, str], bool]] = None,
    today: Optional[date] = None,
    skip_confidence_checks: bool = False,
) -> ValidationResult:
    """Evaluate Document AI confidence scores and AP business/fraud validation rules."""
    issues: List[ValidationIssue] = []
    confidence_passed = True
    rules_passed = True
    current_date = today or date.today()

    # 1. Confidence gating (skipped only when validating human-corrected HITL submissions)
    if not skip_confidence_checks:
        if invoice.average_confidence < settings.min_global_confidence:
            confidence_passed = False
            issues.append(
                ValidationIssue(
                    code="LOW_GLOBAL_CONFIDENCE",
                    field="average_confidence",
                    message=(
                        f"Average confidence {invoice.average_confidence:.2f} is below "
                        f"threshold {settings.min_global_confidence:.2f}"
                    ),
                    actual_value=f"{invoice.average_confidence:.4f}",
                    expected_value=f">={settings.min_global_confidence:.2f}",
                )
            )

        # Map canonical field names to Document AI entity names for confidence lookup
        conf_aliases = {
            "invoice_id": ("invoice_id",),
            "invoice_date": ("invoice_date",),
            "supplier_name": ("supplier_name",),
            "total_amount": ("total_amount",),
            "currency": ("currency",),
            "subtotal": ("net_amount", "subtotal"),
            "tax_amount": ("total_tax_amount", "tax_amount"),
            "supplier_tax_id": ("supplier_tax_id",),
        }

        for canonical_field, aliases in conf_aliases.items():
            val = getattr(invoice, canonical_field)
            if val is None and canonical_field not in _REQUIRED_FIELDS:
                continue

            threshold = None
            matched_conf = None
            for alias in aliases:
                if alias in settings.min_field_confidence:
                    threshold = settings.min_field_confidence[alias]
                if alias in invoice.field_confidences:
                    matched_conf = invoice.field_confidences[alias]
                    break

            if threshold is not None and matched_conf is not None and matched_conf < threshold:
                confidence_passed = False
                issues.append(
                    ValidationIssue(
                        code="LOW_FIELD_CONFIDENCE",
                        field=canonical_field,
                        message=(
                            f"Field '{canonical_field}' confidence {matched_conf:.2f} "
                            f"is below {threshold:.2f}"
                        ),
                        actual_value=f"{matched_conf:.4f}",
                        expected_value=f">={threshold:.2f}",
                    )
                )

        for idx, item in enumerate(invoice.line_items):
            if item.confidence < settings.min_line_item_confidence:
                confidence_passed = False
                issues.append(
                    ValidationIssue(
                        code="LOW_LINE_ITEM_CONFIDENCE",
                        field=f"line_items[{idx}]",
                        message=(
                            f"Line item {idx + 1} confidence {item.confidence:.2f} "
                            f"is below {settings.min_line_item_confidence:.2f}"
                        ),
                        actual_value=f"{item.confidence:.4f}",
                        expected_value=f">={settings.min_line_item_confidence:.2f}",
                    )
                )

    # 2. Required field completeness
    for req_field in _REQUIRED_FIELDS:
        if getattr(invoice, req_field) in (None, ""):
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="MISSING_REQUIRED_FIELD",
                    field=req_field,
                    message=f"Required invoice field '{req_field}' is missing",
                )
            )

    # 3. Currency validation
    if invoice.currency and invoice.currency.upper() not in settings.allowed_currencies:
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="INVALID_CURRENCY",
                field="currency",
                message=f"Currency '{invoice.currency}' is not an allowed ISO currency code",
                actual_value=invoice.currency,
                expected_value=",".join(settings.allowed_currencies),
            )
        )

    # 4. Tax ID / GSTIN / VAT / EIN format check
    if invoice.supplier_tax_id and not is_valid_tax_id(invoice.supplier_tax_id):
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="INVALID_TAX_ID",
                field="supplier_tax_id",
                message=(
                    f"Supplier tax ID '{invoice.supplier_tax_id}' failed GSTIN/EIN/VAT/ABN format validation"
                ),
                actual_value=invoice.supplier_tax_id,
            )
        )

    # 5. Date sanity checks (non-future, not excessively stale, due_date >= invoice_date)
    if invoice.invoice_date is not None:
        if invoice.invoice_date > current_date:
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="FUTURE_INVOICE_DATE",
                    field="invoice_date",
                    message=(
                        f"Invoice date {invoice.invoice_date.isoformat()} is in the future "
                        f"(today={current_date.isoformat()})"
                    ),
                    actual_value=invoice.invoice_date.isoformat(),
                    expected_value=f"<={current_date.isoformat()}",
                )
            )
        min_date = current_date - timedelta(days=settings.max_invoice_age_days)
        if invoice.invoice_date < min_date:
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="STALE_INVOICE_DATE",
                    field="invoice_date",
                    message=(
                        f"Invoice date {invoice.invoice_date.isoformat()} exceeds max age "
                        f"({settings.max_invoice_age_days} days)"
                    ),
                    actual_value=invoice.invoice_date.isoformat(),
                    expected_value=f">={min_date.isoformat()}",
                )
            )
        if invoice.due_date is not None and invoice.due_date < invoice.invoice_date:
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="DUE_BEFORE_INVOICE_DATE",
                    field="due_date",
                    message=(
                        f"Due date {invoice.due_date.isoformat()} precedes invoice date "
                        f"{invoice.invoice_date.isoformat()}"
                    ),
                )
            )

    # 6. Arithmetic checks: positive totals & subtotal + tax == total
    tolerance = Decimal(str(settings.amount_tolerance))
    if invoice.total_amount is not None and invoice.total_amount <= Decimal("0"):
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="NON_POSITIVE_TOTAL",
                field="total_amount",
                message=f"Total amount must be > 0, got {invoice.total_amount}",
                actual_value=str(invoice.total_amount),
            )
        )

    if invoice.subtotal is not None and invoice.subtotal < Decimal("0"):
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="NEGATIVE_SUBTOTAL",
                field="subtotal",
                message=f"Subtotal cannot be negative, got {invoice.subtotal}",
            )
        )

    if invoice.tax_amount is not None and invoice.tax_amount < Decimal("0"):
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="NEGATIVE_TAX",
                field="tax_amount",
                message=f"Tax amount cannot be negative, got {invoice.tax_amount}",
            )
        )

    if invoice.subtotal is not None and invoice.total_amount is not None:
        tax = invoice.tax_amount if invoice.tax_amount is not None else Decimal("0.00")
        expected_total = invoice.subtotal + tax
        diff = abs(expected_total - invoice.total_amount)
        if diff > tolerance:
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="TOTAL_ARITHMETIC_MISMATCH",
                    field="total_amount",
                    message=(
                        f"subtotal ({invoice.subtotal}) + tax ({tax}) = {expected_total} "
                        f"does not equal total_amount ({invoice.total_amount})"
                    ),
                    actual_value=str(invoice.total_amount),
                    expected_value=str(expected_total),
                )
            )

    # Line-item sum consistency check (warning/error if line items have amounts)
    line_amounts = [li.amount for li in invoice.line_items if li.amount is not None]
    if line_amounts:
        line_sum = sum(line_amounts, Decimal("0.00"))
        target = invoice.subtotal if invoice.subtotal is not None else invoice.total_amount
        if target is not None and abs(line_sum - target) > tolerance:
            rules_passed = False
            issues.append(
                ValidationIssue(
                    code="LINE_ITEM_SUM_MISMATCH",
                    field="line_items",
                    message=(
                        f"Sum of line item amounts ({line_sum}) does not match "
                        f"expected subtotal/total ({target})"
                    ),
                    actual_value=str(line_sum),
                    expected_value=str(target),
                )
            )

    # 7. Duplicate supplier + invoice_id fraud check
    if (
        is_duplicate_vendor_invoice is not None
        and invoice.supplier_name
        and invoice.invoice_id
        and is_duplicate_vendor_invoice(invoice.supplier_name, invoice.invoice_id)
    ):
        rules_passed = False
        issues.append(
            ValidationIssue(
                code="DUPLICATE_VENDOR_INVOICE",
                field="invoice_id",
                message=(
                    f"Invoice '{invoice.invoice_id}' from supplier '{invoice.supplier_name}' "
                    "was already ingested under a different file hash (possible duplicate billing)"
                ),
                severity=ValidationSeverity.ERROR,
            )
        )

    failure_reasons = [f"{issue.code}: {issue.message}" for issue in issues]
    return ValidationResult(
        passed=confidence_passed and rules_passed,
        confidence_passed=confidence_passed,
        rules_passed=rules_passed,
        issues=issues,
        failure_reasons=failure_reasons,
    )
