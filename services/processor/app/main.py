"""Cloud Run FastAPI entrypoint for Pub/Sub push & direct invoice processing."""

from __future__ import annotations

import base64
import json
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status

from services.processor.app.pipeline import InvoiceProcessorPipeline
from shared.adapters.gcp import build_gcp_adapters
from shared.adapters.interfaces import AdapterBundle
from shared.adapters.memory import build_memory_adapters
from shared.config import Settings, get_settings
from shared.models import GCSNotification, ProcessingOutcome


def create_app(
    settings: Optional[Settings] = None,
    adapters: Optional[AdapterBundle] = None,
) -> FastAPI:
    cfg = settings or get_settings()
    app = FastAPI(title="AP Invoice Processor Service", version="1.0.0")
    app.state.settings = cfg
    app.state.adapters = adapters
    app.state.pipeline = InvoiceProcessorPipeline(cfg, adapters) if adapters is not None else None

    def get_adapters() -> AdapterBundle:
        if app.state.adapters is None:
            app.state.adapters = (
                build_memory_adapters()
                if cfg.backend_mode == "memory"
                else build_gcp_adapters(cfg)
            )
        return app.state.adapters

    def get_pipeline() -> InvoiceProcessorPipeline:
        if app.state.pipeline is None:
            app.state.pipeline = InvoiceProcessorPipeline(cfg, get_adapters())
        return app.state.pipeline

    @app.get("/healthz")
    def healthz() -> Dict[str, str]:
        return {"status": "ok", "service": "invoice-processor", "env": cfg.environment}

    @app.post("/process", response_model=ProcessingOutcome)
    def process_direct(
        notification: GCSNotification,
        x_cloud_trace_context: Optional[str] = Header(default=None),
        svc: InvoiceProcessorPipeline = Depends(get_pipeline),
    ) -> ProcessingOutcome:
        if x_cloud_trace_context and not notification.trace_id:
            notification = notification.model_copy(update={"trace_id": x_cloud_trace_context})
        return svc.process_gcs_notification(notification)

    @app.post("/pubsub/push", response_model=ProcessingOutcome)
    async def pubsub_push(
        request: Request,
        x_cloud_trace_context: Optional[str] = Header(default=None),
        svc: InvoiceProcessorPipeline = Depends(get_pipeline),
    ) -> ProcessingOutcome:
        """Handle both GCS Pub/Sub Push envelopes and Eventarc Storage CloudEvents."""
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid JSON payload: {exc}",
            ) from exc

        # 1. Standard Pub/Sub Push envelope: { "message": { "data": base64, "attributes": {...} } }
        if "message" in body and isinstance(body["message"], dict):
            msg = body["message"]
            attrs = msg.get("attributes") or {}
            raw_data = msg.get("data")
            decoded: Dict[str, Any] = {}
            if raw_data:
                try:
                    decoded = json.loads(base64.b64decode(raw_data).decode("utf-8"))
                except Exception as exc:
                    # Malformed poison-pill payload: route to DLQ and ack (200) to stop retry storm
                    get_adapters().pubsub.publish_dlq(
                        {"raw_message": msg, "error": str(exc)},
                        reason="MALFORMED_PUBSUB_DATA",
                    )
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Malformed Pub/Sub message data: {exc}",
                    ) from exc

            bucket = decoded.get("bucket") or attrs.get("bucketId")
            name = decoded.get("name") or attrs.get("objectId")
            if not bucket or not name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Missing bucket or object name in Pub/Sub notification",
                )
            notification = GCSNotification(
                bucket=bucket,
                name=name,
                generation=str(decoded.get("generation") or attrs.get("objectGeneration") or "") or None,
                content_type=decoded.get("contentType"),
                size=int(decoded["size"]) if decoded.get("size") else None,
                md5_hash=decoded.get("md5Hash"),
                time_created=decoded.get("timeCreated"),
                trace_id=x_cloud_trace_context or attrs.get("trace_id"),
            )
            return svc.process_gcs_notification(notification)

        # 2. Eventarc Storage CloudEvent payload directly containing bucket/name
        if "bucket" in body and "name" in body:
            notification = GCSNotification(
                bucket=body["bucket"],
                name=body["name"],
                generation=str(body.get("generation")) if body.get("generation") else None,
                content_type=body.get("contentType"),
                size=int(body["size"]) if body.get("size") else None,
                md5_hash=body.get("md5Hash"),
                time_created=body.get("timeCreated"),
                trace_id=x_cloud_trace_context,
            )
            return svc.process_gcs_notification(notification)

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unrecognized Pub/Sub or Eventarc notification format",
        )

    return app


app = create_app()
