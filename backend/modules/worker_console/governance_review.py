"""Revisiones del Control Plane desde Worker Console: presentar solicitudes, decidir escalados y avisar bloqueos.

Toda mutación se delega al ingress canónico (submit_objective) con la sesión humana; aquí no se valida ni se autoriza nada propio.
"""
from __future__ import annotations

import json
import os
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Mapping

from tools.mirror_sync import worker_cross_domain_handoff as H

REPO_ROOT = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
STATE_ROOT = REPO_ROOT / ".git" / "universal-worker-queue"
REQUESTS_FILE = REPO_ROOT / "memory" / "F3_HANDOFF_REQUESTS_DBA_SECRBAC_20261223.json"
ESCALATED = "ESCALATED_HUMAN_REQUIRED"
from modules.worker_console.escalated_recommendations import recommendation_for

DECISIONS = ("RESOLVER", "DEVOLVER", "REEMPLAZAR")


class GovernanceError(ValueError):
    def __init__(self, code: str, status: int = 400, detail: Any = None):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail


def _load_handoffs() -> List[Dict[str, Any]]:
    out = []
    for path in sorted(H.handoffs_dir(STATE_ROOT).glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("handoff_id"):
            out.append(doc)
    return out


def _dom(value: Any) -> str:
    return str(value or "").strip().upper()


def _is_active_edge(h: Mapping[str, Any]) -> bool:
    return _dom(h.get("lifecycle_state")) in H.NON_TERMINAL_CYCLE_STATES and h.get("dependency_satisfied") is not True


def blockers_for(source: str, target: str, handoffs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Handoffs activos en algún camino target -> ... -> source (los que el guard de ciclos detectaría)."""
    edges = [h for h in handoffs if _is_active_edge(h)]
    fwd: Dict[str, set] = {}
    rev: Dict[str, set] = {}
    for h in edges:
        fwd.setdefault(_dom(h.get("source_domain")), set()).add(_dom(h.get("target_domain")))
        rev.setdefault(_dom(h.get("target_domain")), set()).add(_dom(h.get("source_domain")))

    def reach(start: str, graph: Dict[str, set]) -> set:
        seen, q = {start}, deque([start])
        while q:
            for nxt in graph.get(q.popleft(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        return seen

    from_target, to_source = reach(target, fwd), reach(source, rev)
    return [
        h for h in edges
        if _dom(h.get("source_domain")) in from_target and _dom(h.get("target_domain")) in to_source
    ]


def _summary(h: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "handoff_id": h.get("handoff_id"),
        "source_domain": h.get("source_domain"),
        "target_domain": h.get("target_domain"),
        "lifecycle_state": h.get("lifecycle_state"),
        "created_at_utc": h.get("created_at_utc"),
    }


def _prepared_requests() -> List[Dict[str, Any]]:
    try:
        data = json.loads(REQUESTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GovernanceError("REVIEW_REQUESTS_FILE_UNAVAILABLE", 503) from exc
    return [r for r in data.get("requests") or [] if isinstance(r, dict) and r.get("request_key")]


def list_review_requests() -> Dict[str, Any]:
    handoffs = _load_handoffs()
    items = []
    for req in _prepared_requests():
        source, target = _dom(req.get("bounded_context")), _dom((req.get("constraints") or {}).get("target_domain"))
        registered = next((h for h in handoffs if h.get("request_key") == req["request_key"]), None)
        blockers = [] if registered else blockers_for(source, target, handoffs)
        items.append({
            "request_key": req["request_key"],
            "source_domain": source,
            "target_domain": target,
            "objective": req.get("objective"),
            "acceptance_criteria": (req.get("constraints") or {}).get("acceptance_criteria") or [],
            "incident_id": (req.get("constraints") or {}).get("incident_id"),
            "status": "REGISTRADA" if registered else ("BLOQUEADA" if blockers else "LISTA"),
            "handoff_id": registered.get("handoff_id") if registered else None,
            "blockers": [_summary(b) for b in blockers],
        })
    return {"items": items, "production_touched": False}


def _submit(payload: Dict[str, Any], current_user: Mapping[str, Any]) -> Dict[str, Any]:
    from modules.worker_ingress.schemas import WorkerObjectiveRequest
    from modules.worker_ingress.service import WorkerIngressError, submit_objective

    body = WorkerObjectiveRequest(**payload).model_dump(exclude_none=True)
    try:
        return submit_objective(body, current_user=current_user)
    except WorkerIngressError as exc:
        raise GovernanceError(str(exc), 422, exc.diagnostic) from exc


def submit_review_request(request_key: str, current_user: Mapping[str, Any]) -> Dict[str, Any]:
    req = next((r for r in _prepared_requests() if r["request_key"] == request_key), None)
    if req is None:
        raise GovernanceError("REVIEW_REQUEST_NOT_FOUND", 404)
    fields = ("objective", "bounded_context", "mode", "capability", "request_key", "constraints")
    return _submit({k: req[k] for k in fields if k in req}, current_user)


def list_escalated() -> Dict[str, Any]:
    handoffs = _load_handoffs()
    blocking: Dict[str, List[str]] = {}
    for req in list_review_requests()["items"]:
        for b in req["blockers"]:
            blocking.setdefault(b["handoff_id"], []).append(req["request_key"])
    items = []
    for h in handoffs:
        if _dom(h.get("lifecycle_state")) != ESCALATED or h.get("dependency_satisfied") is True:
            continue
        items.append({
            **_summary(h),
            "owner_domain": h.get("owner_domain"),
            "requested_capability": h.get("requested_capability"),
            "source_job_id": h.get("source_job_id"),
            "resolution_job_id": h.get("resolution_job_id"),
            "reason": h.get("human_intervention_reason") or h.get("exception_reason"),
            "exception_code": h.get("exception_code"),
            "acceptance_criteria": h.get("acceptance_criteria") or [],
            "blocks_requests": blocking.get(h["handoff_id"], []),
            "recommendation": recommendation_for(h["handoff_id"]),
        })
    items.sort(key=lambda x: (not x["blocks_requests"], str(x.get("created_at_utc") or "")))
    return {"items": items, "blocking_count": sum(1 for i in items if i["blocks_requests"]), "production_touched": False}


def _clean_text(value: Any, field: str, lo: int, hi: int) -> str:
    text = str(value or "").strip()
    if not lo <= len(text) <= hi:
        raise GovernanceError(f"{field.upper()}_INVALID")
    return text


def build_decision_payload(handoff: Mapping[str, Any], action: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    hid, src, tgt = handoff["handoff_id"], _dom(handoff.get("source_domain")), _dom(handoff.get("target_domain"))
    reason = _clean_text(data.get("reason"), "reason", 12, 500)
    if action == "REEMPLAZAR":
        constraints = {
            "handoff_id": hid,
            "superseded_by_job_id": _clean_text(data.get("job_id"), "job_id", 3, 160),
            "reason": reason,
        }
        if str(data.get("authorization_ref") or "").strip():
            constraints["authorization_ref"] = _clean_text(data.get("authorization_ref"), "authorization_ref", 3, 160)
        if handoff.get("source_job_id"):
            constraints["expected_source_job_id"] = handoff["source_job_id"]
        return {
            "objective": f"Reemplazar handoff escalado {hid}: {reason}"[:4000],
            "bounded_context": tgt,
            "mode": "MUTATION",
            "capability": "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
            "request_key": f"{hid}-SUPERSEDE"[:160],
            "constraints": constraints,
        }
    job_id = str(handoff.get("resolution_job_id") or "").strip()
    if not job_id:
        raise GovernanceError("HANDOFF_RESOLUTION_JOB_REQUIRED", 409)
    criteria = [str(c) for c in handoff.get("acceptance_criteria") or [] if str(c).strip()]
    satisfied = action == "RESOLVER"
    assessment: Dict[str, Any] = {"satisfied": satisfied, "summary": reason}
    if satisfied:
        assessment.update(met_criteria=criteria, resolution_stage="RESULT_CERTIFIED")
    else:
        assessment.update(unmet_criteria=criteria, blockers=[reason], resolution_stage="BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED")
    constraints = {"existing_handoff_id": hid, "target_domain": tgt, "resolution_job_id": job_id, "semantic_assessment": assessment}
    if handoff.get("dependency_id"):
        constraints["dependency_id"] = handoff["dependency_id"]
    return {
        "objective": f"{'Resolver' if satisfied else 'Devolver'} handoff escalado {hid}: {reason}"[:4000],
        "bounded_context": src,
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": f"{hid}-{action}-{job_id}"[:160],
        "constraints": constraints,
    }


def decide_escalated(handoff_id: str, action: str, data: Mapping[str, Any], current_user: Mapping[str, Any]) -> Dict[str, Any]:
    action = _dom(action)
    if action not in DECISIONS:
        raise GovernanceError("DECISION_INVALID")
    handoff = H.load_handoff(handoff_id, state_root=STATE_ROOT)
    if not handoff:
        raise GovernanceError("HANDOFF_NOT_FOUND", 404)
    if _dom(handoff.get("lifecycle_state")) != ESCALATED:
        raise GovernanceError("HANDOFF_NOT_ESCALATED", 409)
    return _submit(build_decision_payload(handoff, action, data), current_user)
