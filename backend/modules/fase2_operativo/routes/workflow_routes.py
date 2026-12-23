from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Workflows
CAB-003 | EDARSA HUB - Fase 2A
PROTEGIDO CON RBAC Y AISLAMIENTO EMPRESARIAL FAIL-CLOSED (P0-RBAC-01)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional, List, Dict, Any
from ..services.workflow_service import (
    WorkflowService,
    WorkflowNoEncontradoError,
    TransicionInvalidaError,
    WorkflowYaExisteError,
)
from ..services.operativo_service import OperativoService
from ..api_schemas import (
    WorkflowCreateRequest,
    WorkflowEstadoRequest,
    WorkflowEscalarRequest,
    OperacionResponse,
)
from ..schemas.enums import EstadoWorkflow
from ..db_utils import get_database
from ..access import (
    require_workflow_object_scope,
    filter_records_by_workflow_scope,
    get_authenticated_actor_id,
    get_allowed_unidad_pks,
)

from core.security import get_user_empresas_permitidas, get_servers_for_empresas
from core.rbac.middleware import require_explicit_permission

router = APIRouter()


def get_db():
    """Obtiene conexión a la base de datos."""
    return get_database()


async def get_user_server_ids(current_user: Dict[str, Any]) -> list:
    """Obtiene los server_ids permitidos para el usuario."""
    empresas_permitidas = await get_user_empresas_permitidas(current_user)
    if not empresas_permitidas:
        return []
    return await get_servers_for_empresas(empresas_permitidas)


def _get_authenticated_workflow_actor(current_user: Dict[str, Any]) -> str:
    """Deriva identidad real desde JWT/RBAC, no desde el body del cliente."""
    return get_authenticated_actor_id(current_user)


async def _resolve_procesado_scope_record(procesado_id: str) -> Optional[Dict[str, Any]]:
    """Resuelve server_id y sucursal_id canónicos del folio procesado para validar alcance (fail-closed)."""
    pid = str(procesado_id or "").strip()
    if not pid:
        return None
    try:
        from ..sql_repository import _execute_sql_async
        rows = await _execute_sql_async(
            """
            SELECT TOP 1
                procesado_id,
                server_id,
                sucursal_id,
                almacen_id,
                folio_inventario
            FROM dbo.automatizacion_inventarios_folios_procesados
            WHERE procesado_id = %s
            """,
            (pid,),
        )
        if rows:
            return rows[0]
    except Exception:
        return None
    return None


@router.post("", response_model=OperacionResponse, status_code=201)
async def crear_workflow(
    request: WorkflowCreateRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_CREAR")),
):
    """Crea un nuevo workflow para un folio procesado (requiere WORKFLOW_CREAR y alcance de unidad)."""
    try:
        actor_id = _get_authenticated_workflow_actor(current_user)
        allowed_units = get_allowed_unidad_pks(current_user, ("WORKFLOW_CREAR",))
        if allowed_units is not None:
            procesado_record = await _resolve_procesado_scope_record(request.procesado_id)
            await require_workflow_object_scope(current_user, "WORKFLOW_CREAR", procesado_record)
        db = get_db()
        operativo_svc = OperativoService(db)
        resultado = await operativo_svc.iniciar_workflow_completo(
            procesado_id=request.procesado_id,
            diferencias=request.diferencias or [],
            usuario_asignador_id=actor_id,
            usuario_revisor_id=request.usuario_revisor_id,
        )
        return OperacionResponse(
            success=True,
            message="Workflow creado exitosamente",
            data=resultado,
        )
    except HTTPException:
        raise
    except WorkflowYaExisteError:
        raise HTTPException(status_code=409, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/{workflow_id}")
async def obtener_workflow(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Obtiene un workflow por ID con validacion fail-closed de permiso y unidad."""
    try:
        db = get_db()
        workflow_svc = WorkflowService(db)
        workflow = await workflow_svc.obtener_workflow_completo(workflow_id)
        if not workflow:
            raise HTTPException(status_code=404, detail=f"Workflow no encontrado: {workflow_id}")
        await require_workflow_object_scope(current_user, "WORKFLOW_VER", workflow)
        return workflow
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("")
async def listar_workflows(
    estado: Optional[EstadoWorkflow] = Query(None, description="Filtrar por estado"),
    procesado_id: Optional[str] = Query(None, description="Filtrar por procesado_id"),
    unidad: Optional[str] = Query(None, description="Unidad de negocio canónica (unidad_codigo o id)."),
    server_id: Optional[str] = Query(None, description="DEPRECATED: usar 'unidad'."),
    skip: int = Query(0, ge=0, description="Registros a saltar"),
    limit: int = Query(50, ge=1, le=100, description="Límite de registros"),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Lista workflows aplicando aislamiento por unidad/sucursal fail-closed (incluyendo procesado_id)."""
    try:
        from core.corporate_filters.request_resolver import resolve_unidad_scope
        db = get_db()
        workflow_svc = WorkflowService(db)

        if procesado_id:
            workflow = await workflow_svc.obtener_workflow_por_procesado_id(procesado_id)
            if not workflow:
                return {"items": [], "total": 0}
            await require_workflow_object_scope(current_user, "WORKFLOW_VER", workflow)
            return {"items": [workflow], "total": 1}

        resultado = await workflow_svc.listar_workflows(estado, skip, limit)
        if isinstance(resultado, dict) and isinstance(resultado.get("items"), list):
            scoped_items = filter_records_by_workflow_scope(
                current_user, "WORKFLOW_VER", resultado["items"]
            )
            if unidad or server_id:
                scope = await resolve_unidad_scope(current_user, unidad=unidad, server_id_legacy=server_id)
                target_server = scope.server_id
                labels = {l.lower() for l in (scope.sucursal_labels or [])}

                def _match(w):
                    if scope.access_denied:
                        return False
                    if str(w.get("servidor_id") or w.get("server_id") or "") != str(target_server or ""):
                        return False
                    if labels:
                        return str(w.get("sucursal_id") or "").lower() in labels
                    return True

                scoped_items = [w for w in scoped_items if _match(w)]
            resultado = {"items": scoped_items, "total": len(scoped_items)}
        return resultado
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.patch("/{workflow_id}/estado", response_model=OperacionResponse)
async def cambiar_estado_workflow(
    workflow_id: str,
    request: WorkflowEstadoRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Cambia el estado de un workflow tras validar permiso y alcance de unidad."""
    try:
        db = get_db()
        workflow_svc = WorkflowService(db)
        existente = await workflow_svc.obtener_workflow_completo(workflow_id)
        if not existente:
            raise HTTPException(status_code=404, detail="Workflow no encontrado")
        await require_workflow_object_scope(current_user, "WORKFLOW_GESTIONAR", existente)
        workflow = await workflow_svc.cambiar_estado(
            workflow_id,
            request.nuevo_estado,
            verificar_requisitos_cierre=True,
        )
        return OperacionResponse(
            success=True,
            message=f"Estado cambiado a {request.nuevo_estado.value}",
            data=workflow,
        )
    except HTTPException:
        raise
    except WorkflowNoEncontradoError as exc:
        raise HTTPException(status_code=404, detail=str(exc)[:240] or "Workflow no encontrado")
    except TransicionInvalidaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:240] or "Transición de estado no válida")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.post("/{workflow_id}/escalar", response_model=OperacionResponse)
async def escalar_workflow(
    workflow_id: str,
    request: WorkflowEscalarRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
):
    """Escala un workflow tras validar permiso y alcance de unidad."""
    try:
        db = get_db()
        workflow_svc = WorkflowService(db)
        existente = await workflow_svc.obtener_workflow_completo(workflow_id)
        if not existente:
            raise HTTPException(status_code=404, detail="Workflow no encontrado")
        await require_workflow_object_scope(current_user, "WORKFLOW_GESTIONAR", existente)
        operativo_svc = OperativoService(db)
        usuario_id = _get_authenticated_workflow_actor(current_user)
        resultado = await operativo_svc.escalar_workflow(
            workflow_id=workflow_id,
            motivo=request.motivo,
            usuario_id=usuario_id,
        )
        return OperacionResponse(
            success=True,
            message="Workflow escalado exitosamente",
            data=resultado,
        )
    except HTTPException:
        raise
    except WorkflowNoEncontradoError:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/{workflow_id}/resumen")
async def obtener_resumen_workflow(
    workflow_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
):
    """Obtiene resumen del workflow validando permiso y alcance de unidad."""
    try:
        db = get_db()
        workflow_svc = WorkflowService(db)
        from ..services.justificacion_service import JustificacionService
        workflow = await workflow_svc.obtener_workflow_completo(workflow_id)
        if not workflow:
            raise HTTPException(status_code=404, detail=f"Workflow no encontrado: {workflow_id}")
        await require_workflow_object_scope(current_user, "WORKFLOW_VER", workflow)
        just_svc = JustificacionService(db)
        estado_justificacion = await just_svc.verificar_workflow_completamente_justificado(workflow_id)
        return {
            "workflow": workflow,
            "estado_justificacion": estado_justificacion,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno del servidor")
