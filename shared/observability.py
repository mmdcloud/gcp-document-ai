"""Structured JSON logging, PII redaction, and Cloud Logging metric emission."""

from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from typing import Any, Dict, Optional

from shared.models import utc_now

_SENSITIVE_KEYS = {
    "supplier_tax_id",
    "tax_id",
    "bank_account",
    "iban",
    "routing_number",
    "ssn",
    "email",
    "phone",
}


def mask_sensitive_value(value: Optional[str], visible_suffix: int = 4) -> Optional[str]:
    """Mask PII/tax identifiers while preserving last characters for audit traceability."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if len(cleaned) <= visible_suffix:
        return "*" * len(cleaned)
    return ("*" * (len(cleaned) - visible_suffix)) + cleaned[-visible_suffix:]


def redact_pii(payload: Any) -> Any:
    """Recursively redact sensitive keys in dictionaries/lists before logging."""
    if isinstance(payload, dict):
        redacted: Dict[str, Any] = {}
        for key, val in payload.items():
            if key.lower() in _SENSITIVE_KEYS and isinstance(val, str):
                redacted[key] = mask_sensitive_value(val)
            else:
                redacted[key] = redact_pii(val)
        return redacted
    if isinstance(payload, list):
        return [redact_pii(item) for item in payload]
    if isinstance(payload, str):
        # Mask email patterns if accidentally embedded in free text
        return re.sub(
            r"([a-zA-Z0-9_.+-])[a-zA-Z0-9_.+-]*@([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)",
            r"\1***@\2",
            payload,
        )
    return payload


def extract_trace_id(trace_header: Optional[str], project_id: str) -> str:
    """Parse X-Cloud-Trace-Context or generate a deterministic Cloud Trace resource string."""
    if trace_header:
        trace_token = trace_header.split("/")[0].strip()
        if trace_token:
            return f"projects/{project_id}/traces/{trace_token}"
    return f"projects/{project_id}/traces/{uuid.uuid4().hex}"


class StructuredLogger:
    """Emit Cloud Logging-friendly single-line JSON logs with trace_id and document_id."""

    def __init__(self, component: str, project_id: str) -> None:
        self.component = component
        self.project_id = project_id
        self._logger = logging.getLogger(f"ap.{component}")
        if not self._logger.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
            self._logger.setLevel(logging.INFO)
            self._logger.propagate = False

    def log(
        self,
        severity: str,
        message: str,
        *,
        trace_id: Optional[str] = None,
        document_id: Optional[str] = None,
        doc_hash: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        record: Dict[str, Any] = {
            "timestamp": utc_now().isoformat(),
            "severity": severity.upper(),
            "component": self.component,
            "message": redact_pii(message),
        }
        if trace_id:
            record["logging.googleapis.com/trace"] = trace_id
            record["trace_id"] = trace_id
        if document_id:
            record["document_id"] = document_id
        if doc_hash:
            record["doc_hash"] = doc_hash
        if extra:
            record.update(redact_pii(extra))

        level = getattr(logging, severity.upper(), logging.INFO)
        self._logger.log(level, json.dumps(record, default=str))

    def info(self, message: str, **kwargs: Any) -> None:
        self.log("INFO", message, **kwargs)

    def warning(self, message: str, **kwargs: Any) -> None:
        self.log("WARNING", message, **kwargs)

    def error(self, message: str, **kwargs: Any) -> None:
        self.log("ERROR", message, **kwargs)

    def emit_metric(
        self,
        metric_name: str,
        value: float,
        *,
        trace_id: Optional[str] = None,
        document_id: Optional[str] = None,
        labels: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Emit structured metric log consumed by Cloud Logging log-based metrics."""
        self.log(
            "INFO",
            f"metric:{metric_name}",
            trace_id=trace_id,
            document_id=document_id,
            extra={
                "metric_type": metric_name,
                "metric_value": value,
                "metric_labels": labels or {},
            },
        )
