"""Repositorio solo lectura de Inteligencia Operativa (Frente C / M4).

Fuentes SQL Server EDARSAHUB exclusivamente (NO-LIVE, NO MongoDB):
- ``dbo.Unidades_Negocio`` (vía ``UnidadesService``)
- ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` (meseros, tickets, upsell, incidencias)
- ``dbo.Sync_Mesas`` (mesas, secciones, apertura/cierre cuando exista)
- ``dbo.Sistema_CapacidadInstaladaUnidad`` / ``Sistema_HorariosServicioUnidad`` (lectura defensiva)
- ``dbo.RH_Asistencia`` (lectura defensiva; si no está poblada se reporta ``DATO_AUSENTE`` o proxy)
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Sequence

from modules.comercial_v2.repository_readonly import _execute_readonly_query as execute_sql_query_params
from core.unidades_service import UnidadesService

logger = logging.getLogger(__name__)


def _placeholders(values: Sequence[str]) -> str:
    return ", ".join(["%s"] * len(values))


def _rango_exclusivo(fecha_fin: date) -> date:
    return fecha_fin + timedelta(days=1)


def resolver_unidades_operativas_comercial(unidades_permitidas: Sequence[str]) -> List[Dict[str, Any]]:
    permitidas_norm = {str(v).strip().upper() for v in unidades_permitidas if str(v or "").strip()}
    if not permitidas_norm:
        return []
    activas = UnidadesService.obtener_activas() or []
    res: List[Dict[str, Any]] = []
    for u in activas:
        pk = str(u.get("unidad_negocio_pk") or u.get("id") or "").strip()
        cod = str(u.get("codigo") or "").strip().upper()
        srv = str(u.get("server_id") or "").strip().upper()
        if pk.upper() in permitidas_norm or cod in permitidas_norm or srv in permitidas_norm:
            res.append({
                "unidad_negocio_pk": pk or cod,
                "codigo": cod or pk,
                "nombre": str(u.get("nombre") or cod or pk).strip(),
                "system_type": str(u.get("system_type") or "").strip(),
            })
    return res


def fetch_tickets_por_mesero(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) AS unidad_codigo,
            CAST(ISNULL(Vendedor, 'SIN_MESERO_ASIGNADO') AS NVARCHAR(150)) AS mesero_nombre,
            CAST(ISNULL(Vendedor, 'SIN_MESERO_ASIGNADO') AS NVARCHAR(150)) AS mesero_id,
            COUNT(DISTINCT CONCAT(CONVERT(VARCHAR(10), Fecha, 23), '|', CAST(NumeroTicket AS VARCHAR(64)))) AS tickets_total,
            SUM(CAST(ISNULL(ImporteTotal, 0) AS FLOAT)) AS ventas_total,
            SUM(CAST(ISNULL(Comensales, 0) AS INT)) AS pax_total
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
          AND ISNULL(CanceladoOrigen, 0) = 0
        GROUP BY
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))),
            CAST(ISNULL(Vendedor, 'SIN_MESERO_ASIGNADO') AS NVARCHAR(150))
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente C tickets por mesero omitidos: %s", exc)
        return []


def fetch_lineas_upsell_operativa(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
    max_rows: int = 20000,
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT TOP ({int(max_rows)})
            CONCAT(UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))), '|', CONVERT(VARCHAR(10), Fecha, 23), '|', CAST(NumeroTicket AS VARCHAR(64))) AS ticket_id,
            CAST(ISNULL(Vendedor, 'SIN_MESERO_ASIGNADO') AS NVARCHAR(150)) AS mesero_id,
            CAST(ISNULL(Familia, '') AS NVARCHAR(150)) AS familia,
            CAST(ISNULL(Subfamilia, '') AS NVARCHAR(150)) AS subfamilia,
            CAST(ISNULL(CanceladoOrigen, 0) AS INT) AS cancelado_origen
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
          AND ISNULL(CanceladoOrigen, 0) = 0
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente C líneas upsell omitidas: %s", exc)
        return []


def fetch_mesas_operativa(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) AS unidad_codigo,
            CAST(ISNULL(Mesa, 'SIN_MESA') AS NVARCHAR(64)) AS mesa_id,
            CAST(ISNULL(Seccion, 'GENERAL') AS NVARCHAR(64)) AS seccion_id,
            COUNT(DISTINCT CONCAT(CONVERT(VARCHAR(10), Fecha, 23), '|', CAST(NumeroTicket AS VARCHAR(64)))) AS ciclos,
            SUM(CAST(ISNULL(ImporteTotal, 0) AS FLOAT)) AS ventas_total,
            SUM(CAST(ISNULL(Comensales, 0) AS INT)) AS comensales
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
          AND ISNULL(CanceladoOrigen, 0) = 0
          AND Mesa IS NOT NULL
        GROUP BY
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))),
            CAST(ISNULL(Mesa, 'SIN_MESA') AS NVARCHAR(64)),
            CAST(ISNULL(Seccion, 'GENERAL') AS NVARCHAR(64))
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente C mesas omitidas: %s", exc)
        return []


def fetch_capacidad_instalada_operativa(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    pks = [str(u.get("unidad_negocio_pk") or "").strip() for u in unidades_catalogo if u.get("unidad_negocio_pk")]
    if not pks:
        return []
    ph = _placeholders(pks)
    sql = f"""
        SELECT
            CAST(UnidadNegocioPK AS VARCHAR(64)) AS unidad_negocio_pk,
            CAST(ISNULL(AsientosInstalados, 0) AS INT) AS asientos_instalados,
            CAST(ISNULL(MesasInstaladas, 0) AS INT) AS mesas_instaladas,
            CAST(ISNULL(HorasServicioDia, 0) AS FLOAT) AS horas_servicio_periodo
        FROM dbo.Comercial_CapacidadInstalada
        WHERE CAST(UnidadNegocioPK AS VARCHAR(64)) IN ({ph})
          AND Activo = 1
    """
    try:
        return execute_sql_query_params(sql, tuple(pks)) or []
    except Exception as exc:
        logger.debug("Frente C capacidad instalada ausente (reportará DATO_AUSENTE): %s", exc)
        return []


def fetch_incidencias_operativas_periodo(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            CAST(ISNULL(Vendedor, 'SIN_MESERO_ASIGNADO') AS NVARCHAR(150)) AS mesero_id,
            CASE
                WHEN ISNULL(CanceladoOrigen, 0) = 1 THEN 'CANCELACIONES_PRODUCTOS'
                WHEN ISNULL(Descuento, 0) > 0 THEN 'DESCUENTOS'
                ELSE 'OTRA_INCIDENCIA'
            END AS tipo_incidencia,
            CASE
                WHEN ISNULL(CanceladoOrigen, 0) = 1 THEN CAST(ISNULL(ImporteTotal, 0) AS FLOAT)
                ELSE CAST(ISNULL(Descuento, 0) AS FLOAT)
            END AS impacto_economico
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
          AND (ISNULL(CanceladoOrigen, 0) = 1 OR ISNULL(Descuento, 0) > 0)
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente C incidencias omitidas: %s", exc)
        return []
