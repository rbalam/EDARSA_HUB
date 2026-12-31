from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Auditoría
CAB-003 | EDARSA HUB - Fase 2A
PROTEGIDO CON RBAC Y AISLAMIENTO FAIL-CLOSED (P0-RBAC-02)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional, Dict, Any
from ..services.auditoria_service import (
    AuditoriaService,
    WorkflowNoEnAuditoriaError,
    DecisionInvalidaError,
)
from ..services.operativo_service import OperativoService
from ..services.workflow_service import WorkflowService
from ..api_schemas import DecisionAuditoriaRequest, OperacionResponse
from ..schemas.enums import DecisionAuditoria
from ..db_utils import get_database
from ..access import (
    require_workflow_object_scope,
    filter_records_by_workflow_scope,
    get_authenticated_actor_id,
)

from core.rbac.middleware import require_explicit_permission

router = APIRouter()


def get_db():
    """Obtiene conexión a la base de datos."""
    return get_database()


async def _require_workflow_scope(db, current_user: Dict[str, Any], permission: str, workflow_id: str):
    wf = await WorkflowService(db).obtener_workflow_completo(workflow_id)
    await require_workflow_object_scope(current_user, permission, wf)
    return wf


async def _filter_decisiones_by_scope(db, current_user: Dict[str, Any], permission: str, decisiones: list):
    wf_svc = WorkflowService(db)
    wf_map = {}
    for dec in decisiones or []:
        wid = str(dec.get("workflow_id") or "").strip()
        if wid and wid not in wf_map:
            wf_map[wid] = await wf_svc.obtener_workflow_completo(wid)
    return filter_records_by_workflow_scope(current_user, permission, decisiones, workflows_by_id=wf_map)


@router.post("/decisiones", response_model=OperacionResponse, status_code=201)
async def registrar_decision(
    request: DecisionAuditoriaRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_GESTIONAR")),
):
    """Registra una decisión de auditoría con permiso explícito, scope de unidad y actor autenticado."""
    try:
        db = get_db()
        await _require_workflow_scope(db, current_user, "AUDITORIAS_GESTIONAR", request.workflow_id)
        auditor_id = get_authenticated_actor_id(current_user)
        from ..services.justificacion_service import JustificacionService
        justificaciones_wf = await JustificacionService(db).obtener_justificaciones_workflow(request.workflow_id)
        audit_svc = AuditoriaService(db)
        decision = await audit_svc.registrar_decision(
            workflow_id=request.workflow_id,
            decision=request.decision,
            comentarios_auditor=request.comentarios_auditor,
            usuario_auditor_id=auditor_id,
            requiere_accion_adicional=request.requiere_accion_adicional,
            justificaciones_workflow=justificaciones_wf,
        )
        return OperacionResponse(
            success=True,
            message=f"Decisión {request.decision.value} registrada exitosamente",
            data=decision,
        )
    except HTTPException:
        raise
    except (WorkflowNoEnAuditoriaError, DecisionInvalidaError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:240] or "Decisión de auditoría inválida")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.post("/decisiones/procesar", response_model=OperacionResponse)
async def procesar_decision_completa(
    request: DecisionAuditoriaRequest,
    tarea_id: str = Query(..., description="ID de la tarea de auditoría a completar"),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_GESTIONAR")),
):
    """Procesa decisión de auditoría validando permiso, scope y actor autenticado."""
    try:
        db = get_db()
        await _require_workflow_scope(db, current_user, "AUDITORIAS_GESTIONAR", request.workflow_id)
        auditor_id = get_authenticated_actor_id(current_user)
        operativo_svc = OperativoService(db)
        resultado = await operativo_svc.procesar_decision_auditoria(
            workflow_id=request.workflow_id,
            tarea_id=tarea_id,
            decision=request.decision,
            comentarios=request.comentarios_auditor,
            auditor_id=auditor_id,
            requiere_accion=request.requiere_accion_adicional,
        )
        return OperacionResponse(
            success=True,
            message=f"Decisión procesada: {request.decision.value}",
            data=resultado,
        )
    except HTTPException:
        raise
    except (WorkflowNoEnAuditoriaError, DecisionInvalidaError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:240] or "Decisión de auditoría inválida")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/decisiones/{decision_id}")
async def obtener_decision(
    decision_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Obtiene una decisión de auditoría por su ID dentro del alcance autorizado."""
    try:
        db = get_db()
        audit_svc = AuditoriaService(db)
        decision = await audit_svc.obtener_decision(decision_id)
        if not decision:
            raise HTTPException(status_code=404, detail=f"Decisión no encontrada: {decision_id}")
        await _require_workflow_scope(db, current_user, "AUDITORIAS_VER", str(decision.get("workflow_id") or ""))
        return decision
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/workflow/{workflow_id}/decisiones")
async def obtener_decisiones_workflow(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Obtiene decisiones de auditoría de un workflow tras validar permiso y scope."""
    try:
        db = get_db()
        await _require_workflow_scope(db, current_user, "AUDITORIAS_VER", workflow_id)
        audit_svc = AuditoriaService(db)
        decisiones = await audit_svc.obtener_decisiones_workflow(workflow_id)
        return {"items": decisiones, "total": len(decisiones)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/workflow/{workflow_id}/ultima-decision")
async def obtener_ultima_decision(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Obtiene la última decisión de auditoría de un workflow dentro del alcance autorizado."""
    try:
        db = get_db()
        await _require_workflow_scope(db, current_user, "AUDITORIAS_VER", workflow_id)
        audit_svc = AuditoriaService(db)
        decision = await audit_svc.obtener_ultima_decision(workflow_id)
        if not decision:
            return {"decision": None, "message": "No hay decisiones para este workflow"}
        return decision
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/pendientes")
async def obtener_pendientes_auditoria(
    limit: int = Query(50, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Obtiene workflows pendientes de auditoría filtrados por alcance de unidad."""
    try:
        db = get_db()
        audit_svc = AuditoriaService(db)
        workflows = await audit_svc.obtener_workflows_pendientes_auditoria(limit)
        scoped = filter_records_by_workflow_scope(current_user, "AUDITORIAS_VER", workflows)
        return {"items": scoped, "total": len(scoped)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/resumen")
async def obtener_resumen_auditoria(
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Obtiene resumen de auditoría restringido por alcance de unidad."""
    try:
        db = get_db()
        audit_svc = AuditoriaService(db)
        pendientes = await audit_svc.obtener_workflows_pendientes_auditoria()
        scoped_pendientes = filter_records_by_workflow_scope(current_user, "AUDITORIAS_VER", pendientes)
        todas_decisiones = await audit_svc.listar_decisiones(limit=500)
        scoped_decisiones = await _filter_decisiones_by_scope(db, current_user, "AUDITORIAS_VER", todas_decisiones)
        resumen = {}
        for dec in scoped_decisiones:
            k = dec.get("decision") or "DESCONOCIDA"
            resumen[k] = resumen.get(k, 0) + 1
        return {
            "decisiones_por_tipo": resumen,
            "workflows_pendientes_auditoria": len(scoped_pendientes),
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("")
async def listar_decisiones(
    workflow_id: Optional[str] = Query(None, description="Filtrar por workflow"),
    auditor_id: Optional[str] = Query(None, description="Filtrar por auditor"),
    decision: Optional[DecisionAuditoria] = Query(None, description="Filtrar por tipo de decisión"),
    limit: int = Query(50, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_VER")),
):
    """Lista decisiones de auditoría aplicando aislamiento de unidad."""
    try:
        db = get_db()
        audit_svc = AuditoriaService(db)
        if workflow_id:
            await _require_workflow_scope(db, current_user, "AUDITORIAS_VER", workflow_id)
            decisiones = await audit_svc.obtener_decisiones_workflow(workflow_id)
            return {"items": decisiones, "total": len(decisiones)}
        if auditor_id:
            decisiones = await audit_svc.listar_por_auditor(auditor_id, limit)
            scoped = await _filter_decisiones_by_scope(db, current_user, "AUDITORIAS_VER", decisiones)
            return {"items": scoped, "total": len(scoped)}
        if decision:
            decisiones = await audit_svc.listar_por_decision(decision, limit)
            scoped = await _filter_decisiones_by_scope(db, current_user, "AUDITORIAS_VER", decisiones)
            return {"items": scoped, "total": len(scoped)}
        return {"items": [], "total": 0, "message": "Proporcione al menos un filtro"}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")
