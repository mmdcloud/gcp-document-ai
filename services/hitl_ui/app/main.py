"""FastAPI backend + UI serving the Accounts Payable HITL Review Console."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.responses import HTMLResponse

from services.hitl_ui.app.service import HITLReviewService, HITLValidationError
from shared.adapters.gcp import build_gcp_adapters
from shared.adapters.interfaces import AdapterBundle
from shared.adapters.memory import build_memory_adapters
from shared.config import Settings, get_settings
from shared.models import (
    HITLDecisionRequest,
    HITLDecisionResponse,
    HITLReviewItem,
    ProcessingStatus,
)

_TEMPLATE_PATH = Path(__file__).parent / "templates" / "index.html"


def create_app(
    settings: Optional[Settings] = None,
    adapters: Optional[AdapterBundle] = None,
) -> FastAPI:
    cfg = settings or get_settings()
    app = FastAPI(title="AP Invoice HITL Review UI", version="1.0.0")
    app.state.settings = cfg
    app.state.adapters = adapters
    app.state.hitl_service = HITLReviewService(cfg, adapters) if adapters is not None else None

    def get_service() -> HITLReviewService:
        if app.state.adapters is None:
            app.state.adapters = (
                build_memory_adapters()
                if cfg.backend_mode == "memory"
                else build_gcp_adapters(cfg)
            )
        if app.state.hitl_service is None:
            app.state.hitl_service = HITLReviewService(cfg, app.state.adapters)
        return app.state.hitl_service

    @app.get("/healthz")
    def healthz() -> Dict[str, str]:
        return {"status": "ok", "service": "hitl-review-ui", "env": cfg.environment}

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(content=_TEMPLATE_PATH.read_text(encoding="utf-8"))

    @app.get("/api/reviews", response_model=List[HITLReviewItem])
    def list_reviews(
        status_filter: Optional[ProcessingStatus] = Query(default=ProcessingStatus.HITL_PENDING, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
        svc: HITLReviewService = Depends(get_service),
    ) -> List[HITLReviewItem]:
        return svc.list_reviews(status=status_filter, limit=limit)

    @app.get("/api/reviews/{review_id}", response_model=HITLReviewItem)
    def get_review(
        review_id: str,
        svc: HITLReviewService = Depends(get_service),
    ) -> HITLReviewItem:
        item = svc.get_review(review_id)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found")
        return item

    @app.get("/api/reviews/{review_id}/document")
    def get_review_document(
        review_id: str,
        svc: HITLReviewService = Depends(get_service),
    ) -> Response:
        item = svc.get_review(review_id)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found")
        try:
            data, mime_type = svc.fetch_document_bytes(item)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return Response(content=data, media_type=mime_type)

    @app.post("/api/reviews/{review_id}/decision", response_model=HITLDecisionResponse)
    def submit_decision(
        review_id: str,
        decision: HITLDecisionRequest,
        svc: HITLReviewService = Depends(get_service),
    ) -> HITLDecisionResponse:
        try:
            return svc.submit_decision(review_id, decision)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except HITLValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"message": str(exc), "failure_reasons": exc.failure_reasons},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return app


app = create_app()
