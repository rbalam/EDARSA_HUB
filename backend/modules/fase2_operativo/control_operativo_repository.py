"""Repositorio canónico solo lectura para KPIs de Control Operativo POS (Macrolotes B+C).

Fuentes SQL Server EDARSAHUB (sin conexiones LIVE a POS ni MongoDB):
- ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` (SoftRestaurant y MPRO)
- ``dbo.Sync_Sales`` (Toast POS — ``ToastUniversalRobot``)
- ``dbo.vw_Comercial_KPIs_Diarios_v2_Runtime`` (denominador ``ventas_total`` con IVA)
- ``core.unidades_service.UnidadesService`` (``dbo.Unidades_Negocio``)
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)


def _execute_readonly_query(query: str, params: Any = None) -> List[Dict[str, Any]]:
    """Ejecuta consulta SQL parametrizada de SOLO LECTURA en EDARSAHUB (HRLectura)."""
    import pymssql
    from core.server_registry import EDARSAHUB_CONFIG

    conn = pymssql.connect(
        server=EDARSAHUB_CONFIG["host"],
        port=int(EDARSAHUB_CONFIG["port"]),
        database=EDARSAHUB_CONFIG["database"],
        user=EDARSAHUB_CONFIG["username"],
        password=EDARSAHUB_CONFIG["password"],
        timeout=30,
        login_timeout=15,
        as_dict=True,
    )
    try:
        cur = conn.cursor()
        if params:
            cur.execute(query, tuple(params))
        else:
            cur.execute(query)
        rows = cur.fetchall() or []
        return [dict(r) for r in rows]
    finally:
        conn.close()


def resolver_unidades_operativas(codigos_permitidos: Sequence[str]) -> List[Dict[str, Any]]:
    from core.unidades_service import UnidadesService

    allowed = {str(c).strip().upper() for c in codigos_permitidos if str(c).strip()}
    if not allowed:
        return []
    out: List[Dict[str, Any]] = []
    for u in UnidadesService.get_all():
        cod = str(u.get("codigo") or "").strip().upper()
        if cod in allowed:
            out.append({
                "codigo": cod,
                "nombre": str(u.get("nombre") or cod),
                "unidad_negocio_pk": str(u.get("unidad_negocio_pk") or u.get("id") or "").strip().lower(),
                "sistema_origen": str(u.get("sistema_origen") or "").strip().upper(),
                "server_id": str(u.get("server_id") or "").strip(),
                "sucursal_origen_id": str(u.get("sucursal_origen_id") or "").strip(),
            })
    out.sort(key=lambda x: x["codigo"])
    return out


def fetch_filas_control_detalle_pos(
    *,
    codigos_unidades: Sequence[str],
    fecha_inicio: date,
    fecha_fin: date,
    sistema_origen: Optional[str] = None,
    numero_ticket: Optional[str] = None,
    max_rows: int = 15000,
) -> List[Dict[str, Any]]:
    """Consulta indexada sobre ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` filtrando solo filas relevantes."""
    clean = sorted({str(c).strip().upper() for c in codigos_unidades if str(c).strip()})
    if not clean:
        return []

    ph = ", ".join(["%s"] * len(clean))
    params: List[Any] = [fecha_inicio.isoformat(), fecha_fin.isoformat(), *clean]
    extra_clauses: List[str] = []

    if sistema_origen:
        sis = str(sistema_origen).strip().upper()
        if sis == "TOAST_POS":
            return []
        extra_clauses.append("AND UPPER(LTRIM(RTRIM(ISNULL(sistema_origen, '')))) = %s")
        params.append(sis)

    if numero_ticket:
        extra_clauses.append("AND LTRIM(RTRIM(ISNULL(numero_ticket, ''))) = %s")
        params.append(str(numero_ticket).strip())
        # En drilldown de ticket devolvemos todas las partidas del ticket para trazabilidad completa
        control_predicate = ""
    else:
        control_predicate = """
          AND (
              ISNULL(cancelado_origen, 0) = 1
              OR UPPER(LTRIM(RTRIM(ISNULL(estado_origen, '')))) IN ('CA', 'CANCELADO', 'VOID', 'VOIDED')
              OR ISNULL(descuento, 0) > 0
              OR ISNULL(descuento_pct, 0) > 0
              OR (ISNULL(importe_bruto, 0) > 0 AND ISNULL(importe_neto, 0) = 0)
              OR ISNULL(ticket_impresiones, 0) > 1
              OR ISNULL(cantidad, 0) < 0
              OR ISNULL(importe_neto, 0) < 0
              OR (ticket_oper_baja IS NOT NULL AND LTRIM(RTRIM(ticket_oper_baja)) <> '')
              OR (partida_oper_baja IS NOT NULL AND LTRIM(RTRIM(partida_oper_baja)) <> '')
              OR (tipo_descuento_descripcion IS NOT NULL AND LTRIM(RTRIM(tipo_descuento_descripcion)) <> '')
              OR (partida_comentario_cancelacion IS NOT NULL AND LTRIM(RTRIM(partida_comentario_cancelacion)) <> '')
              OR (partida_comentario_descuento IS NOT NULL AND LTRIM(RTRIM(partida_comentario_descuento)) <> '')
              OR (ticket_comentario_descuento IS NOT NULL AND LTRIM(RTRIM(ticket_comentario_descuento)) <> '')
          )
        """

    limit_n = max(1, min(int(max_rows), 25000))
    extra_sql = "\n".join(extra_clauses)
    query = f"""
        SELECT TOP ({limit_n})
            UPPER(LTRIM(RTRIM(unidad_negocio_id))) AS unidad_negocio_id,
            unidad_negocio_nombre,
            sucursal_id,
            sistema_origen,
            CAST(fecha_operacion AS DATE) AS fecha_operacion,
            fecha_hora,
            numero_ticket,
            id_transaccion,
            folio_origen,
            producto_codigo_fuente,
            producto_nombre,
            cantidad,
            precio_unitario,
            importe_bruto,
            importe_neto,
            descuento,
            descuento_pct,
            estado_origen,
            cancelado_origen,
            vendedor_id,
            vendedor_nombre,
            ticket_fecha,
            ticket_fecha_cierre,
            ticket_impresiones,
            ticket_comentario,
            ticket_comentario_descuento,
            ticket_oper_ult_modif,
            ticket_oper_baja,
            ticket_fecha_baja,
            partida_comentario,
            partida_comentario_descuento,
            partida_comentario_cancelacion,
            partida_oper_baja,
            partida_fecha_baja,
            tipo_descuento_id,
            tipo_descuento_descripcion,
            tipo_descuento_valor,
            ticket_total
        FROM dbo.Comercial_Inteligencia_VentasDetalleProducto WITH (NOLOCK)
        WHERE fecha_operacion >= %s
          AND fecha_operacion <= %s
          AND UPPER(LTRIM(RTRIM(unidad_negocio_id))) IN ({ph})
          {control_predicate}
          {extra_sql}
        ORDER BY fecha_operacion DESC, fecha_hora DESC
    """
    return _execute_readonly_query(query, tuple(params))


def fetch_ordenes_toast_sync_sales(
    *,
    codigos_unidades: Sequence[str],
    fecha_inicio: date,
    fecha_fin: date,
    sistema_origen: Optional[str] = None,
    numero_ticket: Optional[str] = None,
    max_rows: int = 5000,
) -> List[Dict[str, Any]]:
    """Consulta órdenes homologadas Toast POS desde ``dbo.Sync_Sales`` (tolerante a tabla vacía)."""
    if sistema_origen and str(sistema_origen).strip().upper() != "TOAST_POS":
        return []
    clean = sorted({str(c).strip().upper() for c in codigos_unidades if str(c).strip()})
    if not clean:
        return []

    ph = ", ".join(["%s"] * len(clean))
    params: List[Any] = [fecha_inicio.isoformat(), fecha_fin.isoformat(), *clean]
    ticket_clause = ""
    if numero_ticket:
        ticket_clause = "AND (LTRIM(RTRIM(ISNULL(NumeroTicket, ''))) = %s OR LTRIM(RTRIM(ISNULL(IdTransaccion, ''))) = %s)"
        t = str(numero_ticket).strip()
        params.extend([t, t])

    limit_n = max(1, min(int(max_rows), 10000))
    query = f"""
        SELECT TOP ({limit_n})
            id, branch, items, total, status, created_at, last_modified,
            IdTransaccion, UPPER(LTRIM(RTRIM(ISNULL(UnidadNegocio, branch)))) AS UnidadNegocio,
            MontoTotal, NumeroTicket, FechaHora
        FROM dbo.Sync_Sales WITH (NOLOCK)
        WHERE CAST(COALESCE(FechaHora, created_at) AS DATE) >= %s
          AND CAST(COALESCE(FechaHora, created_at) AS DATE) <= %s
          AND UPPER(LTRIM(RTRIM(ISNULL(UnidadNegocio, branch)))) IN ({ph})
          AND (IdTransaccion LIKE 'TST:%%' OR UPPER(LTRIM(RTRIM(ISNULL(status, '')))) IN ('VOIDED', 'REFUNDED', 'PARTIALLY_REFUNDED', 'MODIFIED'))
          {ticket_clause}
        ORDER BY COALESCE(FechaHora, created_at) DESC
    """
    try:
        return _execute_readonly_query(query, tuple(params))
    except Exception as exc:
        logger.warning("Sync_Sales Toast consulta no disponible: %s", type(exc).__name__)
        return []


def fetch_ventas_totales_por_unidad(
    *,
    codigos_unidades: Sequence[str],
    fecha_inicio: date,
    fecha_fin: date,
) -> Dict[str, float]:
    """Obtiene denominador canónico ``ventas_total`` con IVA por unidad en el periodo."""
    clean = sorted({str(c).strip().upper() for c in codigos_unidades if str(c).strip()})
    if not clean:
        return {}
    ph = ", ".join(["%s"] * len(clean))
    query = f"""
        SELECT
            UPPER(LTRIM(RTRIM(unidad_negocio_id))) AS codigo,
            SUM(CAST(ISNULL(ventas_total, 0) AS DECIMAL(18, 2))) AS ventas_total
        FROM dbo.vw_Comercial_KPIs_Diarios_v2_Runtime WITH (NOLOCK)
        WHERE UPPER(LTRIM(RTRIM(unidad_negocio_id))) IN ({ph})
          AND fecha_operacion >= %s
          AND fecha_operacion <= %s
        GROUP BY UPPER(LTRIM(RTRIM(unidad_negocio_id)))
    """
    rows = _execute_readonly_query(
        query,
        tuple(clean) + (fecha_inicio.isoformat(), fecha_fin.isoformat()),
    )
    return {
        str(r.get("codigo") or "").strip().upper(): round(float(r.get("ventas_total") or 0.0), 2)
        for r in rows
        if r.get("codigo")
    }
