"""Repositorio solo lectura de Datos y Conciliación Comercial (Frente A).

Fuentes SQL Server EDARSAHUB exclusivamente (NO-LIVE, NO MongoDB):
- ``dbo.Unidades_Negocio`` (vía ``UnidadesService``)
- ``dbo.vw_Comercial_KPIs_Diarios_v2_Runtime`` (ventas canónicas con IVA)
- ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` (detalle SR y MPRO)
- ``dbo.Sync_Sales`` (órdenes homologadas Toast POS)
- ``dbo.CavaSocios_Cargos`` (cargos financieros de Cava, lectura defensiva)
- ``dbo.Finanzas_Presupuestos`` (reutilizando ``presupuestos_repository``)
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Sequence

from modules.comercial_v2.repository_readonly import _execute_readonly_query as execute_sql_query_params
from core.unidades_service import UnidadesService

from .presupuestos_repository import (
    get_presupuestos_mensuales_finanzas,
    resolver_unidades_catalogo,
)

logger = logging.getLogger(__name__)


def _placeholders(values: Sequence[str]) -> str:
    return ", ".join(["%s"] * len(values))


def _rango_exclusivo(fecha_fin: date) -> date:
    return fecha_fin + timedelta(days=1)


def fetch_kpis_canonicos_periodo(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    """Consulta ``vw_Comercial_KPIs_Diarios_v2_Runtime`` para ventas canónicas con IVA."""
    pks = [str(u.get("unidad_negocio_pk") or "").strip() for u in unidades_catalogo if u.get("unidad_negocio_pk")]
    if not pks:
        return []
    ph = _placeholders(pks)
    sql = f"""
        SELECT
            CAST(unidad_negocio_pk AS VARCHAR(64)) AS unidad_negocio_pk,
            SUM(CAST(ISNULL(ventas_total, 0) AS FLOAT)) AS ventas_total,
            SUM(CAST(ISNULL(tickets_total, 0) AS INT)) AS tickets_total,
            SUM(CAST(ISNULL(pax_total, 0) AS INT)) AS pax_total,
            SUM(CAST(ISNULL(propinas_total, 0) AS FLOAT)) AS propinas_total,
            SUM(CAST(ISNULL(descuentos_total, 0) AS FLOAT)) AS descuentos_total
        FROM dbo.vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE CAST(unidad_negocio_pk AS VARCHAR(64)) IN ({ph})
          AND fecha_operacion >= %s
          AND fecha_operacion < %s
        GROUP BY CAST(unidad_negocio_pk AS VARCHAR(64))
    """
    params = tuple(pks) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    return execute_sql_query_params(sql, params) or []


def fetch_movimientos_detalle_conciliacion(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    """Consulta detalle de productos/partidas en EDARSAHUB para separar venta efectiva, anticipos, cavas y apps."""
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) AS unidad_codigo,
            CAST(ISNULL(Familia, '') AS NVARCHAR(150)) AS familia,
            CAST(ISNULL(Subfamilia, '') AS NVARCHAR(150)) AS subfamilia,
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)) AS nombre_producto,
            CAST(ISNULL(CanceladoOrigen, 0) AS INT) AS cancelado_origen,
            SUM(CAST(ISNULL(ImporteTotal, 0) AS FLOAT)) AS importe_con_iva,
            SUM(CAST(ISNULL(Descuento, 0) AS FLOAT)) AS descuento
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
        GROUP BY
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))),
            CAST(ISNULL(Familia, '') AS NVARCHAR(150)),
            CAST(ISNULL(Subfamilia, '') AS NVARCHAR(150)),
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)),
            CAST(ISNULL(CanceladoOrigen, 0) AS INT)
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.warning("Frente A detalle POS no disponible temporalmente: %s", exc)
        return []


def fetch_cava_cargos_periodo(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    """Consulta referencia solo lectura de cargos financieros en ``dbo.CavaSocios_Cargos``."""
    pks = [str(u.get("unidad_negocio_pk") or "").strip() for u in unidades_catalogo if u.get("unidad_negocio_pk")]
    if not pks:
        return []
    ph = _placeholders(pks)
    sql = f"""
        SELECT
            CAST(UnidadNegocioPK AS VARCHAR(64)) AS unidad_negocio_pk,
            SUM(CAST(ISNULL(Monto, 0) AS FLOAT)) AS monto
        FROM dbo.CavaSocios_Cargos
        WHERE CAST(UnidadNegocioPK AS VARCHAR(64)) IN ({ph})
          AND FechaCargo >= %s
          AND FechaCargo < %s
        GROUP BY CAST(UnidadNegocioPK AS VARCHAR(64))
    """
    params = tuple(pks) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente A CavaSocios_Cargos omitido por esquema/ausencia: %s", exc)
        return []


def fetch_presupuesto_agregado_periodo(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> Dict[str, float]:
    """Obtiene presupuesto mensual agregado desde ``dbo.Finanzas_Presupuestos`` sin duplicar lógica."""
    anios = sorted({fecha_inicio.year, fecha_fin.year})
    meses_por_anio: Dict[int, set[int]] = {}
    cur = date(fecha_inicio.year, fecha_inicio.month, 1)
    lim = date(fecha_fin.year, fecha_fin.month, 1)
    while cur <= lim:
        meses_por_anio.setdefault(cur.year, set()).add(cur.month)
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)

    totales: Dict[str, float] = {}
    for anio in anios:
        try:
            rows = get_presupuestos_mensuales_finanzas(unidades_catalogo, anio) or []
        except Exception as exc:
            logger.debug("Frente A presupuestos omitido para anio %s: %s", anio, exc)
            continue
        meses_validos = meses_por_anio.get(anio, set())
        for r in rows:
            mes = int(r.get("mes") or r.get("Mes") or 0)
            if mes not in meses_validos:
                continue
            pk = str(r.get("unidad_negocio_pk") or "").strip().upper()
            if not pk:
                continue
            monto = float(r.get("monto_presupuestado") or r.get("MontoPresupuestado") or 0.0)
            totales[pk] = round(totales.get(pk, 0.0) + monto, 2)
    return totales


__all__ = [
    "UnidadesService",
    "resolver_unidades_catalogo",
    "fetch_kpis_canonicos_periodo",
    "fetch_movimientos_detalle_conciliacion",
    "fetch_cava_cargos_periodo",
    "fetch_presupuesto_agregado_periodo",
]
