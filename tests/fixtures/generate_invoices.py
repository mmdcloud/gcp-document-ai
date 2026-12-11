"""Synthetic invoice PDF and skewed image generator for integration testing."""

from __future__ import annotations

import io
from typing import Dict, List

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter


def _render_invoice_image(lines: List[str], *, rotate_deg: float = 0.0) -> Image.Image:
    img = Image.new("RGB", (850, 1100), color="white")
    draw = ImageDraw.Draw(img)
    y = 50
    for idx, line in enumerate(lines):
        draw.text((55, y), line, fill="black")
        y += 38 if idx == 0 else 28
    if rotate_deg:
        img = img.rotate(rotate_deg, expand=False, fillcolor="white")
    return img


def _image_to_pdf_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PDF", resolution=100.0)
    return buf.getvalue()


def generate_clean_invoice_pdf() -> bytes:
    """Single-page clean invoice PDF."""
    img = _render_invoice_image(
        [
            "TAX INVOICE - ACME CLOUD SUPPLIES INC.",
            "Invoice ID: INV-2026-1001",
            "Invoice Date: 2026-11-15",
            "Due Date: 2026-12-15",
            "Supplier Tax ID (GSTIN): 27AABCU9603R1ZM",
            "Currency: USD",
            "----------------------------------------",
            "Item 1: Enterprise GPU Hours x10 @ 100.00 = 1000.00",
            "Subtotal: 1000.00",
            "Tax (18%): 180.00",
            "Total Amount: 1180.00",
        ]
    )
    return _image_to_pdf_bytes(img)


def generate_skewed_scan_png() -> bytes:
    """Skewed/rotated scanned PNG invoice simulating low OCR confidence."""
    img = _render_invoice_image(
        [
            "SCANNED INVOICE - GLOBAL LOGISTICS",
            "Invoice ID: INV-2026-2002",
            "Invoice Date: 2026-11-10",
            "Currency: USD",
            "Subtotal: 500.00",
            "Tax: 50.00",
            "Total: 550.00",
        ],
        rotate_deg=7.5,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def generate_multipage_invoice_pdf(num_pages: int = 3) -> bytes:
    """Multi-page invoice PDF triggering async batch Document AI processing."""
    writer = PdfWriter()
    for page_idx in range(1, num_pages + 1):
        img = _render_invoice_image(
            [
                f"MULTI-PAGE INVOICE (Page {page_idx} of {num_pages})",
                "Vendor: Apex Industrial Corp",
                "Invoice ID: INV-2026-3003",
                "Invoice Date: 2026-11-01",
                "Supplier EIN: 12-3456789",
                "Currency: USD",
                f"Line Item Page {page_idx}: Hardware Lot {page_idx} = 1000.00",
                "Subtotal: 3000.00" if page_idx == num_pages else "",
                "Tax: 300.00" if page_idx == num_pages else "",
                "Total Amount: 3300.00" if page_idx == num_pages else "",
            ]
        )
        reader = PdfReader(io.BytesIO(_image_to_pdf_bytes(img)))
        writer.add_page(reader.pages[0])

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def generate_bad_math_invoice_pdf() -> bytes:
    """Single-page PDF with arithmetic mismatch (subtotal + tax != total)."""
    img = _render_invoice_image(
        [
            "INVOICE - MISMATCHED TOTALS LLC",
            "Invoice ID: INV-2026-4004",
            "Invoice Date: 2026-11-20",
            "Supplier EIN: 98-7654321",
            "Currency: USD",
            "Subtotal: 1000.00",
            "Tax: 100.00",
            "Total Amount: 1250.00",
        ]
    )
    return _image_to_pdf_bytes(img)


def generate_all_fixtures() -> Dict[str, bytes]:
    return {
        "clean.pdf": generate_clean_invoice_pdf(),
        "skewed.png": generate_skewed_scan_png(),
        "multipage.pdf": generate_multipage_invoice_pdf(3),
        "bad_math.pdf": generate_bad_math_invoice_pdf(),
    }
