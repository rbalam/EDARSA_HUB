"""Rutas de revisión y aprobación del Worker Console (solo RBAC_ADMIN)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.rbac.middleware import require_explicit_permission

from . import governance_review as G
from . import r1_restore as R1
from .convergence import convergence_status

router = APIRouter(prefix="/worker/console/governance", tags=["worker-console-governance"])
RBAC_ADMIN = require_explicit_permission("RBAC_ADMIN")


class DecisionBody(BaseModel):
    action: str = Field(min_length=3, max_length=20)
    reason: str = Field(min_length=12, max_length=500)
    job_id: Optional[str] = Field(default=None, max_length=160)
    authorization_ref: Optional[str] = Field(default=None, max_length=160)


def _run(fn, *args):
    try:
        return fn(*args)
    except G.GovernanceError as exc:
        raise HTTPException(status_code=exc.status, detail={"error": exc.code, "diagnostic": exc.detail}) from exc


@router.get("/review-requests")
def review_requests(current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(G.list_review_requests)


@router.post("/review-requests/{request_key}/submit")
def submit_review_request(request_key: str, current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(G.submit_review_request, request_key, current_user)


@router.get("/escalated")
def escalated(current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(G.list_escalated)


@router.post("/escalated/{handoff_id}/decision")
def decide(handoff_id: str, body: DecisionBody = Body(...), current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(G.decide_escalated, handoff_id, body.action, body.model_dump(), current_user)


@router.get("/r1")
def r1_status(current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(R1.status, current_user)


@router.post("/r1/approve/{domain}")
def r1_approve(domain: str, current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(R1.approve, domain, current_user)


@router.post("/r1/post-review/{role}")
def r1_post_review(role: str, current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(R1.complete_post_review, role, current_user)


@router.post("/r1/execute")
def r1_execute(request: Request, current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return _run(R1.execute, current_user, request.client.host if request.client else None)


@router.get("/convergence")
def convergence(current_user: dict = Depends(RBAC_ADMIN)) -> Dict[str, Any]:
    return convergence_status()
