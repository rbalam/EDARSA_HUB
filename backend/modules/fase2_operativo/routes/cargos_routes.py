from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Rutas API para Cargos Económicos
CAB-003 | EDARSA HUB - Fase 2C.3

Endpoints REST para gestión del ciclo de vida de cargos económicos.
PROTEGIDOS CON RBAC (Fase 2D)

Endpoints:
- POST /api/v2/cargos                     - Crear propuesta (CARGOS_CREAR)
- GET /api/v2/cargos                      - Listar con filtros (CARGOS_VER)
- GET /api/v2/cargos/pendientes           - Pendientes de autorización (CARGOS_VER)
- GET /api/v2/cargos/aplicados            - Cargos aplicados (CARGOS_VER)
- GET /api/v2/cargos/metricas             - Métricas agregadas (CARGOS_VER)
- GET /api/v2/cargos/elegibilidad/{id}    - Evaluar elegibilidad (CARGOS_VER)
- GET /api/v2/cargos/{id}                 - Obtener cargo (CARGOS_VER)
- GET /api/v2/cargos/{id}/log             - Historial de log (CARGOS_VER)
- POST /api/v2/cargos/{id}/autorizar      - Autorizar cargo (CARGOS_AUTORIZAR)
- POST /api/v2/cargos/{id}/aplicar        - Aplicar cargo (CARGOS_APLICAR)
- POST /api/v2/cargos/{id}/rechazar       - Rechazar cargo (CARGOS_RECHAZAR)
- POST /api/v2/cargos/{id}/revertir       - Revertir cargo (CARGOS_REVERTIR)
- POST /api/v2/cargos/{id}/cancelar       - Cancelar cargo (CARGOS_CANCELAR)
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional
import logging

from ..services.cargos_service import (
    CargosService,
    CargosServiceError,
    ResponsabilidadNoEncontradaError,
    CargoNoEncontradoError,
    CargoYaExisteError,
    NoElegibleParaCargoError,
    TransicionInvalidaError,
    PermisoInsuficienteError,
)
from ..schemas.cargos_schemas import (
    CargoEconomicoCreate,
    CargoAccionRequest,
    CargoReversaRequest,
    CargoEconomicoResponse,
    CargoEconomicoListResponse,
    CargoAccionResponse,
    CargoLogListResponse,
    CargosPendientesResponse,
    CargosAplicadosResponse,
    CargosMetricasResponse,
    ElegibilidadCargoResponse,
)
from ..db_utils import get_database
from ..access import require_cargo_workflow_scope, get_cargos_query_scope

# RBAC - Fase 2D
from core.rbac.middleware import require_permission, require_explicit_permission
from core.rbac_helper_sql import get_role_code

router = APIRouter(prefix="/cargos", tags=["Cargos Económicos"])
logger = logging.getLogger(__name__)


def get_cargos_service():
    """Dependency injection para CargosService."""
    db = get_database()
    return CargosService(db)


def _get_authenticated_cargos_actor(current_user: dict):
    """Deriva identidad real desde JWT/RBAC, no desde el body del cliente."""
    usuario_id = str(
        current_user.get("id")
        or current_user.get("user_id")
        or current_user.get("sub")
        or current_user.get("email")
        or ""
    ).strip()
    usuario_rol = get_role_code(current_user)

    if not usuario_id or not usuario_rol:
        raise HTTPException(
            status_code=403,
            detail="No fue posible resolver identidad RBAC del usuario autenticado"
        )

    return usuario_id, usuario_rol




async def _require_cargo_object_scope(service, current_user, permission_code, *, cargo_id=None, responsabilidad_id=None):
    """Valida referencias persistidas antes de exponer o modificar un objeto."""
    if cargo_id is not None:
        record = await service.cargos_repo.get_by_id(cargo_id)
    elif responsabilidad_id is not None:
        record = await service._obtener_responsabilidad(responsabilidad_id)
    else:
        record = None
    if not record or not record.get("workflow_id"):
        raise HTTPException(status_code=403, detail="No tiene alcance para este registro.")
    workflow = await service.workflow_repo.get_by_id(record["workflow_id"])
    if not workflow or str(workflow.get("id") or workflow.get("_id") or "") != str(record["workflow_id"]):
        raise HTTPException(status_code=403, detail="No tiene alcance para este registro.")
    await require_cargo_workflow_scope(current_user, permission_code, workflow, record)


# ==================== CREACIÓN ====================

@router.post(
    "",
    response_model=CargoAccionResponse,
    summary="Crear propuesta de cargo",
    description="Crea una propuesta de cargo económico desde una responsabilidad aprobada. Requiere permiso CARGOS_CREAR."
)
async def crear_propuesta_cargo(
    request: CargoEconomicoCreate,
    current_user: dict = Depends(require_explicit_permission("CARGOS_CREAR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Crea una propuesta de cargo económico.

    Requiere que la responsabilidad esté en estado APROBADO
    y no tenga controversia activa, exoneración, ni cargo previo.
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_CREAR", responsabilidad_id=request.responsabilidad_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        resultado = await service.crear_propuesta_cargo(
            responsabilidad_id=request.responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario
        )
        return resultado
    except NoElegibleParaCargoError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except ResponsabilidadNoEncontradaError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except CargosServiceError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")


# ==================== CONSULTAS ====================

@router.get(
    "",
    response_model=CargoEconomicoListResponse,
    summary="Listar cargos",
    description="Lista cargos económicos con filtros opcionales. Requiere permiso CARGOS_VER."
)
async def listar_cargos(
    estatus: Optional[str] = Query(None, description="Filtrar por estatus"),
    sucursal_id: Optional[str] = Query(None, description="Filtrar por sucursal"),
    responsable_id: Optional[str] = Query(None, description="Filtrar por responsable"),
    workflow_id: Optional[str] = Query(None, description="Filtrar por workflow"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Lista cargos económicos con filtros opcionales."""
    scope = await get_cargos_query_scope(current_user, "CARGOS_VER")
    resultado = await service.listar_cargos(
        scope=scope,
        estatus=estatus,
        sucursal_id=sucursal_id,
        responsable_id=responsable_id,
        workflow_id=workflow_id,
        skip=skip,
        limit=limit
    )
    return CargoEconomicoListResponse(
        total=resultado["total"],
        items=resultado["items"]
    )


@router.get(
    "/pendientes",
    response_model=CargosPendientesResponse,
    summary="Cargos pendientes",
    description="Lista cargos pendientes de autorización. Requiere permiso CARGOS_VER."
)
async def obtener_pendientes(
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Obtiene cargos pendientes de autorización."""
    scope = await get_cargos_query_scope(current_user, "CARGOS_VER")
    return await service.obtener_pendientes_autorizacion(scope=scope)


@router.get(
    "/aplicados",
    response_model=CargosAplicadosResponse,
    summary="Cargos aplicados",
    description="Lista cargos que han sido aplicados. Requiere permiso CARGOS_VER."
)
async def obtener_aplicados(
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Obtiene cargos aplicados."""
    scope = await get_cargos_query_scope(current_user, "CARGOS_VER")
    return await service.obtener_aplicados(scope=scope)


@router.get(
    "/metricas",
    response_model=CargosMetricasResponse,
    summary="Métricas de cargos",
    description="Obtiene métricas agregadas de cargos económicos. Requiere permiso CARGOS_VER."
)
async def obtener_metricas(
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Obtiene métricas agregadas de cargos."""
    scope = await get_cargos_query_scope(current_user, "CARGOS_VER")
    return await service.obtener_metricas(scope=scope)


@router.get(
    "/elegibilidad/{responsabilidad_id}",
    response_model=ElegibilidadCargoResponse,
    summary="Evaluar elegibilidad",
    description="Evalúa si una responsabilidad es elegible para generar cargo. Requiere permiso CARGOS_VER."
)
async def evaluar_elegibilidad(
    responsabilidad_id: str,
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Evalúa si una responsabilidad es elegible para generar cargo.

    Criterios:
    - Estado APROBADO
    - Sin controversia activa
    - Sin exoneración
    - Sin cargo previo activo
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_VER", responsabilidad_id=responsabilidad_id)
    return await service.evaluar_elegibilidad(responsabilidad_id)


@router.get(
    "/{cargo_id}",
    response_model=CargoEconomicoResponse,
    summary="Obtener cargo",
    description="Obtiene un cargo económico por su ID. Requiere permiso CARGOS_VER."
)
async def obtener_cargo(
    cargo_id: str,
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Obtiene un cargo por su ID."""
    await _require_cargo_object_scope(service, current_user, "CARGOS_VER", cargo_id=cargo_id)
    try:
        return await service.obtener_cargo(cargo_id)
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")


@router.get(
    "/{cargo_id}/log",
    response_model=CargoLogListResponse,
    summary="Historial de cargo",
    description="Obtiene el historial completo de un cargo. Requiere permiso CARGOS_VER."
)
async def obtener_log_cargo(
    cargo_id: str,
    current_user: dict = Depends(require_explicit_permission("CARGOS_VER")),
    service: CargosService = Depends(get_cargos_service)
):
    """Obtiene el historial de log de un cargo."""
    await _require_cargo_object_scope(service, current_user, "CARGOS_VER", cargo_id=cargo_id)
    try:
        return await service.obtener_log_cargo(cargo_id)
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")


# ==================== ACCIONES ====================

@router.post(
    "/{cargo_id}/autorizar",
    response_model=CargoAccionResponse,
    summary="Autorizar cargo",
    description="Autoriza un cargo pendiente (PENDIENTE → AUTORIZADO). Requiere permiso CARGOS_AUTORIZAR."
)
async def autorizar_cargo(
    cargo_id: str,
    request: CargoAccionRequest,
    current_user: dict = Depends(require_explicit_permission("CARGOS_AUTORIZAR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Autoriza un cargo pendiente.

    Validaciones:
    - Cargo debe estar en estado PENDIENTE
    - Usuario debe tener rol suficiente según monto
    - Requiere permiso CARGOS_AUTORIZAR
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_AUTORIZAR", cargo_id=cargo_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        return await service.autorizar_cargo(
            cargo_id=cargo_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except PermisoInsuficienteError as e:
        raise HTTPException(status_code=403, detail="Error interno del servidor")


@router.post(
    "/{cargo_id}/aplicar",
    response_model=CargoAccionResponse,
    summary="Aplicar cargo",
    description="Aplica formalmente un cargo autorizado (AUTORIZADO → APLICADO). Requiere permiso CARGOS_APLICAR."
)
async def aplicar_cargo(
    cargo_id: str,
    request: CargoAccionRequest,
    current_user: dict = Depends(require_explicit_permission("CARGOS_APLICAR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Aplica formalmente un cargo autorizado.

    Este es el punto de no retorno. El cargo queda registrado
    para integración con nómina/ERP.
    Requiere permiso CARGOS_APLICAR.
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_APLICAR", cargo_id=cargo_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        return await service.aplicar_cargo(
            cargo_id=cargo_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except PermisoInsuficienteError as e:
        raise HTTPException(status_code=403, detail="Error interno del servidor")


@router.post(
    "/{cargo_id}/rechazar",
    response_model=CargoAccionResponse,
    summary="Rechazar cargo",
    description="Rechaza un cargo pendiente (PENDIENTE → RECHAZADO). Requiere permiso CARGOS_RECHAZAR."
)
async def rechazar_cargo(
    cargo_id: str,
    request: CargoAccionRequest,
    current_user: dict = Depends(require_explicit_permission("CARGOS_RECHAZAR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Rechaza un cargo pendiente.

    El cargo no procedía según la evaluación.
    Requiere permiso CARGOS_RECHAZAR.
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_RECHAZAR", cargo_id=cargo_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        return await service.rechazar_cargo(
            cargo_id=cargo_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except PermisoInsuficienteError as e:
        raise HTTPException(status_code=403, detail="Error interno del servidor")


@router.post(
    "/{cargo_id}/revertir",
    response_model=CargoAccionResponse,
    summary="Revertir cargo",
    description="Revierte un cargo ya aplicado (APLICADO → REVERTIDO). Requiere permiso CARGOS_REVERTIR."
)
async def revertir_cargo(
    cargo_id: str,
    request: CargoReversaRequest,
    current_user: dict = Depends(require_explicit_permission("CARGOS_REVERTIR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Revierte un cargo ya aplicado.

    Operación crítica que requiere:
    - Motivo detallado (mínimo 20 caracteres)
    - Rol GERENTE_OPS o superior
    - Permiso CARGOS_REVERTIR
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_REVERTIR", cargo_id=cargo_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        return await service.revertir_cargo(
            cargo_id=cargo_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            motivo_reversa=request.motivo_reversa,
            motivo_codigo=request.motivo_codigo
        )
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except PermisoInsuficienteError as e:
        raise HTTPException(status_code=403, detail="Error interno del servidor")


@router.post(
    "/{cargo_id}/cancelar",
    response_model=CargoAccionResponse,
    summary="Cancelar cargo",
    description="Cancela un cargo antes de ser aplicado (PENDIENTE/AUTORIZADO → CANCELADO). Requiere permiso CARGOS_CANCELAR."
)
async def cancelar_cargo(
    cargo_id: str,
    request: CargoAccionRequest,
    current_user: dict = Depends(require_explicit_permission("CARGOS_CANCELAR")),
    service: CargosService = Depends(get_cargos_service)
):
    """
    Cancela un cargo antes de ser aplicado.

    Solo válido para cargos en estado PENDIENTE o AUTORIZADO.
    Requiere permiso CARGOS_CANCELAR.
    """
    await _require_cargo_object_scope(service, current_user, "CARGOS_CANCELAR", cargo_id=cargo_id)
    try:
        usuario_id, usuario_rol = _get_authenticated_cargos_actor(current_user)
        return await service.cancelar_cargo(
            cargo_id=cargo_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except CargoNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except TransicionInvalidaError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except PermisoInsuficienteError as e:
        raise HTTPException(status_code=403, detail="Error interno del servidor")
