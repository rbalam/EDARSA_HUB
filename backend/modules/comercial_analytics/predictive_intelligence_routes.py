"""Rutas canónicas de Inteligencia Predictiva (Frente D — Worker 14.0 / M5).

Montadas vía ``modules.comercial_analytics.routes.router`` bajo
``/api/v2/comercial/analytics/predictivo/*``:
- ``GET  /api/v2/comercial/analytics/predictivo/resumen``
- ``GET  /api/v2/comercial/analytics/predictivo/pronostico``
- ``GET  /api/v2/comercial/analytics/predictivo/backtesting``
- ``GET  /api/v2/comercial/analytics/predictivo/factores-externos``
- ``POST /api/v2/comercial/analytics/predictivo/simular``
- ``GET  /api/v2/comercial/analytics/predictivo/alertas``
- ``GET  /api/v2/comercial/analytics/predictivo/recomendaciones``

RBAC fail-closed:
- Reutiliza ``get_current_user_dual_dependency`` + ``get_unidades_permitidas_v2``.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.security import get_current_user_dual_dependency
from core.utils.operational_window import get_mexico_now
from modules.comercial_v2.routes import get_unidades_permitidas_v2

from .predictive_intelligence_repository import (
    fetch_factores_externos_observados,
    fetch_serie_diaria_ventas_canonicas,
    resolver_unidades_predictivo,
)
from .predictive_intelligence_service import (
    construir_inteligencia_predictiva,
    simular_escenario_what_if,
)

router = APIRouter(
    prefix="/predictivo",
    tags=["Commercial Analytics - Inteligencia Predictiva (Frente D)"],
)


class SimulacionWhatIfRequest(BaseModel):
    unidad_negocio_pk: Optional[str] = Field(default=None, max_length=64)
    anio: Optional[int] = Field(default=None, ge=2020, le=2100)
    mes: Optional[int] = Field(default=None, ge=1, le=12)
    delta_precio_pct: float = Field(default=0.0, ge=-50.0, le=50.0)
    elasticidad_precio: float = Field(default=-0.35, ge=-3.0, le=0.5)
    delta_pax_pct: float = Field(default=0.0, ge=-80.0, le=100.0)
    delta_ocupacion_hotelera_pp: float = Field(default=0.0, ge=-50.0, le=50.0)
    dias_cierre_adicionales: int = Field(default=0, ge=0, le=31)


async def _resolver_alcance(
    current_user: Dict[str, Any],
    unidad_negocio_pk: Optional[str] = None,
) -> List[Dict[str, Any]]:
    permitidas = await get_unidades_permitidas_v2(current_user)
    if not permitidas:
        raise HTTPException(status_code=403, detail="No tiene unidades autorizadas para Inteligencia Predictiva")
    catalogo = resolver_unidades_predictivo(permitidas)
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


def _ejecutar_predictivo(
    *,
    unidades: List[Dict[str, Any]],
    anio: Optional[int] = None,
    mes: Optional[int] = None,
    presupuesto_objetivo: Optional[float] = None,
) -> Dict[str, Any]:
    hoy = get_mexico_now().date()
    y = anio or hoy.year
    m = mes or hoy.month
    primer_dia = date(y, m, 1)
    ultimo_dia = date(y, m, calendar.monthrange(y, m)[1])
    corte = min(hoy, ultimo_dia) if (y == hoy.year and m == hoy.month) else ultimo_dia

    inicio_respaldo = primer_dia - timedelta(days=90)
    serie_total = fetch_serie_diaria_ventas_canonicas(
        unidades_catalogo=unidades,
        fecha_inicio=inicio_respaldo,
        fecha_fin=corte,
    )
    historico_respaldo = [r for r in serie_total if str(r.get("fecha_operacion", ""))[:10] < primer_dia.isoformat()]
    historico_mes = [r for r in serie_total if str(r.get("fecha_operacion", ""))[:10] >= primer_dia.isoformat()]
    ventas_reales_acum = sum(float(r.get("ventas_total") or 0.0) for r in historico_mes)

    fechas_pendientes: List[date] = []
    if corte < ultimo_dia:
        cur = corte + timedelta(days=1)
        while cur <= ultimo_dia:
            fechas_pendientes.append(cur)
            cur += timedelta(days=1)

    factores = fetch_factores_externos_observados(anio=y, mes=m, unidades_catalogo=unidades)
    return construir_inteligencia_predictiva(
        fecha_corte=corte,
        ventas_reales_acumuladas=ventas_reales_acum,
        fechas_pendientes=fechas_pendientes,
        historico_mes=historico_mes,
        historico_respaldo=historico_respaldo,
        presupuesto_objetivo=presupuesto_objetivo,
        factores_externos=factores,
    )


@router.get("/resumen")
async def get_predictivo_resumen(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    presupuesto_objetivo: Optional[float] = Query(None, ge=0.0),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    return {
        "success": True,
        "data": _ejecutar_predictivo(
            unidades=unidades,
            anio=anio,
            mes=mes,
            presupuesto_objetivo=presupuesto_objetivo,
        ),
    }


@router.get("/pronostico")
async def get_predictivo_pronostico(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_predictivo(unidades=unidades, anio=anio, mes=mes)
    return {"success": True, "data": {"fecha_corte": data["fecha_corte"], "pronostico": data["pronostico"]}}


@router.get("/backtesting")
async def get_predictivo_backtesting(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_predictivo(unidades=unidades, anio=anio, mes=mes)
    return {"success": True, "data": {"fecha_corte": data["fecha_corte"], "backtesting": data["backtesting"]}}


@router.get("/factores-externos")
async def get_predictivo_factores_externos(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_predictivo(unidades=unidades, anio=anio, mes=mes)
    return {
        "success": True,
        "data": {"fecha_corte": data["fecha_corte"], "factores_externos": data["factores_externos"]},
    }


@router.post("/simular")
async def post_predictivo_simular(
    payload: SimulacionWhatIfRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, payload.unidad_negocio_pk)
    base = _ejecutar_predictivo(unidades=unidades, anio=payload.anio, mes=payload.mes)
    pron = base["pronostico"]
    try:
        sim = simular_escenario_what_if(
            ventas_reales_acumuladas=pron["ventas_reales_acumuladas"],
            ventas_pendientes_base=pron["ventas_pendientes_ajustadas"],
            delta_precio_pct=payload.delta_precio_pct,
            elasticidad_precio=payload.elasticidad_precio,
            delta_pax_pct=payload.delta_pax_pct,
            delta_ocupacion_hotelera_pp=payload.delta_ocupacion_hotelera_pp,
            dias_pendientes_totales=pron["dias_pendientes"],
            dias_cierre_adicionales=payload.dias_cierre_adicionales,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"success": True, "data": sim}


@router.get("/alertas")
async def get_predictivo_alertas(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    presupuesto_objetivo: Optional[float] = Query(None, ge=0.0),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_predictivo(
        unidades=unidades,
        anio=anio,
        mes=mes,
        presupuesto_objetivo=presupuesto_objetivo,
    )
    return {"success": True, "data": {"fecha_corte": data["fecha_corte"], "alertas": data["alertas"]}}


@router.get("/recomendaciones")
async def get_predictivo_recomendaciones(
    anio: Optional[int] = Query(None, ge=2020, le=2100),
    mes: Optional[int] = Query(None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(None),
    presupuesto_objetivo: Optional[float] = Query(None, ge=0.0),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
):
    unidades = await _resolver_alcance(current_user, unidad_negocio_pk)
    data = _ejecutar_predictivo(
        unidades=unidades,
        anio=anio,
        mes=mes,
        presupuesto_objetivo=presupuesto_objetivo,
    )
    return {
        "success": True,
        "data": {"fecha_corte": data["fecha_corte"], "recomendaciones": data["recomendaciones"]},
    }
