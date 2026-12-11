"""Controlled processor version promotion after QA evaluation verification."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict

from shared.adapters.gcp import build_gcp_adapters
from shared.adapters.interfaces import AdapterBundle
from shared.config import Settings, get_settings
from shared.models import utc_now
from shared.observability import StructuredLogger


class PromotionGateError(RuntimeError):
    """Raised when a candidate processor version fails QA verification gates."""


def verify_and_promote_version(
    *,
    run_id: str,
    settings: Settings,
    adapters: AdapterBundle,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Verify QA evaluation report passed thresholds before promoting default traffic."""
    logger = StructuredLogger("docai-promotion", settings.project_id)
    eval_blob = f"training_runs/{run_id}/qa_evaluation.json"
    raw = adapters.storage.download_bytes(settings.retraining_bucket, eval_blob)
    report = json.loads(raw.decode("utf-8"))

    if not report.get("qa_passed"):
        raise PromotionGateError(
            f"Run '{run_id}' did not pass QA gate "
            f"(qa_f1_score={report.get('qa_f1_score')}, threshold={report.get('qa_min_f1_threshold')})"
        )

    version_id = report.get("candidate_version_id")
    if not version_id:
        raise PromotionGateError(f"Run '{run_id}' is missing candidate_version_id")

    if not dry_run and settings.backend_mode == "gcp":
        from google.api_core.client_options import ClientOptions
        from google.cloud import documentai_v1 as documentai

        opts = ClientOptions(api_endpoint=f"{settings.docai_location}-documentai.googleapis.com")
        client = documentai.DocumentProcessorServiceClient(client_options=opts)
        processor_path = client.processor_path(
            settings.project_id, settings.docai_location, settings.docai_processor_id
        )
        version_path = client.processor_version_path(
            settings.project_id,
            settings.docai_location,
            settings.docai_processor_id,
            version_id,
        )
        op = client.set_default_processor_version(
            request=documentai.SetDefaultProcessorVersionRequest(
                processor=processor_path,
                default_processor_version=version_path,
            )
        )
        op.result(timeout=300)

    report["promoted_to_prod"] = not dry_run
    report["promoted_at"] = utc_now().isoformat()
    report["dry_run"] = dry_run

    adapters.storage.upload_bytes(
        settings.retraining_bucket,
        eval_blob,
        json.dumps(report, indent=2).encode("utf-8"),
        content_type="application/json",
    )
    logger.info(
        "Processor version promotion check completed",
        extra={
            "run_id": run_id,
            "candidate_version_id": version_id,
            "dry_run": dry_run,
            "qa_f1_score": report.get("qa_f1_score"),
        },
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify QA evaluation and promote Document AI processor version."
    )
    parser.add_argument("--run-id", required=True, help="Retraining run ID to promote")
    parser.add_argument("--dry-run", action="store_true", help="Verify gates without switching traffic")
    args = parser.parse_args()

    settings = get_settings()
    adapters = build_gcp_adapters(settings)
    result = verify_and_promote_version(
        run_id=args.run_id,
        settings=settings,
        adapters=adapters,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
