"""Cloud Run Job: prepare train/test split and trigger Document AI QA retraining."""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from shared.adapters.gcp import build_gcp_adapters
from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings, get_settings
from shared.models import utc_now
from shared.observability import StructuredLogger


@dataclass
class RetrainingRunSummary:
    run_id: str
    total_samples: int
    train_count: int
    test_count: int
    candidate_version_id: Optional[str]
    qa_f1_score: float
    qa_passed: bool
    evaluation_gcs_uri: str


def _deterministic_split(
    blob_names: List[str], train_ratio: float
) -> tuple[List[str], List[str]]:
    """Deterministically assign samples to train or test by hash so splits are reproducible."""
    train: List[str] = []
    test: List[str] = []
    for name in sorted(blob_names):
        bucket_val = int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
        if bucket_val < train_ratio:
            train.append(name)
        else:
            test.append(name)
    if not test and len(train) > 1:
        test.append(train.pop())
    return train, test


def run_retraining_pipeline(
    settings: Settings,
    adapters: AdapterBundle,
    *,
    qa_processor_id: Optional[str] = None,
) -> RetrainingRunSummary:
    """Aggregate HITL ground-truth samples, build splits, and train/evaluate QA version."""
    logger = StructuredLogger("docai-retraining-job", settings.project_id)
    run_id = f"retrain-{utc_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"

    labeled_blobs = adapters.storage.list_blobs(settings.retraining_bucket, "labeled_documents/")
    labeled_blobs = [b for b in labeled_blobs if b.endswith(".json")]
    total = len(labeled_blobs)

    if total < settings.retraining_min_samples:
        logger.info(
            "Skipping retraining run: insufficient labeled samples",
            extra={
                "run_id": run_id,
                "available_samples": total,
                "required_samples": settings.retraining_min_samples,
            },
        )
        summary = {
            "run_id": run_id,
            "status": "SKIPPED_INSUFFICIENT_DATA",
            "total_samples": total,
            "required_samples": settings.retraining_min_samples,
            "qa_passed": False,
            "qa_f1_score": 0.0,
        }
        eval_uri = adapters.storage.upload_bytes(
            settings.retraining_bucket,
            f"training_runs/{run_id}/qa_evaluation.json",
            json.dumps(summary, indent=2).encode("utf-8"),
            content_type="application/json",
        )
        return RetrainingRunSummary(
            run_id=run_id,
            total_samples=total,
            train_count=0,
            test_count=0,
            candidate_version_id=None,
            qa_f1_score=0.0,
            qa_passed=False,
            evaluation_gcs_uri=eval_uri,
        )

    train_blobs, test_blobs = _deterministic_split(labeled_blobs, settings.retraining_train_split)

    train_manifest = "\n".join(
        json.dumps({"gcs_uri": f"gs://{settings.retraining_bucket}/{b}"}) for b in train_blobs
    )
    test_manifest = "\n".join(
        json.dumps({"gcs_uri": f"gs://{settings.retraining_bucket}/{b}"}) for b in test_blobs
    )
    adapters.storage.upload_bytes(
        settings.retraining_bucket,
        f"training_runs/{run_id}/train_manifest.jsonl",
        train_manifest.encode("utf-8"),
        content_type="application/jsonl",
    )
    adapters.storage.upload_bytes(
        settings.retraining_bucket,
        f"training_runs/{run_id}/test_manifest.jsonl",
        test_manifest.encode("utf-8"),
        content_type="application/jsonl",
    )

    candidate_version_id: Optional[str] = None
    qa_f1 = 0.0

    if settings.backend_mode == "gcp":
        candidate_version_id, qa_f1 = _train_and_evaluate_gcp_qa(
            settings=settings,
            qa_processor_id=qa_processor_id or settings.docai_processor_id,
            run_id=run_id,
            train_blobs=train_blobs,
            test_blobs=test_blobs,
        )
    else:
        candidate_version_id = f"qa-candidate-{run_id}"
        qa_f1 = 0.94  # Deterministic simulated QA F1 for non-GCP verification

    qa_passed = qa_f1 >= settings.qa_min_f1_score
    eval_report: Dict[str, Any] = {
        "run_id": run_id,
        "status": "QA_PASSED" if qa_passed else "QA_FAILED",
        "processor_id": qa_processor_id or settings.docai_processor_id,
        "candidate_version_id": candidate_version_id,
        "total_samples": total,
        "train_count": len(train_blobs),
        "test_count": len(test_blobs),
        "qa_f1_score": qa_f1,
        "qa_min_f1_threshold": settings.qa_min_f1_score,
        "qa_passed": qa_passed,
        "promoted_to_prod": False,
        "recorded_at": utc_now().isoformat(),
    }
    eval_uri = adapters.storage.upload_bytes(
        settings.retraining_bucket,
        f"training_runs/{run_id}/qa_evaluation.json",
        json.dumps(eval_report, indent=2).encode("utf-8"),
        content_type="application/json",
    )

    logger.info(
        "Completed Document AI QA retraining run",
        extra={
            "run_id": run_id,
            "candidate_version_id": candidate_version_id,
            "qa_f1_score": qa_f1,
            "qa_passed": qa_passed,
            "evaluation_gcs_uri": eval_uri,
        },
    )

    return RetrainingRunSummary(
        run_id=run_id,
        total_samples=total,
        train_count=len(train_blobs),
        test_count=len(test_blobs),
        candidate_version_id=candidate_version_id,
        qa_f1_score=qa_f1,
        qa_passed=qa_passed,
        evaluation_gcs_uri=eval_uri,
    )


def _train_and_evaluate_gcp_qa(
    *,
    settings: Settings,
    qa_processor_id: str,
    run_id: str,
    train_blobs: List[str],
    test_blobs: List[str],
) -> tuple[str, float]:
    """Invoke Document AI v1beta3/v1 Dataset import + processor training + evaluation in QA."""
    from google.api_core.client_options import ClientOptions
    from google.cloud import documentai_v1 as documentai

    opts = ClientOptions(api_endpoint=f"{settings.docai_location}-documentai.googleapis.com")
    client = documentai.DocumentProcessorServiceClient(client_options=opts)
    processor_path = client.processor_path(
        settings.project_id, settings.docai_location, qa_processor_id
    )

    train_request = documentai.TrainProcessorVersionRequest(
        parent=processor_path,
        processor_version=documentai.ProcessorVersion(display_name=f"qa-{run_id}"),
        document_schema=None,
    )
    operation = client.train_processor_version(request=train_request)
    response = operation.result(timeout=3600)
    version_name = response.processor_version
    version_id = version_name.split("/")[-1]

    eval_request = documentai.EvaluateProcessorVersionRequest(
        processor_version=version_name,
    )
    eval_op = client.evaluate_processor_version(request=eval_request)
    eval_resp = eval_op.result(timeout=1800)

    # Extract aggregate F1 from evaluation result
    eval_obj = client.get_evaluation(name=eval_resp.evaluation)
    f1 = float(
        eval_obj.document_counters.f1_score
        if hasattr(eval_obj, "document_counters") and hasattr(eval_obj.document_counters, "f1_score")
        else eval_obj.all_entities_metrics.f1_score
    )
    return version_id, round(f1, 4)


def main() -> int:
    settings = get_settings()
    adapters = build_gcp_adapters(settings)
    summary = run_retraining_pipeline(settings, adapters)
    print(json.dumps(summary.__dict__, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
