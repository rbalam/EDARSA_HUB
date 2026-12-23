from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Tareas
CAB-003 | EDARSA HUB - Fase 2A
PROTEGIDO CON RBAC Y AISLAMIENTO FAIL-CLOSED (P0-RBAC-05)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional, Dict, Any
from ..services.tarea_service import (
    TareaService,
    TareaNoEncontradaError,
    TareaYaCompletadaError,
)
from ..services.workflow_service import WorkflowService
from ..api_schemas import (
    TareaCreateRequest,
    TareaAsignarRequest,
    TareaReasignarRequest,
    OperacionResponse,
)
from ..schemas.enums import EstadoTarea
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


async def _require_tarea_scope(db, current_user: Dict[str, Any], permission: str, *, workflow_id: str = None, tarea_id: str = None):
    wid = workflow_id
    if not wid and tarea_id:
        t = await TareaService(db).obtener_tarea(tarea_id)
        if not t:
            raise HTTPException(status_code=404, detail=f"Tarea no encontrada: {tarea_id}")
        wid = t.get("workflow_id")
    wf = await WorkflowService(db).obtener_workflow_completo(str(wid or ""))
    await require_workflow_object_scope(current_user, permission, wf)


async def _filter_tareas_scope(db, current_user: Dict[str, Any], permission: str, tareas: list):
    wf_svc = WorkflowService(db)
    wf_map = {}
    for t in tareas or []:
        wid = str(t.get("workflow_id") or "").strip()
        if wid and wid not in wf_map:
            wf_map[wid] = await wf_svc.obtener_workflow_completo(wid)
    return filter_records_by_workflow_scope(current_user, permission, tareas, workflows_by_id=wf_map)


@router.post("", response_model=OperacionResponse, status_code=201)
async def crear_tarea(
    request: TareaCreateRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_CREAR")),
):
    """Crea una nueva tarea para un workflow tras validar permiso y scope."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "TAREAS_CREAR", workflow_id=request.workflow_id)
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.crear_tarea(
            workflow_id=request.workflow_id,
            tipo_tarea=request.tipo_tarea,
            usuario_asignado_id=request.usuario_asignado_id,
        )
        return OperacionResponse(success=True, message="Tarea creada exitosamente", data=tarea)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/{tarea_id}")
async def obtener_tarea(
    tarea_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_VER")),
):
    """Obtiene una tarea por su ID validando permiso y alcance de unidad."""
    try:
        db = get_db()
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.obtener_tarea(tarea_id)
        if not tarea:
            raise HTTPException(status_code=404, detail=f"Tarea no encontrada: {tarea_id}")
        await _require_tarea_scope(db, current_user, "TAREAS_VER", workflow_id=str(tarea.get("workflow_id") or ""))
        return tarea
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("")
async def listar_tareas(
    usuario_id: Optional[str] = Query(None, description="Filtrar por usuario asignado"),
    workflow_id: Optional[str] = Query(None, description="Filtrar por workflow"),
    estado: Optional[EstadoTarea] = Query(None, description="Filtrar por estado"),
    vencidas: bool = Query(False, description="Solo tareas vencidas"),
    pendientes: bool = Query(False, description="Solo tareas pendientes"),
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    server_id: Optional[str] = Query(None, description="DEPRECATED: usar 'unidad'."),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_VER")),
):
    """Lista tareas aplicando permiso TAREAS_VER y aislamiento fail-closed por unidad."""
    try:
        db = get_db()
        tarea_svc = TareaService(db)
        from core.corporate_filters.request_resolver import resolve_unidad_scope
        workflow_uuids = None
        if unidad or server_id:
            scope = await resolve_unidad_scope(current_user, unidad=unidad, server_id_legacy=server_id)
            if scope.access_denied:
                return {"items": [], "total": 0}
            workflow_uuids = await WorkflowService(db).get_uuids_by_servers(
                server_ids=scope.effective_server_ids,
                sucursal_ids=scope.sucursal_labels,
            )

        if workflow_id:
            await _require_tarea_scope(db, current_user, "TAREAS_VER", workflow_id=workflow_id)
            tareas = await tarea_svc.obtener_tareas_workflow(workflow_id)
            return {"items": tareas, "total": len(tareas)}
        if vencidas:
            tareas = await tarea_svc.obtener_tareas_vencidas(workflow_ids=workflow_uuids)
        elif usuario_id:
            tareas = await tarea_svc.obtener_tareas_por_usuario(usuario_id, solo_pendientes=pendientes)
        else:
            tareas = await tarea_svc.obtener_tareas_pendientes(limit, workflow_ids=workflow_uuids)
        scoped = await _filter_tareas_scope(db, current_user, "TAREAS_VER", tareas)
        return {"items": scoped, "total": len(scoped)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.patch("/{tarea_id}/asignar", response_model=OperacionResponse)
async def asignar_tarea(
    tarea_id: str,
    request: TareaAsignarRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Asigna una tarea validando permiso, scope y actor autenticado."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "WORKFLOW_GESTIONAR", tarea_id=tarea_id)
        actor_id = get_authenticated_actor_id(current_user)
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.asignar_tarea(
            tarea_id=tarea_id,
            usuario_asignado_id=request.usuario_asignado_id,
            asignado_por_id=actor_id,
            fecha_limite=request.fecha_limite,
        )
        return OperacionResponse(success=True, message="Tarea asignada exitosamente", data=tarea)
    except HTTPException:
        raise
    except TareaNoEncontradaError:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.patch("/{tarea_id}/reasignar", response_model=OperacionResponse)
async def reasignar_tarea(
    tarea_id: str,
    request: TareaReasignarRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Reasigna una tarea validando permiso, scope y actor autenticado."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "WORKFLOW_GESTIONAR", tarea_id=tarea_id)
        actor_id = get_authenticated_actor_id(current_user)
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.reasignar_tarea(
            tarea_id=tarea_id,
            usuario_nuevo_id=request.usuario_nuevo_id,
            motivo=request.motivo,
            cambiado_por_id=actor_id,
        )
        return OperacionResponse(success=True, message="Tarea reasignada exitosamente", data=tarea)
    except HTTPException:
        raise
    except TareaNoEncontradaError:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TareaYaCompletadaError:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.patch("/{tarea_id}/completar", response_model=OperacionResponse)
async def completar_tarea(
    tarea_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Marca una tarea como completada tras validar permiso y scope."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "WORKFLOW_GESTIONAR", tarea_id=tarea_id)
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.completar_tarea(tarea_id)
        return OperacionResponse(success=True, message="Tarea completada exitosamente", data=tarea)
    except HTTPException:
        raise
    except TareaNoEncontradaError:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TareaYaCompletadaError:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.patch("/{tarea_id}/en-progreso", response_model=OperacionResponse)
async def marcar_en_progreso(
    tarea_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Marca una tarea en progreso tras validar permiso y scope."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "WORKFLOW_GESTIONAR", tarea_id=tarea_id)
        tarea_svc = TareaService(db)
        tarea = await tarea_svc.marcar_en_progreso(tarea_id)
        return OperacionResponse(success=True, message="Tarea marcada en progreso", data=tarea)
    except HTTPException:
        raise
    except TareaNoEncontradaError:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/{tarea_id}/historial")
async def obtener_historial_tarea(
    tarea_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_VER")),
):
    """Obtiene historial de asignaciones de una tarea tras validar permiso y scope."""
    try:
        db = get_db()
        await _require_tarea_scope(db, current_user, "TAREAS_VER", tarea_id=tarea_id)
        tarea_svc = TareaService(db)
        historial = await tarea_svc.obtener_historial_tarea(tarea_id)
        return {"historial": historial, "total": len(historial)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.post("/marcar-vencidas", response_model=OperacionResponse)
async def marcar_tareas_vencidas(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Marca tareas vencidas dentro del alcance de unidad autorizado (fail-closed)."""
    try:
        db = get_db()
        from core.corporate_filters.request_resolver import resolve_unidad_scope
        scope = await resolve_unidad_scope(current_user, unidad=unidad)
        if getattr(scope, "access_denied", False):
            workflow_uuids = []
        elif scope.effective_server_ids is not None:
            wf_svc = WorkflowService(db)
            workflow_uuids = await wf_svc.get_uuids_by_servers(
                server_ids=scope.effective_server_ids,
                sucursal_ids=scope.sucursal_labels,
            )
        else:
            workflow_uuids = None
        tarea_svc = TareaService(db)
        cantidad = await tarea_svc.marcar_vencidas(workflow_ids=workflow_uuids)
        return OperacionResponse(
            success=True,
            message=f"{cantidad} tareas marcadas como vencidas",
            data={"tareas_marcadas": cantidad},
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")
