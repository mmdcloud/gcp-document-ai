"""Lightweight document pre-check utilities (MIME sniffing, size/page limits, hashing)."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from typing import List

from pypdf import PdfReader


class DocumentPrecheckError(Exception):
    """Raised when a document violates ingestion cost, format, or integrity guardrails."""

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class DocumentInspection:
    """Result of lightweight document inspection prior to calling Document AI."""

    doc_hash: str
    mime_type: str
    size_bytes: int
    page_count: int


def compute_sha256(content: bytes) -> str:
    """Compute SHA-256 hex digest used as deterministic idempotency key."""
    return hashlib.sha256(content).hexdigest()


def detect_mime_type(content: bytes, filename: str = "", declared_mime: str = "") -> str:
    """Sniff magic bytes first, falling back to declared MIME or filename extension."""
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"

    lower = filename.lower()
    if lower.endswith(".pdf"):
        return "application/pdf"
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lower.endswith((".tif", ".tiff")):
        return "image/tiff"

    return declared_mime or "application/octet-stream"


def count_pages(content: bytes, mime_type: str) -> int:
    """Determine page count accurately without invoking Document AI."""
    if mime_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                raise DocumentPrecheckError(
                    "ENCRYPTED_PDF",
                    "Encrypted PDFs cannot be processed automatically",
                    retryable=False,
                )
            pages = len(reader.pages)
            if pages <= 0:
                raise DocumentPrecheckError(
                    "EMPTY_PDF",
                    "PDF has zero pages",
                    retryable=False,
                )
            return pages
        except DocumentPrecheckError:
            raise
        except Exception as exc:
            raise DocumentPrecheckError(
                "CORRUPT_PDF",
                f"Failed to parse PDF structure: {exc}",
                retryable=False,
            ) from exc

    if mime_type in {"image/png", "image/jpeg", "image/tiff"}:
        if len(content) < 16:
            raise DocumentPrecheckError(
                "CORRUPT_IMAGE",
                "Image payload is truncated or invalid",
                retryable=False,
            )
        return 1

    raise DocumentPrecheckError(
        "UNSUPPORTED_MIME",
        f"Unsupported document MIME type: {mime_type}",
        retryable=False,
    )


def inspect_document(
    content: bytes,
    *,
    filename: str,
    declared_mime: str,
    max_file_size_bytes: int,
    max_page_limit: int,
    allowed_mime_types: List[str],
) -> DocumentInspection:
    """Validate size, MIME, integrity, and page count before incurring Document AI cost."""
    if not content:
        raise DocumentPrecheckError("EMPTY_FILE", "Uploaded document is 0 bytes", retryable=False)

    size_bytes = len(content)
    if size_bytes > max_file_size_bytes:
        raise DocumentPrecheckError(
            "FILE_TOO_LARGE",
            f"File size {size_bytes} bytes exceeds max limit {max_file_size_bytes} bytes",
            retryable=False,
        )

    mime_type = detect_mime_type(content, filename=filename, declared_mime=declared_mime)
    if mime_type not in allowed_mime_types:
        raise DocumentPrecheckError(
            "UNSUPPORTED_MIME",
            f"MIME type '{mime_type}' is not in allowed types {allowed_mime_types}",
            retryable=False,
        )

    page_count = count_pages(content, mime_type)
    if page_count > max_page_limit:
        raise DocumentPrecheckError(
            "PAGE_LIMIT_EXCEEDED",
            f"Page count {page_count} exceeds max cost-control limit of {max_page_limit}",
            retryable=False,
        )

    return DocumentInspection(
        doc_hash=compute_sha256(content),
        mime_type=mime_type,
        size_bytes=size_bytes,
        page_count=page_count,
    )
