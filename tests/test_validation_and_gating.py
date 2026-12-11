"""Unit tests for Document AI entity normalization, confidence gating, and fraud/math rules."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from decimal import Decimal

from services.processor.app.docai_parser import parse_docai_document
from services.processor.app.validation import is_valid_tax_id, validate_invoice
from shared.adapters.memory import make_docai_entity
from shared.config import Settings


class ValidationAndGatingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(backend_mode="memory")
        self.today = date(2026, 12, 1)

    def _clean_docai_payload(self) -> dict:
        return {
            "entities": [
                make_docai_entity("invoice_id", "INV-2026-1001", 0.97),
                make_docai_entity("invoice_date", "2026-11-15", 0.96, normalized_text="2026-11-15"),
                make_docai_entity("due_date", "2026-12-15", 0.95, normalized_text="2026-12-15"),
                make_docai_entity("supplier_name", "Acme Cloud Supplies Inc.", 0.95),
                make_docai_entity("supplier_tax_id", "27AABCU9603R1ZM", 0.93),
                make_docai_entity("currency", "$", 0.98),
                make_docai_entity("net_amount", "1,000.00", 0.94),
                make_docai_entity("total_tax_amount", "180.00", 0.92),
                make_docai_entity("total_amount", "1,180.00", 0.97),
                make_docai_entity(
                    "line_item",
                    "Enterprise GPU Hours",
                    0.91,
                    properties=[
                        make_docai_entity("line_item/description", "Enterprise GPU Hours", 0.92),
                        make_docai_entity("line_item/quantity", "10", 0.91),
                        make_docai_entity("line_item/unit_price", "100.00", 0.91),
                        make_docai_entity("line_item/amount", "1000.00", 0.93),
                    ],
                ),
            ]
        }

    def test_clean_invoice_passes_all_gates(self) -> None:
        invoice = parse_docai_document(self._clean_docai_payload())
        self.assertEqual(invoice.currency, "USD")
        self.assertEqual(invoice.total_amount, Decimal("1180.00"))
        self.assertEqual(len(invoice.line_items), 1)

        result = validate_invoice(invoice, self.settings, today=self.today)
        self.assertTrue(result.passed, result.failure_reasons)
        self.assertTrue(result.confidence_passed)
        self.assertTrue(result.rules_passed)

    def test_low_confidence_routes_to_hitl(self) -> None:
        payload = self._clean_docai_payload()
        # Drop total_amount confidence below 0.90 threshold
        for ent in payload["entities"]:
            if ent["type"] == "total_amount":
                ent["confidence"] = 0.62
        invoice = parse_docai_document(payload)
        result = validate_invoice(invoice, self.settings, today=self.today)

        self.assertFalse(result.passed)
        self.assertFalse(result.confidence_passed)
        self.assertTrue(any(i.code == "LOW_FIELD_CONFIDENCE" for i in result.issues))

    def test_bad_math_fails_arithmetic_rule(self) -> None:
        payload = self._clean_docai_payload()
        for ent in payload["entities"]:
            if ent["type"] == "total_amount":
                ent["mentionText"] = "1250.00"
        invoice = parse_docai_document(payload)
        result = validate_invoice(invoice, self.settings, today=self.today)

        self.assertFalse(result.passed)
        self.assertFalse(result.rules_passed)
        self.assertTrue(any(i.code == "TOTAL_ARITHMETIC_MISMATCH" for i in result.issues))

    def test_future_invoice_date_and_bad_tax_id_flagged(self) -> None:
        payload = self._clean_docai_payload()
        future_str = (self.today + timedelta(days=10)).isoformat()
        for ent in payload["entities"]:
            if ent["type"] == "invoice_date":
                ent["mentionText"] = future_str
                ent["normalizedValue"]["text"] = future_str
            if ent["type"] == "supplier_tax_id":
                ent["mentionText"] = "INVALID-999"
        invoice = parse_docai_document(payload)
        result = validate_invoice(invoice, self.settings, today=self.today)

        codes = {i.code for i in result.issues}
        self.assertIn("FUTURE_INVOICE_DATE", codes)
        self.assertIn("INVALID_TAX_ID", codes)

    def test_tax_id_formats(self) -> None:
        self.assertTrue(is_valid_tax_id("27AABCU9603R1ZM"))  # India GSTIN
        self.assertTrue(is_valid_tax_id("12-3456789"))       # US EIN
        self.assertTrue(is_valid_tax_id("DE123456789"))      # EU VAT
        self.assertFalse(is_valid_tax_id("000000000"))
        self.assertFalse(is_valid_tax_id("N/A"))

    def test_duplicate_vendor_invoice_and_pii_redaction(self) -> None:
        from shared.observability import mask_sensitive_value, redact_pii

        invoice = parse_docai_document(self._clean_docai_payload())
        result = validate_invoice(
            invoice,
            self.settings,
            today=self.today,
            is_duplicate_vendor_invoice=lambda supplier, inv_id: True,
        )
        self.assertFalse(result.passed)
        self.assertTrue(any(i.code == "DUPLICATE_VENDOR_INVOICE" for i in result.issues))

        redacted = redact_pii(
            {
                "supplier_tax_id": "27AABCU9603R1ZM",
                "note": "Contact ap-billing@acme.com for details",
            }
        )
        self.assertEqual(redacted["supplier_tax_id"], mask_sensitive_value("27AABCU9603R1ZM"))
        self.assertIn("a***@acme.com", redacted["note"])


if __name__ == "__main__":
    unittest.main()
