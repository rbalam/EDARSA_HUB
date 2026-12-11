"""EDARSA HUB - FINANZAS_CXP Bloque C: Conciliación Integral de 11 Dominios M4.

Reconcilia de manera read-only, determinista y SQL-first las 11 fuentes canónicas:
1. Compras (dbo.Compras_Ordenes)
2. Recepciones (dbo.Compras_Recepciones)
3. Documentos fiscales (dbo.Compras_DocumentosFiscales + Compras_DocumentosFiscalesRelaciones + Compras_ConciliacionSAT)
4. Cuentas por pagar (dbo.Finanzas_CuentasPorPagar)
5. Pagos (dbo.Finanzas_Pagos + dbo.Finanzas_CxP_PagosOrigenQueue)
6. Presupuestos (dbo.Finanzas_Presupuestos)
7. Tesorería (dbo.Finanzas_CxP_DecisionesPago + dbo.Usuario_Autorizaciones AUT_TES_PAGOS)
8. Bancos (dbo.Finanzas_Cat_CuentasBancarias + dbo.Finanzas_SaldosBancarios + dbo.Proveedor_Bancos)
9. COA (dbo.COA_Expedientes + dbo.COA_ExpedienteEventos)
10. Contabilidad (dbo.Finanzas_AuditoriaFinanciera)
11. MPRO sincronizado (dbo.Finanzas_CxP_Sync + dbo.Sys_Scheduler_RuntimeState)

Reglas invariantes:
- Separa explícitamente estados financieros, fiscales, bancarios y de autorización.
- Nunca considera una instrucción enviada (EN_PROCESO) como un pago efectivo.
- Cero MongoDB, cero LIVE, cero DML/DDL, RBAC fail-closed por unidad de negocio.
- Exportación CSV UTF-8 con BOM protegida contra CSV formula injection.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import io
from typing import Any, Dict, List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from core.security import get_current_user
from core.sql_first.db import fetch_all_dict
from modules.finanzas._sql_read_session import (
    query_all,
    shared_read_connection,
)

_DEFAULT_FETCH_ALL_DICT = fetch_all_dict
_CONCILIACION_TABLES = (
    "dbo.Compras_Ordenes",
    "dbo.Compras_Recepciones",
    "dbo.Compras_ConciliacionSAT",
    "dbo.Compras_DocumentosFiscales",
    "dbo.Compras_DocumentosFiscalesRelaciones",
    "dbo.Finanzas_CxP_PagosOrigenQueue",
    "dbo.Finanzas_CxP_DecisionesPago",
    "dbo.Finanzas_CuentasPorPagar",
    "dbo.Finanzas_CxP_Sync",
    "dbo.Sys_Scheduler_RuntimeState",
    "dbo.Finanzas_Presupuestos",
    "dbo.Finanzas_Cat_CuentasBancarias",
    "dbo.Finanzas_SaldosBancarios",
    "dbo.COA_Expedientes",
    "dbo.Finanzas_AuditoriaFinanciera",
)


def _q(sql: str, params=None):
    return query_all(
        sql,
        params,
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
    )
from modules.finanzas.access import (
    FINANZAS_VER,
    require_any_finanzas_permission,
    resolve_finanzas_unit_filter,
)
from modules.finanzas.utils_bancarios import mask_numero_cuenta


router = APIRouter(
    prefix="/finanzas/cuentas-por-pagar/conciliacion-integral",
    tags=["Cuentas por Pagar - Conciliación Integral 11 Dominios"],
)

DOMINIOS_CONCILIACION_11 = (
    "COMPRAS",
    "RECEPCIONES",
    "DOCUMENTOS_FISCALES",
    "CUENTAS_POR_PAGAR",
    "PAGOS",
    "PRESUPUESTOS",
    "TESORERIA",
    "BANCOS",
    "COA",
    "CONTABILIDAD",
    "MPRO_SYNC",
)

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _to_decimal(value: Any, default: str = "0.00") -> Decimal:
    if value is None or isinstance(value, bool):
        return Decimal(default)
    try:
        d = Decimal(str(value).strip())
        if not d.is_finite():
            return Decimal(default)
        return d.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _coerce_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            continue
    return None


def _table_exists(table_name: str) -> bool:
    rows = _q(
        "SELECT CASE WHEN OBJECT_ID(%s, 'U') IS NOT NULL THEN 1 ELSE 0 END AS ok",
        (table_name,),
    )
    return bool(rows and rows[0].get("ok"))


def _unit_where(
    col_expr: str,
    unidad_negocio_pk: Optional[str],
    unidades_permitidas: Optional[Sequence[str]],
    params: List[Any],
) -> Optional[str]:
    if unidad_negocio_pk:
        params.append(str(unidad_negocio_pk))
        return f"CONVERT(varchar(36), {col_expr}) = %s"
    if unidades_permitidas is not None:
        allowed = [str(u) for u in unidades_permitidas if u]
        if not allowed:
            return "1 = 0"
        ph = ", ".join(["%s"] * len(allowed))
        params.extend(allowed)
        return f"CONVERT(varchar(36), {col_expr}) IN ({ph})"
    return None


def _ppd_deadline(fecha_pago: date, day: int = 5) -> date:
    y = fecha_pago.year + (1 if fecha_pago.month == 12 else 0)
    m = 1 if fecha_pago.month == 12 else fecha_pago.month + 1
    return date(y, m, max(1, min(28, day)))


def _sanitize_csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def _build_finding(
    *,
    dominio: str,
    codigo: str,
    severidad: str,
    referencia: str,
    proveedor: Optional[str],
    unidad_codigo: Optional[str],
    monto_referencia: Decimal,
    diferencia: Decimal,
    estado_financiero: str,
    estado_fiscal: str,
    estado_bancario: str,
    estado_autorizacion: str,
    mensaje: str,
    accion_sugerida: str,
) -> Dict[str, Any]:
    return {
        "dominio": dominio,
        "codigo": codigo,
        "severidad": severidad,
        "referencia": referencia,
        "proveedor": proveedor,
        "unidad_codigo": unidad_codigo,
        "monto_referencia": float(_to_decimal(monto_referencia)),
        "diferencia": float(_to_decimal(diferencia)),
        "estados_separados": {
            "financiero": estado_financiero,
            "fiscal": estado_fiscal,
            "bancario": estado_bancario,
            "autorizacion": estado_autorizacion,
        },
        "mensaje": mensaje,
        "accion_sugerida": accion_sugerida,
    }


def get_conciliacion_integral_11_dominios(
    *,
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    solo_discrepancias: bool = False,
    dominio_filtro: Optional[str] = None,
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    """Ejecuta conciliación integral read-only sobre los 11 dominios canónicos."""
    dom_filter = str(dominio_filtro or "").strip().upper() or None
    if dom_filter and dom_filter not in DOMINIOS_CONCILIACION_11:
        raise HTTPException(
            status_code=400,
            detail=f"dominio '{dom_filter}' inválido. Valores permitidos: {', '.join(DOMINIOS_CONCILIACION_11)}",
        )
    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
        prefetch_tables=_CONCILIACION_TABLES,
    ):
        return _get_conciliacion_integral_11_dominios_impl(
            unidad_negocio_pk=unidad_negocio_pk,
            unidades_permitidas=unidades_permitidas,
            solo_discrepancias=solo_discrepancias,
            dominio_filtro=dom_filter,
            hoy=hoy,
        )


def _get_conciliacion_integral_11_dominios_impl(
    *,
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    solo_discrepancias: bool = False,
    dominio_filtro: Optional[str] = None,
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    hoy_ref = hoy or date.today()
    dom_filter = str(dominio_filtro or "").strip().upper() or None
    if dom_filter and dom_filter not in DOMINIOS_CONCILIACION_11:
        raise HTTPException(
            status_code=400,
            detail=f"dominio '{dom_filter}' inválido. Valores permitidos: {', '.join(DOMINIOS_CONCILIACION_11)}",
        )

    hallazgos: List[Dict[str, Any]] = []
    resumen_dominios: Dict[str, Dict[str, Any]] = {}

    def _register_domain(
        dom: str,
        *,
        disponible: bool,
        registros_evaluados: int,
        conciliados: int,
        discrepancias: int,
        monto_evaluado: Decimal = Decimal("0.00"),
        detalle: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not disponible:
            estado = "SIN_TABLA_CANONICA"
        elif discrepancias > 0:
            estado = "CON_DISCREPANCIAS"
        elif int(registros_evaluados) <= 0:
            estado = "DISPONIBLE_SIN_MOVIMIENTOS"
        else:
            estado = "CONCILIADO"
        resumen_dominios[dom] = {
            "dominio": dom,
            "disponible": disponible,
            "conciliacion_efectiva": bool(disponible and int(registros_evaluados) > 0 and int(discrepancias) == 0),
            "estado": estado,
            "registros_evaluados": int(registros_evaluados),
            "conciliados": int(conciliados),
            "discrepancias": int(discrepancias),
            "monto_evaluado": float(_to_decimal(monto_evaluado)),
            "detalle": detalle or {},
        }

    # 1 & 2. COMPRAS y RECEPCIONES vs CFDI (dbo.Compras_Ordenes, Compras_Recepciones, Compras_ConciliacionSAT)
    has_oc = _table_exists("dbo.Compras_Ordenes")
    has_rec = _table_exists("dbo.Compras_Recepciones")
    has_sat_conc = _table_exists("dbo.Compras_ConciliacionSAT")
    if has_oc and has_rec and has_sat_conc:
        p_cr: List[Any] = []
        w_cr = ["ISNULL(cs.Activo, 1) = 1"]
        uc = _unit_where("COALESCE(r.unidad_negocio_pk, o.unidad_negocio_pk)", unidad_negocio_pk, unidades_permitidas, p_cr)
        if uc:
            w_cr.append(uc)
        cr_rows = _q(
            "SELECT TOP 150 cs.ConciliacionSATID, cs.DocumentoFiscalID, cs.RecepcionCompraID, "
            "cs.TotalCoincide, cs.DiferenciaTotal, cs.UUIDDuplicado, cs.XMLValido, "
            "o.FolioOrden, o.Total AS TotalOrden, "
            "r.FolioRecepcion, r.Total AS TotalRecepcion, r.TieneIncidencias, "
            "UPPER(df.UUID) AS UUID, df.Total AS TotalCFDI, df.MetodoPago, df.EstatusSAT, "
            "p.RazonSocial AS ProveedorNombre, u.codigo AS unidad_codigo "
            "FROM dbo.Compras_ConciliacionSAT cs "
            "LEFT JOIN dbo.Compras_Recepciones r ON r.RecepcionCompraID = cs.RecepcionCompraID "
            "LEFT JOIN dbo.Compras_Ordenes o ON o.OrdenCompraID = r.OrdenCompraID "
            "LEFT JOIN dbo.Compras_DocumentosFiscales df ON df.DocumentoFiscalID = cs.DocumentoFiscalID "
            "LEFT JOIN dbo.Proveedor_Catalogo p ON p.ProveedorID = COALESCE(df.ProveedorID, r.ProveedorID, o.ProveedorID) "
            "LEFT JOIN dbo.Unidades_Negocio u ON CONVERT(varchar(36), u.id) = CONVERT(varchar(36), COALESCE(r.unidad_negocio_pk, o.unidad_negocio_pk)) "
            "WHERE " + " AND ".join(w_cr) + " "
            "ORDER BY cs.ConciliacionSATID DESC",
            tuple(p_cr),
        )
        oc_disc = 0
        rec_disc = 0
        oc_total = Decimal("0.00")
        rec_total = Decimal("0.00")
        for row in cr_rows:
            t_oc = _to_decimal(row.get("TotalOrden"))
            t_rec = _to_decimal(row.get("TotalRecepcion"))
            t_cfdi = _to_decimal(row.get("TotalCFDI"))
            diff_total = _to_decimal(row.get("DiferenciaTotal"))
            oc_total += t_oc
            rec_total += t_rec
            if t_oc > Decimal("0.00") and t_cfdi > Decimal("0.00") and abs(t_oc - t_cfdi) > Decimal("0.01"):
                oc_disc += 1
                hallazgos.append(_build_finding(
                    dominio="COMPRAS",
                    codigo="DESFASE_COMPRAS_VS_CFDI",
                    severidad="ALTA",
                    referencia=str(row.get("FolioOrden") or row.get("UUID") or row.get("ConciliacionSATID")),
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=t_oc,
                    diferencia=t_cfdi - t_oc,
                    estado_financiero="PENDIENTE",
                    estado_fiscal=str(row.get("MetodoPago") or "SIN_CFDI"),
                    estado_bancario="SIN_INSTRUCCION",
                    estado_autorizacion="SIN_DECISION",
                    mensaje="El importe de la Orden de Compra difiere del CFDI recibido.",
                    accion_sugerida="Revisar diferencia entre Orden de Compra y factura fiscal antes de autorizar pago.",
                ))
            if (not bool(row.get("TotalCoincide", True))) or abs(diff_total) > Decimal("0.01") or bool(row.get("TieneIncidencias")):
                rec_disc += 1
                hallazgos.append(_build_finding(
                    dominio="RECEPCIONES",
                    codigo="DESFASE_RECEPCION_VS_CFDI",
                    severidad="ALTA",
                    referencia=str(row.get("FolioRecepcion") or row.get("ConciliacionSATID")),
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=t_rec,
                    diferencia=diff_total if diff_total != Decimal("0.00") else (t_cfdi - t_rec),
                    estado_financiero="PENDIENTE",
                    estado_fiscal=str(row.get("MetodoPago") or "SIN_CFDI"),
                    estado_bancario="SIN_INSTRUCCION",
                    estado_autorizacion="SIN_DECISION",
                    mensaje="La recepción física registra diferencias o incidencias frente al CFDI.",
                    accion_sugerida="Aclarar recepción con almacén/compras antes de liberar tesorería.",
                ))
        _register_domain("COMPRAS", disponible=True, registros_evaluados=len(cr_rows), conciliados=max(0, len(cr_rows) - oc_disc), discrepancias=oc_disc, monto_evaluado=oc_total)
        _register_domain("RECEPCIONES", disponible=True, registros_evaluados=len(cr_rows), conciliados=max(0, len(cr_rows) - rec_disc), discrepancias=rec_disc, monto_evaluado=rec_total)
    else:
        _register_domain("COMPRAS", disponible=has_oc, registros_evaluados=0, conciliados=0, discrepancias=0)
        _register_domain("RECEPCIONES", disponible=has_rec, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 3. DOCUMENTOS FISCALES y COMPLEMENTOS PPD (contrato a35ee1ee)
    has_df = _table_exists("dbo.Compras_DocumentosFiscales") and _table_exists("dbo.Compras_DocumentosFiscalesRelaciones")
    if has_df:
        p_df: List[Any] = []
        w_df = [
            "ISNULL(df.Activo, 1) = 1",
            "UPPER(ISNULL(df.TipoComprobante, '')) = 'I'",
            "ISNULL(df.EstatusDocumentoFiscalID, 0) <> 5",
        ]
        uc = _unit_where("rel_cxp.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, p_df)
        if uc:
            w_df.append(uc)
        df_rows = _q(
            "SELECT TOP 150 df.DocumentoFiscalID, UPPER(df.UUID) AS UUID, df.Serie, df.Folio, "
            "df.MetodoPago, df.Total, df.EstatusSAT, df.FechaEmision, "
            "p.RazonSocial AS ProveedorNombre, u.codigo AS unidad_codigo, "
            "COALESCE(p_agg.TotalPagadoReal, cxp.MontoPagado, 0) AS MontoPagado, "
            "p_agg.UltimaFechaPago, "
            "COALESCE(rep_agg.TotalComplementado, 0) AS TotalComplementado "
            "FROM dbo.Compras_DocumentosFiscales df "
            "OUTER APPLY ("
            "  SELECT TOP 1 r.UnidadNegocioID FROM dbo.Compras_DocumentosFiscalesRelaciones r "
            "  WHERE r.DocumentoFiscalID = df.DocumentoFiscalID AND ISNULL(r.Activo, 1) = 1 "
            "  ORDER BY r.DocumentoFiscalRelacionID DESC"
            ") rel_cxp "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.id = rel_cxp.UnidadNegocioID "
            "LEFT JOIN dbo.Proveedor_Catalogo p ON p.ProveedorID = df.ProveedorID "
            "LEFT JOIN dbo.Finanzas_CuentasPorPagar cxp ON cxp.DocumentoFiscalID = df.DocumentoFiscalID AND ISNULL(cxp.Activo, 1) = 1 "
            "OUTER APPLY ("
            "  SELECT SUM(fp.MontoPagado) AS TotalPagadoReal, MAX(fp.FechaPago) AS UltimaFechaPago "
            "  FROM dbo.Finanzas_Pagos fp WHERE fp.CuentaPorPagarID = cxp.CuentaPorPagarID AND ISNULL(fp.Activo, 1) = 1"
            ") p_agg "
            "OUTER APPLY ("
            "  SELECT SUM(rel.MontoAplicado) AS TotalComplementado "
            "  FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
            "  INNER JOIN dbo.Compras_DocumentosFiscales rep_df ON rep_df.DocumentoFiscalID = rel.DocumentoFiscalID "
            "   AND ISNULL(rep_df.Activo, 1) = 1 AND UPPER(ISNULL(rep_df.TipoComprobante, '')) = 'P' "
            "   AND ISNULL(rep_df.EstatusDocumentoFiscalID, 0) <> 5 "
            "  WHERE rel.TipoContexto = N'CXP' AND rel.EntidadID LIKE 'PPD:' + UPPER(df.UUID) + ':%' AND ISNULL(rel.Activo, 1) = 1"
            ") rep_agg "
            "WHERE " + " AND ".join(w_df) + " ORDER BY df.DocumentoFiscalID DESC",
            tuple(p_df),
        )
        df_disc = 0
        df_total = Decimal("0.00")
        for row in df_rows:
            tot = _to_decimal(row.get("Total"))
            pag = _to_decimal(row.get("MontoPagado"))
            comp = _to_decimal(row.get("TotalComplementado"))
            df_total += tot
            metodo = str(row.get("MetodoPago") or "").upper()
            sat_est = str(row.get("EstatusSAT") or "").upper()
            if sat_est == "CANCELADO" and pag > Decimal("0.00"):
                df_disc += 1
                hallazgos.append(_build_finding(
                    dominio="DOCUMENTOS_FISCALES",
                    codigo="CFDI_CANCELADO_CON_PAGO",
                    severidad="CRITICA",
                    referencia=str(row.get("UUID") or row.get("Folio")),
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=tot,
                    diferencia=pag,
                    estado_financiero="PAGADA" if pag >= tot else "PARCIALMENTE_PAGADA",
                    estado_fiscal="CFDI_CANCELADO",
                    estado_bancario="CONFIRMADA_BANCARIA",
                    estado_autorizacion="AUTORIZADA",
                    mensaje="Existe un pago aplicado contra un CFDI cancelado ante el SAT.",
                    accion_sugerida="Solicitar sustitución de CFDI o iniciar aclaración/reversión con proveedor.",
                ))
            elif metodo == "PPD" and pag > Decimal("0.00") and (pag - comp) > Decimal("0.01"):
                df_disc += 1
                ref_dt = _coerce_date(row.get("UltimaFechaPago")) or _coerce_date(row.get("FechaEmision")) or hoy_ref
                limite = _ppd_deadline(ref_dt)
                vencido = hoy_ref > limite
                hallazgos.append(_build_finding(
                    dominio="DOCUMENTOS_FISCALES",
                    codigo="PPD_COMPLEMENTO_VENCIDO" if vencido else "PPD_COMPLEMENTO_PENDIENTE",
                    severidad="CRITICA" if vencido else "ALTA",
                    referencia=str(row.get("UUID") or row.get("Folio")),
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=pag,
                    diferencia=pag - comp,
                    estado_financiero="PAGADA" if pag >= tot else "PARCIALMENTE_PAGADA",
                    estado_fiscal="PPD_VENCIDO" if vencido else "PPD_PENDIENTE_COMPLEMENTO",
                    estado_bancario="CONFIRMADA_BANCARIA",
                    estado_autorizacion="AUTORIZADA",
                    mensaje=f"Complemento de pago PPD faltante (límite fiscal {limite.isoformat()}).",
                    accion_sugerida="Requerir al proveedor el CFDI de pago tipo P en el Portal de Proveedores.",
                ))
        _register_domain("DOCUMENTOS_FISCALES", disponible=True, registros_evaluados=len(df_rows), conciliados=max(0, len(df_rows) - df_disc), discrepancias=df_disc, monto_evaluado=df_total)
    else:
        _register_domain("DOCUMENTOS_FISCALES", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 4 & 5 & 7. CUENTAS POR PAGAR, PAGOS (separando instrucciones enviadas vs pagos efectivos) y TESORERÍA
    has_queue = _table_exists("dbo.Finanzas_CxP_PagosOrigenQueue") and _table_exists("dbo.Finanzas_CxP_DecisionesPago")
    instrucciones_en_transito_count = 0
    instrucciones_en_transito_monto = Decimal("0.00")
    pagos_efectivos_count = 0
    pagos_efectivos_monto = Decimal("0.00")

    if has_queue:
        p_q: List[Any] = []
        w_q = ["ISNULL(q.Activo, 1) = 1"]
        uc = _unit_where("q.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, p_q)
        if uc:
            w_q.append(uc)
        q_rows = _q(
            "SELECT TOP 200 q.PagoOrigenQueueID, q.DecisionPagoID, q.ImporteAPagar, q.EstadoEnvio, "
            "d.EstadoAutorizacion, s.FolioFactura, s.ProveedorNombre, s.Saldo AS SyncSaldo, "
            "u.codigo AS unidad_codigo, "
            "COALESCE(p_agg.TotalPagado, 0) AS MontoPagadoEfectivo, "
            "COALESCE(p_agg.PagosCount, 0) AS PagosCount, "
            "aut.Estado AS AutEstado "
            "FROM dbo.Finanzas_CxP_PagosOrigenQueue q "
            "INNER JOIN dbo.Finanzas_CxP_DecisionesPago d ON d.DecisionPagoID = q.DecisionPagoID "
            "LEFT JOIN dbo.Finanzas_CxP_Sync s ON s.HashOrigen = q.HashOrigen AND ISNULL(s.Activo, 1) = 1 "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.id = q.UnidadNegocioID "
            "OUTER APPLY ("
            "  SELECT SUM(fp.MontoPagado) AS TotalPagado, COUNT(1) AS PagosCount "
            "  FROM dbo.Finanzas_Pagos fp "
            "  WHERE ISNULL(fp.Activo, 1) = 1 AND fp.Observaciones LIKE '%[QUEUE:' + CAST(q.PagoOrigenQueueID AS varchar(20)) + ']%'"
            ") p_agg "
            "OUTER APPLY ("
            "  SELECT TOP 1 ua.EstatusAutorizacion AS Estado FROM dbo.Usuario_Autorizaciones ua "
            "  INNER JOIN dbo.Usuario_TiposAutorizacion ut ON ut.TipoAutorizacionID = ua.TipoAutorizacionID "
            "  WHERE ut.CodigoTipoAutorizacion = 'AUT_TES_PAGOS' AND ua.EntidadID = 'CXP_DECISION:' + CAST(q.DecisionPagoID AS varchar(20)) "
            "  ORDER BY ua.AutorizacionID DESC"
            ") aut "
            "WHERE " + " AND ".join(w_q) + " ORDER BY q.PagoOrigenQueueID DESC",
            tuple(p_q),
        )
        pagos_disc = 0
        tes_disc = 0
        for row in q_rows:
            imp = _to_decimal(row.get("ImporteAPagar"))
            est = str(row.get("EstadoEnvio") or "").upper()
            pag_ef = _to_decimal(row.get("MontoPagadoEfectivo"))
            aut_est = str(row.get("AutEstado") or row.get("EstadoAutorizacion") or "").upper()
            if est == "EN_PROCESO":
                instrucciones_en_transito_count += 1
                instrucciones_en_transito_monto += imp
                pagos_disc += 1
                hallazgos.append(_build_finding(
                    dominio="PAGOS",
                    codigo="INSTRUCCION_SIN_CONFIRMACION_BANCARIA",
                    severidad="MEDIA",
                    referencia=f"QUEUE-{row.get('PagoOrigenQueueID')}",
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=imp,
                    diferencia=imp - pag_ef,
                    estado_financiero="PENDIENTE",
                    estado_fiscal="SIN_CFDI",
                    estado_bancario="INSTRUCCION_ENVIADA",
                    estado_autorizacion=aut_est or "PENDIENTE",
                    mensaje="Instrucción bancaria enviada aún NO confirmada por el banco (NO es pago efectivo).",
                    accion_sugerida="Confirmar con comprobante bancario o registrar rechazo bancario.",
                ))
            elif est == "ENVIADO":
                pagos_efectivos_count += 1
                pagos_efectivos_monto += pag_ef
                if abs(imp - pag_ef) > Decimal("0.01"):
                    pagos_disc += 1
                    hallazgos.append(_build_finding(
                        dominio="PAGOS",
                        codigo="DESFASE_COLA_VS_PAGO_EFECTIVO",
                        severidad="CRITICA",
                        referencia=f"QUEUE-{row.get('PagoOrigenQueueID')}",
                        proveedor=row.get("ProveedorNombre"),
                        unidad_codigo=row.get("unidad_codigo"),
                        monto_referencia=imp,
                        diferencia=imp - pag_ef,
                        estado_financiero="PARCIALMENTE_PAGADA" if pag_ef > Decimal("0.00") else "PENDIENTE",
                        estado_fiscal="SIN_CFDI",
                        estado_bancario="CONFIRMADA_BANCARIA" if pag_ef > Decimal("0.00") else "INSTRUCCION_ENVIADA",
                        estado_autorizacion=aut_est or "AUTORIZADA",
                        mensaje="La orden marcada ENVIADO no coincide con el monto aplicado en Finanzas_Pagos.",
                        accion_sugerida="Conciliar pago efectivo en Finanzas_Pagos antes de cerrar la obligación.",
                    ))
            if aut_est not in ("AUTORIZADA", "APROBADA"):
                tes_disc += 1
                hallazgos.append(_build_finding(
                    dominio="TESORERIA",
                    codigo="SIN_AUTORIZACION_CANONICA",
                    severidad="CRITICA",
                    referencia=f"DECISION-{row.get('DecisionPagoID')}",
                    proveedor=row.get("ProveedorNombre"),
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=imp,
                    diferencia=imp,
                    estado_financiero="PENDIENTE",
                    estado_fiscal="SIN_CFDI",
                    estado_bancario="PROGRAMADA" if est == "PENDIENTE" else "INSTRUCCION_ENVIADA",
                    estado_autorizacion=aut_est or "PENDIENTE",
                    mensaje="Orden en cola sin autorización canónica AUT_TES_PAGOS aprobada.",
                    accion_sugerida="Obtener autorización formal antes de emitir o confirmar pago.",
                ))
        _register_domain(
            "PAGOS",
            disponible=True,
            registros_evaluados=len(q_rows),
            conciliados=max(0, len(q_rows) - pagos_disc),
            discrepancias=pagos_disc,
            monto_evaluado=pagos_efectivos_monto,
            detalle={
                "pagos_efectivos_confirmados": pagos_efectivos_count,
                "monto_pagos_efectivos": float(pagos_efectivos_monto),
                "instrucciones_enviadas_no_efectivas": instrucciones_en_transito_count,
                "monto_instrucciones_no_efectivas": float(instrucciones_en_transito_monto),
            },
        )
        _register_domain("TESORERIA", disponible=True, registros_evaluados=len(q_rows), conciliados=max(0, len(q_rows) - tes_disc), discrepancias=tes_disc, monto_evaluado=pagos_efectivos_monto + instrucciones_en_transito_monto)
    else:
        _register_domain("PAGOS", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)
        _register_domain("TESORERIA", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 4 & 11. CUENTAS POR PAGAR vs MPRO SINCRONIZADO (Finanzas_CuentasPorPagar vs Finanzas_CxP_Sync + Scheduler)
    has_cxp = _table_exists("dbo.Finanzas_CuentasPorPagar")
    has_sync = _table_exists("dbo.Finanzas_CxP_Sync")
    if has_cxp and has_sync:
        p_cm: List[Any] = []
        w_cm = ["ISNULL(s.Activo, 1) = 1"]
        uc = _unit_where("u.id", unidad_negocio_pk, unidades_permitidas, p_cm)
        if uc:
            w_cm.append(uc)
        cm_rows = _q(
            "SELECT TOP 150 s.CxpSyncID, s.FolioFactura, s.ProveedorNombre, "
            "s.MontoOriginal AS SyncOriginal, s.Saldo AS SyncSaldo, s.FechaSync, "
            "u.codigo AS unidad_codigo, "
            "cxp.CuentaPorPagarID, cxp.MontoOriginal AS CxpOriginal, cxp.MontoPagado AS CxpPagado "
            "FROM dbo.Finanzas_CxP_Sync s "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.codigo = s.UnidadNegocio "
            "LEFT JOIN dbo.Finanzas_CuentasPorPagar cxp ON ISNULL(cxp.Activo, 1) = 1 "
            "  AND (cxp.NumeroDocumento = s.FolioFactura OR cxp.NumeroDocumento = s.FolioEntrada) "
            "WHERE " + " AND ".join(w_cm) + " ORDER BY s.CxpSyncID DESC",
            tuple(p_cm),
        )
        cxp_disc = 0
        mpro_disc = 0
        cxp_total = Decimal("0.00")
        mpro_total = Decimal("0.00")
        for row in cm_rows:
            s_saldo = _to_decimal(row.get("SyncSaldo"))
            mpro_total += s_saldo
            if row.get("CuentaPorPagarID") is not None:
                c_orig = _to_decimal(row.get("CxpOriginal"))
                c_pag = _to_decimal(row.get("CxpPagado"))
                c_saldo = max(Decimal("0.00"), c_orig - c_pag)
                cxp_total += c_saldo
                if abs(c_saldo - s_saldo) > Decimal("0.01"):
                    mpro_disc += 1
                    cxp_disc += 1
                    hallazgos.append(_build_finding(
                        dominio="MPRO_SYNC",
                        codigo="DESFASE_MPRO_VS_CXP",
                        severidad="ALTA",
                        referencia=str(row.get("FolioFactura") or row.get("CxpSyncID")),
                        proveedor=row.get("ProveedorNombre"),
                        unidad_codigo=row.get("unidad_codigo"),
                        monto_referencia=s_saldo,
                        diferencia=c_saldo - s_saldo,
                        estado_financiero="PAGADA" if c_saldo <= Decimal("0.01") else "PENDIENTE",
                        estado_fiscal="SIN_CFDI",
                        estado_bancario="SIN_INSTRUCCION",
                        estado_autorizacion="SIN_DECISION",
                        mensaje="El saldo en Finanzas_CuentasPorPagar difiere del saldo sincronizado desde MPRO.",
                        accion_sugerida="Verificar última ejecución de sync_cxp_facturas y aplicar pagos pendientes.",
                    ))
        # Revisar pausa administrativa de Scheduler sync_cxp_facturas
        scheduler_pausado = False
        if _table_exists("dbo.Sys_Scheduler_RuntimeState"):
            st_rows = _q(
                "SELECT TOP 1 PausadoAdministrativo FROM dbo.Sys_Scheduler_RuntimeState WHERE JobID = 'sync_cxp_facturas'"
            )
            if st_rows and (bool(st_rows[0].get("PausadoAdministrativo")) or str(st_rows[0].get("EstadoEjecucion") or "").upper() in ("PAUSADO", "PAUSED", "DETENIDO")):
                scheduler_pausado = True
                mpro_disc += 1
                hallazgos.append(_build_finding(
                    dominio="MPRO_SYNC",
                    codigo="SCHEDULER_PAUSADO_O_OBSOLETO",
                    severidad="MEDIA",
                    referencia="sync_cxp_facturas",
                    proveedor=None,
                    unidad_codigo=None,
                    monto_referencia=Decimal("0.00"),
                    diferencia=Decimal("0.00"),
                    estado_financiero="PENDIENTE",
                    estado_fiscal="SIN_CFDI",
                    estado_bancario="SIN_INSTRUCCION",
                    estado_autorizacion="SIN_DECISION",
                    mensaje="El job canónico sync_cxp_facturas se encuentra pausado administrativamente.",
                    accion_sugerida="Reanudar el sincronizador en Scheduler para mantener saldos MPRO al día.",
                ))
        _register_domain("CUENTAS_POR_PAGAR", disponible=True, registros_evaluados=len(cm_rows), conciliados=max(0, len(cm_rows) - cxp_disc), discrepancias=cxp_disc, monto_evaluado=cxp_total)
        _register_domain("MPRO_SYNC", disponible=True, registros_evaluados=len(cm_rows), conciliados=max(0, len(cm_rows) - mpro_disc), discrepancias=mpro_disc, monto_evaluado=mpro_total, detalle={"scheduler_pausado": scheduler_pausado})
    else:
        _register_domain("CUENTAS_POR_PAGAR", disponible=has_cxp, registros_evaluados=0, conciliados=0, discrepancias=0)
        _register_domain("MPRO_SYNC", disponible=has_sync, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 6. PRESUPUESTOS (dbo.Finanzas_Presupuestos)
    has_pres = _table_exists("dbo.Finanzas_Presupuestos")
    if has_pres:
        p_pr: List[Any] = [hoy_ref.year, hoy_ref.month]
        w_pr = ["ISNULL(p.Activo, 1) = 1", "p.Anio = %s", "p.Mes = %s"]
        uc = _unit_where("p.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, p_pr)
        if uc:
            w_pr.append(uc)
        pr_rows = _q(
            "SELECT p.PresupuestoID, p.Categoria, p.Monto_Presupuestado, p.Monto_Ejecutado, "
            "u.codigo AS unidad_codigo "
            "FROM dbo.Finanzas_Presupuestos p "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.id = p.UnidadNegocioID "
            "WHERE " + " AND ".join(w_pr),
            tuple(p_pr),
        )
        pr_disc = 0
        pr_total = Decimal("0.00")
        for row in pr_rows:
            pres = _to_decimal(row.get("Monto_Presupuestado"))
            ejec = _to_decimal(row.get("Monto_Ejecutado"))
            pr_total += pres
            if ejec > pres + Decimal("0.01"):
                pr_disc += 1
                hallazgos.append(_build_finding(
                    dominio="PRESUPUESTOS",
                    codigo="DEFICIT_PRESUPUESTAL",
                    severidad="ALTA",
                    referencia=f"PRES-{row.get('PresupuestoID')}-{row.get('Categoria')}",
                    proveedor=None,
                    unidad_codigo=row.get("unidad_codigo"),
                    monto_referencia=pres,
                    diferencia=pres - ejec,
                    estado_financiero="PENDIENTE",
                    estado_fiscal="SIN_CFDI",
                    estado_bancario="SIN_INSTRUCCION",
                    estado_autorizacion="PENDIENTE",
                    mensaje="El monto ejecutado excede el presupuesto autorizado del periodo.",
                    accion_sugerida="Tramitar excepción presupuestal AUT_TES_PAGOS o reclasificar partida.",
                ))
        _register_domain("PRESUPUESTOS", disponible=True, registros_evaluados=len(pr_rows), conciliados=max(0, len(pr_rows) - pr_disc), discrepancias=pr_disc, monto_evaluado=pr_total)
    else:
        _register_domain("PRESUPUESTOS", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 8. BANCOS (dbo.Finanzas_Cat_CuentasBancarias + Finanzas_SaldosBancarios + pagos sin referencia)
    has_bancos = _table_exists("dbo.Finanzas_Cat_CuentasBancarias") and _table_exists("dbo.Finanzas_SaldosBancarios")
    if has_bancos:
        b_rows = _q(
            "SELECT cb.CuentaBancariaID, cb.Alias, cb.NumeroCuenta, cb.Activo, "
            "sb.SaldoFinal, sb.FechaSaldo "
            "FROM dbo.Finanzas_Cat_CuentasBancarias cb "
            "OUTER APPLY ("
            "  SELECT TOP 1 SaldoFinal, FechaSaldo FROM dbo.Finanzas_SaldosBancarios s "
            "  WHERE s.CuentaBancariaID = cb.CuentaBancariaID AND ISNULL(s.Activo, 1) = 1 AND ISNULL(s.EsVigente, 1) = 1 "
            "  ORDER BY s.FechaSaldo DESC, s.SaldoBancarioID DESC"
            ") sb "
            "WHERE ISNULL(cb.Activo, 1) = 1"
        )
        saldo_bancario_total = sum((_to_decimal(r.get("SaldoFinal")) for r in b_rows), Decimal("0.00"))
        b_disc = 0
        if saldo_bancario_total < instrucciones_en_transito_monto:
            b_disc += 1
            hallazgos.append(_build_finding(
                dominio="BANCOS",
                codigo="COBERTURA_BANCARIA_INSUFICIENTE",
                severidad="CRITICA",
                referencia="LIQUIDEZ_BANCARIA",
                proveedor=None,
                unidad_codigo=None,
                monto_referencia=saldo_bancario_total,
                diferencia=saldo_bancario_total - instrucciones_en_transito_monto,
                estado_financiero="PENDIENTE",
                estado_fiscal="SIN_CFDI",
                estado_bancario="INSTRUCCION_ENVIADA",
                estado_autorizacion="AUTORIZADA",
                mensaje="El saldo bancario vigente es menor al total de instrucciones bancarias en tránsito.",
                accion_sugerida="Fondear cuentas autorizadas o reprogramar pagos antes de confirmar.",
            ))
        _register_domain(
            "BANCOS",
            disponible=True,
            registros_evaluados=len(b_rows),
            conciliados=max(0, len(b_rows) - b_disc),
            discrepancias=b_disc,
            monto_evaluado=saldo_bancario_total,
            detalle={
                "cuentas_activas": len(b_rows),
                "cuentas_enmascaradas": [
                    {"alias": r.get("Alias"), "cuenta": mask_numero_cuenta(r.get("NumeroCuenta"))}
                    for r in b_rows[:10]
                ],
            },
        )
    else:
        _register_domain("BANCOS", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 9. COA (dbo.COA_Expedientes)
    has_coa = _table_exists("dbo.COA_Expedientes")
    if has_coa:
        p_coa: List[Any] = []
        w_coa = ["ISNULL(e.Activo, 1) = 1"]
        uc = _unit_where("e.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, p_coa)
        if uc:
            w_coa.append(uc)
        coa_rows = _q(
            "SELECT TOP 100 e.ExpedienteID, e.TipoOperacionCodigo, e.EstadoCodigo, "
            "e.ReferenciaOperacion, u.codigo AS unidad_codigo "
            "FROM dbo.COA_Expedientes e "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.id = e.UnidadNegocioID "
            "WHERE " + " AND ".join(w_coa) + " ORDER BY e.ExpedienteID DESC",
            tuple(p_coa),
        )
        coa_disc = sum(1 for r in coa_rows if str(r.get("EstadoCodigo") or "").upper() in ("BLOQUEADO", "OBSERVADO", "RECHAZADO"))
        for r in coa_rows:
            if str(r.get("EstadoCodigo") or "").upper() in ("BLOQUEADO", "OBSERVADO", "RECHAZADO"):
                hallazgos.append(_build_finding(
                    dominio="COA",
                    codigo="EXPEDIENTE_COA_OBSERVADO",
                    severidad="MEDIA",
                    referencia=str(r.get("ReferenciaOperacion") or r.get("ExpedienteID")),
                    proveedor=None,
                    unidad_codigo=r.get("unidad_codigo"),
                    monto_referencia=Decimal("0.00"),
                    diferencia=Decimal("0.00"),
                    estado_financiero="PENDIENTE",
                    estado_fiscal="SIN_CFDI",
                    estado_bancario="SIN_INSTRUCCION",
                    estado_autorizacion="PENDIENTE",
                    mensaje=f"Expediente COA en estado '{r.get('EstadoCodigo')}' requiere atención.",
                    accion_sugerida="Resolver observación del expediente COA vinculado.",
                ))
        _register_domain("COA", disponible=True, registros_evaluados=len(coa_rows), conciliados=max(0, len(coa_rows) - coa_disc), discrepancias=coa_disc)
    else:
        _register_domain("COA", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    # 10. CONTABILIDAD (dbo.Finanzas_AuditoriaFinanciera — sin fabricar pólizas falsas)
    has_aud = _table_exists("dbo.Finanzas_AuditoriaFinanciera")
    if has_aud:
        aud_rows = _q(
            "SELECT TOP 100 Id, ColeccionOrigen, FechaCreacion "
            "FROM dbo.Finanzas_AuditoriaFinanciera "
            "WHERE ISNULL(Activo, 1) = 1 "
            "ORDER BY FechaCreacion DESC"
        )
        cont_disc = 1 if (pagos_efectivos_count > 0 and len(aud_rows) == 0) else 0
        if cont_disc:
            hallazgos.append(_build_finding(
                dominio="CONTABILIDAD",
                codigo="SIN_RESPALDO_CONTABLE_AUDITADO",
                severidad="MEDIA",
                referencia="AUDITORIA_FINANCIERA",
                proveedor=None,
                unidad_codigo=None,
                monto_referencia=pagos_efectivos_monto,
                diferencia=pagos_efectivos_monto,
                estado_financiero="PAGADA",
                estado_fiscal="SIN_CFDI",
                estado_bancario="CONFIRMADA_BANCARIA",
                estado_autorizacion="AUTORIZADA",
                mensaje="Existen pagos efectivos sin eventos recientes en auditoría financiera/contable.",
                accion_sugerida="Verificar generación de respaldo contable y bitácora financiera.",
            ))
        _register_domain("CONTABILIDAD", disponible=True, registros_evaluados=len(aud_rows), conciliados=max(0, len(aud_rows) - cont_disc), discrepancias=cont_disc, monto_evaluado=pagos_efectivos_monto)
    else:
        _register_domain("CONTABILIDAD", disponible=False, registros_evaluados=0, conciliados=0, discrepancias=0)

    if dom_filter:
        hallazgos = [h for h in hallazgos if h["dominio"] == dom_filter]

    dominios_list = [resumen_dominios[d] for d in DOMINIOS_CONCILIACION_11]
    if solo_discrepancias:
        dominios_filtrados = [d for d in dominios_list if d["discrepancias"] > 0]
    else:
        dominios_filtrados = dominios_list

    total_disc = sum(d["discrepancias"] for d in dominios_list)
    criticas = sum(1 for h in hallazgos if h["severidad"] == "CRITICA")

    return {
        "schema": "edarsahub.cxp.conciliacion-integral-11.v1",
        "generado_utc": datetime.now(timezone.utc).isoformat(),
        "unidad_negocio_pk": unidad_negocio_pk,
        "solo_discrepancias": solo_discrepancias,
        "dominio_filtro": dom_filter,
        "regla_bancaria_estricta": "INSTRUCCION_ENVIADA_NUNCA_ES_PAGO_EFECTIVO",
        "resumen": {
            "total_dominios": len(DOMINIOS_CONCILIACION_11),
            "dominios_disponibles": sum(1 for d in dominios_list if d["disponible"]),
            "dominios_con_datos": sum(1 for d in dominios_list if d["disponible"] and d["registros_evaluados"] > 0),
            "dominios_sin_movimientos": sum(1 for d in dominios_list if d["estado"] == "DISPONIBLE_SIN_MOVIMIENTOS"),
            "dominios_conciliados": sum(1 for d in dominios_list if d["estado"] == "CONCILIADO"),
            "dominios_con_discrepancias": sum(1 for d in dominios_list if d["discrepancias"] > 0),
            "total_discrepancias": total_disc,
            "discrepancias_criticas": criticas,
            "pagos_efectivos_confirmados": pagos_efectivos_count,
            "monto_pagos_efectivos": float(pagos_efectivos_monto),
            "instrucciones_enviadas_no_efectivas": instrucciones_en_transito_count,
            "monto_instrucciones_no_efectivas": float(instrucciones_en_transito_monto),
        },
        "dominios": dominios_filtrados,
        "hallazgos": hallazgos,
    }


def render_conciliacion_csv(data: Dict[str, Any]) -> str:
    """Genera CSV UTF-8 con BOM sanitizado contra CSV formula injection."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Dominio",
        "Codigo",
        "Severidad",
        "Referencia",
        "Proveedor",
        "Unidad",
        "MontoReferencia",
        "Diferencia",
        "EstadoFinanciero",
        "EstadoFiscal",
        "EstadoBancario",
        "EstadoAutorizacion",
        "Mensaje",
        "AccionSugerida",
    ])
    for h in data.get("hallazgos") or []:
        est = h.get("estados_separados") or {}
        writer.writerow([
            _sanitize_csv_cell(h.get("dominio")),
            _sanitize_csv_cell(h.get("codigo")),
            _sanitize_csv_cell(h.get("severidad")),
            _sanitize_csv_cell(h.get("referencia")),
            _sanitize_csv_cell(h.get("proveedor")),
            _sanitize_csv_cell(h.get("unidad_codigo")),
            _sanitize_csv_cell(h.get("monto_referencia")),
            _sanitize_csv_cell(h.get("diferencia")),
            _sanitize_csv_cell(est.get("financiero")),
            _sanitize_csv_cell(est.get("fiscal")),
            _sanitize_csv_cell(est.get("bancario")),
            _sanitize_csv_cell(est.get("autorizacion")),
            _sanitize_csv_cell(h.get("mensaje")),
            _sanitize_csv_cell(h.get("accion_sugerida")),
        ])
    return "\ufeff" + buf.getvalue()


@router.get("")
async def endpoint_conciliacion_integral(
    unidad_negocio_pk: Optional[str] = Query(default=None),
    solo_discrepancias: bool = Query(default=False),
    dominio: Optional[str] = Query(default=None),
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_VER,))
    unidad_filtrada, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user, unidad_negocio_pk, permission_code=permission["permission_code"]
    )
    return get_conciliacion_integral_11_dominios(
        unidad_negocio_pk=unidad_filtrada,
        unidades_permitidas=unidades_permitidas,
        solo_discrepancias=solo_discrepancias,
        dominio_filtro=dominio,
    )


@router.get("/export")
async def endpoint_conciliacion_integral_export(
    unidad_negocio_pk: Optional[str] = Query(default=None),
    solo_discrepancias: bool = Query(default=False),
    dominio: Optional[str] = Query(default=None),
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_VER,))
    unidad_filtrada, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user, unidad_negocio_pk, permission_code=permission["permission_code"]
    )
    data = get_conciliacion_integral_11_dominios(
        unidad_negocio_pk=unidad_filtrada,
        unidades_permitidas=unidades_permitidas,
        solo_discrepancias=solo_discrepancias,
        dominio_filtro=dominio,
    )
    csv_body = render_conciliacion_csv(data)
    filename = f"conciliacion_integral_cxp_{date.today().isoformat()}.csv"
    return StreamingResponse(
        iter([csv_body.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
