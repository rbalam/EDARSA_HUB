"""Rutas canónicas de Presupuestos de Ventas (Macrolote A).

Prefijo montado en ``get_comercial_v2_router()``: ``/api/v2/comercial/presupuestos/*``.
Reutiliza estrictamente:
- ``get_current_user_dual_dependency``
- ``get_unidades_permitidas_v2`` (resolución RBAC fail-closed certificada en 63b943a50e)
- ``dbo.Finanzas_Presupuestos`` + ``vw_Comercial_KPIs_Diarios_v2_Runtime`` + calendario operativo.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.security import get_current_user_dual_dependency
from core.unidades_service import UnidadesService
from core.utils.operational_window import get_mexico_now

from .presupuestos_repository import (
    get_calendario_laboral,
    get_fechas_operativas_actuales,
    get_horarios_operativos_unidades,
    get_presupuestos_mensuales_finanzas,
    get_ventas_dia_abiertas_mapa,
    get_ventas_diarias_y_pesos,
    resolver_unidades_catalogo,
    upsert_presupuesto_mensual_finanzas,
)
from .presupuestos_service import calcular_resumen_presupuestos_ventas
from .routes import get_unidades_permitidas_v2

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/comercial/presupuestos",
    tags=["Comercial V2 - Presupuestos de Ventas"],
)

_PERMISOS_EDICION_PRESUPUESTO = frozenset({
    "FINANZAS_EDITAR",
    "FINANZAS_ADMINISTRAR",
    "COMERCIAL_EDITAR",
    "PRESUPUESTOS_EDITAR",
    "RBAC_ADMIN",
})


class PresupuestoMensualUpsertRequest(BaseModel):
    unidad_negocio_pk: str = Field(..., min_length=3, max_length=64)
    anio: int = Field(..., ge=2020, le=2100)
    mes: int = Field(..., ge=1, le=12)
    monto_presupuestado: float = Field(..., ge=0.0, le=1_000_000_000.0)
    categoria: str = Field(default="Ventas", min_length=2, max_length=80)
    subcategoria: Optional[str] = Field(default="Presupuesto Comercial", max_length=120)
    notas: Optional[str] = Field(default=None, max_length=500)


async def _puede_editar_presupuesto(current_user: Dict[str, Any]) -> bool:
    try:
        from core.rbac_helper_sql import has_full_access

        if has_full_access(current_user):
            return True
    except Exception:
        pass
    try:
        from core.user_access_context import resolve_user_access_context

        ctx = await resolve_user_access_context(current_user)
        if getattr(ctx, "tiene_acceso_global", False):
            return True
        permisos = {str(p or "").strip().upper() for p in (getattr(ctx, "permisos", None) or ())}
        return bool(permisos & _PERMISOS_EDICION_PRESUPUESTO)
    except Exception:
        return False


async def _resolver_alcance_unidades(
    current_user: Dict[str, Any],
    unidad_negocio_pk: Optional[str] = None,
) -> List[Dict[str, Any]]:
    permitidas = await get_unidades_permitidas_v2(current_user)
    if not permitidas:
        raise HTTPException(
            status_code=403,
            detail="No tiene unidades de negocio asignadas para consultar presupuestos de ventas",
        )
    catalogo = resolver_unidades_catalogo(permitidas)
    if not catalogo:
        raise HTTPException(
            status_code=403,
            detail="No se resolvieron unidades de negocio activas autorizadas",
        )

    if unidad_negocio_pk:
        raw = str(unidad_negocio_pk).strip()
        if raw.lower() not in {"all", "todas", "todos"}:
            codigo_req = None
            try:
                codigo_req = UnidadesService.resolver_codigo(raw)
            except Exception:
                codigo_req = None
            codigo_norm = str(codigo_req or raw).strip().upper()
            pk_norm = raw.lower()
            filtradas = [
                u
                for u in catalogo
                if u["codigo"] == codigo_norm or u["unidad_negocio_pk"] == pk_norm
            ]
            if not filtradas:
                raise HTTPException(
                    status_code=403,
                    detail="No tiene permiso para consultar la unidad de negocio solicitada",
                )
            return filtradas
    return catalogo


def _parse_periodos_param(periodos: Optional[str]) -> Optional[List[Tuple[int, int]]]:
    if not periodos or not isinstance(periodos, str):
        return None
    raw_items = [item.strip() for item in periodos.split(",") if item.strip()]
    if not raw_items:
        return None
    parsed: List[Tuple[int, int]] = []
    seen: set[Tuple[int, int]] = set()
    for item in raw_items:
        parts = item.split("-")
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise HTTPException(
                status_code=400,
                detail="periodos debe usar formato YYYY-MM separado por coma",
            )
        y = int(parts[0])
        m = int(parts[1])
        if not (2000 <= y <= 2100 and 1 <= m <= 12):
            raise HTTPException(
                status_code=400,
                detail="periodos fuera de rango permitido",
            )
        pair = (y, m)
        if pair not in seen:
            seen.add(pair)
            parsed.append(pair)
    return sorted(parsed)


def _resolver_fechas_consulta(
    *,
    fecha_inicio: Optional[date],
    fecha_fin: Optional[date],
    anio: Optional[int],
    mes: Optional[int],
    fecha_corte: Optional[date] = None,
    fecha_operativa_actual: Optional[date] = None,
) -> tuple[date, date, date]:
    hoy = fecha_operativa_actual or get_mexico_now().date()
    if fecha_inicio and fecha_fin:
        if fecha_inicio > fecha_fin:
            raise HTTPException(
                status_code=400,
                detail="fecha_inicio no puede ser mayor que fecha_fin",
            )
        corte_base = fecha_corte if fecha_corte is not None else hoy
        ref = min(fecha_fin, corte_base)
        return ref, fecha_inicio, fecha_fin

    ref_base = fecha_corte if fecha_corte is not None else hoy
    y = int(anio or ref_base.year)
    m = int(mes or ref_base.month)
    if not (1 <= m <= 12):
        raise HTTPException(status_code=400, detail="mes debe estar entre 1 y 12")
    _, last_d = calendar.monthrange(y, m)
    f_ini = date(y, m, 1)
    f_fin = date(y, m, last_d)
    ref = min(f_fin, ref_base)
    return ref, f_ini, f_fin


def _construir_resumen_presupuestos_sync(
    *,
    unidades: List[Dict[str, Any]],
    fecha_inicio: Optional[date],
    fecha_fin: Optional[date],
    anio: Optional[int],
    mes: Optional[int],
    fecha_corte: Optional[date],
    incluir_dia_actual: bool,
    meses_acumulado: Optional[List[Tuple[int, int]]],
) -> Dict[str, Any]:
    codigos = [u["codigo"] for u in unidades]
    ventas_abiertas = get_ventas_dia_abiertas_mapa(codigos) if incluir_dia_actual else {}

    fecha_operativa_actual: Optional[date] = None
    if ventas_abiertas:
        fecha_operativa_actual = max(f for f, _ in ventas_abiertas.values())
    elif fecha_corte is None:
        fechas_op = get_fechas_operativas_actuales(codigos)
        if fechas_op:
            fecha_operativa_actual = max(fechas_op.values())

    fecha_ref, f_ini, f_fin = _resolver_fechas_consulta(
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        anio=anio,
        mes=mes,
        fecha_corte=fecha_corte,
        fecha_operativa_actual=fecha_operativa_actual,
    )
    anios_req = {fecha_ref.year, f_ini.year, f_fin.year}
    if meses_acumulado:
        anios_req.update(a for a, _ in meses_acumulado)

    presupuestos = get_presupuestos_mensuales_finanzas(unidades=unidades, anios=anios_req)
    horarios = get_horarios_operativos_unidades(codigos)
    descansos, festivos = get_calendario_laboral(
        min(date(fecha_ref.year, 1, 1), f_ini),
        max(date(fecha_ref.year, 12, 31), f_fin),
    )
    ventas_map, pesos_dow, respaldo_map = get_ventas_diarias_y_pesos(
        codigos=codigos,
        fecha_inicio=min(date(fecha_ref.year, 1, 1), f_ini),
        fecha_fin=max(date(fecha_ref.year, 12, 31), f_fin),
        fecha_referencia=fecha_ref,
    )

    return calcular_resumen_presupuestos_ventas(
        unidades=unidades,
        fecha_referencia=fecha_ref,
        fecha_inicio_acumulado=f_ini,
        fecha_fin_acumulado=f_fin,
        presupuestos_mensuales=presupuestos,
        ventas_diarias_cerradas=ventas_map,
        ventas_dia_abiertas=ventas_abiertas,
        horarios_operativos=horarios,
        pesos_historicos_dow=pesos_dow,
        dias_descanso=descansos,
        dias_festivos=festivos,
        ventas_historicas_respaldo=respaldo_map,
        incluir_dia_actual=incluir_dia_actual,
        meses_acumulado=meses_acumulado,
    )


async def _construir_payload_presupuestos(
    *,
    current_user: Dict[str, Any],
    fecha_inicio: Optional[date],
    fecha_fin: Optional[date],
    anio: Optional[int],
    mes: Optional[int],
    unidad_negocio_pk: Optional[str],
    incluir_dia_actual: bool,
    fecha_corte: Optional[date] = None,
    periodos: Optional[str] = None,
) -> Dict[str, Any]:
    meses_acumulado = _parse_periodos_param(periodos)
    unidades = await _resolver_alcance_unidades(current_user, unidad_negocio_pk)
    puede_editar = await _puede_editar_presupuesto(current_user)
    codigos = [u["codigo"] for u in unidades]

    resumen = await asyncio.to_thread(
        _construir_resumen_presupuestos_sync,
        unidades=unidades,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        anio=anio,
        mes=mes,
        fecha_corte=fecha_corte,
        incluir_dia_actual=incluir_dia_actual,
        meses_acumulado=meses_acumulado,
    )
    resumen["permisos"] = {
        "puede_editar": puede_editar,
        "unidades_autorizadas": codigos,
    }
    return resumen


@router.get("/resumen")
async def obtener_resumen_presupuestos(
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    anio: Optional[int] = Query(default=None, ge=2020, le=2100),
    mes: Optional[int] = Query(default=None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    incluir_dia_actual: bool = Query(default=True),
    fecha_corte: Optional[date] = Query(default=None),
    periodos: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Resumen consolidado y por unidad de ventas reales vs presupuesto (diario, mensual, acumulado, anual)."""
    corte_val = fecha_corte if isinstance(fecha_corte, date) else None
    periodos_val = periodos if isinstance(periodos, str) else None
    data = await _construir_payload_presupuestos(
        current_user=current_user,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        anio=anio,
        mes=mes,
        unidad_negocio_pk=unidad_negocio_pk,
        incluir_dia_actual=incluir_dia_actual,
        fecha_corte=corte_val,
        periodos=periodos_val,
    )
    return {"success": True, "data": data}


@router.get("/serie-diaria")
async def obtener_serie_diaria_presupuestos(
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    anio: Optional[int] = Query(default=None, ge=2020, le=2100),
    mes: Optional[int] = Query(default=None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    incluir_dia_actual: bool = Query(default=True),
    fecha_corte: Optional[date] = Query(default=None),
    periodos: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Serie día a día de venta real vs presupuesto diario ponderado por calendario operativo."""
    corte_val = fecha_corte if isinstance(fecha_corte, date) else None
    periodos_val = periodos if isinstance(periodos, str) else None
    data = await _construir_payload_presupuestos(
        current_user=current_user,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        anio=anio,
        mes=mes,
        unidad_negocio_pk=unidad_negocio_pk,
        incluir_dia_actual=incluir_dia_actual,
        fecha_corte=corte_val,
        periodos=periodos_val,
    )
    return {
        "success": True,
        "data": {
            "fecha_referencia": data["fecha_referencia"],
            "rango_acumulado": data["rango_acumulado"],
            "serie_diaria": data["serie_diaria"],
            "fuentes_canonicas": data["fuentes_canonicas"],
        },
    }


@router.get("/alertas")
async def obtener_alertas_presupuestos(
    anio: Optional[int] = Query(default=None, ge=2020, le=2100),
    mes: Optional[int] = Query(default=None, ge=1, le=12),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Alertas priorizadas de desviación presupuestal y ritmo diario requerido."""
    data = await _construir_payload_presupuestos(
        current_user=current_user,
        fecha_inicio=None,
        fecha_fin=None,
        anio=anio,
        mes=mes,
        unidad_negocio_pk=unidad_negocio_pk,
        incluir_dia_actual=True,
    )
    return {
        "success": True,
        "data": {
            "fecha_referencia": data["fecha_referencia"],
            "total_alertas": len(data["alertas"]),
            "alertas": data["alertas"],
        },
    }


@router.put("/mensual")
async def guardar_presupuesto_mensual(
    body: PresupuestoMensualUpsertRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Crea o actualiza el presupuesto mensual de ventas en ``dbo.Finanzas_Presupuestos`` (RBAC estricto)."""
    if not await _puede_editar_presupuesto(current_user):
        raise HTTPException(
            status_code=403,
            detail="No cuenta con permiso para capturar o modificar presupuestos de ventas",
        )
    requested = body.unidad_negocio_pk.strip()
    if not requested or requested.lower() in {"all", "todas", "todos"}:
        raise HTTPException(422, "Seleccione una unidad específica para el presupuesto")
    unidades = await _resolver_alcance_unidades(current_user, requested)
    if len(unidades) != 1:
        raise HTTPException(409, "La unidad del presupuesto no es inequívoca")
    unidad = unidades[0]
    if not unidad.get("unidad_negocio_pk"):
        raise HTTPException(status_code=400, detail="No se pudo resolver unidad_negocio_pk canónica")

    saved = await asyncio.to_thread(
        upsert_presupuesto_mensual_finanzas,
        unidad_negocio_pk=unidad["unidad_negocio_pk"],
        anio=body.anio,
        mes=body.mes,
        monto_presupuestado=body.monto_presupuestado,
        usuario_email=str(current_user.get("email") or "sistema"),
        categoria=body.categoria,
        subcategoria=body.subcategoria,
        notas=body.notas,
    )
    return {
        "success": True,
        "data": {
            **saved,
            "unidad_codigo": unidad["codigo"],
            "unidad_nombre": unidad["nombre"],
        },
    }
