"""End-to-end integration tests covering clean, skewed, multi-page, bad-math, duplicate, and DLQ paths."""

from __future__ import annotations

import base64
import json
import unittest

from fastapi.testclient import TestClient

from services.processor.app.main import create_app
from shared.adapters.memory import build_memory_adapters, make_docai_entity
from shared.config import Settings
from shared.models import ProcessingStatus
from shared.pdf_utils import compute_sha256
from tests.fixtures.generate_invoices import (
    generate_bad_math_invoice_pdf,
    generate_clean_invoice_pdf,
    generate_multipage_invoice_pdf,
    generate_skewed_scan_png,
)


class PipelineE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            backend_mode="memory",
            raw_bucket="ap-raw-invoices-test",
            batch_staging_bucket="ap-docai-staging-test",
            retraining_bucket="ap-hitl-retraining-test",
            max_page_limit=10,
            docai_sync_max_pages=1,
        )
        self.adapters = build_memory_adapters()
        self.app = create_app(settings=self.settings, adapters=self.adapters)
        self.client = TestClient(self.app)

    def _pubsub_push(self, bucket: str, name: str, content_type: str = "application/pdf"):
        payload = {
            "bucket": bucket,
            "name": name,
            "generation": "1",
            "contentType": content_type,
        }
        encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
        return self.client.post(
            "/pubsub/push",
            json={
                "message": {
                    "data": encoded,
                    "messageId": "msg-123",
                    "attributes": {"bucketId": bucket, "objectId": name},
                }
            },
            headers={"X-Cloud-Trace-Context": "abcdef1234567890abcdef1234567890/1;o=1"},
        )

    def test_clean_invoice_sync_happy_path_and_idempotency(self) -> None:
        pdf_bytes = generate_clean_invoice_pdf()
        doc_hash = compute_sha256(pdf_bytes)
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/acme/clean.pdf", pdf_bytes, "application/pdf"
        )
        self.adapters.docai.sync_responses_by_hash[doc_hash] = {
            "entities": [
                make_docai_entity("invoice_id", "INV-2026-1001", 0.98),
                make_docai_entity("invoice_date", "2026-11-15", 0.97, normalized_text="2026-11-15"),
                make_docai_entity("supplier_name", "Acme Cloud Supplies Inc.", 0.96),
                make_docai_entity("supplier_tax_id", "27AABCU9603R1ZM", 0.94),
                make_docai_entity("currency", "USD", 0.99),
                make_docai_entity("net_amount", "1000.00", 0.95),
                make_docai_entity("total_tax_amount", "180.00", 0.95),
                make_docai_entity("total_amount", "1180.00", 0.98),
            ]
        }

        res1 = self._pubsub_push(self.settings.raw_bucket, "vendors/acme/clean.pdf")
        self.assertEqual(res1.status_code, 200)
        body1 = res1.json()
        self.assertEqual(body1["status"], ProcessingStatus.VERIFIED.value)
        self.assertEqual(body1["execution_mode"], "SYNC")
        self.assertEqual(len(self.adapters.bigquery.verified_invoices), 1)
        self.assertEqual(len(self.adapters.pubsub.verified_events), 1)
        self.assertEqual(len(self.adapters.docai.sync_calls), 1)

        # Replay identical message / duplicate file upload -> skipped idempotently without re-calling DocAI
        res2 = self._pubsub_push(self.settings.raw_bucket, "vendors/acme/clean.pdf")
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()["status"], ProcessingStatus.SKIPPED_DUPLICATE.value)
        self.assertEqual(len(self.adapters.docai.sync_calls), 1)
        self.assertEqual(len(self.adapters.pubsub.verified_events), 1)

    def test_multipage_invoice_uses_batch_docai(self) -> None:
        pdf_bytes = generate_multipage_invoice_pdf(num_pages=3)
        gcs_uri = self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/apex/multipage.pdf", pdf_bytes, "application/pdf"
        )
        self.adapters.docai.batch_responses_by_uri[gcs_uri] = {
            "entities": [
                make_docai_entity("invoice_id", "INV-2026-3003", 0.95),
                make_docai_entity("invoice_date", "2026-11-01", 0.94, normalized_text="2026-11-01"),
                make_docai_entity("supplier_name", "Apex Industrial Corp", 0.95),
                make_docai_entity("supplier_tax_id", "12-3456789", 0.92),
                make_docai_entity("currency", "USD", 0.99),
                make_docai_entity("net_amount", "3000.00", 0.94),
                make_docai_entity("total_tax_amount", "300.00", 0.93),
                make_docai_entity("total_amount", "3300.00", 0.96),
            ]
        }

        res = self._pubsub_push(self.settings.raw_bucket, "vendors/apex/multipage.pdf")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["status"], ProcessingStatus.VERIFIED.value)
        self.assertEqual(body["execution_mode"], "BATCH")
        self.assertEqual(body["page_count"], 3)
        self.assertEqual(len(self.adapters.docai.batch_calls), 1)
        self.assertEqual(len(self.adapters.docai.sync_calls), 0)

    def test_skewed_and_bad_math_invoices_route_to_hitl(self) -> None:
        skewed_png = generate_skewed_scan_png()
        skewed_hash = compute_sha256(skewed_png)
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/global/skewed.png", skewed_png, "image/png"
        )
        self.adapters.docai.sync_responses_by_hash[skewed_hash] = {
            "entities": [
                make_docai_entity("invoice_id", "INV-2026-2002", 0.72),
                make_docai_entity("invoice_date", "2026-11-10", 0.78, normalized_text="2026-11-10"),
                make_docai_entity("supplier_name", "Global Logistics", 0.69),
                make_docai_entity("currency", "USD", 0.92),
                make_docai_entity("net_amount", "500.00", 0.74),
                make_docai_entity("total_tax_amount", "50.00", 0.73),
                make_docai_entity("total_amount", "550.00", 0.71),
            ]
        }

        bad_math_pdf = generate_bad_math_invoice_pdf()
        bad_math_hash = compute_sha256(bad_math_pdf)
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/bad/bad_math.pdf", bad_math_pdf, "application/pdf"
        )
        self.adapters.docai.sync_responses_by_hash[bad_math_hash] = {
            "entities": [
                make_docai_entity("invoice_id", "INV-2026-4004", 0.96),
                make_docai_entity("invoice_date", "2026-11-20", 0.95, normalized_text="2026-11-20"),
                make_docai_entity("supplier_name", "Mismatched Totals LLC", 0.94),
                make_docai_entity("supplier_tax_id", "98-7654321", 0.93),
                make_docai_entity("currency", "USD", 0.99),
                make_docai_entity("net_amount", "1000.00", 0.95),
                make_docai_entity("total_tax_amount", "100.00", 0.95),
                make_docai_entity("total_amount", "1250.00", 0.97),
            ]
        }

        r1 = self._pubsub_push(self.settings.raw_bucket, "vendors/global/skewed.png", "image/png")
        r2 = self._pubsub_push(self.settings.raw_bucket, "vendors/bad/bad_math.pdf", "application/pdf")

        self.assertEqual(r1.json()["status"], ProcessingStatus.HITL_PENDING.value)
        self.assertEqual(r2.json()["status"], ProcessingStatus.HITL_PENDING.value)
        self.assertEqual(len(self.adapters.hitl_store.list_reviews(ProcessingStatus.HITL_PENDING)), 2)
        self.assertEqual(len(self.adapters.bigquery.verified_invoices), 0)
        self.assertEqual(len(self.adapters.pubsub.hitl_events), 2)

    def test_poison_pill_corrupt_and_over_page_limit_route_to_dlq_without_docai_cost(self) -> None:
        # 1. Corrupt PDF bytes
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/evil/corrupt.pdf", b"%PDF-1.4-corrupted-junk", "application/pdf"
        )
        res_corrupt = self._pubsub_push(self.settings.raw_bucket, "vendors/evil/corrupt.pdf")
        self.assertEqual(res_corrupt.status_code, 200)
        self.assertEqual(res_corrupt.json()["status"], ProcessingStatus.FAILED.value)

        # 2. Exceeds max_page_limit (10)
        big_pdf = generate_multipage_invoice_pdf(num_pages=12)
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, "vendors/huge/too_many_pages.pdf", big_pdf, "application/pdf"
        )
        res_big = self._pubsub_push(self.settings.raw_bucket, "vendors/huge/too_many_pages.pdf")
        self.assertEqual(res_big.status_code, 200)
        self.assertEqual(res_big.json()["status"], ProcessingStatus.FAILED.value)

        self.assertEqual(len(self.adapters.pubsub.dlq_events), 2)
        self.assertEqual(len(self.adapters.docai.sync_calls), 0)
        self.assertEqual(len(self.adapters.docai.batch_calls), 0)


if __name__ == "__main__":
    unittest.main()
