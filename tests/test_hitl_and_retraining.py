"""Integration tests for HITL review UI, ground-truth label export, retraining, and safe promotion."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal

from fastapi.testclient import TestClient

from services.hitl_ui.app.main import create_app as create_hitl_app
from services.processor.app.main import create_app as create_processor_app
from services.retraining.app.promote_processor import (
    PromotionGateError,
    verify_and_promote_version,
)
from services.retraining.app.retrain_job import run_retraining_pipeline
from shared.adapters.memory import build_memory_adapters, make_docai_entity
from shared.config import Settings
from shared.models import ProcessingStatus
from shared.pdf_utils import compute_sha256
from tests.fixtures.generate_invoices import generate_bad_math_invoice_pdf


class HITLAndRetrainingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            backend_mode="memory",
            raw_bucket="ap-raw-invoices-test",
            retraining_bucket="ap-hitl-retraining-test",
            retraining_min_samples=3,
            qa_min_f1_score=0.90,
        )
        self.adapters = build_memory_adapters()
        self.processor_client = TestClient(
            create_processor_app(settings=self.settings, adapters=self.adapters)
        )
        self.hitl_client = TestClient(
            create_hitl_app(settings=self.settings, adapters=self.adapters)
        )

    def _ingest_bad_math_invoice(self, name: str = "bad_math.pdf") -> str:
        pdf_bytes = generate_bad_math_invoice_pdf()
        doc_hash = compute_sha256(pdf_bytes)
        self.adapters.storage.upload_bytes(
            self.settings.raw_bucket, name, pdf_bytes, "application/pdf"
        )
        self.adapters.docai.sync_responses_by_hash[doc_hash] = {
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
        res = self.processor_client.post(
            "/process",
            json={"bucket": self.settings.raw_bucket, "name": name, "contentType": "application/pdf"},
        )
        self.assertEqual(res.status_code, 200)
        return res.json()["review_id"]

    def test_hitl_console_blocks_unfixed_math_then_approves_and_exports_label(self) -> None:
        review_id = self._ingest_bad_math_invoice()

        # UI loads HTML & API returns pending review + raw document bytes
        ui_res = self.hitl_client.get("/")
        self.assertEqual(ui_res.status_code, 200)
        self.assertIn("AP Fraud-Gated Invoice HITL Console", ui_res.text)

        doc_res = self.hitl_client.get(f"/api/reviews/{review_id}/document")
        self.assertEqual(doc_res.status_code, 200)
        self.assertEqual(doc_res.headers["content-type"], "application/pdf")

        review = self.hitl_client.get(f"/api/reviews/{review_id}").json()
        inv = review["extracted_invoice"]

        # Attempt to approve without fixing total_amount -> blocked (422)
        bad_approve = self.hitl_client.post(
            f"/api/reviews/{review_id}/decision",
            json={
                "action": "approve",
                "reviewer_id": "reviewer-1",
                "corrected_invoice": inv,
            },
        )
        self.assertEqual(bad_approve.status_code, 422)

        # Fix total_amount to 1100.00 (1000 + 100) and approve
        inv["total_amount"] = "1100.00"
        good_approve = self.hitl_client.post(
            f"/api/reviews/{review_id}/decision",
            json={
                "action": "approve",
                "reviewer_id": "reviewer-1",
                "reviewer_notes": "Corrected OCR misread total from 1250 to 1100",
                "corrected_invoice": inv,
            },
        )
        self.assertEqual(good_approve.status_code, 200)
        decision_body = good_approve.json()
        self.assertEqual(decision_body["status"], ProcessingStatus.HITL_APPROVED.value)
        self.assertIsNotNone(decision_body["retraining_label_uri"])

        # Verify BigQuery write, Pub/Sub verified_invoice event, and Retraining GCS JSON export
        self.assertEqual(len(self.adapters.bigquery.verified_invoices), 1)
        self.assertEqual(len(self.adapters.bigquery.retraining_exports), 1)
        self.assertEqual(len(self.adapters.pubsub.verified_events), 1)
        self.assertEqual(
            Decimal(str(self.adapters.pubsub.verified_events[0].invoice.total_amount)),
            Decimal("1100.00"),
        )

    def test_retraining_pipeline_and_qa_promotion_gate(self) -> None:
        # Populate 3 labeled samples directly in retraining bucket to meet min_samples=3
        for idx in range(3):
            self.adapters.storage.upload_bytes(
                self.settings.retraining_bucket,
                f"labeled_documents/sample_{idx}.json",
                json.dumps({"entities": [], "uri": f"gs://raw/{idx}.pdf"}).encode("utf-8"),
                "application/json",
            )

        summary = run_retraining_pipeline(self.settings, self.adapters)
        self.assertTrue(summary.qa_passed)
        self.assertEqual(summary.total_samples, 3)
        self.assertGreaterEqual(summary.train_count, 1)
        self.assertGreaterEqual(summary.test_count, 1)

        # Promote verified QA version
        promo = verify_and_promote_version(
            run_id=summary.run_id,
            settings=self.settings,
            adapters=self.adapters,
            dry_run=False,
        )
        self.assertTrue(promo["promoted_to_prod"])

        # Verify promotion gate blocks a failed QA run
        self.adapters.storage.upload_bytes(
            self.settings.retraining_bucket,
            "training_runs/failed-run/qa_evaluation.json",
            json.dumps(
                {
                    "run_id": "failed-run",
                    "qa_passed": False,
                    "qa_f1_score": 0.72,
                    "qa_min_f1_threshold": 0.90,
                    "candidate_version_id": "bad-v1",
                }
            ).encode("utf-8"),
            "application/json",
        )
        with self.assertRaises(PromotionGateError):
            verify_and_promote_version(
                run_id="failed-run",
                settings=self.settings,
                adapters=self.adapters,
            )

    def test_hitl_reject_fraud_invoice(self) -> None:
        review_id = self._ingest_bad_math_invoice("fraud_invoice.pdf")
        res = self.hitl_client.post(
            f"/api/reviews/{review_id}/decision",
            json={
                "action": "reject",
                "reviewer_id": "fraud-analyst-1",
                "reviewer_notes": "Suspected altered invoice total",
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], ProcessingStatus.REJECTED.value)
        self.assertEqual(len(self.adapters.bigquery.verified_invoices), 0)
        self.assertEqual(len(self.adapters.pubsub.verified_events), 0)


if __name__ == "__main__":
    unittest.main()
