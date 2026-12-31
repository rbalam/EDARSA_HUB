"""Rutas canónicas de Datos y Conciliación Comercial (Frente A — Worker 14.0).

Montadas bajo ``get_comercial_v2_router()``:
- ``GET /api/v2/comercial/conciliacion/resumen``
- ``GET /api/v2/comercial/conciliacion/anticipos-cavas``
- ``GET /api/v2/comercial/conciliacion/aplicaciones``
- ``GET /api/v2/comercial/conciliacion/homologacion-pos``

RBAC fail-closed:
- Reutiliza ``get_current_user_dual_dependency`` + ``get_unidades_permitidas_v2``
  + ``resolver_unidades_catalogo``.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from core.security import get_current_user_dual_dependency
from core.utils.operational_window import get_mexico_now

from .conciliacion_datos_repository import (
    fetch_cava_cargos_periodo,
    fetch_kpis_canonicos_periodo,
    fetch_movimientos_detalle_conciliacion,
    fetch_presupuesto_agregado_periodo,
    resolver_unidades_catalogo,
)
from .conciliacion_datos_service import (
    TOLERANCIA_CONCILIACION_MXN_DEFAULT,
    TOLERANCIA_VARIACION_PCT_DEFAULT,
    conciliar_datos_comerciales,
    construir_matriz_homologacion_pos_frente_a,
)
from .routes import get_unidades_permitidas_v2

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/comercial/conciliacion",
    tags=["Comercial V2 - Datos y Conciliación"],
)

MAX_WINDOW_DAYS = 366


def _parse_window(fecha_inicio: Optional[str], fecha_fin: Optional[str]) -> tuple[date, date]:
    hoy = get_mexico_now().date()
    try:
        fi = date.fromisoformat(fecha_inicio) if fecha_inicio else date(hoy.year, hoy.month, 1)
        ff = date.fromisoformat(fecha_fin) if fecha_fin else hoy
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Formato de fecha inválido (use YYYY-MM-DD): {exc}") from exc
    if ff < fi:
        raise HTTPException(status_code=422, detail="fecha_fin no puede ser anterior a fecha_inicio")
    if (ff - fi).days > MAX_WINDOW_DAYS:
        raise HTTPException(status_code=422, detail=f"La ventana máxima permitida es de {MAX_WINDOW_DAYS} días")
    return fi, ff


async def _resolver_unidades_autorizadas(
    current_user: Dict[str, Any],
    unidad_negocio_pk: Optional[str] = None,
) -> List[Dict[str, Any]]:
    permitidas = await get_unidades_permitidas_v2(current_user)
    if not permitidas:
        raise HTTPException(
            status_code=403,
            detail="No tiene unidades de negocio asignadas para consultar conciliación comercial",
        )
    catalogo = resolver_unidades_catalogo(permitidas)
    if not catalogo:
        raise HTTPException(
            status_code=403,
            detail="No se resolvieron unidades activas autorizadas para conciliación comercial",
        )
    if unidad_negocio_pk:
        raw = str(unidad_negocio_pk).strip().upper()
        filtradas = [
            u
            for u in catalogo
            if str(u.get("unidad_negocio_pk") or "").strip().upper() == raw
            or str(u.get("codigo") or "").strip().upper() == raw
        ]
        if not filtradas:
            raise HTTPException(
                status_code=403,
                detail="La unidad solicitada no pertenece al alcance autorizado del usuario",
            )
        return filtradas
    return catalogo


def _ejecutar_conciliacion(
    *,
    unidades_catalogo: List[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
    tolerancia_mxn: float = TOLERANCIA_CONCILIACION_MXN_DEFAULT,
    tolerancia_pct: float = TOLERANCIA_VARIACION_PCT_DEFAULT,
) -> Dict[str, Any]:
    kpis = fetch_kpis_canonicos_periodo(
        unidades_catalogo=unidades_catalogo,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    detalle = fetch_movimientos_detalle_conciliacion(
        unidades_catalogo=unidades_catalogo,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    cavas = fetch_cava_cargos_periodo(
        unidades_catalogo=unidades_catalogo,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    presupuestos = fetch_presupuesto_agregado_periodo(
        unidades_catalogo=unidades_catalogo,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    return conciliar_datos_comerciales(
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        unidades_catalogo=unidades_catalogo,
        kpis_diarios_rows=kpis,
        movimientos_detalle_rows=detalle,
        cava_cargos_rows=cavas,
        presupuestos_por_unidad=presupuestos,
        tolerancia_mxn=tolerancia_mxn,
        tolerancia_pct=tolerancia_pct,
    )


@router.get("/resumen")
async def get_conciliacion_resumen(
    fecha_inicio: Optional[str] = Query(None, description="YYYY-MM-DD"),
    fecha_fin: Optional[str] = Query(None, description="YYYY-MM-DD"),
    unidad_negocio_pk: Optional[str] = Query(None),
    tolerancia_mxn: float = Query(TOLERANCIA_CONCILIACION_MXN_DEFAULT, ge=0.0, le=100000.0),
    tolerancia_pct: float = Query(TOLERANCIA_VARIACION_PCT_DEFAULT, ge=0.0, le=100.0),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_unidades_autorizadas(current_user, unidad_negocio_pk)
    data = _ejecutar_conciliacion(
        unidades_catalogo=unidades,
        fecha_inicio=fi,
        fecha_fin=ff,
        tolerancia_mxn=tolerancia_mxn,
        tolerancia_pct=tolerancia_pct,
    )
    return {"success": True, "data": data}


@router.get("/anticipos-cavas")
async def get_conciliacion_anticipos_cavas(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_unidades_autorizadas(current_user, unidad_negocio_pk)
    data = _ejecutar_conciliacion(
        unidades_catalogo=unidades,
        fecha_inicio=fi,
        fecha_fin=ff,
    )
    return {
        "success": True,
        "data": {
            "periodo": data["periodo"],
            "anticipos_financieros_excluidos": data["resumen_global"]["anticipos_financieros_excluidos"],
            "cavas_financieras_pos_excluidas": data["resumen_global"]["cavas_financieras_pos_excluidas"],
            "cavas_cargos_sql_referencia": data["resumen_global"]["cavas_cargos_sql_referencia"],
            "por_unidad": [
                {
                    "unidad_negocio_pk": u["unidad_negocio_pk"],
                    "unidad_codigo": u["unidad_codigo"],
                    "motor_pos": u["motor_pos"],
                    "anticipos_financieros": u["anticipos_financieros"],
                    "cavas_financieras_pos": u["cavas_financieras_pos"],
                    "cavas_cargos_sql": u["cavas_cargos_sql"],
                }
                for u in data["por_unidad"]
            ],
            "alertas": [a for a in data["alertas"] if "CAVA" in a["tipo"]],
        },
    }


@router.get("/aplicaciones")
async def get_conciliacion_aplicaciones(
    fecha_inicio: Optional[str] = Query(None),
    fecha_fin: Optional[str] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    fi, ff = _parse_window(fecha_inicio, fecha_fin)
    unidades = await _resolver_unidades_autorizadas(current_user, unidad_negocio_pk)
    data = _ejecutar_conciliacion(
        unidades_catalogo=unidades,
        fecha_inicio=fi,
        fecha_fin=ff,
    )
    return {
        "success": True,
        "data": {
            "periodo": data["periodo"],
            "venta_aplicaciones_delivery": data["resumen_global"]["venta_aplicaciones_delivery"],
            "aplicaciones_delivery": data["aplicaciones_delivery"],
        },
    }


@router.get("/homologacion-pos")
async def get_conciliacion_homologacion_pos(
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_unidades_autorizadas(current_user, unidad_negocio_pk)
    return {
        "success": True,
        "data": construir_matriz_homologacion_pos_frente_a(unidades),
    }
