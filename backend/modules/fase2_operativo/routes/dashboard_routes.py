from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Dashboard
CAB-003 | EDARSA HUB - Fase 2A / 2B.4
PROTEGIDO CON RBAC (Fase 3.1)

Expone KPIs, resúmenes y alertas vía HTTP.
Incluye métricas de SLA.

Permisos requeridos:
- Todos los endpoints requieren autenticación y filtran por empresas_permitidas del usuario
"""
from fastapi import APIRouter, HTTPException, Depends, Query
from typing import Dict, Any, Optional
from ..services.operativo_service import OperativoService
from ..services.workflow_service import WorkflowService
from ..services.tarea_service import TareaService
from ..services.sla_service import get_sla_service
from ..db_utils import get_database

# RBAC - Fase 3.1 + M6 Paquete 1 Seguridad P0
from core.rbac.middleware import require_explicit_permission
from core.corporate_filters.request_resolver import resolve_unidad_scope

router = APIRouter()


def get_db():
    """Obtiene conexión a la base de datos."""
    return get_database()


async def _resolve_dashboard_workflow_uuids(db, scope):
    if getattr(scope, "access_denied", False):
        return []
    if scope.effective_server_ids is not None:
        if len(scope.effective_server_ids) == 0:
            return []
        workflow_svc = WorkflowService(db)
        return await workflow_svc.get_uuids_by_servers(
            server_ids=scope.effective_server_ids,
            sucursal_ids=scope.sucursal_labels,
        )
    return None


@router.get("/resumen")
async def obtener_resumen_dashboard(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    server_id: Optional[str] = Query(None, description="DEPRECATED: usar 'unidad'."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad, server_id_legacy=server_id)
        operativo_svc = OperativoService(db)
        return await operativo_svc.obtener_resumen_dashboard(
            server_ids=[] if getattr(scope, "access_denied", False) else scope.effective_server_ids,
            sucursal_ids=scope.sucursal_labels,
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/alertas")
async def obtener_alertas(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    server_id: Optional[str] = Query(None, description="DEPRECATED: usar 'unidad'."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad, server_id_legacy=server_id)
        operativo_svc = OperativoService(db)
        alertas = await operativo_svc.obtener_alertas_activas(
            server_ids=[] if getattr(scope, "access_denied", False) else scope.effective_server_ids,
            sucursal_ids=scope.sucursal_labels,
        )
        return {
            "alertas": alertas,
            "total": len(alertas),
            "tiene_alertas_criticas": any(a["severidad"] == "ALTA" for a in alertas),
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/workflows/por-estado")
async def obtener_workflows_por_estado(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad)
        workflow_svc = WorkflowService(db)
        resumen = await workflow_svc.resumen_por_estado(
            server_ids=[] if getattr(scope, "access_denied", False) else scope.effective_server_ids,
            sucursal_ids=scope.sucursal_labels,
        )
        return {"por_estado": resumen, "total": sum(resumen.values()) if resumen else 0}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/tareas/por-estado")
async def obtener_tareas_por_estado(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad)
        workflow_uuids = await _resolve_dashboard_workflow_uuids(db, scope)
        tarea_svc = TareaService(db)
        resumen = await tarea_svc.resumen_por_estado(workflow_ids=workflow_uuids)
        return {"por_estado": resumen, "total": sum(resumen.values()) if resumen else 0}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/tareas/vencidas/conteo")
async def obtener_conteo_tareas_vencidas(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("TAREAS_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad)
        workflow_uuids = await _resolve_dashboard_workflow_uuids(db, scope)
        tarea_svc = TareaService(db)
        vencidas = await tarea_svc.obtener_tareas_vencidas(workflow_ids=workflow_uuids)
        return {"tareas_vencidas": len(vencidas), "detalle": vencidas[:10] if vencidas else []}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/kpis")
async def obtener_kpis(
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica."),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER"))
):
    try:
        db = get_db()
        scope = await resolve_unidad_scope(current_user, unidad=unidad)
        eff_servers = [] if getattr(scope, "access_denied", False) else scope.effective_server_ids
        workflow_uuids = await _resolve_dashboard_workflow_uuids(db, scope)

        workflow_svc = WorkflowService(db)
        tarea_svc = TareaService(db)
        sla_svc = get_sla_service(db)

        workflows_por_estado = await workflow_svc.resumen_por_estado(
            server_ids=eff_servers,
            sucursal_ids=scope.sucursal_labels,
        )
        tareas_por_estado = await tarea_svc.resumen_por_estado(workflow_ids=workflow_uuids)
        tareas_vencidas = await tarea_svc.obtener_tareas_vencidas(workflow_ids=workflow_uuids)
        metricas_sla = await sla_svc.obtener_metricas_globales(workflow_ids=workflow_uuids)

        total_workflows = sum(workflows_por_estado.values()) if workflows_por_estado else 0
        cerrados = workflows_por_estado.get("CERRADO", 0)
        return {
            "total_workflows": total_workflows,
            "workflows_cerrados": cerrados,
            "workflows_activos": total_workflows - cerrados,
            "workflows_pendientes_asignacion": workflows_por_estado.get("PENDIENTE_ASIGNACION", 0),
            "workflows_en_auditoria": workflows_por_estado.get("EN_AUDITORIA", 0),
            "workflows_escalados": workflows_por_estado.get("ESCALADO", 0),
            "tareas_pendientes": tareas_por_estado.get("PENDIENTE", 0) + tareas_por_estado.get("EN_PROGRESO", 0),
            "tareas_vencidas": len(tareas_vencidas),
            "tasa_cierre": round(cerrados / total_workflows * 100, 2) if total_workflows > 0 else 0,
            "sla": {
                "cumplimiento_porcentaje": metricas_sla["cumplimiento"]["porcentaje"],
                "tareas_en_tiempo": metricas_sla["activas"]["por_estado"].get("EN_TIEMPO", 0),
                "tareas_advertencia": metricas_sla["activas"]["por_estado"].get("ADVERTENCIA", 0),
                "tareas_urgentes": metricas_sla["activas"]["por_estado"].get("URGENTE", 0),
                "tareas_vencidas_sla": metricas_sla["activas"]["por_estado"].get("VENCIDA", 0),
                "promedio_respuesta_horas": metricas_sla["tiempos_promedio"]["respuesta_horas"],
                "promedio_resolucion_horas": metricas_sla["tiempos_promedio"]["resolucion_horas"],
            },
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")
