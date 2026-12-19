"""Rutas canónicas de Inteligencia Operativa (Frente C — Worker 14.0 / M4).

Montadas vía ``modules.comercial.get_router()`` bajo ``/api/v2/comercial/operativa/*``:
- ``GET /api/v2/comercial/operativa/resumen``
- ``GET /api/v2/comercial/operativa/meseros``
- ``GET /api/v2/comercial/operativa/venta-sugestiva``
- ``GET /api/v2/comercial/operativa/rotacion-ocupacion``
- ``GET /api/v2/comercial/operativa/productividad``
- ``GET /api/v2/comercial/operativa/incidencias``

RBAC fail-closed:
- Reutiliza ``get_current_user_dual_dependency`` + ``get_unidades_permitidas_v2``.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from core.security import get_current_user_dual_dependency
from core.utils.operational_window import get_mexico_now
from modules.comercial_v2.routes import get_unidades_permitidas_v2

from .inteligencia_operativa_repository import (
    fetch_capacidad_instalada_operativa,
    fetch_incidencias_operativas_periodo,
    fetch_lineas_upsell_operativa,
    fetch_mesas_operativa,
    fetch_tickets_por_mesero,
    resolver_unidades_operativas_comercial,
)
from .inteligencia_operativa_service import calcular_inteligencia_operativa

router = APIRouter(
    prefix="/v2/comercial/operativa",
    tags=["Comercial - Inteligencia Operativa (Frente C)"],
)

MAX_WINDOW_DAYS = 93


def _parse_window(fecha_inicio: Optional[str], fecha_fin: Optional[str]) -> tuple[date, date]:
    hoy = get_mexico_now().date()
    try:
        fi = date.fromisoformat(fecha_inicio) if fecha_inicio else date(hoy.year, hoy.month, 1)
        ff = date.fromisoformat(fecha_fin) if fecha_fin else hoy
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Fecha inválida (YYYY-MM-DD): {exc}") from exc
    if ff < fi:
        raise HTTPException(status_code=422, detail="fecha_fin no puede ser menor a fecha_inicio")
    if (ff - fi).days > MAX_WINDOW_DAYS:
        raise HTTPException(status_code=422, detail=f"La ventana máxima es de {MAX_WINDOW_DAYS} días")
    return fi, ff


async def _resolver_alcance(
    current_user: Dict[str, Any],
    unidad_negocio_pk: Optional[str] = None,
) -> List[Dict[str, Any]]:
    permitidas = await get_unidades_permitidas_v2(current_user)
    if not permitidas:
        raise HTTPException(status_code=403, detail="No tiene unidades autorizadas para Inteligencia Operativa")
    catalogo = resolver_unidades_operativas_comercial(permitidas)
    if not catalogo:
        raise HTTPException(status_code=403, detail="No se resolvieron unidades activas autorizadas")
    if unidad_negocio_pk:
        raw = str(unidad_negocio_pk).strip().upper()
        filtradas = [
            u
            for u in catalogo
            if str(u.get("unidad_negocio_pk") or "").strip().upper() == raw
            or str(u.get("codigo") or "").strip().upper() == raw
        ]
        if not filtradas:
            raise HTTPException(status_code=403, detail="Unidad fuera de alcance autorizado")
        return filtradas
    return catalogo


def _ejecutar_operativa(
    *,
    unidades: List[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> Dict[str, Any]:
    return calcular_inteligencia_operativa(
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        tickets_mesero_rows=fetch_tickets_por_mesero(
            unidades_catalogo=unidades,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
        ),
        lineas_upsell_rows=fetch_lineas_upsell_operativa(
            unidades_catalogo=unidades,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
        ),
        mesas_rows=fetch_mesas_operativa(
            unidades_catalogo=unidades,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
        ),
        capacidad_instalada_rows=fetch_capacidad_instalada_operativa(
            unidades_catalogo=unidades,
        ),
        incidencias_rows=fetch_incidencias_operativas_periodo(
            unidades_catalogo=unidades,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
        ),
    )


@router.get("/resumen")
async def get_operativa_resumen(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    return {"success": True, "data": _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)}


@router.get("/meseros")
async def get_operativa_meseros(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)
    return {"success": True, "data": {"periodo": data["periodo"], "meseros": data["meseros"]}}


@router.get("/venta-sugestiva")
async def get_operativa_venta_sugestiva(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)
    return {"success": True, "data": {"periodo": data["periodo"], "venta_sugestiva": data["venta_sugestiva"]}}


@router.get("/rotacion-ocupacion")
async def get_operativa_rotacion_ocupacion(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)
    return {"success": True, "data": {"periodo": data["periodo"], "rotacion_y_ocupacion": data["rotacion_y_ocupacion"]}}


@router.get("/productividad")
async def get_operativa_productividad(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)
    return {"success": True, "data": {"periodo": data["periodo"], "productividad": data["productividad"]}}


@router.get("/incidencias")
async def get_operativa_incidencias(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_operativa(unidades=unidades, fecha_inicio=fi, fecha_fin=ff)
    return {"success": True, "data": {"periodo": data["periodo"], "control_incidencias": data["control_incidencias"]}}
