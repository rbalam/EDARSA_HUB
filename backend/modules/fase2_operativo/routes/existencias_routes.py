"""Endpoints FastAPI para Existencias de Inventario — M6 Ola 2C (SQL-First, NO-LIVE).

Montado bajo /api/v2/existencias en backend/modules/fase2_operativo/router.py.
Reutiliza RBAC explícito canónico (WORKFLOW_VER) y aislamiento por unidad/sucursal fail-closed.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from core.inventarios.resolver_canonico import resolver_sucursal_id
from core.rbac.middleware import require_explicit_permission
from core.unidades_service import UnidadesService

from ..access import get_unidad_metadata, resolve_operativo_unit_filter
from ..repositories.existencias_repository import ExistenciasRepository
from ..services.existencias_service import ExistenciasService

router = APIRouter()

_DEFAULT_SERVICE: Optional[ExistenciasService] = None


def get_existencias_service() -> ExistenciasService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = ExistenciasService(ExistenciasRepository())
    return _DEFAULT_SERVICE


def _is_shared_server_unit(unidad_meta: Mapping[str, Any]) -> bool:
    server_key = str((unidad_meta or {}).get("server_id") or "").strip().casefold()
    if not server_key:
        return False
    units = UnidadesService.get_all() or []
    return sum(1 for u in units if str((u or {}).get("server_id") or "").strip().casefold() == server_key) > 1


def _resolve_unit_sql_scope(current_user: Mapping[str, Any], unidad: str) -> tuple[Mapping[str, Any], Optional[int], bool]:
    unidad_pk, _ = resolve_operativo_unit_filter(current_user, unidad, ("WORKFLOW_VER",))
    if not unidad_pk:
        raise HTTPException(status_code=400, detail="Debe especificar una unidad de negocio canónica válida.")
    unidad_meta = get_unidad_metadata(unidad_pk)
    server_id = str(unidad_meta.get("server_id") or "").strip()
    if not server_id:
        raise HTTPException(status_code=400, detail="Unidad sin servidor canónico configurado.")
    shared_server = _is_shared_server_unit(unidad_meta)
    sucursal_origen = str(unidad_meta.get("sucursal_origen_id") or "").strip() or None
    if shared_server and not sucursal_origen:
        raise HTTPException(
            status_code=400,
            detail="Unidad en servidor compartido MPRO requiere sucursal_origen_id canónica (fail-closed).",
        )
    sucursal_res = resolver_sucursal_id(server_id, sucursal_origen) if server_id else None
    sucursal_int = int(sucursal_res.canonical_id) if (sucursal_res and sucursal_res.resuelto) else None
    return unidad_meta, sucursal_int, shared_server


@router.get("/almacenes")
async def listar_almacenes_existencias(
    unidad: str = Query(..., min_length=1, description="Unidad de negocio canónica"),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: ExistenciasService = Depends(get_existencias_service),
):
    unidad_meta, sucursal_int, shared_server = _resolve_unit_sql_scope(current_user, unidad)
    server_id = str(unidad_meta.get("server_id") or "").strip()
    sucursal_origen = str(unidad_meta.get("sucursal_origen_id") or "").strip() or None
    almacenes = await service.listar_almacenes(
        sucursal_id=sucursal_int,
        server_id=server_id,
        sucursal_codigo=sucursal_origen,
        shared_server=shared_server,
    )
    return {
        "success": True,
        "unidad_negocio_pk": str(unidad_meta.get("unidad_negocio_pk") or unidad_meta.get("id") or ""),
        "source": "EDARSAHUB_SQL_CANONICAL_NO_LIVE",
        "almacenes": almacenes,
        "total": len(almacenes),
    }


@router.get("")
async def listar_existencias(
    unidad: str = Query(..., min_length=1, description="Unidad de negocio canónica"),
    almacen_id: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None, description="Búsqueda por SKU o nombre"),
    incluir_cero: bool = Query(default=True, description="Preservar SKUs con existencia cero (regla #6)"),
    solo_cero: bool = Query(default=False),
    solo_negativas: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: ExistenciasService = Depends(get_existencias_service),
):
    unidad_meta, sucursal_int, shared_server = _resolve_unit_sql_scope(current_user, unidad)
    return await service.obtener_existencias(
        unidad_meta=unidad_meta,
        sucursal_id=sucursal_int,
        shared_server=shared_server,
        almacen_id=almacen_id,
        query=q,
        incluir_cero=incluir_cero,
        solo_cero=solo_cero,
        solo_negativas=solo_negativas,
        limit=limit,
        offset=offset,
    )


@router.get("/resumen")
async def obtener_resumen_existencias(
    unidad: str = Query(..., min_length=1, description="Unidad de negocio canónica"),
    almacen_id: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("WORKFLOW_VER")),
    service: ExistenciasService = Depends(get_existencias_service),
):
    unidad_meta, sucursal_int, shared_server = _resolve_unit_sql_scope(current_user, unidad)
    data = await service.obtener_existencias(
        unidad_meta=unidad_meta,
        sucursal_id=sucursal_int,
        shared_server=shared_server,
        almacen_id=almacen_id,
        limit=1,
        offset=0,
    )
    return {
        "success": True,
        "unidad_negocio_pk": data["unidad_negocio_pk"],
        "unidad_nombre": data["unidad_nombre"],
        "source": data["source"],
        "fuente_tabla": data["fuente_tabla"],
        "contract": data["contract"],
        "resumen": data["resumen"],
    }
