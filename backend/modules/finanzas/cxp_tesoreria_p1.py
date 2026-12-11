"""
EDARSA HUB - Tesorería de Obligaciones CxP (P1 M4)
===================================================
Módulo cohesionado de controles financieros P1 para FINANZAS_CXP,
estrictamente separado de Tesorería de Ingresos y Cuadres Z (`tesoreria.py`).

Reglas canónicas:
- SQL-First exclusivamente sobre tablas canónicas de EDARSAHUB.
- CERO DDL/DML destructivo, CERO MongoDB, CERO conexiones LIVE, CERO pagos bancarios reales.
- Backend authoritative para disponibilidad presupuestal, disponibilidad de fondos,
  priorización de obligaciones, validación de cuentas bancarias autorizadas,
  excepciones financieras, programación de pagos, confirmación efectiva idempotente,
  conciliación 3 vías (bancaria, financiera y fiscal PPD), estado de Scheduler y
  trazabilidad integral.
- RBAC obligatorio y fail-closed (`FINANZAS_VER`, `FINANZAS_EDITAR`, `FINANZAS_ADMINISTRAR`)
  + Segregación de Funciones (SoD).
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.security import get_current_user
from core.sql_first.db import execute_sql, fetch_all_dict, sql_connection
from modules.finanzas.access import (
    FINANZAS_ADMINISTRAR,
    FINANZAS_EDITAR,
    FINANZAS_VER,
    require_any_finanzas_permission,
    require_finanzas_permission,
    resolve_finanzas_unit_filter,
)
from modules.finanzas.utils_bancarios import mask_clabe, mask_numero_cuenta

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tesoreria", tags=["Tesorería CxP P1"])

CXP_EXCEPCION_ENTITY_NAME = "FINANZAS_CXP_EXCEPCION_P1"
CXP_AUTHORIZATION_TYPE_CODE = "AUT_TES_PAGOS"

from modules.finanzas._sql_read_session import (
    query_all,
    shared_read_connection,
)

_DEFAULT_EXECUTE_SQL = execute_sql
_DEFAULT_SQL_CONNECTION = sql_connection
_DEFAULT_FETCH_ALL_DICT = fetch_all_dict
_TESORERIA_TABLES = (
    "dbo.Finanzas_Presupuestos",
    "dbo.Finanzas_CxP_DecisionesPago",
    "dbo.Finanzas_Cat_CuentasBancarias",
    "dbo.Finanzas_CxP_PagosOrigenQueue",
    "dbo.Proveedor_CuentasBancarias",
    "dbo.Proveedor_Catalogo",
    "dbo.Usuario_Autorizaciones",
    "dbo.Compras_DocumentosFiscales",
    "dbo.Compras_DocumentosFiscalesRelaciones",
)


def _q(sql: str, params=None):
    return query_all(
        sql,
        params,
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
    )


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
        return value if value >= minimum else default
    except ValueError:
        return default


def _to_decimal(value: Any, default: str = "0.00") -> Decimal:
    try:
        return Decimal(str(value if value is not None else default)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _to_float(value: Any) -> float:
    return float(_to_decimal(value))


def _coerce_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _coerce_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _get_usuario_id(current_user: Dict[str, Any]) -> Optional[int]:
    for key in ("_sql_usuario_id", "UsuarioID", "usuario_id"):
        val = current_user.get(key)
        if isinstance(val, bool) or val is None:
            continue
        try:
            uid = int(val)
            if uid > 0:
                return uid
        except (TypeError, ValueError):
            continue
    return None


def _execute_write(sql: str, params=None) -> int:
    if execute_sql is _DEFAULT_EXECUTE_SQL:
        return execute_sql(sql, params, profile="writer")
    return execute_sql(sql, params)


def _unit_where(
    alias_col: str,
    unidad_negocio_pk: Optional[str],
    unidades_permitidas: Optional[Sequence[str]],
    params: List[Any],
) -> Optional[str]:
    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in ("", "all", "todas"):
        params.append(str(unidad_negocio_pk))
        return f"CONVERT(varchar(36), {alias_col}) = %s"
    if unidades_permitidas is not None:
        allowed = [str(u).strip() for u in unidades_permitidas if str(u or "").strip()]
        if not allowed:
            return "1=0"
        placeholders = ",".join(["%s"] * len(allowed))
        params.extend(allowed)
        return f"CONVERT(varchar(36), {alias_col}) IN ({placeholders})"
    return None


def _table_exists(table_name: str) -> bool:
    rows = _q(
        "SELECT CASE WHEN OBJECT_ID(%s, 'U') IS NOT NULL THEN 1 ELSE 0 END AS ok",
        (table_name,),
    )
    return bool(rows and rows[0].get("ok"))


def _column_exists(table_name: str, column_name: str) -> bool:
    rows = _q(
        "SELECT CASE WHEN COL_LENGTH(%s, %s) IS NOT NULL THEN 1 ELSE 0 END AS ok",
        (table_name, column_name),
    )
    return bool(rows and rows[0].get("ok"))


def _ppd_deadline_for_payment(fecha_pago: date, deadline_day: int) -> date:
    if fecha_pago.month == 12:
        year, month = fecha_pago.year + 1, 1
    else:
        year, month = fecha_pago.year, fecha_pago.month + 1
    day = max(1, min(int(deadline_day), 28))
    return date(year, month, day)


# ============================================================================
# 1. DISPONIBILIDAD PRESUPUESTAL (dbo.Finanzas_Presupuestos)
# ============================================================================

def get_disponibilidad_presupuestal(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    anio: Optional[int] = None,
    mes: Optional[int] = None,
) -> Dict[str, Any]:
    """Calcula disponibilidad presupuestal de egresos vs decisiones CxP activas."""
    hoy = date.today()
    target_anio = int(anio or hoy.year)
    target_mes = int(mes or hoy.month)
    if not (1 <= target_mes <= 12):
        raise HTTPException(status_code=400, detail="mes debe estar entre 1 y 12.")

    if not _table_exists("dbo.Finanzas_Presupuestos"):
        return {
            "fuente": "dbo.Finanzas_Presupuestos",
            "periodo": {"anio": target_anio, "mes": target_mes},
            "estado": "ESQUEMA_NO_DISPONIBLE",
            "tiene_presupuesto_configurado": False,
            "resumen": {
                "presupuestado": 0.0,
                "ejecutado": 0.0,
                "comprometido_cxp": 0.0,
                "disponible": 0.0,
                "porcentaje_uso": None,
                "excede_presupuesto": False,
            },
            "unidades": [],
        }

    params_p: List[Any] = [target_anio, target_mes]
    where_p = [
        "ISNULL(p.Activo, 1) = 1",
        "UPPER(LTRIM(RTRIM(p.Tipo))) = 'EGRESO'",
        "p.Anio = %s",
        "p.Mes = %s",
    ]
    unit_cond_p = _unit_where("p.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, params_p)
    if unit_cond_p:
        where_p.append(unit_cond_p)

    pres_rows = _q(
        "SELECT CONVERT(varchar(36), p.UnidadNegocioID) AS unidad_negocio_pk, "
        "u.codigo AS unidad_codigo, u.nombre AS unidad_nombre, "
        "COUNT(*) AS partidas, "
        "SUM(ISNULL(p.Monto_Presupuestado, 0)) AS presupuestado, "
        "SUM(ISNULL(p.Monto_Ejecutado, 0)) AS ejecutado "
        "FROM dbo.Finanzas_Presupuestos p "
        "INNER JOIN dbo.Unidades_Negocio u ON u.id = p.UnidadNegocioID AND ISNULL(u.activo, 1) = 1 "
        "WHERE " + " AND ".join(where_p) + " "
        "GROUP BY p.UnidadNegocioID, u.codigo, u.nombre",
        tuple(params_p),
    )

    params_d: List[Any] = []
    where_d = [
        "ISNULL(d.Activo, 1) = 1",
        "d.DecisionPago = 1",
        "d.EstadoAutorizacion IN ('PENDIENTE_AUTORIZACION', 'AUTORIZADO')",
    ]
    unit_cond_d = _unit_where("d.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, params_d)
    if unit_cond_d:
        where_d.append(unit_cond_d)

    dec_rows = (
        _q(
            "SELECT CONVERT(varchar(36), d.UnidadNegocioID) AS unidad_negocio_pk, "
            "u.codigo AS unidad_codigo, u.nombre AS unidad_nombre, "
            "SUM(ISNULL(d.ImporteAPagar, 0)) AS comprometido_cxp, "
            "SUM(CASE WHEN d.EstadoAutorizacion = 'AUTORIZADO' THEN ISNULL(d.ImporteAPagar, 0) ELSE 0 END) AS autorizado_cxp "
            "FROM dbo.Finanzas_CxP_DecisionesPago d "
            "INNER JOIN dbo.Unidades_Negocio u ON u.id = d.UnidadNegocioID AND ISNULL(u.activo, 1) = 1 "
            "WHERE " + " AND ".join(where_d) + " "
            "GROUP BY d.UnidadNegocioID, u.codigo, u.nombre",
            tuple(params_d),
        )
        if _table_exists("dbo.Finanzas_CxP_DecisionesPago")
        else []
    )

    by_unit: Dict[str, Dict[str, Any]] = {}
    for row in pres_rows:
        uid = str(row.get("unidad_negocio_pk") or "")
        by_unit[uid] = {
            "unidad_negocio_pk": uid,
            "unidad_codigo": row.get("unidad_codigo"),
            "unidad_nombre": row.get("unidad_nombre"),
            "partidas": int(row.get("partidas") or 0),
            "presupuestado": _to_decimal(row.get("presupuestado")),
            "ejecutado": _to_decimal(row.get("ejecutado")),
            "comprometido_cxp": Decimal("0.00"),
            "autorizado_cxp": Decimal("0.00"),
        }

    for row in dec_rows:
        uid = str(row.get("unidad_negocio_pk") or "")
        entry = by_unit.setdefault(
            uid,
            {
                "unidad_negocio_pk": uid,
                "unidad_codigo": row.get("unidad_codigo"),
                "unidad_nombre": row.get("unidad_nombre"),
                "partidas": 0,
                "presupuestado": Decimal("0.00"),
                "ejecutado": Decimal("0.00"),
                "comprometido_cxp": Decimal("0.00"),
                "autorizado_cxp": Decimal("0.00"),
            },
        )
        entry["comprometido_cxp"] = _to_decimal(row.get("comprometido_cxp"))
        entry["autorizado_cxp"] = _to_decimal(row.get("autorizado_cxp"))

    unidades_out: List[Dict[str, Any]] = []
    tot_pres = Decimal("0.00")
    tot_ejec = Decimal("0.00")
    tot_comp = Decimal("0.00")
    tot_auto = Decimal("0.00")

    for uid in sorted(by_unit):
        u = by_unit[uid]
        pres = u["presupuestado"]
        ejec = u["ejecutado"]
        comp = u["comprometido_cxp"]
        auto = u["autorizado_cxp"]
        consumo = ejec + comp
        disp = max(pres - consumo, Decimal("0.00"))
        excede = consumo > pres if pres > 0 else comp > 0
        estado_u = (
            "SIN_PRESUPUESTO_CONFIGURADO"
            if pres <= 0
            else ("EXCEDIDO" if excede else "DISPONIBLE")
        )
        uso_pct = float((consumo / pres * Decimal("100")).quantize(Decimal("0.01"))) if pres > 0 else None
        unidades_out.append({
            "unidad_negocio_pk": uid,
            "unidad_codigo": u["unidad_codigo"],
            "unidad_nombre": u["unidad_nombre"],
            "partidas": u["partidas"],
            "presupuestado": float(pres),
            "ejecutado": float(ejec),
            "comprometido_cxp": float(comp),
            "autorizado_cxp": float(auto),
            "disponible": float(disp),
            "porcentaje_uso": uso_pct,
            "excede_presupuesto": excede,
            "estado": estado_u,
        })
        tot_pres += pres
        tot_ejec += ejec
        tot_comp += comp
        tot_auto += auto

    tiene_pres = tot_pres > Decimal("0.00")
    tot_consumo = tot_ejec + tot_comp
    tot_disp = max(tot_pres - tot_consumo, Decimal("0.00"))
    excede_global = tot_consumo > tot_pres if tiene_pres else tot_comp > Decimal("0.00")
    estado_global = (
        "SIN_PRESUPUESTO_CONFIGURADO"
        if not tiene_pres
        else ("EXCEDIDO" if excede_global else "DISPONIBLE")
    )
    uso_global = (
        float((tot_consumo / tot_pres * Decimal("100")).quantize(Decimal("0.01")))
        if tiene_pres
        else None
    )

    return {
        "fuente": "dbo.Finanzas_Presupuestos",
        "periodo": {"anio": target_anio, "mes": target_mes},
        "estado": estado_global,
        "tiene_presupuesto_configurado": tiene_pres,
        "resumen": {
            "presupuestado": float(tot_pres),
            "ejecutado": float(tot_ejec),
            "comprometido_cxp": float(tot_comp),
            "autorizado_cxp": float(tot_auto),
            "disponible": float(tot_disp),
            "porcentaje_uso": uso_global,
            "excede_presupuesto": excede_global,
        },
        "unidades": unidades_out,
    }


# ============================================================================
# 2. DISPONIBILIDAD DE FONDOS Y CUENTAS BANCARIAS AUTORIZADAS
# ============================================================================

def get_disponibilidad_fondos(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Calcula liquidez bancaria vigente (cuentas autorizadas) vs cola programada CxP."""
    max_stale_days = _env_int("CXP_BALANCE_MAX_STALE_DAYS", 3, minimum=1)

    if not _table_exists("dbo.Finanzas_Cat_CuentasBancarias"):
        return {
            "fuente": "dbo.Finanzas_Cat_CuentasBancarias + dbo.Finanzas_SaldosBancarios",
            "estado": "ESQUEMA_NO_DISPONIBLE",
            "max_dias_antiguedad_saldo": max_stale_days,
            "resumen": {
                "cuentas_activas": 0,
                "cuentas_con_saldo": 0,
                "cuentas_sin_saldo": 0,
                "cuentas_desactualizadas": 0,
                "saldo_bancario_vigente": 0.0,
                "programado_cola_cxp": 0.0,
                "fondos_disponibles_netos": 0.0,
                "fondos_suficientes": False,
            },
            "cuentas": [],
        }

    params_c: List[Any] = []
    where_c = ["ISNULL(cb.Activo, 1) = 1"]
    unit_cond_c = _unit_where("un.id", unidad_negocio_pk, unidades_permitidas, params_c)
    if unit_cond_c:
        where_c.append(unit_cond_c)

    cuentas_rows = _q(
        "SELECT cb.CuentaBancariaID, cb.EmpresaID, cb.BancoID, cb.Alias, cb.Moneda, "
        "cb.NumeroCuenta, cb.CLABE, cb.EsCuentaPrincipal, cb.Activo, "
        "b.NombreBanco, b.NombreCorto AS BancoNombreCorto, "
        "se.CodigoEmpresa, se.NombreEmpresa, "
        "CONVERT(varchar(36), un.id) AS unidad_negocio_pk, "
        "un.codigo AS unidad_codigo, un.nombre AS unidad_nombre, "
        "sb.SaldoBancarioID, sb.FechaSaldo, sb.SaldoFinal, sb.FuenteDatos "
        "FROM dbo.Finanzas_Cat_CuentasBancarias cb "
        "LEFT JOIN dbo.Global_Cat_Bancos b ON b.BancoID = cb.BancoID "
        "LEFT JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
        "LEFT JOIN dbo.Unidades_Negocio un "
        "  ON UPPER(LTRIM(RTRIM(un.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
        " AND ISNULL(un.activo, 1) = 1 "
        "OUTER APPLY ("
        "  SELECT TOP 1 s.SaldoBancarioID, s.FechaSaldo, s.SaldoFinal, s.FuenteDatos "
        "  FROM dbo.Finanzas_SaldosBancarios s "
        "  WHERE s.CuentaBancariaID = cb.CuentaBancariaID "
        "    AND ISNULL(s.EsVigente, 1) = 1 "
        "    AND ISNULL(s.Activo, 1) = 1 "
        "    AND UPPER(ISNULL(s.Estatus, 'VIGENTE')) = 'VIGENTE' "
        "  ORDER BY s.FechaSaldo DESC, s.SaldoBancarioID DESC"
        ") sb "
        "WHERE " + " AND ".join(where_c) + " "
        "ORDER BY cb.EsCuentaPrincipal DESC, cb.Alias ASC",
        tuple(params_c),
    )

    params_q: List[Any] = []
    where_q = [
        "ISNULL(q.Activo, 1) = 1",
        "q.EstadoEnvio IN ('PENDIENTE', 'EN_PROCESO')",
    ]
    unit_cond_q = _unit_where("q.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, params_q)
    if unit_cond_q:
        where_q.append(unit_cond_q)

    queue_rows = (
        _q(
            "SELECT SUM(ISNULL(q.ImporteAPagar, 0)) AS total_programado, COUNT(*) AS ordenes "
            "FROM dbo.Finanzas_CxP_PagosOrigenQueue q "
            "WHERE " + " AND ".join(where_q),
            tuple(params_q),
        )
        if _table_exists("dbo.Finanzas_CxP_PagosOrigenQueue")
        else []
    )
    programado_cola = _to_decimal(queue_rows[0].get("total_programado")) if queue_rows else Decimal("0.00")
    ordenes_cola = int(queue_rows[0].get("ordenes") or 0) if queue_rows else 0

    hoy = date.today()
    saldo_total = Decimal("0.00")
    con_saldo = 0
    sin_saldo = 0
    desactualizadas = 0
    cuentas_out: List[Dict[str, Any]] = []

    for row in cuentas_rows:
        fecha_saldo = _coerce_date(row.get("FechaSaldo"))
        has_balance = row.get("SaldoBancarioID") is not None and row.get("SaldoFinal") is not None
        saldo_val = _to_decimal(row.get("SaldoFinal")) if has_balance else Decimal("0.00")
        dias_ant = (hoy - fecha_saldo).days if fecha_saldo else None
        es_desactualizada = bool(has_balance and dias_ant is not None and dias_ant > max_stale_days)
        if has_balance:
            con_saldo += 1
            saldo_total += saldo_val
            if es_desactualizada:
                desactualizadas += 1
        else:
            sin_saldo += 1

        unidad_vinculada = bool(row.get("unidad_negocio_pk"))
        cuentas_out.append({
            "cuenta_bancaria_id": row.get("CuentaBancariaID"),
            "alias": row.get("Alias") or f"Cuenta {row.get('CuentaBancariaID')}",
            "banco": row.get("BancoNombreCorto") or row.get("NombreBanco") or "N/D",
            "moneda": str(row.get("Moneda") or "MXN").upper(),
            "numero_cuenta_enmascarado": mask_numero_cuenta(row.get("NumeroCuenta")),
            "clabe_enmascarada": mask_clabe(row.get("CLABE")) if row.get("CLABE") else None,
            "es_cuenta_principal": bool(row.get("EsCuentaPrincipal")),
            "empresa_id": row.get("EmpresaID"),
            "empresa_nombre": row.get("NombreEmpresa"),
            "unidad_negocio_pk": row.get("unidad_negocio_pk"),
            "unidad_codigo": row.get("unidad_codigo"),
            "unidad_nombre": row.get("unidad_nombre"),
            "saldo_vigente": float(saldo_val) if has_balance else None,
            "fecha_saldo": fecha_saldo.isoformat() if fecha_saldo else None,
            "dias_desde_actualizacion": dias_ant,
            "alerta_desactualizada": es_desactualizada,
            "autorizada_para_pago": bool(row.get("Activo")) and unidad_vinculada,
            "motivo_no_elegible": None if unidad_vinculada else "Cuenta sin Empresa/Unidad canónica vinculada",
        })

    disponibles_netos = saldo_total - programado_cola
    if len(cuentas_out) == 0:
        estado = "SIN_CUENTAS_AUTORIZADAS"
    elif con_saldo == 0:
        estado = "SIN_SALDOS_VIGENTES"
    elif disponibles_netos < Decimal("0.00"):
        estado = "INSUFICIENTE"
    elif desactualizadas > 0:
        estado = "SALDO_DESACTUALIZADO"
    else:
        estado = "SUFICIENTE"

    return {
        "fuente": "dbo.Finanzas_Cat_CuentasBancarias + dbo.Finanzas_SaldosBancarios",
        "estado": estado,
        "max_dias_antiguedad_saldo": max_stale_days,
        "resumen": {
            "cuentas_activas": len(cuentas_out),
            "cuentas_con_saldo": con_saldo,
            "cuentas_sin_saldo": sin_saldo,
            "cuentas_desactualizadas": desactualizadas,
            "saldo_bancario_vigente": float(saldo_total),
            "programado_cola_cxp": float(programado_cola),
            "ordenes_en_cola": ordenes_cola,
            "fondos_disponibles_netos": float(disponibles_netos),
            "fondos_suficientes": estado == "SUFICIENTE" and disponibles_netos >= Decimal("0.00"),
        },
        "cuentas": cuentas_out,
    }


def get_cuentas_autorizadas(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    proveedor_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Lista cuentas origen autorizadas (empresa), cuentas destino validadas (proveedor) y formas de pago SAT."""
    fondos = get_disponibilidad_fondos(unidad_negocio_pk, unidades_permitidas)

    cuentas_proveedor: List[Dict[str, Any]] = []
    if _table_exists("dbo.Proveedor_CuentasBancarias"):
        params_pv: List[Any] = []
        where_pv = ["ISNULL(pcb.Activa, 1) = 1"]
        if proveedor_id is not None:
            where_pv.append("pcb.ProveedorID = %s")
            params_pv.append(int(proveedor_id))
        pv_rows = _q(
            "SELECT TOP 200 pcb.CuentaBancariaID, pcb.ProveedorID, pcb.BancoID, pcb.TitularCuenta, "
            "pcb.RFC_Titular, pcb.Cuenta, pcb.CLABE, pcb.EsPrincipal, pcb.Validada, pcb.FechaValidacion, "
            "p.RazonSocial, p.NombreComercial, p.RFC AS ProveedorRFC, "
            "b.NombreBanco, b.NombreCorto "
            "FROM dbo.Proveedor_CuentasBancarias pcb "
            "LEFT JOIN dbo.Proveedor_Catalogo p ON p.ProveedorID = pcb.ProveedorID "
            "LEFT JOIN dbo.Global_Cat_Bancos b ON b.BancoID = pcb.BancoID "
            "WHERE " + " AND ".join(where_pv) + " "
            "ORDER BY pcb.Validada DESC, pcb.EsPrincipal DESC, pcb.CuentaBancariaID DESC",
            tuple(params_pv),
        )
        for r in pv_rows:
            cuentas_proveedor.append({
                "cuenta_proveedor_id": r.get("CuentaBancariaID"),
                "proveedor_id": r.get("ProveedorID"),
                "proveedor_nombre": r.get("NombreComercial") or r.get("RazonSocial") or f"Proveedor {r.get('ProveedorID')}",
                "proveedor_rfc": r.get("ProveedorRFC") or r.get("RFC_Titular") or "",
                "banco": r.get("NombreCorto") or r.get("NombreBanco") or "N/D",
                "titular_cuenta": r.get("TitularCuenta"),
                "cuenta_enmascarada": mask_numero_cuenta(r.get("Cuenta")),
                "clabe_enmascarada": mask_clabe(r.get("CLABE")) if r.get("CLABE") else None,
                "es_principal": bool(r.get("EsPrincipal")),
                "validada": bool(r.get("Validada")),
                "fecha_validacion": str(r.get("FechaValidacion"))[:19] if r.get("FechaValidacion") else None,
            })

    formas_pago = (
        _q(
            "SELECT FormaPagoID AS forma_pago_id, Clave AS clave, Descripcion AS descripcion "
            "FROM dbo.Global_Cat_FormaPagoSAT WHERE ISNULL(Activo, 1) = 1 ORDER BY Clave"
        )
        if _table_exists("dbo.Global_Cat_FormaPagoSAT")
        else []
    )

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "cuentas_origen_empresa": fondos["cuentas"],
        "cuentas_destino_proveedor": cuentas_proveedor,
        "formas_pago_sat": formas_pago,
        "resumen": {
            "cuentas_origen_total": len(fondos["cuentas"]),
            "cuentas_origen_autorizadas": sum(1 for c in fondos["cuentas"] if c["autorizada_para_pago"]),
            "cuentas_proveedor_total": len(cuentas_proveedor),
            "cuentas_proveedor_validadas": sum(1 for c in cuentas_proveedor if c["validada"]),
        },
    }


# ============================================================================
# 3. PRIORIZACIÓN DE OBLIGACIONES (Backend Authoritative)
# ============================================================================

def _clasificar_prioridad_obligacion(
    dias_vencida: int,
    fecha_vencimiento: Optional[date],
    saldo: Decimal,
    tiene_cfdi: bool,
    decision_autorizada: bool,
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    ref_hoy = hoy or date.today()
    crit_days = _env_int("CXP_PRIORITY_CRITICAL_DAYS", 60, minimum=1)
    high_days = _env_int("CXP_PRIORITY_HIGH_DAYS", 30, minimum=1)
    due_soon = _env_int("CXP_PRIORITY_DUE_SOON_DAYS", 7, minimum=1)

    dias_para_vencer = (fecha_vencimiento - ref_hoy).days if fecha_vencimiento else None

    score = 0
    motivos: List[str] = []
    if dias_vencida >= crit_days:
        prioridad = "CRITICA"
        score += 90
        motivos.append(f"Vencida >= {crit_days} días ({dias_vencida}d)")
    elif dias_vencida >= high_days:
        prioridad = "ALTA"
        score += 70
        motivos.append(f"Vencida >= {high_days} días ({dias_vencida}d)")
    elif dias_vencida > 0:
        prioridad = "MEDIA"
        score += 50
        motivos.append(f"Vencida {dias_vencida} días")
    elif dias_para_vencer is not None and 0 <= dias_para_vencer <= due_soon:
        prioridad = "MEDIA"
        score += 40
        motivos.append(f"Vence en {dias_para_vencer} días")
    else:
        prioridad = "NORMAL"
        score += 15
        motivos.append("Vigente")

    if decision_autorizada:
        score += 10
        motivos.append("Autorizada AUT_TES_PAGOS")
    if tiene_cfdi:
        score += 5
    else:
        motivos.append("Sin CFDI vinculado")
    if saldo >= Decimal("100000.00"):
        score += 5

    return {
        "prioridad": prioridad,
        "puntaje_prioridad": min(score, 100),
        "dias_para_vencer": dias_para_vencer,
        "motivos_prioridad": motivos,
    }


def get_obligaciones_priorizadas(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    prioridad: Optional[str] = None,
    tipo_proveedor: Optional[str] = None,
    solo_elegibles: bool = False,
    limit: int = 200,
    precomputed_fondos: Optional[Dict[str, Any]] = None,
    precomputed_presupuesto: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Devuelve obligaciones CxP priorizadas desde backend con banderas de elegibilidad."""
    from modules.finanzas import cuentas_por_pagar as cxp_mod

    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
        prefetch_tables=_TESORERIA_TABLES,
        enabled=(cxp_mod._cxp_rows_canonico is cxp_mod._DEFAULT_CXP_ROWS_CANONICO),
    ):
        try:
            rows = cxp_mod._cxp_rows_canonico(
                unidad_negocio_pk=unidad_negocio_pk,
                tipo=tipo_proveedor,
                unidades_permitidas=unidades_permitidas,
                include_wide_columns=False,
            )
        except TypeError:
            rows = cxp_mod._cxp_rows_canonico(
                unidad_negocio_pk=unidad_negocio_pk,
                tipo=tipo_proveedor,
                unidades_permitidas=unidades_permitidas,
            )

        # Cuentas validadas por proveedor (RFC / ProveedorID)
        validated_rfcs: set[str] = set()
        if _table_exists("dbo.Proveedor_CuentasBancarias") and _table_exists("dbo.Proveedor_Catalogo"):
            pv_val = _q(
                "SELECT DISTINCT UPPER(LTRIM(RTRIM(ISNULL(p.RFC, '')))) AS rfc "
                "FROM dbo.Proveedor_CuentasBancarias pcb "
                "INNER JOIN dbo.Proveedor_Catalogo p ON p.ProveedorID = pcb.ProveedorID "
                "WHERE ISNULL(pcb.Activa, 1) = 1 AND ISNULL(pcb.Validada, 0) = 1"
            )
            validated_rfcs = {str(r.get("rfc") or "").strip().upper() for r in pv_val if r.get("rfc")}

        fondos = (
            precomputed_fondos
            if precomputed_fondos is not None
            else get_disponibilidad_fondos(unidad_negocio_pk, unidades_permitidas)
        )
        presupuesto = (
            precomputed_presupuesto
            if precomputed_presupuesto is not None
            else get_disponibilidad_presupuestal(unidad_negocio_pk, unidades_permitidas)
        )
    disponible_fondos_total = _to_decimal(fondos["resumen"]["fondos_disponibles_netos"])
    disponible_pres_by_unit = {
        u["unidad_negocio_pk"]: _to_decimal(u["disponible"])
        for u in presupuesto["unidades"]
    }

    hoy = date.today()
    items: List[Dict[str, Any]] = []
    conteo = {"CRITICA": 0, "ALTA": 0, "MEDIA": 0, "NORMAL": 0}
    tot_elegible = Decimal("0.00")

    for r in rows:
        saldo = _to_decimal(r.get("Saldo"))
        dias = int(r.get("DiasVencido") or 0)
        fv = _coerce_date(r.get("FechaVencimiento"))
        tiene_cfdi = bool(r.get("CFDIUUIDCanonico"))
        decision_activa = bool(r.get("DecisionPagoCanonica"))
        estado_aut = str(r.get("EstadoAutorizacionPago") or "SIN_DECISION").upper()
        decision_autorizada = decision_activa and estado_aut == "AUTORIZADO"
        rfc = str(r.get("ProveedorRFC") or "").strip().upper()
        cuenta_prov_ok = bool(rfc and rfc in validated_rfcs)
        uid = str(r.get("UnidadNegocioIDCanonica") or "")
        pres_disp = disponible_pres_by_unit.get(uid, Decimal("0.00"))

        clas = _clasificar_prioridad_obligacion(
            dias_vencida=dias,
            fecha_vencimiento=fv,
            saldo=saldo,
            tiene_cfdi=tiene_cfdi,
            decision_autorizada=decision_autorizada,
            hoy=hoy,
        )

        bloqueos: List[str] = []
        if not tiene_cfdi:
            bloqueos.append("CFDI_NO_VINCULADO")
        if not cuenta_prov_ok:
            bloqueos.append("CUENTA_PROVEEDOR_NO_VALIDADA")
        if not presupuesto["tiene_presupuesto_configurado"]:
            bloqueos.append("PRESUPUESTO_NO_CONFIGURADO")
        elif saldo > pres_disp:
            bloqueos.append("EXCEDE_DISPONIBILIDAD_PRESUPUESTAL")
        if fondos["estado"] in ("SIN_CUENTAS_AUTORIZADAS", "SIN_SALDOS_VIGENTES"):
            bloqueos.append("FONDOS_NO_REGISTRADOS")
        elif saldo > disponible_fondos_total:
            bloqueos.append("EXCEDE_DISPONIBILIDAD_FONDOS")

        elegible_programacion = bool(decision_autorizada and len(bloqueos) == 0)
        if prioridad and clas["prioridad"] != prioridad.strip().upper():
            continue
        if solo_elegibles and not elegible_programacion:
            continue

        conteo[clas["prioridad"]] += 1
        if elegible_programacion:
            tot_elegible += saldo

        hash_origen = str(r.get("HashOrigen") or "").strip()
        items.append({
            "factura_id": f"CXP_{hash_origen or r.get('CxpSyncID')}",
            "factura_sync_id": r.get("CxpSyncID"),
            "decision_pago_id": r.get("DecisionPagoIDCanonica"),
            "unidad_negocio_pk": uid,
            "unidad_codigo": r.get("UnidadNegocioCodigoCanonico") or r.get("UnidadNegocio"),
            "unidad_nombre": r.get("UnidadNegocioNombreCanonico") or r.get("UnidadNegocioNombre"),
            "proveedor_id": r.get("ProveedorID"),
            "proveedor_nombre": r.get("ProveedorNombre") or "N/A",
            "proveedor_rfc": rfc,
            "tipo_proveedor": r.get("TipoProveedor") or "X",
            "folio_factura": r.get("FolioFactura") or r.get("FolioEntrada") or "-",
            "fecha_vencimiento": fv.isoformat() if fv else None,
            "dias_vencida": dias,
            "saldo": float(saldo),
            "importe_a_pagar": _to_float(r.get("ImporteAPagarCanonico")) if decision_activa else 0.0,
            "decision_pago": decision_activa,
            "estado_autorizacion_pago": estado_aut,
            "cfdi_uuid": r.get("CFDIUUIDCanonico"),
            "cuenta_proveedor_validada": cuenta_prov_ok,
            "bloqueos_financieros": bloqueos,
            "elegible_programacion": elegible_programacion,
            **clas,
        })

    items.sort(key=lambda x: (-x["puntaje_prioridad"], -x["dias_vencida"], -x["saldo"]))
    safe_limit = max(1, min(int(limit or 200), 500))
    return {
        "fuente": "CANONICO_EDARSAHUB",
        "resumen": {
            "total_obligaciones": len(items),
            "por_prioridad": conteo,
            "elegibles_programacion": sum(1 for i in items if i["elegible_programacion"]),
            "monto_elegible": float(tot_elegible),
        },
        "obligaciones": items[:safe_limit],
    }


# ============================================================================
# 4. PROGRAMACIÓN DE PAGOS (dbo.Finanzas_CxP_PagosOrigenQueue)
# ============================================================================

def listar_programacion_pagos(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    estado_envio: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
) -> Dict[str, Any]:
    """Lista la programación de pagos CxP en dbo.Finanzas_CxP_PagosOrigenQueue."""
    if not _table_exists("dbo.Finanzas_CxP_PagosOrigenQueue"):
        return {
            "fuente": "dbo.Finanzas_CxP_PagosOrigenQueue",
            "resumen": {"total_ordenes": 0, "monto_total": 0.0, "por_estado": {}},
            "por_fecha": [],
            "ordenes": [],
        }

    params: List[Any] = []
    where = ["1=1"]
    unit_cond = _unit_where("q.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, params)
    if unit_cond:
        where.append(unit_cond)
    if estado_envio:
        st = str(estado_envio).strip().upper()
        if st not in ("PENDIENTE", "EN_PROCESO", "ENVIADO", "ERROR", "CANCELADO"):
            raise HTTPException(status_code=400, detail="estado_envio inválido.")
        where.append("q.EstadoEnvio = %s")
        params.append(st)
    if fecha_inicio:
        d_ini = _coerce_date(fecha_inicio)
        if not d_ini:
            raise HTTPException(status_code=400, detail="fecha_inicio debe usar YYYY-MM-DD.")
        where.append("CAST(q.FechaProgramada AS DATE) >= %s")
        params.append(d_ini.isoformat())
    if fecha_fin:
        d_fin = _coerce_date(fecha_fin)
        if not d_fin:
            raise HTTPException(status_code=400, detail="fecha_fin debe usar YYYY-MM-DD.")
        where.append("CAST(q.FechaProgramada AS DATE) <= %s")
        params.append(d_fin.isoformat())

    rows = _q(
        "SELECT q.PagoOrigenQueueID, q.DecisionPagoID, q.HashOrigen, "
        "CONVERT(varchar(36), q.UnidadNegocioID) AS unidad_negocio_pk, "
        "q.CxpSyncID, q.ImporteAPagar, q.EstadoEnvio, q.Intentos, q.UltimoError, "
        "q.FechaProgramada, q.FechaUltimoIntento, q.FechaEnviado, q.UsuarioAutorizacionID, q.Activo, "
        "d.EstadoAutorizacion, d.UsuarioID AS UsuarioSolicitanteID, "
        "c.ProveedorID, c.ProveedorNombre, c.ProveedorRFC, c.FolioFactura, c.FolioEntrada, "
        "c.FechaVencimiento, c.DiasVencido, c.Saldo AS SaldoSync, "
        "u.codigo AS unidad_codigo, u.nombre AS unidad_nombre "
        "FROM dbo.Finanzas_CxP_PagosOrigenQueue q "
        "LEFT JOIN dbo.Finanzas_CxP_DecisionesPago d ON d.DecisionPagoID = q.DecisionPagoID "
        "LEFT JOIN dbo.Finanzas_CxP_Sync c ON c.HashOrigen = q.HashOrigen AND ISNULL(c.Activo, 1) = 1 "
        "LEFT JOIN dbo.Unidades_Negocio u ON u.id = q.UnidadNegocioID "
        "WHERE " + " AND ".join(where) + " "
        "ORDER BY q.FechaProgramada ASC, q.PagoOrigenQueueID DESC",
        tuple(params),
    )

    por_estado: Dict[str, Dict[str, Any]] = {}
    por_fecha_map: Dict[str, Dict[str, Any]] = {}
    ordenes: List[Dict[str, Any]] = []
    monto_total = Decimal("0.00")

    for r in rows:
        imp = _to_decimal(r.get("ImporteAPagar"))
        st = str(r.get("EstadoEnvio") or "PENDIENTE").upper()
        fp_dt = _coerce_date(r.get("FechaProgramada"))
        fp_str = fp_dt.isoformat() if fp_dt else "SIN_FECHA"

        if bool(r.get("Activo")) and st in ("PENDIENTE", "EN_PROCESO"):
            monto_total += imp

        st_entry = por_estado.setdefault(st, {"cantidad": 0, "monto": 0.0})
        st_entry["cantidad"] += 1
        st_entry["monto"] = round(st_entry["monto"] + float(imp), 2)

        f_entry = por_fecha_map.setdefault(fp_str, {"fecha": fp_str, "cantidad": 0, "monto": 0.0})
        f_entry["cantidad"] += 1
        f_entry["monto"] = round(f_entry["monto"] + float(imp), 2)

        ordenes.append({
            "pago_origen_queue_id": r.get("PagoOrigenQueueID"),
            "decision_pago_id": r.get("DecisionPagoID"),
            "factura_id": f"CXP_{r.get('HashOrigen') or r.get('CxpSyncID')}",
            "unidad_negocio_pk": r.get("unidad_negocio_pk"),
            "unidad_codigo": r.get("unidad_codigo"),
            "unidad_nombre": r.get("unidad_nombre"),
            "proveedor_id": r.get("ProveedorID"),
            "proveedor_nombre": r.get("ProveedorNombre") or "N/A",
            "proveedor_rfc": r.get("ProveedorRFC") or "",
            "folio_factura": r.get("FolioFactura") or r.get("FolioEntrada") or "-",
            "fecha_vencimiento": str(r.get("FechaVencimiento"))[:10] if r.get("FechaVencimiento") else None,
            "dias_vencida": int(r.get("DiasVencido") or 0),
            "importe_programado": float(imp),
            "saldo_sync": _to_float(r.get("SaldoSync")),
            "estado_envio": st,
            "estado_autorizacion": r.get("EstadoAutorizacion"),
            "intentos": int(r.get("Intentos") or 0),
            "ultimo_error": r.get("UltimoError"),
            "fecha_programada": str(r.get("FechaProgramada"))[:19] if r.get("FechaProgramada") else None,
            "fecha_enviado": str(r.get("FechaEnviado"))[:19] if r.get("FechaEnviado") else None,
            "activo": bool(r.get("Activo")),
            "ejecucion_bancaria_real": False,
        })

    return {
        "fuente": "dbo.Finanzas_CxP_PagosOrigenQueue",
        "nota_seguridad": "Cola de programación exclusivamente documental/operativa. No ejecuta pagos bancarios reales.",
        "resumen": {
            "total_ordenes": len(ordenes),
            "monto_activo_programado": float(monto_total),
            "por_estado": por_estado,
        },
        "por_fecha": [por_fecha_map[k] for k in sorted(por_fecha_map)],
        "ordenes": ordenes,
    }


def _verificar_excepcion_autorizada(excepcion_autorizada_id: Optional[int], decision_pago_id: int) -> bool:
    if not excepcion_autorizada_id:
        return False
    rows = _q(
        "SELECT TOP 1 A.AutorizacionID, A.EstatusAutorizacion, A.EntidadNombre, A.EntidadID "
        "FROM dbo.Usuario_Autorizaciones A "
        "WHERE A.AutorizacionID = %s AND ISNULL(A.Activo, 1) = 1",
        (int(excepcion_autorizada_id),),
    )
    if not rows:
        return False
    r = rows[0]
    return (
        str(r.get("EstatusAutorizacion") or "").upper() == "AUTORIZADA"
        and str(r.get("EntidadNombre") or "").upper() == CXP_EXCEPCION_ENTITY_NAME
        and str(r.get("EntidadID") or "").strip() == str(int(decision_pago_id))
    )


def _validar_cuenta_origen_en_alcance(
    cuenta_bancaria_id: int,
    unidad_negocio_pk: str,
) -> Dict[str, Any]:
    rows = _q(
        "SELECT TOP 1 cb.CuentaBancariaID, cb.Alias, cb.Moneda, cb.NumeroCuenta, cb.CLABE, "
        "cb.Activo, cb.EmpresaID, CONVERT(varchar(36), un.id) AS unidad_negocio_pk, un.codigo AS unidad_codigo "
        "FROM dbo.Finanzas_Cat_CuentasBancarias cb "
        "LEFT JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
        "LEFT JOIN dbo.Unidades_Negocio un "
        "  ON UPPER(LTRIM(RTRIM(un.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
        " AND ISNULL(un.activo, 1) = 1 "
        "WHERE cb.CuentaBancariaID = %s",
        (int(cuenta_bancaria_id),),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Cuenta bancaria origen no encontrada.")
    cuenta = rows[0]
    if not bool(cuenta.get("Activo")):
        raise HTTPException(status_code=409, detail="La cuenta bancaria origen está inactiva.")
    cuenta_unidad = str(cuenta.get("unidad_negocio_pk") or "").strip()
    if not cuenta_unidad or cuenta_unidad.lower() != str(unidad_negocio_pk).strip().lower():
        raise HTTPException(
            status_code=403,
            detail="La cuenta bancaria origen no pertenece a la unidad de negocio de la obligación CxP.",
        )
    return cuenta


# ============================================================================
# 5. EXCEPCIONES FINANCIERAS
# ============================================================================

def evaluar_excepciones_financieras(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Evalúa excepciones financieras canónicas (presupuesto, fondos, cuentas, CFDI, PPD, cola)."""
    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
        prefetch_tables=_TESORERIA_TABLES,
    ):
        return _evaluar_excepciones_financieras_impl(unidad_negocio_pk, unidades_permitidas)


def _evaluar_excepciones_financieras_impl(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    pres = get_disponibilidad_presupuestal(unidad_negocio_pk, unidades_permitidas)
    fondos = get_disponibilidad_fondos(unidad_negocio_pk, unidades_permitidas)
    prog = listar_programacion_pagos(unidad_negocio_pk, unidades_permitidas)
    prio = get_obligaciones_priorizadas(
        unidad_negocio_pk,
        unidades_permitidas,
        limit=500,
        precomputed_fondos=fondos,
        precomputed_presupuesto=pres,
    )

    excepciones: List[Dict[str, Any]] = []

    if not pres["tiene_presupuesto_configurado"]:
        excepciones.append({
            "codigo": "PRESUPUESTO_NO_CONFIGURADO",
            "severidad": "BLOQUEANTE",
            "dominio": "PRESUPUESTOS",
            "mensaje": f"No existe presupuesto de egresos configurado para {pres['periodo']['anio']}-{pres['periodo']['mes']:02d}.",
            "requiere_autorizacion_excepcion": True,
        })
    elif pres["resumen"]["excede_presupuesto"]:
        excepciones.append({
            "codigo": "EXCEDE_PRESUPUESTO",
            "severidad": "BLOQUEANTE",
            "dominio": "PRESUPUESTOS",
            "mensaje": "El monto comprometido + ejecutado supera el presupuesto mensual configurado.",
            "detalle": pres["resumen"],
            "requiere_autorizacion_excepcion": True,
        })

    if fondos["estado"] == "SIN_CUENTAS_AUTORIZADAS":
        excepciones.append({
            "codigo": "CUENTA_ORIGEN_NO_AUTORIZADA",
            "severidad": "BLOQUEANTE",
            "dominio": "TESORERIA_BANCOS",
            "mensaje": "No existen cuentas bancarias activas autorizadas para el alcance seleccionado.",
            "requiere_autorizacion_excepcion": True,
        })
    elif fondos["estado"] == "SIN_SALDOS_VIGENTES":
        excepciones.append({
            "codigo": "FONDOS_NO_REGISTRADOS",
            "severidad": "BLOQUEANTE",
            "dominio": "TESORERIA_BANCOS",
            "mensaje": "No existen saldos bancarios vigentes capturados en dbo.Finanzas_SaldosBancarios.",
            "requiere_autorizacion_excepcion": True,
        })
    elif fondos["estado"] == "INSUFICIENTE":
        excepciones.append({
            "codigo": "FONDOS_INSUFICIENTES",
            "severidad": "BLOQUEANTE",
            "dominio": "TESORERIA_BANCOS",
            "mensaje": "Los fondos bancarios vigentes son menores al monto programado en la cola de pagos.",
            "detalle": fondos["resumen"],
            "requiere_autorizacion_excepcion": True,
        })
    elif fondos["estado"] == "SALDO_DESACTUALIZADO":
        excepciones.append({
            "codigo": "SALDO_BANCARIO_DESACTUALIZADO",
            "severidad": "ADVERTENCIA",
            "dominio": "TESORERIA_BANCOS",
            "mensaje": f"Existen {fondos['resumen']['cuentas_desactualizadas']} cuenta(s) con saldo mayor a {fondos['max_dias_antiguedad_saldo']} días.",
            "requiere_autorizacion_excepcion": False,
        })

    cuentas_sin_unidad = [c for c in fondos["cuentas"] if not c["autorizada_para_pago"]]
    if cuentas_sin_unidad:
        excepciones.append({
            "codigo": "CUENTA_ORIGEN_SIN_UNIDAD_CANONICA",
            "severidad": "ADVERTENCIA",
            "dominio": "TESORERIA_BANCOS",
            "mensaje": f"{len(cuentas_sin_unidad)} cuenta(s) bancaria(s) activa(s) no tienen Empresa/Unidad canónica vinculada.",
            "requiere_autorizacion_excepcion": False,
        })

    ordenes_error = [o for o in prog["ordenes"] if o["estado_envio"] in ("ERROR", "EN_PROCESO")]
    if ordenes_error:
        excepciones.append({
            "codigo": "COLA_PAGO_REQUIERE_CONCILIACION",
            "severidad": "BLOQUEANTE",
            "dominio": "COLA_PAGOS",
            "mensaje": f"Existen {len(ordenes_error)} orden(es) en estado ERROR o EN_PROCESO que requieren conciliación antes de reintentar.",
            "requiere_autorizacion_excepcion": True,
        })

    sin_cfdi = sum(1 for o in prio["obligaciones"] if not o["cfdi_uuid"])
    if sin_cfdi > 0:
        excepciones.append({
            "codigo": "CFDI_NO_VINCULADO",
            "severidad": "ADVERTENCIA",
            "dominio": "FISCAL",
            "mensaje": f"{sin_cfdi} obligación(es) CxP evaluadas no tienen CFDI vinculado en dbo.Compras_DocumentosFiscalesRelaciones.",
            "requiere_autorizacion_excepcion": False,
        })

    sin_cuenta_prov = sum(1 for o in prio["obligaciones"] if not o["cuenta_proveedor_validada"])
    if sin_cuenta_prov > 0:
        excepciones.append({
            "codigo": "CUENTA_PROVEEDOR_NO_VALIDADA",
            "severidad": "ADVERTENCIA",
            "dominio": "PROVEEDORES",
            "mensaje": f"{sin_cuenta_prov} obligación(es) corresponden a proveedores sin cuenta bancaria validada en dbo.Proveedor_CuentasBancarias.",
            "requiere_autorizacion_excepcion": False,
        })

    # Autorizaciones de excepción existentes
    autorizaciones_excepcion = (
        _q(
            "SELECT TOP 50 A.AutorizacionID AS autorizacion_id, A.FolioAutorizacion AS folio, "
            "A.EntidadID AS decision_pago_id, A.EstatusAutorizacion AS estatus, "
            "A.Monto AS monto, A.Justificacion AS justificacion, A.FechaSolicitud AS fecha_solicitud "
            "FROM dbo.Usuario_Autorizaciones A "
            "WHERE A.EntidadNombre = %s AND ISNULL(A.Activo, 1) = 1 "
            "ORDER BY A.AutorizacionID DESC",
            (CXP_EXCEPCION_ENTITY_NAME,),
        )
        if _table_exists("dbo.Usuario_Autorizaciones")
        else []
    )

    bloqueantes = sum(1 for e in excepciones if e["severidad"] == "BLOQUEANTE")
    advertencias = sum(1 for e in excepciones if e["severidad"] == "ADVERTENCIA")

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "resumen": {
            "total": len(excepciones),
            "bloqueantes": bloqueantes,
            "advertencias": advertencias,
            "puede_operar_sin_excepcion": bloqueantes == 0,
        },
        "excepciones": excepciones,
        "solicitudes_excepcion": [
            {
                **a,
                "monto": _to_float(a.get("monto")),
                "fecha_solicitud": str(a.get("fecha_solicitud"))[:19] if a.get("fecha_solicitud") else None,
            }
            for a in autorizaciones_excepcion
        ],
    }


# ============================================================================
# 6. CONFIRMACIÓN EFECTIVA DE PAGOS (Idempotente, SoD, Cero Pagos Reales)
# ============================================================================

def confirmar_pago_efectivo_tx(
    *,
    pago_origen_queue_id: int,
    cuenta_bancaria_id: int,
    forma_pago_id: int,
    fecha_pago: date,
    numero_referencia: str,
    monto_confirmado: Decimal,
    observaciones: Optional[str],
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Registra la confirmación efectiva de un pago previamente autorizado en cola.

    Fail-closed:
    - Exige orden activa en Finanzas_CxP_PagosOrigenQueue (PENDIENTE o EN_PROCESO).
    - Exige decisión AUTORIZADA + AUT_TES_PAGOS AUTORIZADA por monto exacto.
    - Exige Segregación de Funciones (confirmador != solicitante).
    - Exige cuenta bancaria activa y en alcance de la unidad de negocio.
    - Exige forma de pago SAT activa.
    - Exige idempotencia estricta (no permite doble confirmación).
    - Exige CuentaPorPagarID canónico en dbo.Finanzas_CuentasPorPagar (sin filas sintéticas).
    - NO invoca bancos ni ERPs externos.
    """
    if fecha_pago > date.today():
        raise HTTPException(status_code=400, detail="fecha_pago no puede ser futura.")
    ref_clean = str(numero_referencia or "").strip()[:100]
    if not ref_clean:
        raise HTTPException(status_code=400, detail="numero_referencia bancaria es obligatorio.")
    if monto_confirmado <= Decimal("0.00"):
        raise HTTPException(status_code=400, detail="monto_confirmado debe ser mayor a cero.")

    has_queue_col = _column_exists("dbo.Finanzas_Pagos", "PagoOrigenQueueID")
    queue_tag = f"[QUEUE:{int(pago_origen_queue_id)}]"
    obs_final = f"{queue_tag} {(observaciones or '').strip()}".strip()[:500]

    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()

    with ctx as conn:
        cur = conn.cursor()
        try:
            if using_canonical:
                cur.execute("SET XACT_ABORT ON")
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cur.execute(
                "SELECT TOP 1 q.PagoOrigenQueueID, q.DecisionPagoID, q.HashOrigen, "
                "CONVERT(varchar(36), q.UnidadNegocioID) AS UnidadNegocioID, q.CxpSyncID, "
                "q.ImporteAPagar, q.EstadoEnvio, q.Intentos, q.Activo, "
                "d.DecisionPago, d.ImporteAPagar AS DecisionImporte, d.UsuarioID AS SolicitanteID, "
                "d.EstadoAutorizacion, "
                "c.FolioFactura, c.FolioEntrada, c.ProveedorID, c.ProveedorNombre "
                "FROM dbo.Finanzas_CxP_PagosOrigenQueue q WITH (UPDLOCK, HOLDLOCK) "
                "INNER JOIN dbo.Finanzas_CxP_DecisionesPago d WITH (UPDLOCK, HOLDLOCK) "
                "  ON d.DecisionPagoID = q.DecisionPagoID "
                "LEFT JOIN dbo.Finanzas_CxP_Sync c ON c.HashOrigen = q.HashOrigen AND ISNULL(c.Activo, 1) = 1 "
                "WHERE q.PagoOrigenQueueID = %s",
                (int(pago_origen_queue_id),),
            )
            cols = [c[0] for c in cur.description]
            q_rows = [dict(zip(cols, row)) for row in cur.fetchall()]
            if not q_rows:
                raise HTTPException(status_code=404, detail="Orden en cola de pagos CxP no encontrada.")
            qrow = q_rows[0]

            unidad_pk = str(qrow["UnidadNegocioID"])
            if unidades_permitidas is not None and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="La orden queda fuera de su alcance RBAC por unidad.")

            if not bool(qrow.get("Activo")):
                raise HTTPException(status_code=409, detail="La orden en cola de pagos está inactiva.")
            if str(qrow.get("EstadoEnvio") or "").upper() == "ENVIADO":
                raise HTTPException(status_code=409, detail="ALREADY_RECORDED: la orden ya fue confirmada previamente.")
            if str(qrow.get("EstadoEnvio") or "").upper() not in ("PENDIENTE", "EN_PROCESO"):
                raise HTTPException(status_code=409, detail="El estado de la orden no permite confirmación.")

            # Segregación de funciones (SoD)
            solicitante_id = qrow.get("SolicitanteID")
            if solicitante_id is not None and int(solicitante_id) == int(actor_id):
                raise HTTPException(
                    status_code=403,
                    detail="Segregación de funciones: el solicitante de la decisión no puede confirmar el pago efectivo.",
                )

            # Validar autorización canónica AUT_TES_PAGOS vigente y monto exacto
            if not bool(qrow.get("DecisionPago")) or str(qrow.get("EstadoAutorizacion") or "").upper() != "AUTORIZADO":
                raise HTTPException(status_code=409, detail="La decisión de pago no está AUTORIZADA.")

            expected_amount = _to_decimal(qrow.get("ImporteAPagar"))
            if monto_confirmado != expected_amount or _to_decimal(qrow.get("DecisionImporte")) != expected_amount:
                raise HTTPException(
                    status_code=409,
                    detail="El monto confirmado no coincide exactamente con el monto autorizado en cola.",
                )

            cur.execute(
                "SELECT TOP 1 A.AutorizacionID, A.EstatusAutorizacion, A.Monto "
                "FROM dbo.Usuario_Autorizaciones A WITH (HOLDLOCK) "
                "INNER JOIN dbo.Usuario_TiposAutorizacion TA ON TA.TipoAutorizacionID = A.TipoAutorizacionID "
                "WHERE TA.CodigoTipoAutorizacion = %s AND A.EntidadNombre = 'FINANZAS_CXP_DECISION_PAGO' "
                "  AND A.EntidadID = %s AND ISNULL(A.Activo, 1) = 1 "
                "ORDER BY A.AutorizacionID DESC",
                (CXP_AUTHORIZATION_TYPE_CODE, str(int(qrow["DecisionPagoID"]))),
            )
            acols = [c[0] for c in cur.description]
            arows = [dict(zip(acols, row)) for row in cur.fetchall()]
            if (
                not arows
                or str(arows[0].get("EstatusAutorizacion") or "").upper() != "AUTORIZADA"
                or _to_decimal(arows[0].get("Monto")) != expected_amount
            ):
                raise HTTPException(
                    status_code=409,
                    detail="No existe autorización canónica AUT_TES_PAGOS AUTORIZADA por el monto exacto.",
                )

            # Validar cuenta bancaria origen autorizada en alcance de la unidad
            cur.execute(
                "SELECT TOP 1 cb.CuentaBancariaID, cb.Activo, CONVERT(varchar(36), un.id) AS unidad_pk "
                "FROM dbo.Finanzas_Cat_CuentasBancarias cb "
                "LEFT JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
                "LEFT JOIN dbo.Unidades_Negocio un "
                "  ON UPPER(LTRIM(RTRIM(un.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
                " AND ISNULL(un.activo, 1) = 1 "
                "WHERE cb.CuentaBancariaID = %s",
                (int(cuenta_bancaria_id),),
            )
            cbcols = [c[0] for c in cur.description]
            cbrows = [dict(zip(cbcols, row)) for row in cur.fetchall()]
            if not cbrows or not bool(cbrows[0].get("Activo")):
                raise HTTPException(status_code=409, detail="Cuenta bancaria origen inexistente o inactiva.")
            if str(cbrows[0].get("unidad_pk") or "").lower() != unidad_pk.lower():
                raise HTTPException(
                    status_code=403,
                    detail="La cuenta bancaria origen no corresponde a la unidad de negocio autorizada.",
                )

            # Validar forma de pago SAT activa
            cur.execute(
                "SELECT TOP 1 FormaPagoID FROM dbo.Global_Cat_FormaPagoSAT "
                "WHERE FormaPagoID = %s AND ISNULL(Activo, 1) = 1",
                (int(forma_pago_id),),
            )
            if not cur.fetchall():
                raise HTTPException(status_code=400, detail="Forma de pago SAT inválida o inactiva.")

            # Idempotencia estricta contra Finanzas_Pagos
            if has_queue_col:
                cur.execute(
                    "SELECT TOP 1 PagoID FROM dbo.Finanzas_Pagos WITH (UPDLOCK, HOLDLOCK) "
                    "WHERE PagoOrigenQueueID = %s AND ISNULL(Activo, 1) = 1",
                    (int(pago_origen_queue_id),),
                )
            else:
                cur.execute(
                    "SELECT TOP 1 PagoID FROM dbo.Finanzas_Pagos WITH (UPDLOCK, HOLDLOCK) "
                    "WHERE ISNULL(Activo, 1) = 1 AND (Observaciones LIKE %s OR (NumeroReferencia = %s AND CuentaBancariaID = %s AND FechaPago = %s AND MontoPagado = %s))",
                    (f"{queue_tag}%", ref_clean, int(cuenta_bancaria_id), fecha_pago.isoformat(), expected_amount),
                )
            if cur.fetchall():
                raise HTTPException(
                    status_code=409,
                    detail="ALREADY_RECORDED: ya existe un pago confirmado para esta orden/referencia.",
                )

            # Resolver CuentaPorPagarID canónico en dbo.Finanzas_CuentasPorPagar (sin filas sintéticas)
            folio_match = str(qrow.get("FolioFactura") or qrow.get("FolioEntrada") or "").strip()
            cur.execute(
                "SELECT TOP 1 cxp.CuentaPorPagarID, cxp.MontoOriginal, ISNULL(cxp.MontoPagado, 0) AS MontoPagado "
                "FROM dbo.Finanzas_CuentasPorPagar cxp WITH (UPDLOCK, HOLDLOCK) "
                "WHERE ISNULL(cxp.Activo, 1) = 1 AND ("
                "  cxp.DocumentoFiscalID IN ("
                "    SELECT rel.DocumentoFiscalID FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
                "    WHERE rel.TipoContexto = N'CXP' AND rel.EntidadID = CAST(%s AS NVARCHAR(160)) AND ISNULL(rel.Activo, 1) = 1"
                "  ) OR (LTRIM(RTRIM(ISNULL(cxp.NumeroDocumento, ''))) <> '' AND LTRIM(RTRIM(cxp.NumeroDocumento)) = %s)"
                ") ORDER BY cxp.CuentaPorPagarID DESC",
                (int(qrow["CxpSyncID"]) if qrow.get("CxpSyncID") is not None else -1, folio_match),
            )
            cxpcols = [c[0] for c in cur.description]
            cxprows = [dict(zip(cxpcols, row)) for row in cur.fetchall()]
            if not cxprows:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "No existe registro canónico vinculado en dbo.Finanzas_CuentasPorPagar "
                        "para asentar el pago efectivo (fail-closed, sin registros sintéticos)."
                    ),
                )
            cxp_header = cxprows[0]
            cxp_id = int(cxp_header["CuentaPorPagarID"])
            monto_orig = _to_decimal(cxp_header.get("MontoOriginal"))
            pagado_previo = _to_decimal(cxp_header.get("MontoPagado"))
            nuevo_pagado = (pagado_previo + expected_amount).quantize(Decimal("0.01"))
            if monto_orig > Decimal("0.00") and nuevo_pagado > monto_orig:
                raise HTTPException(
                    status_code=409,
                    detail="El monto acumulado de pagos excede el monto original de dbo.Finanzas_CuentasPorPagar.",
                )

            if has_queue_col:
                cur.execute(
                    "INSERT INTO dbo.Finanzas_Pagos "
                    "(CuentaPorPagarID, FechaPago, MontoPagado, FormaPagoID, CuentaBancariaID, "
                    " NumeroReferencia, Observaciones, PagoOrigenQueueID, Activo, FechaAlta) "
                    "OUTPUT INSERTED.PagoID "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, SYSUTCDATETIME())",
                    (
                        cxp_id,
                        fecha_pago.isoformat(),
                        expected_amount,
                        int(forma_pago_id),
                        int(cuenta_bancaria_id),
                        ref_clean,
                        obs_final,
                        int(pago_origen_queue_id),
                    ),
                )
            else:
                cur.execute(
                    "INSERT INTO dbo.Finanzas_Pagos "
                    "(CuentaPorPagarID, FechaPago, MontoPagado, FormaPagoID, CuentaBancariaID, "
                    " NumeroReferencia, Observaciones, Activo, FechaAlta) "
                    "OUTPUT INSERTED.PagoID "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, 1, SYSUTCDATETIME())",
                    (
                        cxp_id,
                        fecha_pago.isoformat(),
                        expected_amount,
                        int(forma_pago_id),
                        int(cuenta_bancaria_id),
                        ref_clean,
                        obs_final,
                    ),
                )
            inserted = cur.fetchall()
            if len(inserted) != 1:
                raise HTTPException(status_code=500, detail="No se pudo obtener PagoID insertado.")
            pago_id = int(inserted[0][0])

            # EstatusPagoID: 3 = PAGADO, 2 = PARCIAL (auditado en dbo.Finanzas_EstatusPago)
            estatus_pago_id = 3 if (monto_orig > Decimal("0.00") and nuevo_pagado >= monto_orig) else 2
            cur.execute(
                "UPDATE dbo.Finanzas_CuentasPorPagar "
                "SET MontoPagado = %s, EstatusPagoID = %s, FechaModificacion = SYSUTCDATETIME() "
                "WHERE CuentaPorPagarID = %s AND ISNULL(Activo, 1) = 1",
                (nuevo_pagado, estatus_pago_id, cxp_id),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="Conflicto actualizando dbo.Finanzas_CuentasPorPagar.")

            cur.execute(
                "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                "SET EstadoEnvio = 'ENVIADO', Intentos = ISNULL(Intentos, 0) + 1, "
                "    FechaUltimoIntento = SYSUTCDATETIME(), FechaEnviado = SYSUTCDATETIME(), "
                "    UltimoError = NULL, FechaModificacion = SYSUTCDATETIME() "
                "WHERE PagoOrigenQueueID = %s AND Activo = 1 AND EstadoEnvio IN ('PENDIENTE', 'EN_PROCESO')",
                (int(pago_origen_queue_id),),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="Conflicto cerrando la orden en cola de pagos.")

            conn.commit()
            return {
                "pago_id": pago_id,
                "pago_origen_queue_id": int(pago_origen_queue_id),
                "decision_pago_id": int(qrow["DecisionPagoID"]),
                "cuenta_por_pagar_id": cxp_id,
                "unidad_negocio_pk": unidad_pk,
                "monto_confirmado": float(expected_amount),
                "monto_pagado_acumulado": float(nuevo_pagado),
                "estatus_pago_id": estatus_pago_id,
                "fecha_pago": fecha_pago.isoformat(),
                "numero_referencia": ref_clean,
                "folio_factura": folio_match,
                "estado_envio": "ENVIADO",
                "ejecucion_bancaria_real": False,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()


# ============================================================================
# 7. CONCILIACIÓN BANCARIA, FINANCIERA Y FISCAL (3 VÍAS)
# ============================================================================

def get_conciliacion_integral(
    unidad_negocio_pk: Optional[str] = None,
    unidades_permitidas: Optional[Sequence[str]] = None,
    solo_discrepancias: bool = False,
) -> Dict[str, Any]:
    """Conciliación 3 vías: Financiera (CxP/Cola/Pagos), Bancaria (Saldos/Referencias) y Fiscal (CFDI/PPD)."""
    deadline_day = _env_int("CXP_PPD_DEADLINE_DAY", 5, minimum=1)
    hoy = date.today()

    # 1. Capa financiera: cola vs decisiones vs pagos
    prog = listar_programacion_pagos(unidad_negocio_pk, unidades_permitidas)
    financiera_items: List[Dict[str, Any]] = []
    for o in prog["ordenes"]:
        discrepancias: List[str] = []
        if o["estado_envio"] == "ERROR":
            discrepancias.append("ORDEN_EN_ERROR")
        elif o["estado_envio"] == "EN_PROCESO":
            discrepancias.append("ORDEN_EN_PROCESO_PENDIENTE_CONCILIACION")
        if o["estado_autorizacion"] != "AUTORIZADO" and o["activo"]:
            discrepancias.append("COLA_ACTIVA_SIN_DECISION_AUTORIZADA")
        if o["saldo_sync"] > 0 and o["importe_programado"] > o["saldo_sync"]:
            discrepancias.append("IMPORTE_PROGRAMADO_SUPERA_SALDO_SYNC")
        if solo_discrepancias and not discrepancias:
            continue
        financiera_items.append({
            "pago_origen_queue_id": o["pago_origen_queue_id"],
            "factura_id": o["factura_id"],
            "folio_factura": o["folio_factura"],
            "proveedor_nombre": o["proveedor_nombre"],
            "unidad_codigo": o["unidad_codigo"],
            "importe_programado": o["importe_programado"],
            "saldo_sync": o["saldo_sync"],
            "estado_envio": o["estado_envio"],
            "conciliado": len(discrepancias) == 0,
            "discrepancias": discrepancias,
        })

    # 2. Capa bancaria: pagos confirmados en Finanzas_Pagos vs cuentas/saldos
    bancaria_items: List[Dict[str, Any]] = []
    total_pagos_confirmados = Decimal("0.00")
    if _table_exists("dbo.Finanzas_Pagos"):
        params_b: List[Any] = []
        where_b = ["ISNULL(fp.Activo, 1) = 1"]
        unit_cond_b = _unit_where("un.id", unidad_negocio_pk, unidades_permitidas, params_b)
        if unit_cond_b:
            where_b.append(unit_cond_b)
        b_rows = _q(
            "SELECT TOP 200 fp.PagoID, fp.CuentaPorPagarID, fp.FechaPago, fp.MontoPagado, "
            "fp.CuentaBancariaID, fp.NumeroReferencia, fp.Observaciones, "
            "cb.Alias AS CuentaAlias, cb.NumeroCuenta, cb.Activo AS CuentaActiva, "
            "un.codigo AS unidad_codigo "
            "FROM dbo.Finanzas_Pagos fp "
            "LEFT JOIN dbo.Finanzas_Cat_CuentasBancarias cb ON cb.CuentaBancariaID = fp.CuentaBancariaID "
            "LEFT JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
            "LEFT JOIN dbo.Unidades_Negocio un "
            "  ON UPPER(LTRIM(RTRIM(un.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
            " AND ISNULL(un.activo, 1) = 1 "
            "WHERE " + " AND ".join(where_b) + " "
            "ORDER BY fp.FechaPago DESC, fp.PagoID DESC",
            tuple(params_b),
        )
        for r in b_rows:
            monto = _to_decimal(r.get("MontoPagado"))
            total_pagos_confirmados += monto
            disc: List[str] = []
            if not r.get("CuentaBancariaID") or not bool(r.get("CuentaActiva")):
                disc.append("CUENTA_BANCARIA_NO_AUTORIZADA_O_AUSENTE")
            if not str(r.get("NumeroReferencia") or "").strip():
                disc.append("SIN_REFERENCIA_BANCARIA")
            if solo_discrepancias and not disc:
                continue
            bancaria_items.append({
                "pago_id": r.get("PagoID"),
                "cuenta_por_pagar_id": r.get("CuentaPorPagarID"),
                "fecha_pago": str(r.get("FechaPago"))[:10] if r.get("FechaPago") else None,
                "monto_pagado": float(monto),
                "cuenta_alias": r.get("CuentaAlias"),
                "numero_cuenta_enmascarado": mask_numero_cuenta(r.get("NumeroCuenta")) if r.get("NumeroCuenta") else None,
                "numero_referencia": r.get("NumeroReferencia"),
                "unidad_codigo": r.get("unidad_codigo"),
                "conciliado": len(disc) == 0,
                "discrepancias": disc,
            })

    # 3. Capa fiscal: CFDI tipo I (PPD/PUE) vs Pagos vs Complementos PPD tipo P (contrato a35ee1ee)
    fiscal_items: List[Dict[str, Any]] = []
    if _table_exists("dbo.Compras_DocumentosFiscales") and _table_exists("dbo.Compras_DocumentosFiscalesRelaciones"):
        params_f: List[Any] = []
        where_f = [
            "ISNULL(df.Activo, 1) = 1",
            "UPPER(ISNULL(df.TipoComprobante, '')) = 'I'",
            "ISNULL(df.EstatusDocumentoFiscalID, 0) <> 5",
        ]
        unit_cond_f = _unit_where("rel_cxp.UnidadNegocioID", unidad_negocio_pk, unidades_permitidas, params_f)
        if unit_cond_f:
            where_f.append(unit_cond_f)

        f_rows = _q(
            "SELECT TOP 200 df.DocumentoFiscalID, UPPER(df.UUID) AS UUID, df.Serie, df.Folio, "
            "df.MetodoPago, df.Total, df.EstatusSAT, df.FechaEmision, "
            "p.RazonSocial AS ProveedorNombre, "
            "COALESCE(p_agg.TotalPagadoReal, cxp.MontoPagado, 0) AS MontoPagado, "
            "p_agg.UltimaFechaPago, "
            "COALESCE(rep_agg.TotalComplementado, 0) AS TotalComplementado, "
            "COALESCE(rep_agg.CantidadComplementos, 0) AS CantidadComplementos "
            "FROM dbo.Compras_DocumentosFiscales df "
            "OUTER APPLY ("
            "  SELECT TOP 1 r.UnidadNegocioID FROM dbo.Compras_DocumentosFiscalesRelaciones r "
            "  WHERE r.DocumentoFiscalID = df.DocumentoFiscalID AND ISNULL(r.Activo, 1) = 1 "
            "  ORDER BY r.DocumentoFiscalRelacionID DESC"
            ") rel_cxp "
            "LEFT JOIN dbo.Proveedor_Catalogo p ON p.ProveedorID = df.ProveedorID "
            "LEFT JOIN dbo.Finanzas_CuentasPorPagar cxp ON cxp.DocumentoFiscalID = df.DocumentoFiscalID AND ISNULL(cxp.Activo, 1) = 1 "
            "OUTER APPLY ("
            "  SELECT SUM(fp.MontoPagado) AS TotalPagadoReal, MAX(fp.FechaPago) AS UltimaFechaPago "
            "  FROM dbo.Finanzas_Pagos fp "
            "  WHERE fp.CuentaPorPagarID = cxp.CuentaPorPagarID AND ISNULL(fp.Activo, 1) = 1"
            ") p_agg "
            "OUTER APPLY ("
            "  SELECT SUM(rel.MontoAplicado) AS TotalComplementado, COUNT(1) AS CantidadComplementos "
            "  FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
            "  INNER JOIN dbo.Compras_DocumentosFiscales rep_df "
            "    ON rep_df.DocumentoFiscalID = rel.DocumentoFiscalID "
            "   AND ISNULL(rep_df.Activo, 1) = 1 "
            "   AND UPPER(ISNULL(rep_df.TipoComprobante, '')) = 'P' "
            "   AND ISNULL(rep_df.EstatusDocumentoFiscalID, 0) <> 5 "
            "  WHERE rel.TipoContexto = N'CXP' "
            "    AND rel.EntidadID LIKE 'PPD:' + UPPER(df.UUID) + ':%' "
            "    AND ISNULL(rel.Activo, 1) = 1"
            ") rep_agg "
            "WHERE " + " AND ".join(where_f) + " "
            "ORDER BY df.FechaEmision DESC, df.DocumentoFiscalID DESC",
            tuple(params_f),
        )
        for r in f_rows:
            metodo = str(r.get("MetodoPago") or "").upper()
            pagado = _to_decimal(r.get("MontoPagado"))
            comp = _to_decimal(r.get("TotalComplementado"))
            faltante = max(pagado - comp, Decimal("0.00"))
            disc: List[str] = []
            fecha_limite_str = None
            if metodo == "PPD" and pagado > Decimal("0.00") and faltante > Decimal("0.01"):
                fp = _coerce_date(r.get("UltimaFechaPago")) or _coerce_date(r.get("FechaEmision")) or hoy
                flim = _ppd_deadline_for_payment(fp, deadline_day)
                fecha_limite_str = flim.isoformat()
                disc.append("PPD_COMPLEMENTO_VENCIDO" if hoy > flim else "PPD_PENDIENTE_COMPLEMENTO")
            elif comp > pagado + Decimal("0.01"):
                disc.append("COMPLEMENTO_SIN_PAGO_CONFIRMADO_O_EXCEDENTE")
            if solo_discrepancias and not disc:
                continue
            fiscal_items.append({
                "documento_fiscal_id": r.get("DocumentoFiscalID"),
                "uuid": r.get("UUID"),
                "folio": f"{r.get('Serie') or ''}{r.get('Folio') or ''}" or "-",
                "proveedor_nombre": r.get("ProveedorNombre") or "N/A",
                "metodo_pago": metodo or "N/D",
                "total_cfdi": _to_float(r.get("Total")),
                "monto_pagado": float(pagado),
                "total_complementado_ppd": float(comp),
                "faltante_complemento_ppd": float(faltante),
                "fecha_limite_ppd": fecha_limite_str,
                "estatus_sat": r.get("EstatusSAT") or "NO_VERIFICADO_SAT",
                "sat_vigencia_verificada": str(r.get("EstatusSAT") or "").upper() == "VIGENTE",
                "conciliado": len(disc) == 0,
                "discrepancias": disc,
            })

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "resumen": {
            "financiera_total": len(financiera_items),
            "financiera_discrepancias": sum(1 for i in financiera_items if not i["conciliado"]),
            "bancaria_total": len(bancaria_items),
            "bancaria_discrepancias": sum(1 for i in bancaria_items if not i["conciliado"]),
            "bancaria_monto_confirmado": float(total_pagos_confirmados),
            "fiscal_total": len(fiscal_items),
            "fiscal_discrepancias": sum(1 for i in fiscal_items if not i["conciliado"]),
        },
        "financiera": financiera_items,
        "bancaria": bancaria_items,
        "fiscal": fiscal_items,
    }


# ============================================================================
# 8. INTEGRACIÓN CON SCHEDULER (Solo lectura + frescura CxP + pausa canónica)
# ============================================================================

def get_scheduler_estado_cxp() -> Dict[str, Any]:
    """Consulta estado operativo real de sync_cxp_facturas sin tocar Sys_Scheduler_Jobs para pausas."""
    max_stale_hours = _env_int("CXP_SYNC_MAX_STALE_HOURS", 26, minimum=1)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

    # 1. Pausa administrativa persistente canónica (Sys_Scheduler_RuntimeState, fail-closed)
    pausa_estado = "DESCONOCIDO"
    pausa_administrativa: Optional[bool] = None
    pausa_motivo = None
    try:
        if _table_exists("dbo.Sys_Scheduler_RuntimeState"):
            p_rows = _q(
                "SELECT TOP 1 PausadoAdministrativo AS IsPaused, NULL AS PauseReason, FechaActualizacion AS UpdatedAtUtc "
                "FROM dbo.Sys_Scheduler_RuntimeState "
                "WHERE JobID = 'sync_cxp_facturas'"
            )
            if p_rows:
                pausa_administrativa = bool(p_rows[0].get("IsPaused"))
                pausa_motivo = p_rows[0].get("PauseReason")
                pausa_estado = "PAUSADO" if pausa_administrativa else "ACTIVO"
            else:
                pausa_administrativa = False
                pausa_estado = "ACTIVO"
        else:
            pausa_estado = "NO_DISPONIBLE_FAIL_CLOSED"
    except Exception as exc:
        logger.warning("[CXP_P1_SCHEDULER] Error leyendo pausa persistente: %s", exc)
        pausa_estado = "ERROR_LECTURA_FAIL_CLOSED"

    # 2. Frescura real en dbo.Finanzas_CxP_Sync
    sync_stats = (
        _q(
            "SELECT COUNT_BIG(*) AS filas_activas, MAX(FechaSync) AS ultima_sync "
            "FROM dbo.Finanzas_CxP_Sync WHERE Activo = 1 AND ISNULL(EsDemo, 0) = 0"
        )
        if _table_exists("dbo.Finanzas_CxP_Sync")
        else []
    )
    filas_activas = int(sync_stats[0].get("filas_activas") or 0) if sync_stats else 0
    ultima_sync_dt = _coerce_datetime(sync_stats[0].get("ultima_sync")) if sync_stats else None
    horas_desde_sync = (
        round(max((now_utc - ultima_sync_dt.replace(tzinfo=None)).total_seconds() / 3600.0, 0.0), 2)
        if ultima_sync_dt
        else None
    )
    frescura_ok = bool(
        filas_activas > 0
        and horas_desde_sync is not None
        and horas_desde_sync <= float(max_stale_hours)
    )

    # 3. Historial reciente en Sistema_SyncPOS_Bitacora (CXP_SYNC)
    bitacora = (
        _q(
            "SELECT TOP 10 BitacoraID AS bitacora_id, Estado AS estado, Mensaje AS mensaje, "
            "Lineas AS lineas, FechaInicioEjecucion AS fecha_inicio, FechaFinEjecucion AS fecha_fin "
            "FROM dbo.Sistema_SyncPOS_Bitacora "
            "WHERE TipoEjecucion = 'CXP_SYNC' "
            "ORDER BY BitacoraID DESC"
        )
        if _table_exists("dbo.Sistema_SyncPOS_Bitacora")
        else []
    )

    return {
        "fuente": "dbo.Finanzas_CxP_Sync + dbo.Sistema_SyncPOS_Bitacora + dbo.Sys_Scheduler_RuntimeState",
        "job_id": "sync_cxp_facturas",
        "cron_canonico": "30 4 * * *",
        "pausa_administrativa": pausa_administrativa,
        "pausa_estado": pausa_estado,
        "pausa_motivo": pausa_motivo,
        "filas_sincronizadas": filas_activas,
        "ultima_sincronizacion": ultima_sync_dt.isoformat(sep=" ")[:19] if ultima_sync_dt else None,
        "horas_desde_sync": horas_desde_sync,
        "sla_horas_max": max_stale_hours,
        "frescura_ok": frescura_ok and pausa_administrativa is False,
        "historial_reciente": [
            {
                "bitacora_id": int(b["bitacora_id"]) if b.get("bitacora_id") is not None else None,
                "estado": b.get("estado"),
                "mensaje": b.get("mensaje"),
                "lineas": int(b.get("lineas") or 0),
                "fecha_inicio": str(b.get("fecha_inicio"))[:19] if b.get("fecha_inicio") else None,
                "fecha_fin": str(b.get("fecha_fin"))[:19] if b.get("fecha_fin") else None,
            }
            for b in bitacora
        ],
    }


# ============================================================================
# 9. TRAZABILIDAD INTEGRAL DE UNA OBLIGACIÓN CxP
# ============================================================================

def get_trazabilidad_factura(
    factura_id: str,
    unidades_permitidas: Optional[Sequence[str]],
    current_user: Dict[str, Any],
) -> Dict[str, Any]:
    """Reconstruye cadena completa de trazabilidad de una factura CxP (7 etapas)."""
    from modules.finanzas.cuentas_por_pagar import (
        _cxp_authorization_visibility,
        _cxp_factura_dict,
        _cxp_row_for_ref,
    )

    row, decoded = _cxp_row_for_ref(factura_id, unidades_permitidas)
    factura = _cxp_factura_dict(row, current_user)
    hash_origen = str(row.get("HashOrigen") or "").strip().lower()
    decision_id = row.get("DecisionPagoIDCanonica")
    sync_id = row.get("CxpSyncID")

    # 1. Decisiones históricas por HashOrigen
    decisiones = (
        _q(
            "SELECT DecisionPagoID, DecisionPago, ImporteAPagar, UsuarioID, EstadoAutorizacion, "
            "Activo, FechaDecision, FechaModificacion "
            "FROM dbo.Finanzas_CxP_DecisionesPago WHERE HashOrigen = %s ORDER BY DecisionPagoID DESC",
            (hash_origen,),
        )
        if hash_origen and _table_exists("dbo.Finanzas_CxP_DecisionesPago")
        else []
    )

    # 2. Autorizaciones AUT_TES_PAGOS y detalle
    autorizaciones = (
        _q(
            "SELECT A.AutorizacionID, A.FolioAutorizacion, A.EntidadNombre, A.EntidadID, "
            "A.EstatusAutorizacion, A.ModoAutorizacion, A.Monto, A.UsuarioSolicitanteID, "
            "A.FechaSolicitud, A.FechaResolucionFinal, A.Activo "
            "FROM dbo.Usuario_Autorizaciones A "
            "WHERE A.EntidadNombre IN ('FINANZAS_CXP_DECISION_PAGO', %s) "
            "  AND A.EntidadID = %s "
            "ORDER BY A.AutorizacionID DESC",
            (CXP_EXCEPCION_ENTITY_NAME, str(int(decision_id))),
        )
        if decision_id is not None and _table_exists("dbo.Usuario_Autorizaciones")
        else []
    )

    # 3. Cola de programación
    cola = (
        _q(
            "SELECT PagoOrigenQueueID, DecisionPagoID, ImporteAPagar, EstadoEnvio, Intentos, "
            "UltimoError, FechaProgramada, FechaUltimoIntento, FechaEnviado, Activo "
            "FROM dbo.Finanzas_CxP_PagosOrigenQueue WHERE HashOrigen = %s ORDER BY PagoOrigenQueueID DESC",
            (hash_origen,),
        )
        if hash_origen and _table_exists("dbo.Finanzas_CxP_PagosOrigenQueue")
        else []
    )

    # 4. Pagos confirmados vinculados
    folio_ref = str(row.get("FolioFactura") or row.get("FolioEntrada") or "").strip()
    pagos = (
        _q(
            "SELECT fp.PagoID, fp.CuentaPorPagarID, fp.FechaPago, fp.MontoPagado, "
            "fp.NumeroReferencia, fp.Observaciones, cb.Alias AS CuentaAlias, cb.NumeroCuenta "
            "FROM dbo.Finanzas_Pagos fp "
            "INNER JOIN dbo.Finanzas_CuentasPorPagar cxp ON cxp.CuentaPorPagarID = fp.CuentaPorPagarID "
            "LEFT JOIN dbo.Finanzas_Cat_CuentasBancarias cb ON cb.CuentaBancariaID = fp.CuentaBancariaID "
            "WHERE ISNULL(fp.Activo, 1) = 1 AND ("
            "  LTRIM(RTRIM(ISNULL(cxp.NumeroDocumento, ''))) = %s "
            "  OR cxp.DocumentoFiscalID = %s"
            ") ORDER BY fp.FechaPago DESC, fp.PagoID DESC",
            (folio_ref, row.get("DocumentoFiscalIDCanonico") or -1),
        )
        if _table_exists("dbo.Finanzas_Pagos") and _table_exists("dbo.Finanzas_CuentasPorPagar")
        else []
    )

    # 5. Documentos fiscales CFDI y complementos PPD
    fiscales: List[Dict[str, Any]] = []
    if _table_exists("dbo.Compras_DocumentosFiscales") and _table_exists("dbo.Compras_DocumentosFiscalesRelaciones"):
        cfdi_uuid = str(row.get("CFDIUUIDCanonico") or "").strip().upper()
        fiscales = _q(
            "SELECT df.DocumentoFiscalID, UPPER(df.UUID) AS UUID, df.TipoComprobante, df.MetodoPago, "
            "df.Total, df.EstatusSAT, rel.TipoContexto, rel.EntidadID, rel.MontoAplicado, rel.EstatusAplicacion "
            "FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
            "INNER JOIN dbo.Compras_DocumentosFiscales df ON df.DocumentoFiscalID = rel.DocumentoFiscalID "
            "WHERE ISNULL(rel.Activo, 1) = 1 AND ISNULL(df.Activo, 1) = 1 "
            "  AND rel.TipoContexto = N'CXP' "
            "  AND (rel.EntidadID = CAST(%s AS NVARCHAR(160)) OR (%s <> '' AND rel.EntidadID LIKE 'PPD:' + %s + ':%')) "
            "ORDER BY df.DocumentoFiscalID DESC",
            (int(sync_id) if sync_id is not None else -1, cfdi_uuid, cfdi_uuid),
        )

    visibilidad_aut = (
        _cxp_authorization_visibility(
            {"DecisionPagoID": decision_id, "ImporteAPagar": row.get("ImporteAPagarCanonico")},
            current_user,
        )
        if decision_id is not None
        else None
    )

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "factura_ref": decoded,
        "obligacion": factura,
        "visibilidad_autorizacion": visibilidad_aut,
        "cadena_trazabilidad": {
            "decisiones": [
                {
                    "decision_pago_id": d.get("DecisionPagoID"),
                    "decision_pago": bool(d.get("DecisionPago")),
                    "importe_a_pagar": _to_float(d.get("ImporteAPagar")),
                    "usuario_id": d.get("UsuarioID"),
                    "estado_autorizacion": d.get("EstadoAutorizacion"),
                    "activo": bool(d.get("Activo")),
                    "fecha_decision": str(d.get("FechaDecision"))[:19] if d.get("FechaDecision") else None,
                }
                for d in decisiones
            ],
            "autorizaciones": [
                {
                    "autorizacion_id": a.get("AutorizacionID"),
                    "folio": a.get("FolioAutorizacion"),
                    "entidad": a.get("EntidadNombre"),
                    "estatus": a.get("EstatusAutorizacion"),
                    "modo": a.get("ModoAutorizacion"),
                    "monto": _to_float(a.get("Monto")),
                    "solicitante_id": a.get("UsuarioSolicitanteID"),
                    "fecha_solicitud": str(a.get("FechaSolicitud"))[:19] if a.get("FechaSolicitud") else None,
                    "fecha_resolucion": str(a.get("FechaResolucionFinal"))[:19] if a.get("FechaResolucionFinal") else None,
                    "activo": bool(a.get("Activo")),
                }
                for a in autorizaciones
            ],
            "cola_programacion": [
                {
                    "pago_origen_queue_id": q.get("PagoOrigenQueueID"),
                    "importe": _to_float(q.get("ImporteAPagar")),
                    "estado_envio": q.get("EstadoEnvio"),
                    "intentos": int(q.get("Intentos") or 0),
                    "ultimo_error": q.get("UltimoError"),
                    "fecha_programada": str(q.get("FechaProgramada"))[:19] if q.get("FechaProgramada") else None,
                    "fecha_enviado": str(q.get("FechaEnviado"))[:19] if q.get("FechaEnviado") else None,
                    "activo": bool(q.get("Activo")),
                }
                for q in cola
            ],
            "pagos_confirmados": [
                {
                    "pago_id": p.get("PagoID"),
                    "fecha_pago": str(p.get("FechaPago"))[:10] if p.get("FechaPago") else None,
                    "monto_pagado": _to_float(p.get("MontoPagado")),
                    "numero_referencia": p.get("NumeroReferencia"),
                    "cuenta_alias": p.get("CuentaAlias"),
                    "numero_cuenta_enmascarado": mask_numero_cuenta(p.get("NumeroCuenta")) if p.get("NumeroCuenta") else None,
                }
                for p in pagos
            ],
            "documentos_fiscales": [
                {
                    "documento_fiscal_id": f.get("DocumentoFiscalID"),
                    "uuid": f.get("UUID"),
                    "tipo_comprobante": f.get("TipoComprobante"),
                    "metodo_pago": f.get("MetodoPago"),
                    "total": _to_float(f.get("Total")),
                    "monto_aplicado": _to_float(f.get("MontoAplicado")),
                    "estatus_aplicacion": f.get("EstatusAplicacion"),
                    "estatus_sat": f.get("EstatusSAT") or "NO_VERIFICADO_SAT",
                }
                for f in fiscales
            ],
        },
    }


# ============================================================================
# SCHEMAS DE REQUEST P1
# ============================================================================

class ProgramarPagoRequest(BaseModel):
    factura_id: str
    fecha_programada: str = Field(..., description="Fecha programada YYYY-MM-DD")
    cuenta_bancaria_id: Optional[int] = None
    excepcion_autorizada_id: Optional[int] = None
    motivo: Optional[str] = None


class SolicitarExcepcionRequest(BaseModel):
    factura_id: str
    codigo_excepcion: str = Field(..., min_length=3, max_length=60)
    justificacion: str = Field(..., min_length=10, max_length=500)


class ConfirmarPagoEfectivoRequest(BaseModel):
    pago_origen_queue_id: int
    cuenta_bancaria_id: int
    forma_pago_id: int
    fecha_pago: str = Field(..., description="Fecha efectiva de pago YYYY-MM-DD")
    numero_referencia: str = Field(..., min_length=3, max_length=100)
    monto_confirmado: Decimal
    observaciones: Optional[str] = None


# ============================================================================
# ENDPOINTS REST P1 (Montados bajo /finanzas/cuentas-por-pagar/tesoreria)
# ============================================================================

@router.get("/disponibilidad")
async def endpoint_disponibilidad(
    unidad_negocio_pk: Optional[str] = None,
    anio: Optional[int] = Query(default=None, ge=2020, le=2100),
    mes: Optional[int] = Query(default=None, ge=1, le=12),
    current_user: Dict = Depends(get_current_user),
):
    """Disponibilidad presupuestal y de fondos bancarios para Tesorería CxP."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return {
        "fuente": "CANONICO_EDARSAHUB",
        "dominio": "TESORERIA_OBLIGACIONES_CXP",
        "presupuesto": get_disponibilidad_presupuestal(unidad_pk, unidades_permitidas, anio=anio, mes=mes),
        "fondos": get_disponibilidad_fondos(unidad_pk, unidades_permitidas),
    }


@router.get("/cuentas-autorizadas")
async def endpoint_cuentas_autorizadas(
    unidad_negocio_pk: Optional[str] = None,
    proveedor_id: Optional[int] = None,
    current_user: Dict = Depends(get_current_user),
):
    """Cuentas bancarias origen autorizadas (enmascaradas) y destino de proveedor."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return get_cuentas_autorizadas(unidad_pk, unidades_permitidas, proveedor_id=proveedor_id)


@router.get("/priorizacion")
async def endpoint_priorizacion(
    unidad_negocio_pk: Optional[str] = None,
    prioridad: Optional[str] = Query(default=None, description="CRITICA|ALTA|MEDIA|NORMAL"),
    tipo_proveedor: Optional[str] = None,
    solo_elegibles: bool = False,
    limit: int = Query(default=200, ge=1, le=500),
    current_user: Dict = Depends(get_current_user),
):
    """Obligaciones CxP priorizadas por backend con bloqueos financieros y fiscales."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return get_obligaciones_priorizadas(
        unidad_pk,
        unidades_permitidas,
        prioridad=prioridad,
        tipo_proveedor=tipo_proveedor,
        solo_elegibles=solo_elegibles,
        limit=limit,
    )


@router.get("/programacion")
async def endpoint_listar_programacion(
    unidad_negocio_pk: Optional[str] = None,
    estado_envio: Optional[str] = None,
    fecha_inicio: Optional[str] = None,
    fecha_fin: Optional[str] = None,
    current_user: Dict = Depends(get_current_user),
):
    """Consulta de pagos CxP programados en dbo.Finanzas_CxP_PagosOrigenQueue."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return listar_programacion_pagos(
        unidad_pk,
        unidades_permitidas,
        estado_envio=estado_envio,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )


@router.post("/programacion")
async def endpoint_programar_pago(
    data: ProgramarPagoRequest,
    current_user: Dict = Depends(get_current_user),
):
    """Programa o reprograma una decisión CxP AUTORIZADA en la cola canónica (cero pagos reales)."""
    from core.auditoria_helpers import registrar_auditoria_cxp
    from modules.finanzas.cuentas_por_pagar import (
        _cxp_amount_matches_authorization,
        _cxp_decision_row_for_hash,
        _cxp_get_canonical_authorization,
        _cxp_require_decisiones_schema,
        _cxp_require_queue_schema,
        _cxp_row_for_ref,
    )
    from modules.finanzas.payment_executor.producer import ProducerConflict, schedule_queued_payment

    permission = require_any_finanzas_permission(current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR))
    _cxp_require_decisiones_schema()
    _cxp_require_queue_schema()

    fecha_prog = _coerce_date(data.fecha_programada)
    if not fecha_prog:
        raise HTTPException(status_code=400, detail="fecha_programada debe usar formato YYYY-MM-DD.")
    if fecha_prog < date.today():
        raise HTTPException(status_code=400, detail="fecha_programada no puede ser anterior a hoy.")

    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )
    row, factura_id_decoded = _cxp_row_for_ref(data.factura_id, unidades_permitidas)
    hash_origen = str(row.get("HashOrigen") or "").strip().lower()
    decision = _cxp_decision_row_for_hash(hash_origen)

    if not bool(decision.get("DecisionPago")) or str(decision.get("EstadoAutorizacion") or "").upper() != "AUTORIZADO":
        raise HTTPException(
            status_code=409,
            detail="Solo se pueden programar decisiones de pago CxP con EstadoAutorizacion=AUTORIZADO.",
        )

    auth = _cxp_get_canonical_authorization(decision)
    if (
        not auth
        or str(auth.get("EstatusAutorizacion") or "").upper() != "AUTORIZADA"
        or not _cxp_amount_matches_authorization(decision, auth)
    ):
        raise HTTPException(
            status_code=409,
            detail="La decisión no cuenta con autorización canónica AUT_TES_PAGOS vigente por el monto exacto.",
        )

    unidad_pk = str(row.get("UnidadNegocioIDCanonica") or "")
    cuenta_validada = None
    if data.cuenta_bancaria_id is not None:
        cuenta_validada = _validar_cuenta_origen_en_alcance(data.cuenta_bancaria_id, unidad_pk)

    # Evaluar disponibilidad presupuestal y de fondos fail-closed salvo excepción autorizada
    pres = get_disponibilidad_presupuestal(unidad_pk, None, anio=fecha_prog.year, mes=fecha_prog.month)
    fondos = get_disponibilidad_fondos(unidad_pk, None)
    bloqueos: List[str] = []
    if not pres["tiene_presupuesto_configurado"]:
        bloqueos.append("PRESUPUESTO_NO_CONFIGURADO")
    elif pres["resumen"]["excede_presupuesto"]:
        bloqueos.append("EXCEDE_PRESUPUESTO")
    if fondos["estado"] in ("SIN_CUENTAS_AUTORIZADAS", "SIN_SALDOS_VIGENTES", "INSUFICIENTE"):
        bloqueos.append(fondos["estado"])

    excepcion_usada = False
    if bloqueos:
        if _verificar_excepcion_autorizada(data.excepcion_autorizada_id, int(decision["DecisionPagoID"])):
            excepcion_usada = True
        else:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Programación bloqueada por control financiero ({', '.join(bloqueos)}). "
                    "Regularice presupuesto/fondos o adjunte una excepción autorizada en Usuario_Autorizaciones."
                ),
            )

    actor_id = _get_usuario_id(current_user)
    fecha_prog_dt = datetime(fecha_prog.year, fecha_prog.month, fecha_prog.day, 12, 0, 0)
    try:
        schedule_queued_payment(
            decision=decision,
            actor_id=actor_id,
            fecha_programada=fecha_prog_dt,
        )
    except ProducerConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion="EDIT",
        factura_id=factura_id_decoded,
        factura_folio=row.get("FolioFactura") or row.get("FolioEntrada"),
        sucursal_id=row.get("UnidadNegocioCodigoCanonico"),
        valor_nuevo={
            "decision_pago_id": decision.get("DecisionPagoID"),
            "fecha_programada": fecha_prog.isoformat(),
            "importe_programado": _to_float(decision.get("ImporteAPagar")),
            "cuenta_bancaria_id": cuenta_validada.get("CuentaBancariaID") if cuenta_validada else None,
            "excepcion_autorizada_id": data.excepcion_autorizada_id if excepcion_usada else None,
        },
        motivo=(data.motivo or "Programación de pago CxP en cola canónica").strip()[:500],
    )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "factura_id": factura_id_decoded,
        "decision_pago_id": decision.get("DecisionPagoID"),
        "fecha_programada": fecha_prog.isoformat(),
        "importe_programado": _to_float(decision.get("ImporteAPagar")),
        "excepcion_autorizada_aplicada": excepcion_usada,
        "ejecucion_bancaria_real": False,
    }


@router.get("/excepciones")
async def endpoint_listar_excepciones(
    unidad_negocio_pk: Optional[str] = None,
    current_user: Dict = Depends(get_current_user),
):
    """Lista excepciones financieras activas y solicitudes de excepción autorizadas."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return evaluar_excepciones_financieras(unidad_pk, unidades_permitidas)


@router.post("/excepciones/solicitar")
async def endpoint_solicitar_excepcion(
    data: SolicitarExcepcionRequest,
    current_user: Dict = Depends(get_current_user),
):
    """Registra una solicitud de excepción financiera en el motor canónico AUT_TES_PAGOS."""
    from core.auditoria_helpers import registrar_auditoria_cxp
    from modules.finanzas.cuentas_por_pagar import (
        _cxp_decision_row_for_hash,
        _cxp_require_decisiones_schema,
        _cxp_row_for_ref,
    )

    permission = require_any_finanzas_permission(current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR))
    _cxp_require_decisiones_schema()
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )
    row, factura_id_decoded = _cxp_row_for_ref(data.factura_id, unidades_permitidas)
    hash_origen = str(row.get("HashOrigen") or "").strip().lower()
    decision = _cxp_decision_row_for_hash(hash_origen)
    unidad_id = str(row.get("UnidadNegocioIDCanonica") or "").strip()
    if not unidad_id:
        raise HTTPException(status_code=409, detail="La factura no tiene UnidadNegocioID canónica.")

    usuario_id = _get_usuario_id(current_user)
    if not usuario_id:
        raise HTTPException(status_code=403, detail="No existe identidad SQL canónica del solicitante.")

    decision_id = int(decision["DecisionPagoID"])
    importe = _to_decimal(decision.get("ImporteAPagar") or row.get("Saldo"))
    if importe <= Decimal("0.00"):
        raise HTTPException(status_code=409, detail="Importe inválido para solicitar excepción.")

    folio_aut = f"EXC-{decision_id}-{uuid4().hex[:8].upper()}"[:30]
    folio_ref = str(row.get("FolioFactura") or row.get("FolioEntrada") or decision_id).strip()[:50]
    justificacion = f"[{data.codigo_excepcion.strip().upper()}] {data.justificacion.strip()}"[:500]

    _execute_write(
        """
        DECLARE @AutorizacionID BIGINT;
        DECLARE @UnidadNegocioID UNIQUEIDENTIFIER = CONVERT(UNIQUEIDENTIFIER, %s);
        EXEC dbo.sp_Usuario_CrearAutorizacion
            @FolioAutorizacion = %s,
            @TipoAutorizacionCodigo = %s,
            @EntidadNombre = %s,
            @EntidadID = %s,
            @FolioReferencia = %s,
            @UsuarioSolicitanteID = %s,
            @Monto = %s,
            @MonedaID = NULL,
            @Justificacion = %s,
            @UnidadNegocioID = @UnidadNegocioID,
            @AutorizacionID = @AutorizacionID OUTPUT;
        """,
        (
            unidad_id,
            folio_aut,
            CXP_AUTHORIZATION_TYPE_CODE,
            CXP_EXCEPCION_ENTITY_NAME,
            str(decision_id),
            folio_ref,
            usuario_id,
            str(importe),
            justificacion,
        ),
    )

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion="AUTHORIZE",
        factura_id=factura_id_decoded,
        factura_folio=folio_ref,
        sucursal_id=row.get("UnidadNegocioCodigoCanonico"),
        valor_nuevo={
            "folio_autorizacion": folio_aut,
            "decision_pago_id": decision_id,
            "codigo_excepcion": data.codigo_excepcion.strip().upper(),
            "monto": float(importe),
        },
        motivo=justificacion,
    )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "folio_autorizacion": folio_aut,
        "entidad": CXP_EXCEPCION_ENTITY_NAME,
        "decision_pago_id": decision_id,
        "codigo_excepcion": data.codigo_excepcion.strip().upper(),
        "estatus": "PENDIENTE",
    }


@router.post("/confirmacion-pago")
async def endpoint_confirmar_pago_efectivo(
    data: ConfirmarPagoEfectivoRequest,
    current_user: Dict = Depends(get_current_user),
):
    """Confirma documentalmente un pago efectivo autorizado (RBAC FINANZAS_ADMINISTRAR + SoD + idempotencia)."""
    from core.auditoria_helpers import registrar_auditoria_cxp

    permission = require_any_finanzas_permission(current_user, (FINANZAS_ADMINISTRAR,))
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )
    fecha_pago_dt = _coerce_date(data.fecha_pago)
    if not fecha_pago_dt:
        raise HTTPException(status_code=400, detail="fecha_pago debe usar formato YYYY-MM-DD.")

    actor_id = _get_usuario_id(current_user)
    if not actor_id:
        raise HTTPException(status_code=403, detail="No existe identidad SQL canónica del confirmador.")

    res = confirmar_pago_efectivo_tx(
        pago_origen_queue_id=data.pago_origen_queue_id,
        cuenta_bancaria_id=data.cuenta_bancaria_id,
        forma_pago_id=data.forma_pago_id,
        fecha_pago=fecha_pago_dt,
        numero_referencia=data.numero_referencia,
        monto_confirmado=_to_decimal(data.monto_confirmado),
        observaciones=data.observaciones,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion="CONFIRM",
        factura_id=f"QUEUE_{data.pago_origen_queue_id}",
        factura_folio=res.get("folio_factura"),
        valor_nuevo=res,
        motivo="Confirmación efectiva de pago CxP (sin transferencia bancaria automática)",
    )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "confirmacion": res,
    }


@router.get("/conciliacion")
async def endpoint_conciliacion(
    unidad_negocio_pk: Optional[str] = None,
    solo_discrepancias: bool = False,
    current_user: Dict = Depends(get_current_user),
):
    """Conciliación integral 3 vías: Financiera, Bancaria y Fiscal (CFDI + PPD Pagos 2.0)."""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk,
        permission_code=FINANZAS_VER,
    )
    return get_conciliacion_integral(
        unidad_pk,
        unidades_permitidas,
        solo_discrepancias=solo_discrepancias,
    )


@router.get("/scheduler-estado")
async def endpoint_scheduler_estado(
    current_user: Dict = Depends(get_current_user),
):
    """Estado de sincronización Scheduler de CxP (solo lectura, pausa canónica fail-closed)."""
    require_finanzas_permission(current_user, FINANZAS_VER)
    return get_scheduler_estado_cxp()


@router.get("/trazabilidad/{factura_id}")
async def endpoint_trazabilidad_factura(
    factura_id: str,
    current_user: Dict = Depends(get_current_user),
):
    """Trazabilidad integral de una obligación CxP (decisión, AUT_TES_PAGOS, cola, pago, CFDI/PPD)."""
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=FINANZAS_VER,
    )
    return get_trazabilidad_factura(factura_id, unidades_permitidas, current_user)
