# Automated Accounts Payable & Fraud-Gated Invoice Pipeline on GCP

A production-grade invoice ingestion, Document AI extraction, confidence/rule gating, Human-in-the-Loop (HITL) review, and continuous model retraining pipeline built on Google Cloud Platform.

## Architecture

1. **Ingestion (`GCS -> Pub/Sub -> DLQ`)**:
   - Vendors upload PDFs or scanned images (`PNG`, `JPEG`, `TIFF`) to a versioned, CMEK-encrypted Cloud Storage bucket (`ap-raw-invoices-<env>`).
   - GCS `OBJECT_FINALIZE` notifications publish metadata to `invoice-ingestion-<env>`.
   - A push subscription with OIDC Workload Identity authentication, exponential backoff, and a `dead_letter_policy` (`max_delivery_attempts = 5`) delivers messages to Cloud Run and isolates poison pills in `invoice-ingestion-dlq-<env>`.
2. **Orchestration & Extraction (`services/processor`)**:
   - **Cost & Poison-Pill Guardrails** (`shared/pdf_utils.py`): Inspects magic bytes, file size (`AP_MAX_FILE_SIZE_BYTES`), PDF integrity/encryption, and page count (`AP_MAX_PAGE_LIMIT`) *before* calling Document AI.
   - **Atomic Idempotency**: Computes a SHA-256 `doc_hash` and acquires a transactional lock in Firestore (`invoice_idempotency`). Already-processed invoices are skipped immediately without duplicate billing or duplicate Document AI charges.
   - **Adaptive Processing**: Single-page invoices (`<= AP_DOCAI_SYNC_MAX_PAGES`) use Document AI online sync (`process_document`); multi-page invoices use async batch processing (`batch_process_documents`) via a CMEK staging bucket.
3. **Confidence & Fraud/Rule Gating (`services/processor/app/validation.py`)**:
   - Enforces global and per-field confidence thresholds (`invoice_id`, `invoice_date`, `supplier_name`, `total_amount`, `currency`, `net_amount`, `total_tax_amount`, `supplier_tax_id`, and `line_items`).
   - Enforces arithmetic consistency (`subtotal + tax == total` and `sum(line_items) == subtotal/total`), ISO currency codes, tax ID format checks (GSTIN, US EIN, EU/UK VAT, AU ABN), non-future invoice date checks, and duplicate vendor+invoice ID fraud detection.
   - **Pass**: Writes normalized invoice & line items to CMEK BigQuery (`verified_invoices` with `insertId = doc_hash`) and publishes a `verified_invoice` event to `verified-invoices-<env>` for downstream ERP/payment workflows.
   - **Fail**: Routes to Firestore `hitl_reviews` and `hitl-events-<env>` without blocking healthy traffic.
4. **HITL Review Console (`services/hitl_ui`)**:
   - FastAPI + interactive Review UI where AP reviewers inspect source PDFs/images (proxied securely from GCS), review per-field confidence badges and gating errors, edit fields, and **Approve & Export Label** or **Reject**.
   - Human corrections are re-validated against business rules before writing to BigQuery, emitting `verified_invoice`, and exporting ground-truth Document AI JSON labels to `ap-hitl-retraining-<env>`.
5. **Continuous Retraining & Safe Promotion (`services/retraining`)**:
   - Weekly Cloud Run Job (`retrain_job.py`) builds deterministic 80/20 train/test manifests, trains & evaluates a candidate Document AI processor version in QA, and records `qa_evaluation.json`.
   - `promote_processor.py` enforces `qa_f1_score >= qa_min_f1_score` before promoting default traffic or updating Terraform's `active_processor_version_id`.

## Production Hardening

- **Terraform IaC (`infra/terraform/`)**: Modular KMS CMEK (`gcs`, `bigquery`, `pubsub`), VPC + Cloud NAT + Private Service Connect (`all-apis`), least-privilege Workload Identity Service Accounts (zero static keys), BigQuery partitioned/clustered tables with PII IAM isolation, Cloud Run v2 with Direct VPC Egress, Cloud Logging log-based metrics, Monitoring Dashboard, and Alert Policies (DLQ spikes, Document AI errors, HITL fallback surge).
- **Observability (`shared/observability.py`)**: Structured JSON logging with `trace_id`, `document_id`, `doc_hash`, PII masking, latency metrics, confidence distribution, HITL fallback counts, and per-1,000-page cost tracking.

## Quick Start

### Run Unit & Integration Tests Locally
```bash
make test
```

### Run Services Locally (In-Memory Backend)
```bash
make run-processor   # http://localhost:8080
make run-hitl        # http://localhost:8081
```

### Deploy Infrastructure with Terraform
```bash
cd infra/terraform
terraform init
terraform plan -var-file=environments/dev.tfvars
terraform apply -var-file=environments/dev.tfvars
```

### Verify & Promote a Retrained Document AI Processor Version
```bash
python3 -m services.retraining.app.promote_processor --run-id <retrain-run-id> --dry-run
python3 -m services.retraining.app.promote_processor --run-id <retrain-run-id>
```
