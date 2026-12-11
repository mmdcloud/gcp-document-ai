"""Normalize Document AI Invoice Parser / Custom Extractor JSON payloads."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from shared.models import ExtractedInvoice, InvoiceLineItem

_CURRENCY_MAP = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "₹": "INR",
    "RS": "INR",
    "INR": "INR",
    "CAD": "CAD",
    "AUD": "AUD",
    "SGD": "SGD",
    "JPY": "JPY",
    "¥": "JPY",
}


def _parse_decimal(raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(raw).replace(",", ""))
    if not cleaned or cleaned in {"-", "."}:
        return None
    try:
        return Decimal(cleaned).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _parse_date(entity: Dict[str, Any]) -> Optional[date]:
    norm = entity.get("normalizedValue") or {}
    date_val = norm.get("dateValue")
    if isinstance(date_val, dict):
        year = date_val.get("year")
        month = date_val.get("month")
        day = date_val.get("day")
        if year and month and day:
            try:
                return date(int(year), int(month), int(day))
            except ValueError:
                pass

    text = norm.get("text") or entity.get("mentionText") or ""
    text = text.strip()
    if not text:
        return None

    # ISO YYYY-MM-DD
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    # US/EU slash or dash formats (YYYY/MM/DD or DD/MM/YYYY or MM/DD/YYYY)
    for pattern, order in [
        (r"^(\d{4})/(\d{1,2})/(\d{1,2})$", "ymd"),
        (r"^(\d{1,2})/(\d{1,2})/(\d{4})$", "mdy"),
        (r"^(\d{1,2})-(\d{1,2})-(\d{4})$", "dmy"),
    ]:
        m = re.match(pattern, text)
        if m:
            a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                if order == "ymd":
                    return date(a, b, c)
                if order == "mdy":
                    return date(c, a, b)
                return date(c, b, a)
            except ValueError:
                continue
    return None


def _entity_text(entity: Dict[str, Any]) -> str:
    norm = entity.get("normalizedValue") or {}
    if norm.get("text"):
        return str(norm["text"]).strip()
    if norm.get("moneyValue"):
        mv = norm["moneyValue"]
        units = int(mv.get("units", 0) or 0)
        nanos = int(mv.get("nanos", 0) or 0)
        val = Decimal(units) + (Decimal(nanos) / Decimal(1_000_000_000))
        return str(val.quantize(Decimal("0.01")))
    return str(entity.get("mentionText") or "").strip()


def _normalize_currency(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    token = raw.strip().upper()
    return _CURRENCY_MAP.get(token, token)


def _parse_line_item(entity: Dict[str, Any]) -> InvoiceLineItem:
    props = entity.get("properties") or []
    desc: Optional[str] = None
    qty: Optional[Decimal] = None
    unit_price: Optional[Decimal] = None
    amount: Optional[Decimal] = None
    product_code: Optional[str] = None
    confidences: List[float] = []

    if "confidence" in entity:
        confidences.append(float(entity["confidence"]))

    for prop in props:
        ptype = str(prop.get("type") or "").lower()
        ptext = _entity_text(prop)
        if "confidence" in prop:
            confidences.append(float(prop["confidence"]))

        if ptype in {"line_item/description", "description"}:
            desc = ptext
        elif ptype in {"line_item/quantity", "quantity"}:
            qty = _parse_decimal(ptext)
        elif ptype in {"line_item/unit_price", "unit_price"}:
            unit_price = _parse_decimal(ptext)
        elif ptype in {"line_item/amount", "amount"}:
            amount = _parse_decimal(ptext)
        elif ptype in {"line_item/product_code", "product_code"}:
            product_code = ptext

    avg_conf = sum(confidences) / len(confidences) if confidences else 0.0
    return InvoiceLineItem(
        description=desc or entity.get("mentionText"),
        quantity=qty,
        unit_price=unit_price,
        amount=amount,
        product_code=product_code,
        confidence=round(avg_conf, 4),
    )


def parse_docai_document(doc_json: Dict[str, Any]) -> ExtractedInvoice:
    """Convert raw Document AI JSON response into a normalized ExtractedInvoice."""
    entities = doc_json.get("entities") or []
    field_values: Dict[str, Any] = {}
    field_confidences: Dict[str, float] = {}
    line_items: List[InvoiceLineItem] = []

    for entity in entities:
        etype = str(entity.get("type") or "").strip()
        if not etype:
            continue
        confidence = float(entity.get("confidence", 0.0))

        if etype == "line_item":
            line_items.append(_parse_line_item(entity))
            continue

        # Keep highest-confidence occurrence if duplicate entity types appear
        prev_conf = field_confidences.get(etype, -1.0)
        if confidence < prev_conf:
            continue

        field_confidences[etype] = round(confidence, 4)

        if etype in {"invoice_date", "due_date"}:
            field_values[etype] = _parse_date(entity)
        elif etype in {"total_amount", "net_amount", "subtotal", "total_tax_amount", "tax_amount"}:
            field_values[etype] = _parse_decimal(_entity_text(entity))
        elif etype == "currency":
            field_values[etype] = _normalize_currency(_entity_text(entity))
        else:
            field_values[etype] = _entity_text(entity)

    subtotal = field_values.get("net_amount") or field_values.get("subtotal")
    tax_amount = field_values.get("total_tax_amount") or field_values.get("tax_amount")

    # Normalize confidence dictionary keys consistently
    if "net_amount" in field_confidences and "subtotal" not in field_confidences:
        field_confidences["net_amount"] = field_confidences["net_amount"]
    if "total_tax_amount" in field_confidences and "tax_amount" not in field_confidences:
        field_confidences["total_tax_amount"] = field_confidences["total_tax_amount"]

    conf_values = list(field_confidences.values())
    avg_confidence = round(sum(conf_values) / len(conf_values), 4) if conf_values else 0.0

    return ExtractedInvoice(
        invoice_id=field_values.get("invoice_id"),
        invoice_date=field_values.get("invoice_date"),
        due_date=field_values.get("due_date"),
        supplier_name=field_values.get("supplier_name"),
        supplier_tax_id=field_values.get("supplier_tax_id"),
        supplier_address=field_values.get("supplier_address"),
        receiver_name=field_values.get("receiver_name"),
        currency=field_values.get("currency"),
        subtotal=subtotal,
        tax_amount=tax_amount,
        total_amount=field_values.get("total_amount"),
        purchase_order=field_values.get("purchase_order"),
        payment_terms=field_values.get("payment_terms"),
        line_items=line_items,
        field_confidences=field_confidences,
        average_confidence=avg_confidence,
        raw_entities=entities,
    )
