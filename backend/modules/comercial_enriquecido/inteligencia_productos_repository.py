"""Repositorio solo lectura de Inteligencia de Productos (Frente B / M6).

Fuentes SQL Server EDARSAHUB exclusivamente (NO-LIVE, NO MongoDB):
- ``dbo.Unidades_Negocio`` (vía ``UnidadesService``)
- ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` (ventas por producto y tickets)
- ``dbo.Comercial_ClasificacionesProducto`` / ``dbo.Comercial_ProductosEnriquecidos`` (disponibilidad y clasificación)
- ``dbo.Recetas`` / costos vigentes de receta (lectura defensiva; si no existe costo retorna vacío y se marca ``SIN_COSTO_RECETA``)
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


def resolver_unidades_productos(unidades_permitidas: Sequence[str]) -> List[Dict[str, Any]]:
    """Resuelve unidades activas desde ``dbo.Unidades_Negocio`` sin hardcodes."""
    permitidas_norm = {str(v).strip().upper() for v in unidades_permitidas if str(v or "").strip()}
    if not permitidas_norm:
        return []
    activas = UnidadesService.obtener_activas() or []
    resultado: List[Dict[str, Any]] = []
    for u in activas:
        pk = str(u.get("unidad_negocio_pk") or u.get("id") or "").strip()
        cod = str(u.get("codigo") or "").strip().upper()
        srv = str(u.get("server_id") or "").strip().upper()
        if pk.upper() in permitidas_norm or cod in permitidas_norm or srv in permitidas_norm:
            resultado.append({
                "unidad_negocio_pk": pk or cod,
                "codigo": cod or pk,
                "nombre": str(u.get("nombre") or cod or pk).strip(),
                "system_type": str(u.get("system_type") or u.get("motor_pos") or "").strip(),
            })
    return resultado


def fetch_ventas_por_producto(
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
            NULLIF(LTRIM(RTRIM(CAST(CodigoProducto AS NVARCHAR(120)))), '') AS producto_id,
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)) AS nombre_producto,
            CAST(ISNULL(Familia, 'SIN_FAMILIA') AS NVARCHAR(150)) AS familia,
            CAST(ISNULL(Subfamilia, 'SIN_SUBFAMILIA') AS NVARCHAR(150)) AS subfamilia,
            CAST(ISNULL(CanceladoOrigen, 0) AS INT) AS cancelado_origen,
            SUM(CAST(ISNULL(Cantidad, 0) AS FLOAT)) AS cantidad,
            SUM(CAST(ISNULL(ImporteTotal, 0) AS FLOAT)) AS ventas_total,
            SUM(CAST(ISNULL(Descuento, 0) AS FLOAT)) AS descuento
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
        GROUP BY
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))),
            NULLIF(LTRIM(RTRIM(CAST(CodigoProducto AS NVARCHAR(120)))), ''),
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)),
            CAST(ISNULL(Familia, 'SIN_FAMILIA') AS NVARCHAR(150)),
            CAST(ISNULL(Subfamilia, 'SIN_SUBFAMILIA') AS NVARCHAR(150)),
            CAST(ISNULL(CanceladoOrigen, 0) AS INT)
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.warning("Frente B ventas por producto no disponibles: %s", exc)
        return []


def fetch_catalogo_disponible_productos(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            UPPER(LTRIM(RTRIM(CAST(UnidadCodigo AS VARCHAR(64))))) AS unidad_codigo,
            CAST(ISNULL(CodigoProductoOrigen, ProductoID) AS NVARCHAR(120)) AS producto_id,
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)) AS nombre_producto,
            CAST(ISNULL(FamiliaOrigen, 'SIN_FAMILIA') AS NVARCHAR(150)) AS familia,
            CAST(ISNULL(Subcategoria, 'SIN_SUBFAMILIA') AS NVARCHAR(150)) AS subfamilia,
            CAST(ISNULL(PrecioVenta, 0) AS FLOAT) AS precio_venta,
            CAST(ISNULL(Activo, 0) AS BIT) AS disponible
        FROM dbo.Comercial_ProductosEnriquecidos
        WHERE UPPER(LTRIM(RTRIM(CAST(UnidadCodigo AS VARCHAR(64))))) IN ({ph})
    """
    try:
        return execute_sql_query_params(sql, tuple(codigos)) or []
    except Exception as exc:
        logger.debug("Frente B catálogo enriquecido omitido: %s", exc)
        return []


def fetch_costos_receta_vigentes(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT
            UPPER(LTRIM(RTRIM(CAST(UnidadCodigo AS VARCHAR(64))))) AS unidad_codigo,
            CAST(CodigoProducto AS NVARCHAR(120)) AS producto_id,
            CAST(CostoUnitario AS FLOAT) AS costo_unitario,
            FechaActualizacion AS fecha_vigencia
        FROM dbo.Comercial_CostosRecetaVigentes
        WHERE UPPER(LTRIM(RTRIM(CAST(UnidadCodigo AS VARCHAR(64))))) IN ({ph})
          AND Activo = 1
    """
    try:
        return execute_sql_query_params(sql, tuple(codigos)) or []
    except Exception as exc:
        logger.debug("Frente B costos receta vigentes no encontrados (se reportará SIN_COSTO_RECETA): %s", exc)
        return []


def fetch_ticket_lineas_afinidad(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
    max_rows: int = 25000,
) -> List[Dict[str, Any]]:
    codigos = [str(u.get("codigo") or "").strip().upper() for u in unidades_catalogo if u.get("codigo")]
    if not codigos:
        return []
    ph = _placeholders(codigos)
    sql = f"""
        SELECT TOP ({int(max_rows)})
            UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) AS unidad_codigo,
            CONVERT(VARCHAR(10), Fecha, 23) AS fecha_operativa,
            CONCAT(UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))), '|', CONVERT(VARCHAR(10), Fecha, 23), '|', CAST(NumeroTicket AS VARCHAR(64))) AS ticket_id,
            NULLIF(LTRIM(RTRIM(CAST(CodigoProducto AS NVARCHAR(120)))), '') AS producto_id,
            CAST(ISNULL(NombreProducto, '') AS NVARCHAR(250)) AS nombre_producto,
            CAST(ISNULL(Familia, '') AS NVARCHAR(150)) AS familia,
            CAST(ISNULL(CanceladoOrigen, 0) AS INT) AS cancelado_origen
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
        WHERE UPPER(LTRIM(RTRIM(CAST(Unidad AS VARCHAR(64))))) IN ({ph})
          AND Fecha >= %s
          AND Fecha < %s
          AND ISNULL(CanceladoOrigen, 0) = 0
        ORDER BY Fecha, Unidad, NumeroTicket
    """
    params = tuple(codigos) + (fecha_inicio.isoformat(), _rango_exclusivo(fecha_fin).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.debug("Frente B líneas de ticket para afinidad omitidas: %s", exc)
        return []
