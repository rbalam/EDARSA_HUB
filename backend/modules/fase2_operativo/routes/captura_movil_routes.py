"""Endpoints FastAPI para Inventarios Físicos M5-C: Captura Móvil y Sesiones Recuperables.

Montado bajo /api/v2/captura-movil en backend/modules/fase2_operativo/router.py.
Reutiliza estrictamente RBAC canónico existente (WORKFLOW_VER, WORKFLOW_GESTIONAR,
AUDITORIAS_GESTIONAR) y aislamiento por empresa/unidad/sucursal fail-closed.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from core.auth.sql_user_identity import resolve_sql_usuario_id
from core.inventarios.resolver_canonico import resolver_sucursal_id
from core.rbac.middleware import require_explicit_permission
from core.unidades_service import UnidadesService

from ..access import (
    get_allowed_unidad_pks,
    get_authenticated_actor_id,
    get_unidad_metadata,
    resolve_operativo_unit_filter,
)
from ..repositories.captura_movil_repository import CapturaMovilRepository
from ..schemas.captura_movil import (
    CancelarSesionCapturaRequest,
    CapturaLoteRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    ReconteoItemRequest,
    SesionCapturaResponse,
)
from ..services.captura_movil_service import CapturaMovilError, CapturaMovilService

router = APIRouter()

_DEFAULT_SERVICE: Optional[CapturaMovilService] = None


def get_captura_movil_service() -> CapturaMovilService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = CapturaMovilService(CapturaMovilRepository())
    return _DEFAULT_SERVICE


def _require_actor_identity(current_user: Mapping[str, Any]) -> tuple[str, int, str]:
    actor_id = get_authenticated_actor_id(current_user)
    sql_uid = resolve_sql_usuario_id(dict(current_user or {}))
    if sql_uid is None or int(sql_uid) <= 0:
        raise HTTPException(
            status_code=403,
            detail="Identidad SQL canónica requerida para captura móvil de inventarios.",
        )
    email = str((current_user or {}).get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=403, detail="Correo de identidad autenticada requerido.")
    return actor_id, int(sql_uid), email


def _assert_session_unit_scope(
    current_user: Mapping[str, Any],
    permission_code: str,
    sesion: Mapping[str, Any],
) -> None:
    """Falla cerrado si el usuario no tiene alcance efectivo sobre la unidad de negocio de la sesión."""
    allowed_units = get_allowed_unidad_pks(current_user, (permission_code,))
    if allowed_units is None:
        return
    sesion_pk = str(sesion.get("unidad_negocio_pk") or "").strip()
    if not sesion_pk or not allowed_units or sesion_pk not in allowed_units:
        raise HTTPException(
            status_code=403,
            detail="No tiene alcance multiempresa/unidad para esta sesión de captura móvil.",
        )


def _is_shared_server_unit(unidad_meta: Mapping[str, Any]) -> bool:
    """Determina desde dbo.Unidades_Negocio si el servidor es compartido (sin hardcodes de sistema)."""
    server_key = str((unidad_meta or {}).get("server_id") or "").strip().casefold()
    if not server_key:
        return False
    units = UnidadesService.get_all() or []
    count = sum(
        1
        for u in units
        if str((u or {}).get("server_id") or "").strip().casefold() == server_key
    )
    return count > 1


def _translate_domain_error(exc: CapturaMovilError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.get("/almacenes")
async def listar_almacenes_captura(
    unidad: str = Query(..., min_length=1, description="Unidad de negocio canónica"),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Lista almacenes canónicos (dbo.Inventario_Almacenes) autorizados para la unidad solicitada."""
    unidad_pk, _ = resolve_operativo_unit_filter(current_user, unidad, ("WORKFLOW_VER",))
    if not unidad_pk:
        raise HTTPException(status_code=400, detail="Debe especificar una unidad de negocio válida.")
    unidad_meta = get_unidad_metadata(unidad_pk)
    server_id = str(unidad_meta.get("server_id") or "").strip()
    if not server_id:
        raise HTTPException(status_code=400, detail="Unidad sin servidor canónico configurado.")
    shared_server = _is_shared_server_unit(unidad_meta)
    sucursal_origen = str(unidad_meta.get("sucursal_origen_id") or "").strip() or None
    if shared_server and not sucursal_origen:
        raise HTTPException(
            status_code=400,
            detail="Unidad en servidor compartido requiere sucursal_origen_id canónica (fail-closed).",
        )
    sucursal_res = resolver_sucursal_id(server_id, sucursal_origen) if server_id else None
    sucursal_int = int(sucursal_res.canonical_id) if (sucursal_res and sucursal_res.resuelto) else None
    almacenes = await service.repo.listar_almacenes_canonicos(
        sucursal_id=sucursal_int,
        server_id=server_id,
        sucursal_codigo=sucursal_origen or (None if shared_server else (str(unidad_meta.get("codigo") or "").strip() or None)),
        shared_server=shared_server,
    )
    return {
        "success": True,
        "unidad_negocio_pk": unidad_pk,
        "unidad_nombre": unidad_meta.get("nombre") or unidad_meta.get("unidad_negocio_nombre"),
        "almacenes": almacenes,
        "total": len(almacenes),
    }


@router.get("/productos")
async def buscar_productos_captura(
    unidad: str = Query(..., min_length=1),
    almacen_id: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None, description="Búsqueda por código o nombre"),
    codigo_barras: Optional[str] = Query(default=None, description="Escaneo exacto de código/SKU"),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Busca o escanea productos canónicos para captura móvil (NO-LIVE, EDARSAHUB SQL)."""
    unidad_pk, _ = resolve_operativo_unit_filter(current_user, unidad, ("WORKFLOW_VER",))
    if not unidad_pk:
        raise HTTPException(status_code=400, detail="Debe especificar una unidad de negocio válida.")
    unidad_meta = get_unidad_metadata(unidad_pk)
    server_id = str(unidad_meta.get("server_id") or "").strip()
    if not server_id:
        raise HTTPException(status_code=400, detail="Unidad sin servidor canónico configurado.")
    shared_server = _is_shared_server_unit(unidad_meta)
    sucursal_origen = str(unidad_meta.get("sucursal_origen_id") or "").strip() or None
    if shared_server and not sucursal_origen:
        raise HTTPException(
            status_code=400,
            detail="Unidad en servidor compartido requiere sucursal_origen_id canónica (fail-closed).",
        )
    productos = await service.repo.buscar_productos_catalogo(
        server_id=server_id,
        unidad_negocio_pk=unidad_pk,
        almacen_id=almacen_id,
        query=q,
        codigo_barras=codigo_barras,
        limit=limit,
        shared_server=shared_server,
        sucursal_codigo=sucursal_origen,
    )
    return {
        "success": True,
        "unidad_negocio_pk": unidad_pk,
        "almacen_id": almacen_id,
        "source": "EDARSAHUB_SQL_CANONICAL_NO_LIVE",
        "productos": productos,
        "total": len(productos),
    }


@router.get("/sesiones")
async def listar_sesiones_captura(
    unidad: Optional[str] = Query(default=None),
    almacen_id: Optional[str] = Query(default=None),
    solo_recuperables: bool = Query(default=False),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Lista sesiones de captura móvil estrictamente dentro del alcance de unidad del usuario."""
    unidad_pk, allowed_units = resolve_operativo_unit_filter(current_user, unidad, ("WORKFLOW_VER",))
    scope_pks = [unidad_pk] if unidad_pk else allowed_units
    if scope_pks is not None and len(scope_pks) == 0:
        return {"success": True, "items": [], "total": 0}
    sesiones = await service.listar_sesiones(
        unidad_negocio_pks=scope_pks,
        almacen_id=almacen_id,
        solo_recuperables=solo_recuperables,
    )
    return {"success": True, "items": sesiones, "total": len(sesiones)}


@router.post("/sesiones", response_model=SesionCapturaResponse, status_code=201)
async def crear_o_recuperar_sesion(
    request: CrearSesionCapturaRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Crea una nueva sesión de captura provisional o recupera la sesión activa existente."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    unidad_pk, _ = resolve_operativo_unit_filter(current_user, request.unidad_ref, ("WORKFLOW_GESTIONAR",))
    if not unidad_pk:
        raise HTTPException(status_code=400, detail="Unidad de negocio canónica requerida.")
    unidad_meta = dict(get_unidad_metadata(unidad_pk))
    unidad_meta["es_servidor_compartido"] = _is_shared_server_unit(unidad_meta)
    try:
        resultado = await service.crear_o_recuperar_sesion(
            request,
            unidad_meta=unidad_meta,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Sesión recuperada." if resultado["recovered"] else "Sesión de captura creada.",
            idempotent_replay=resultado["idempotent_replay"],
            recovered=resultado["recovered"],
            data=resultado["sesion"],
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc


@router.get("/sesiones/{sesion_id}", response_model=SesionCapturaResponse)
async def obtener_sesion_captura(
    sesion_id: str,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Recupera estado completo, partidas, avance y versión de una sesión de captura."""
    try:
        sesion = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "WORKFLOW_VER", sesion)
    return SesionCapturaResponse(success=True, message="Sesión obtenida.", data=sesion)


@router.post("/sesiones/{sesion_id}/capturas", response_model=SesionCapturaResponse)
async def registrar_capturas_provisionales(
    sesion_id: str,
    request: CapturaLoteRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Registra captura provisional (uno o varios productos) con idempotencia y control de concurrencia."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    try:
        sesion_actual = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "WORKFLOW_GESTIONAR", sesion_actual)
    try:
        resultado = await service.registrar_captura_items(
            sesion_id,
            request.items,
            expected_version=request.expected_version,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Captura provisional registrada.",
            idempotent_replay=resultado["idempotent_replay"],
            data={
                "applied_count": resultado["applied_count"],
                "replayed_count": resultado["replayed_count"],
                "sesion": resultado["sesion"],
            },
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc


@router.post("/sesiones/{sesion_id}/reconteos", response_model=SesionCapturaResponse)
async def registrar_reconteo(
    sesion_id: str,
    request: ReconteoItemRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Registra un reconteo auditable de SKU sobre la sesión de captura."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    try:
        sesion_actual = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "WORKFLOW_GESTIONAR", sesion_actual)
    try:
        resultado = await service.registrar_reconteo(
            sesion_id,
            request,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Reconteo registrado con trazabilidad.",
            idempotent_replay=resultado["idempotent_replay"],
            data=resultado["sesion"],
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc


@router.post("/sesiones/{sesion_id}/cerrar", response_model=SesionCapturaResponse)
async def cerrar_sesion_captura(
    sesion_id: str,
    request: CerrarSesionCapturaRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Autoriza el cierre de sesión con RBAC AUDITORIAS_GESTIONAR y segregación de funciones (SoD)."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    try:
        sesion_actual = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "AUDITORIAS_GESTIONAR", sesion_actual)
    try:
        resultado = await service.cerrar_sesion_autorizada(
            sesion_id,
            request,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Cierre de sesión autorizado correctamente.",
            idempotent_replay=resultado["idempotent_replay"],
            data=resultado["sesion"],
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc


@router.post("/sesiones/{sesion_id}/conciliar-m4", response_model=SesionCapturaResponse)
async def conciliar_sesion_m4(
    sesion_id: str,
    request: ConciliarM4Request,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("AUDITORIAS_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Concilia una sesión cerrada contra M4 sin modificar Compras_Inventarios_Fisicos_Sync."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    try:
        sesion_actual = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "AUDITORIAS_GESTIONAR", sesion_actual)
    try:
        resultado = await service.conciliar_con_m4(
            sesion_id,
            request,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Sesión conciliada con M4 preservando snapshot canónico.",
            data=resultado,
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc


@router.post("/sesiones/{sesion_id}/cancelar", response_model=SesionCapturaResponse)
async def cancelar_sesion_captura(
    sesion_id: str,
    request: CancelarSesionCapturaRequest,
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_GESTIONAR")),
    service: CapturaMovilService = Depends(get_captura_movil_service),
):
    """Cancela una sesión provisional abierta (rollback limpio sin tocar inventario sincronizado)."""
    actor_id, actor_sql_id, actor_email = _require_actor_identity(current_user)
    try:
        sesion_actual = await service.obtener_sesion(sesion_id)
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
    _assert_session_unit_scope(current_user, "WORKFLOW_GESTIONAR", sesion_actual)
    try:
        resultado = await service.cancelar_sesion(
            sesion_id,
            request,
            actor_id=actor_id,
            actor_sql_id=actor_sql_id,
            actor_email=actor_email,
        )
        return SesionCapturaResponse(
            success=True,
            message="Sesión cancelada correctamente.",
            idempotent_replay=resultado["idempotent_replay"],
            data=resultado["sesion"],
        )
    except CapturaMovilError as exc:
        raise _translate_domain_error(exc) from exc
