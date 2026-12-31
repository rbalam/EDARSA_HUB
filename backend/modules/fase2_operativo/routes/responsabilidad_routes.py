from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Endpoints de Responsabilidad Económica
CAB-003 | EDARSA HUB - Fase 2C.1 y 2C.2
PROTEGIDOS CON RBAC (Fase 2D)

Expone la funcionalidad de cálculo de impacto económico y aprobaciones vía HTTP.

Permisos requeridos por endpoint:
- POST /calcular - RESPONSABILIDAD_CALCULAR
- GET / - RESPONSABILIDAD_VER
- GET /workflow/{id} - RESPONSABILIDAD_VER
- GET /configuracion - RESPONSABILIDAD_VER
- PUT /configuracion - RESPONSABILIDAD_GESTIONAR
- POST /{id}/proponer - RESPONSABILIDAD_PROPONER
- POST /{id}/aprobar - RESPONSABILIDAD_APROBAR
- POST /{id}/rechazar - RESPONSABILIDAD_RECHAZAR
- POST /{id}/exonerar - RESPONSABILIDAD_EXONERAR
- POST /{id}/disputar - RESPONSABILIDAD_DISPUTAR
"""
from fastapi import APIRouter, HTTPException, Query, Depends
from typing import Optional

from ..services.responsabilidad_service import (
    ResponsabilidadService,
    WorkflowNoEncontradoError,
    CalculoYaExisteError,
    ModuloDesactivadoError,
    SinDiferenciasError,
    AprobacionesDesactivadasError,
    ResponsabilidadNoEncontradaError,
    TransicionInvalidaError,
    PermisoInsuficienteError,
)
from ..schemas.responsabilidad_schemas import (
    ResponsabilidadResumenCalculo,
    ResponsabilidadResponse,
    ResponsabilidadListResponse,
    ConfiguracionResponsabilidadResponse,
    ConfiguracionResponsabilidadUpdate,
    AccionResponsabilidadRequest,
    AccionResponsabilidadResponse,
    HistorialListResponse,
    PendientesAprobacionResponse,
    EnDisputaResponse,
)
from ..api_schemas import OperacionResponse
from ..db_utils import get_database

# RBAC - Fase 2D
from core.rbac.middleware import require_permission, require_explicit_permission
from core.rbac_helper_sql import get_role_code

from ..access import require_workflow_object_scope, filter_records_by_workflow_scope


async def _require_resp_workflow_scope(service, current_user: dict, permission: str, *, workflow_id: str = None, responsabilidad_id: str = None):
    """Valida alcance de unidad sobre responsabilidad/workflow antes de leer o mutar."""
    target_wf_id = workflow_id
    if not target_wf_id and responsabilidad_id:
        reg = await service.responsabilidad_repo.get_by_id(responsabilidad_id)
        if not reg:
            raise HTTPException(status_code=403, detail="No tiene alcance para este registro.")
        target_wf_id = reg.get("workflow_id")
    if not target_wf_id:
        raise HTTPException(status_code=403, detail="No tiene alcance para este registro.")
    wf = await service.workflow_repo.get_by_id(target_wf_id)
    await require_workflow_object_scope(current_user, permission, wf)


async def _filter_resp_items_by_scope(service, current_user: dict, permission: str, items: list):
    wf_map = {}
    raw_items = [it.model_dump() if hasattr(it, "model_dump") else dict(it) for it in (items or [])]
    for it in raw_items:
        wid = str(it.get("workflow_id") or "").strip()
        if wid and wid not in wf_map:
            wf_map[wid] = await service.workflow_repo.get_by_id(wid)
    allowed_ids = {
        str(x.get("id") or x.get("workflow_id") or "")
        for x in filter_records_by_workflow_scope(current_user, permission, raw_items, workflows_by_id=wf_map)
    }
    return [
        it for it, raw in zip(items or [], raw_items)
        if str(raw.get("id") or raw.get("workflow_id") or "") in allowed_ids
    ]


router = APIRouter()


def get_db():
    """Obtiene conexión a la base de datos."""
    return get_database()


# ==================== CÁLCULO ====================

@router.post(
    "/calcular/{workflow_id}",
    response_model=ResponsabilidadResumenCalculo,
    summary="Calcular impacto económico",
    description="""
    Ejecuta el cálculo de responsabilidad económica para un workflow.
    Requiere permiso RESPONSABILIDAD_CALCULAR.
    
    Flujo:
    1. Lee las diferencias del workflow
    2. Clasifica faltantes y sobrantes
    3. Aplica tolerancias configurables
    4. Calcula monto propuesto (solo faltantes fuera de tolerancia)
    5. Persiste con estado CALCULADO
    6. Actualiza workflow a EN_REVISION_FINANCIERA
    
    **Nota:** Los sobrantes se registran pero NO compensan faltantes.
    """
)
async def calcular_responsabilidad(
    workflow_id: str,
    forzar_recalculo: bool = Query(False, description="Forzar recálculo si ya existe"),
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_CALCULAR"))
):
    """Calcula el impacto económico de un workflow."""
    try:
        usuario_id, _ = _get_authenticated_responsabilidad_actor(current_user)
        db = get_db()
        service = ResponsabilidadService(db)
        if hasattr(service, "workflow_repo"):
            from ..access import require_workflow_object_scope as _req_wf_scope
            _wf_obj = await service.workflow_repo.get_by_id(workflow_id)
            await _req_wf_scope(current_user, "RESPONSABILIDAD_CALCULAR", _wf_obj)

        resultado = await service.calcular_responsabilidad(
            workflow_id=workflow_id,
            usuario_id=usuario_id,
            forzar_recalculo=forzar_recalculo
        )
        
        return resultado
        
    except ModuloDesactivadoError as e:
        raise HTTPException(status_code=503, detail="Error interno del servidor")
    except WorkflowNoEncontradoError as e:
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    except CalculoYaExisteError as e:
        raise HTTPException(status_code=409, detail="Error interno del servidor")
    except SinDiferenciasError as e:
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


# ==================== CONSULTAS ====================

@router.get(
    "/workflow/{workflow_id}",
    response_model=ResponsabilidadResponse,
    summary="Obtener cálculo por workflow",
    description="Obtiene el cálculo de responsabilidad económica de un workflow específico. Requiere RESPONSABILIDAD_VER."
)
async def obtener_por_workflow(
    workflow_id: str,
    current_user: dict = Depends(require_permission("RESPONSABILIDAD_VER"))
):
    """Obtiene el cálculo de responsabilidad de un workflow."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_VER", workflow_id=workflow_id)
        resultado = await service.obtener_por_workflow(workflow_id)
        
        if not resultado:
            raise HTTPException(
                status_code=404,
                detail=f"No existe cálculo de responsabilidad para el workflow {workflow_id}"
            )
        
        return resultado
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


@router.get(
    "",
    response_model=ResponsabilidadListResponse,
    summary="Listar cálculos de responsabilidad",
    description="Lista todos los cálculos de responsabilidad económica con filtros opcionales. Requiere RESPONSABILIDAD_VER."
)
async def listar_responsabilidades(
    sucursal_id: Optional[str] = Query(None, description="Filtrar por sucursal"),
    estado: Optional[str] = Query(None, description="Filtrar por estado (CALCULADO)"),
    excede_minimo: Optional[bool] = Query(None, description="Filtrar por si excede mínimo"),
    skip: int = Query(0, ge=0, description="Registros a saltar"),
    limit: int = Query(50, ge=1, le=200, description="Límite de registros"),
    current_user: dict = Depends(require_permission("RESPONSABILIDAD_VER"))
):
    """Lista cálculos de responsabilidad con filtros."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        resultado = await service.listar(
            sucursal_id=sucursal_id,
            estado=estado,
            excede_minimo=excede_minimo,
            skip=skip,
            limit=limit
        )
        
        scoped_items = await _filter_resp_items_by_scope(service, current_user, "RESPONSABILIDAD_VER", resultado["items"])
        return ResponsabilidadListResponse(
            items=scoped_items,
            total=len(scoped_items)
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


# ==================== CONFIGURACIÓN ====================

@router.get(
    "/configuracion",
    response_model=ConfiguracionResponsabilidadResponse,
    summary="Obtener configuración de responsabilidad",
    description="""
    Obtiene la configuración actual del módulo de responsabilidad económica.
    Requiere permiso RESPONSABILIDAD_VER.
    
    Incluye:
    - cargo_minimo_mxn: Monto mínimo para generar cargo
    - tolerancia_unidades: Tolerancia absoluta en unidades
    - tolerancia_porcentaje_diferencia: Tolerancia relativa (%)
    - precio_faltante_default: Precio unitario por defecto
    - modulo_responsabilidad_activo: Si el módulo está habilitado
    - permitir_compensacion_faltantes_sobrantes: Si se permite compensación (default: false)
    """
)
async def obtener_configuracion(
    current_user: dict = Depends(require_permission("RESPONSABILIDAD_VER"))
):
    """Obtiene la configuración de responsabilidad."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        return await service.obtener_configuracion()
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


@router.put(
    "/configuracion",
    response_model=ConfiguracionResponsabilidadResponse,
    summary="Actualizar configuración de responsabilidad",
    description="Actualiza los parámetros de configuración del módulo de responsabilidad económica. Requiere RESPONSABILIDAD_GESTIONAR."
)
async def actualizar_configuracion(
    request: ConfiguracionResponsabilidadUpdate,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_GESTIONAR"))
):
    """Actualiza la configuración de responsabilidad."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        return await service.actualizar_configuracion(
            cargo_minimo_mxn=request.cargo_minimo_mxn,
            tolerancia_unidades=request.tolerancia_unidades,
            tolerancia_porcentaje_diferencia=request.tolerancia_porcentaje_diferencia,
            precio_faltante_default=request.precio_faltante_default,
            modulo_responsabilidad_activo=request.modulo_responsabilidad_activo,
            permitir_compensacion_faltantes_sobrantes=request.permitir_compensacion_faltantes_sobrantes
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


# ==================== INICIALIZACIÓN ====================

@router.post(
    "/inicializar-configuracion",
    response_model=OperacionResponse,
    summary="Inicializar configuración",
    description="Inicializa las claves de configuración del módulo si no existen. Requiere permiso RESPONSABILIDAD_GESTIONAR."
)
async def inicializar_configuracion(
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_GESTIONAR"))
):
    """Inicializa la configuración del módulo."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        resultado = await service.inicializar_configuracion()
        
        return OperacionResponse(
            success=True,
            message=resultado["mensaje"],
            data=resultado
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error interno")


# ==================== MÉTRICAS DASHBOARD ====================

@router.get(
    "/metricas",
    summary="Métricas de responsabilidad económica",
    description="""
    Obtiene métricas agregadas para el dashboard de responsabilidad económica.
    Requiere permiso RESPONSABILIDAD_VER.
    
    Incluye:
    - Total de cálculos
    - Monto total propuesto
    - Cálculos que exceden mínimo
    - Workflows en revisión financiera
    - Top sucursales por monto
    """
)
async def obtener_metricas(
    unidad: Optional[str] = Query(default=None, description="Unidad de negocio canónica opcional"),
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_VER"))
):
    """Obtiene métricas agregadas de responsabilidad económica aisladas por alcance RBAC/MPRO."""
    try:
        from ..access import resolve_operativo_unit_filter
        unidad_pk, _ = resolve_operativo_unit_filter(current_user, unidad, ("RESPONSABILIDAD_VER",))
        db = get_db()
        service = ResponsabilidadService(db)

        metricas = await service.obtener_metricas_dashboard(
            current_user=current_user,
            permission_code="RESPONSABILIDAD_VER",
            unidad_negocio_pk=unidad_pk,
        )
        return metricas
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno")


def _get_authenticated_responsabilidad_actor(current_user: dict):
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


# ==================== FASE 2C.2: APROBACIONES ====================

def _handle_aprobacion_error(e: Exception):
    """Maneja errores comunes de aprobaciones."""
    if isinstance(e, HTTPException):
        raise e
    if isinstance(e, AprobacionesDesactivadasError):
        raise HTTPException(status_code=503, detail="Error interno del servidor")
    elif isinstance(e, ResponsabilidadNoEncontradaError):
        raise HTTPException(status_code=404, detail="Error interno del servidor")
    elif isinstance(e, TransicionInvalidaError):
        raise HTTPException(status_code=400, detail="Error interno del servidor")
    elif isinstance(e, PermisoInsuficienteError):
        raise HTTPException(status_code=403, detail="Error interno del servidor")
    elif isinstance(e, ValueError):
        raise HTTPException(status_code=422, detail="Error interno del servidor")
    else:
        raise HTTPException(status_code=500, detail=f"Error interno")


@router.post(
    "/{responsabilidad_id}/proponer",
    response_model=AccionResponsabilidadResponse,
    summary="Proponer monto para revisión",
    description="""
    Propone formalmente un monto calculado para revisión y aprobación.
    Requiere permiso RESPONSABILIDAD_PROPONER.
    
    **Transición:** CALCULADO → PROPUESTO
    
    **Requiere:** Comentario obligatorio (mínimo 10 caracteres)
    """
)
async def proponer(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_PROPONER"))
):
    """Propone un monto para revisión."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_PROPONER", responsabilidad_id=responsabilidad_id)
        return await service.proponer(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


@router.post(
    "/{responsabilidad_id}/aprobar",
    response_model=AccionResponsabilidadResponse,
    summary="Aprobar monto propuesto",
    description="""
    Aprueba un monto propuesto. El cargo queda pendiente de aplicación (Fase 2C.3).
    Requiere permiso RESPONSABILIDAD_APROBAR.
    
    **Transición:** PROPUESTO → APROBADO
    
    **Requiere:** 
    - Comentario obligatorio (mínimo 10 caracteres)
    - Nivel de autorización según monto
    
    **Nota:** El workflow permanece en EN_REVISION_FINANCIERA
    """
)
async def aprobar(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_APROBAR"))
):
    """Aprueba un monto propuesto."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_APROBAR", responsabilidad_id=responsabilidad_id)
        return await service.aprobar(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


@router.post(
    "/{responsabilidad_id}/rechazar",
    response_model=AccionResponsabilidadResponse,
    summary="Rechazar cargo",
    description="""
    Rechaza un cargo propuesto. El monto NO procedía como fue planteado.
    Requiere permiso RESPONSABILIDAD_RECHAZAR.
    
    **Transición:** PROPUESTO/EN_DISPUTA → RECHAZADO
    
    **Requiere:** Comentario obligatorio explicando por qué no procede
    
    **Diferencia con Exonerar:** Rechazado significa que el cargo no tenía base válida.
    """
)
async def rechazar(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_RECHAZAR"))
):
    """Rechaza un cargo propuesto."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_RECHAZAR", responsabilidad_id=responsabilidad_id)
        return await service.rechazar(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


@router.post(
    "/{responsabilidad_id}/exonerar",
    response_model=AccionResponsabilidadResponse,
    summary="Exonerar cargo",
    description="""
    Exonera al responsable del cargo. El cargo TENÍA base válida, pero se libera al responsable.
    Requiere permiso RESPONSABILIDAD_EXONERAR.
    
    **Transición:** PROPUESTO/EN_DISPUTA → EXONERADO
    
    **Requiere:** 
    - Comentario obligatorio explicando el motivo de exoneración
    - Nivel de autorización superior (GERENTE_OPS o DIRECCION)
    
    **Diferencia con Rechazar:** Exonerado significa que el cargo era válido pero se perdona.
    """
)
async def exonerar(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_EXONERAR"))
):
    """Exonera un cargo."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_EXONERAR", responsabilidad_id=responsabilidad_id)
        return await service.exonerar(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


@router.post(
    "/{responsabilidad_id}/disputar",
    response_model=AccionResponsabilidadResponse,
    summary="Iniciar disputa",
    description="""
    Inicia una disputa sobre el monto propuesto.
    Requiere permiso RESPONSABILIDAD_DISPUTAR.
    
    **Transición:** PROPUESTO → EN_DISPUTA
    
    **Quién puede disputar:**
    - El afectado directo
    - Un supervisor o nivel superior
    
    **Requiere:** Comentario obligatorio explicando el motivo de la disputa
    """
)
async def disputar(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_DISPUTAR"))
):
    """Inicia una disputa."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_DISPUTAR", responsabilidad_id=responsabilidad_id)
        return await service.disputar(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


@router.post(
    "/{responsabilidad_id}/resolver-disputa",
    response_model=AccionResponsabilidadResponse,
    summary="Resolver disputa",
    description="""
    Resuelve una disputa, devolviendo el registro a estado PROPUESTO para revisión.
    Requiere permiso RESPONSABILIDAD_GESTIONAR.
    
    **Transición:** EN_DISPUTA → PROPUESTO
    
    **Requiere:** Comentario obligatorio con la resolución de la disputa
    """
)
async def resolver_disputa(
    responsabilidad_id: str,
    request: AccionResponsabilidadRequest,
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_GESTIONAR"))
):
    """Resuelve una disputa."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        usuario_id, usuario_rol = _get_authenticated_responsabilidad_actor(current_user)

        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_GESTIONAR", responsabilidad_id=responsabilidad_id)
        return await service.resolver_disputa(
            responsabilidad_id=responsabilidad_id,
            usuario_id=usuario_id,
            usuario_rol=usuario_rol,
            comentario=request.comentario,
            motivo_codigo=request.motivo_codigo
        )
    except Exception as e:
        _handle_aprobacion_error(e)


# ==================== CONSULTAS 2C.2 ====================

@router.get(
    "/pendientes-aprobacion",
    response_model=PendientesAprobacionResponse,
    summary="Listar pendientes de aprobación",
    description="Obtiene la lista de responsabilidades pendientes de aprobación (CALCULADO o PROPUESTO). Requiere RESPONSABILIDAD_VER."
)
async def listar_pendientes_aprobacion(
    current_user: dict = Depends(require_permission("RESPONSABILIDAD_VER"))
):
    """Lista responsabilidades pendientes de aprobación."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        res = await service.obtener_pendientes_aprobacion()
        scoped = await _filter_resp_items_by_scope(service, current_user, "RESPONSABILIDAD_VER", res.items)
        monto_total_pendiente = round(sum(float(getattr(i, "monto_propuesto_mxn", 0) or 0) for i in scoped), 2)
        return PendientesAprobacionResponse(
            total=len(scoped),
            monto_total_pendiente=monto_total_pendiente,
            items=scoped,
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno")


@router.get(
    "/en-disputa",
    response_model=EnDisputaResponse,
    summary="Listar en disputa",
    description="Obtiene la lista de responsabilidades actualmente en disputa. Requiere RESPONSABILIDAD_VER."
)
async def listar_en_disputa(
    current_user: dict = Depends(require_explicit_permission("RESPONSABILIDAD_VER"))
):
    """Lista responsabilidades en disputa."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        res = await service.obtener_en_disputa()
        scoped = await _filter_resp_items_by_scope(service, current_user, "RESPONSABILIDAD_VER", res.items)
        monto_total_en_disputa = round(sum(float(getattr(i, "monto_propuesto_mxn", 0) or 0) for i in scoped), 2)
        return EnDisputaResponse(
            total=len(scoped),
            monto_total_en_disputa=monto_total_en_disputa,
            items=scoped,
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno")


@router.get(
    "/{responsabilidad_id}/historial",
    response_model=HistorialListResponse,
    summary="Obtener historial de transiciones",
    description="Obtiene el historial completo de transiciones de una responsabilidad. Requiere RESPONSABILIDAD_VER."
)
async def obtener_historial(
    responsabilidad_id: str,
    current_user: dict = Depends(require_permission("RESPONSABILIDAD_VER"))
):
    """Obtiene el historial de una responsabilidad."""
    try:
        db = get_db()
        service = ResponsabilidadService(db)
        
        await _require_resp_workflow_scope(service, current_user, "RESPONSABILIDAD_VER", responsabilidad_id=responsabilidad_id)
        return await service.obtener_historial(responsabilidad_id)
        
    except HTTPException:
        raise
    except ResponsabilidadNoEncontradaError:
        raise HTTPException(status_code=404, detail="Responsabilidad no encontrada")
    except Exception:
        raise HTTPException(status_code=500, detail="Error interno")
