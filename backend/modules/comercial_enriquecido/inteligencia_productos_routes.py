"""Rutas canónicas de Inteligencia de Productos (Frente B — Worker 14.0 / M6).

Montadas vía ``comercial_enriquecido_router`` bajo ``/api/comercial/inteligencia-productos/*``:
- ``GET /api/comercial/inteligencia-productos/resumen``
- ``GET /api/comercial/inteligencia-productos/top-19``
- ``GET /api/comercial/inteligencia-productos/ventas-cero``
- ``GET /api/comercial/inteligencia-productos/mix``
- ``GET /api/comercial/inteligencia-productos/rentabilidad``
- ``GET /api/comercial/inteligencia-productos/ingenieria-menu``
- ``GET /api/comercial/inteligencia-productos/afinidad``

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

from .inteligencia_productos_repository import (
    fetch_catalogo_disponible_productos,
    fetch_costos_receta_vigentes,
    fetch_ticket_lineas_afinidad,
    fetch_ventas_por_producto,
    resolver_unidades_productos,
)
from .inteligencia_productos_service import calcular_inteligencia_productos

router = APIRouter(
    prefix="/comercial/inteligencia-productos",
    tags=["Comercial - Inteligencia de Productos (Frente B)"],
)

MAX_WINDOW_DAYS = 366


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
        raise HTTPException(status_code=403, detail="No tiene unidades autorizadas para Inteligencia de Productos")
    catalogo = resolver_unidades_productos(permitidas)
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


def _ejecutar_analisis(
    *,
    unidades: List[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
    top_n: int = 19,
    min_soporte_tickets: int = 2,
    min_lift: float = 1.0,
    incluir_afinidad: bool = True,
) -> Dict[str, Any]:
    ventas = fetch_ventas_por_producto(
        unidades_catalogo=unidades,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    catalogo = fetch_catalogo_disponible_productos(unidades_catalogo=unidades)
    costos = fetch_costos_receta_vigentes(unidades_catalogo=unidades)
    tickets = (
        fetch_ticket_lineas_afinidad(
            unidades_catalogo=unidades,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
        )
        if incluir_afinidad
        else []
    )
    origen_por_unidad = {str(u.get('codigo') or '').strip().upper(): str(u.get('system_type') or '').strip().upper() for u in unidades}
    for dataset in (ventas, catalogo, costos, tickets):
        for registro in dataset:
            unidad = str(registro.get('unidad_codigo') or '').strip().upper()
            if unidad:
                registro['origen_sistema'] = origen_por_unidad.get(unidad, '')
    return calcular_inteligencia_productos(
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        ventas_producto_rows=ventas,
        catalogo_disponible_rows=catalogo,
        costos_receta_rows=costos,
        ticket_lineas_rows=tickets,
        top_n=top_n,
        min_soporte_tickets=min_soporte_tickets,
        min_lift=min_lift,
    )


@router.get("/resumen")
async def get_productos_resumen(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    top_n: int = Query(19, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, top_n=top_n)
    return {"success": True, "data": data}


@router.get("/top-19")
async def get_productos_top_19(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    limit: int = Query(19, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, top_n=limit, incluir_afinidad=False)
    return {"success": True, "data": {"periodo": data["periodo"], "resumen": data["resumen"], "top_19": data["top_19"]}}


@router.get("/ventas-cero")
async def get_productos_ventas_cero(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, incluir_afinidad=False)
    return {
        "success": True,
        "data": {
            "periodo": data["periodo"],
            "productos_ventas_cero_disponibles": data["resumen"]["productos_ventas_cero_disponibles"],
            "productos_inactivos_excluidos_cero": data["resumen"]["productos_inactivos_excluidos_cero"],
            "ventas_cero": data["ventas_cero"],
        },
    }


@router.get("/mix")
async def get_productos_mix(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, incluir_afinidad=False)
    return {"success": True, "data": {"periodo": data["periodo"], "mix": data["mix"]}}


@router.get("/rentabilidad")
async def get_productos_rentabilidad(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, incluir_afinidad=False)
    return {
        "success": True,
        "data": {
            "periodo": data["periodo"],
            "rentabilidad": data["rentabilidad"],
            "productos": data["ingenieria_menu"]["productos"],
        },
    }


@router.get("/ingenieria-menu")
async def get_productos_ingenieria_menu(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(unidades=unidades, fecha_inicio=fi, fecha_fin=ff, incluir_afinidad=False)
    return {"success": True, "data": {"periodo": data["periodo"], "ingenieria_menu": data["ingenieria_menu"]}}


@router.get("/afinidad")
async def get_productos_afinidad(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    min_soporte_tickets: int = Query(2, ge=1, le=500),
    min_lift: float = Query(1.0, ge=0.0, le=100.0),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_analisis(
        unidades=unidades,
        fecha_inicio=fi,
        fecha_fin=ff,
        min_soporte_tickets=min_soporte_tickets,
        min_lift=min_lift,
        incluir_afinidad=True,
    )
    return {"success": True, "data": {"periodo": data["periodo"], "afinidad": data["afinidad"]}}
