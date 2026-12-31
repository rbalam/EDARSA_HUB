from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Justificaciones
CAB-003 | EDARSA HUB - Fase 2A
PROTEGIDO CON RBAC Y AISLAMIENTO FAIL-CLOSED (P0-RBAC-03)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional, Dict, Any
from ..services.justificacion_service import (
    JustificacionService,
    JustificacionInvalidaError,
    EvidenciaRequeridaError,
    JustificacionYaExisteError,
)
from ..services.operativo_service import OperativoService
from ..services.workflow_service import WorkflowService
from ..api_schemas import JustificacionCreateRequest, OperacionResponse
from ..schemas.enums import TipoJustificacion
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


async def _require_wf_scope(db, current_user: Dict[str, Any], permission: str, workflow_id: str):
    wf = await WorkflowService(db).obtener_workflow_completo(workflow_id)
    await require_workflow_object_scope(current_user, permission, wf)
    return wf


async def _filter_by_wf_scope(db, current_user: Dict[str, Any], permission: str, items: list):
    wf_svc = WorkflowService(db)
    wf_map = {}
    for item in items or []:
        wid = str(item.get("workflow_id") or "").strip()
        if wid and wid not in wf_map:
            wf_map[wid] = await wf_svc.obtener_workflow_completo(wid)
    return filter_records_by_workflow_scope(current_user, permission, items, workflows_by_id=wf_map)


@router.post("", response_model=OperacionResponse, status_code=201)
async def registrar_justificacion(
    request: JustificacionCreateRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Registra una justificación con permiso explícito, scope de unidad y actor autenticado."""
    try:
        db = get_db()
        await _require_wf_scope(db, current_user, "WORKFLOW_GESTIONAR", request.workflow_id)
        actor_id = get_authenticated_actor_id(current_user)
        operativo_svc = OperativoService(db)
        resultado = await operativo_svc.registrar_justificacion_y_verificar(
            workflow_id=request.workflow_id,
            diferencia_id=request.diferencia_id,
            texto_justificacion=request.texto_justificacion,
            usuario_justificador_id=actor_id,
            evidencia_documental=request.evidencia_documental,
            cantidad_justificada=request.cantidad_justificada,
        )
        return OperacionResponse(
            success=True,
            message="Justificación registrada exitosamente",
            data=resultado,
        )
    except HTTPException:
        raise
    except (JustificacionInvalidaError, EvidenciaRequeridaError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:240] or "Justificación inválida")
    except JustificacionYaExisteError as exc:
        raise HTTPException(status_code=409, detail=str(exc)[:240] or "Ya existe una justificación para esta diferencia")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/umbral")
async def obtener_umbral_justificacion(
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Obtiene el umbral actual para determinar tipo de justificación."""
    try:
        db = get_db()
        just_svc = JustificacionService(db)
        umbral = await just_svc.obtener_umbral_actual()
        return {"umbral_justificacion_simple": umbral, "moneda": "MXN"}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/{justificacion_id}")
async def obtener_justificacion(
    justificacion_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Obtiene una justificación por su ID validando alcance de unidad."""
    try:
        db = get_db()
        just_svc = JustificacionService(db)
        justificacion = await just_svc.obtener_justificacion(justificacion_id)
        if not justificacion:
            raise HTTPException(status_code=404, detail=f"Justificación no encontrada: {justificacion_id}")
        await _require_wf_scope(db, current_user, "WORKFLOW_VER", str(justificacion.get("workflow_id") or ""))
        return justificacion
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("")
async def listar_justificaciones(
    workflow_id: Optional[str] = Query(None, description="Filtrar por workflow"),
    diferencia_id: Optional[str] = Query(None, description="Filtrar por diferencia"),
    usuario_id: Optional[str] = Query(None, description="Filtrar por usuario"),
    tipo: Optional[TipoJustificacion] = Query(None, description="Filtrar por tipo"),
    limit: int = Query(50, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Lista justificaciones filtradas por alcance de unidad."""
    try:
        db = get_db()
        just_svc = JustificacionService(db)
        if workflow_id:
            await _require_wf_scope(db, current_user, "WORKFLOW_VER", workflow_id)
            justificaciones = await just_svc.obtener_justificaciones_workflow(workflow_id)
            return {"items": justificaciones, "total": len(justificaciones)}
        if diferencia_id:
            justificaciones = await just_svc.obtener_justificaciones_diferencia(diferencia_id)
            scoped = await _filter_by_wf_scope(db, current_user, "WORKFLOW_VER", justificaciones)
            return {"items": scoped, "total": len(scoped)}
        if usuario_id:
            justificaciones = await just_svc.listar_por_usuario(usuario_id, limit)
            scoped = await _filter_by_wf_scope(db, current_user, "WORKFLOW_VER", justificaciones)
            return {"items": scoped, "total": len(scoped)}
        if tipo:
            justificaciones = await just_svc.listar_por_tipo(tipo, limit)
            scoped = await _filter_by_wf_scope(db, current_user, "WORKFLOW_VER", justificaciones)
            return {"items": scoped, "total": len(scoped)}
        return {"items": [], "total": 0, "message": "Proporcione al menos un filtro"}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/workflow/{workflow_id}")
async def obtener_justificaciones_workflow(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Obtiene todas las justificaciones de un workflow tras validar alcance."""
    try:
        db = get_db()
        await _require_wf_scope(db, current_user, "WORKFLOW_VER", workflow_id)
        just_svc = JustificacionService(db)
        justificaciones = await just_svc.obtener_justificaciones_workflow(workflow_id)
        return {"items": justificaciones, "total": len(justificaciones)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.post("/workflow/{workflow_id}/verificar")
async def verificar_justificaciones_workflow(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Verifica si todas las diferencias de un workflow tienen justificación tras validar alcance."""
    try:
        db = get_db()
        await _require_wf_scope(db, current_user, "WORKFLOW_VER", workflow_id)
        just_svc = JustificacionService(db)
        return await just_svc.verificar_workflow_completamente_justificado(workflow_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.post("/determinar-tipo")
async def determinar_tipo_justificacion(
    diferencia_valor: float,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Determina tipo de justificación requerida para un monto dado."""
    try:
        db = get_db()
        just_svc = JustificacionService(db)
        tipo = await just_svc.determinar_tipo_justificacion(diferencia_valor)
        umbral = await just_svc.obtener_umbral_actual()
        return {
            "diferencia_valor": diferencia_valor,
            "tipo_requerido": tipo.value,
            "umbral_aplicado": umbral,
            "requiere_evidencia": tipo == TipoJustificacion.COMPLETA,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")
