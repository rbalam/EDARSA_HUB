"""
EDARSA HUB - Cuentas por Pagar (Facturas Pendientes)
=====================================================
Módulo para gestionar facturas pendientes de pago agrupadas por proveedor.
PROTEGIDO CON RBAC (Fase 3.1)

V1.0: lectura SQL-first no-live desde dbo.Finanzas_CxP_Sync
- Decisiones de pago en dbo.Finanzas_CxP_DecisionesPago
- Sin demo, MongoDB ni conexiones live en endpoints

Datos a mostrar:
1. Número de documento / Folio
2. Proveedor
3. Sucursal
4. Fecha de documento
5. Fecha de vencimiento
6. Días vencido
7. Monto original
8. Monto pagado
9. Saldo pendiente
10. Estatus de pago
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Dict, Any, List, Optional
from urllib.parse import unquote
from uuid import uuid4
import gzip
import json
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel
from core.security import get_current_user
from core.sql_first.db import fetch_all_dict, execute_sql
from modules.finanzas._sql_read_session import (
    query_all,
    shared_read_connection,
)

_DEFAULT_EXECUTE_SQL = execute_sql
_DEFAULT_FETCH_ALL_DICT = fetch_all_dict


def _q(sql: str, params=None):
    return query_all(
        sql,
        params,
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
    )


def _execute_cxp_write(sql: str, params=None) -> int:
    """Usa perfil writer canonico en runtime y preserva monkeypatches de 2 args en tests."""
    if execute_sql is _DEFAULT_EXECUTE_SQL:
        return execute_sql(sql, params, profile="writer")
    return execute_sql(sql, params)
from modules.finanzas.access import (
    FINANZAS_ADMINISTRAR,
    FINANZAS_EDITAR,
    FINANZAS_VER,
    require_any_finanzas_permission,
    resolve_finanzas_unit_filter,
)

router = APIRouter(prefix="/finanzas/cuentas-por-pagar", tags=["Cuentas por Pagar"])


# ============================================================================
# COMPATIBILIDAD SERVER.PY
# ============================================================================

def set_finanzas_repository(_repo):
    """Hook legacy: CxP V1.0 no usa repos runtime en endpoints."""
    return None

def set_mpro_repository(_repo):
    """Hook legacy: la lectura funcional viene de dbo.Finanzas_CxP_Sync."""
    return None

def set_softrestaurant_repository(_repo):
    """Hook legacy: la lectura funcional viene de dbo.Finanzas_CxP_Sync."""
    return None

# ============================================================================
# LECTURA NO-LIVE (CANÓNICA) · dbo.Finanzas_CxP_Sync
# La pantalla de CxP lee EXCLUSIVAMENTE de esta tabla, poblada por el job
# core/scheduler/jobs/cxp_sync_job.py (registrado en el scheduler).
# ============================================================================
def _cxp_decisiones_schema_ready() -> bool:
    rows = _q(
        """
        SELECT CASE WHEN
            OBJECT_ID('dbo.Finanzas_CxP_DecisionesPago', 'U') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_DecisionesPago', 'HashOrigen') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_DecisionesPago', 'DecisionPago') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_DecisionesPago', 'ImporteAPagar') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_DecisionesPago', 'UnidadNegocioID') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_DecisionesPago', 'EstadoAutorizacion') IS NOT NULL
        THEN 1 ELSE 0 END AS listo
        """
    )
    return bool(rows and rows[0].get("listo"))


def _cxp_queue_schema_ready() -> bool:
    rows = _q(
        """
        SELECT CASE WHEN
            OBJECT_ID('dbo.Finanzas_CxP_PagosOrigenQueue', 'U') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_PagosOrigenQueue', 'DecisionPagoID') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_PagosOrigenQueue', 'HashOrigen') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_PagosOrigenQueue', 'ImporteAPagar') IS NOT NULL
            AND COL_LENGTH('dbo.Finanzas_CxP_PagosOrigenQueue', 'EstadoEnvio') IS NOT NULL
        THEN 1 ELSE 0 END AS listo
        """
    )
    return bool(rows and rows[0].get("listo"))


def _cxp_fiscal_schema_ready() -> bool:
    rows = _q(
        """
        SELECT CASE WHEN
            OBJECT_ID('dbo.Compras_DocumentosFiscalesRelaciones', 'U') IS NOT NULL
            AND OBJECT_ID('dbo.Compras_DocumentosFiscales', 'U') IS NOT NULL
        THEN 1 ELSE 0 END AS listo
        """
    )
    return bool(rows and rows[0].get("listo"))


def _cxp_fiscal_projection():
    if not _cxp_fiscal_schema_ready():
        return (
            ", CAST(NULL AS bigint) AS DocumentoFiscalIDCanonico, "
            "CAST(NULL AS varchar(36)) AS CFDIUUIDCanonico, "
            "CAST(NULL AS varchar(100)) AS EstatusFiscalCanonico",
            "",
        )

    return (
        ", fis.DocumentoFiscalID AS DocumentoFiscalIDCanonico, "
        "fis.UUID AS CFDIUUIDCanonico, "
        "fis.EstatusFiscal AS EstatusFiscalCanonico",
        "OUTER APPLY ("
        "  SELECT TOP 1 df.DocumentoFiscalID, df.UUID, ef.Descripcion AS EstatusFiscal "
        "  FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
        "  INNER JOIN dbo.Compras_DocumentosFiscales df "
        "    ON df.DocumentoFiscalID = rel.DocumentoFiscalID AND ISNULL(df.Activo, 1) = 1 "
        "  LEFT JOIN dbo.Compras_DocumentosFiscalesEstatus ef "
        "    ON ef.EstatusDocumentoFiscalID = df.EstatusDocumentoFiscalID "
        "  WHERE rel.TipoContexto = N'CXP' "
        "    AND rel.EntidadID = CAST(c.CxpSyncID AS NVARCHAR(160)) "
        "    AND ISNULL(rel.Activo, 1) = 1 "
        "  ORDER BY rel.DocumentoFiscalRelacionID DESC"
        ") fis",
    )


def _cxp_decision_projection():
    if not _cxp_decisiones_schema_ready():
        return (
            ", CAST(0 AS bit) AS DecisionPagoCanonica, "
            "CAST(0 AS decimal(18,2)) AS ImporteAPagarCanonico, "
            "CAST(NULL AS bigint) AS DecisionPagoIDCanonica, "
            "CAST(NULL AS datetime2) AS FechaDecisionPago, "
            "CAST('SIN_DECISION' AS nvarchar(30)) AS EstadoAutorizacionPago",
            "",
        )

    return (
        ", ISNULL(d.DecisionPago, 0) AS DecisionPagoCanonica, "
        "ISNULL(d.ImporteAPagar, 0) AS ImporteAPagarCanonico, "
        "d.DecisionPagoID AS DecisionPagoIDCanonica, "
        "d.FechaDecision AS FechaDecisionPago, "
        "ISNULL(d.EstadoAutorizacion, 'SIN_DECISION') AS EstadoAutorizacionPago",
        "LEFT JOIN dbo.Finanzas_CxP_DecisionesPago d "
        "  ON d.HashOrigen = c.HashOrigen AND ISNULL(d.Activo, 1) = 1",
    )


def _cxp_require_decisiones_schema():
    if _cxp_decisiones_schema_ready():
        return
    raise HTTPException(
        status_code=409,
        detail=(
            "Falta la tabla canonica dbo.Finanzas_CxP_DecisionesPago. "
            "Revise y aplique la migracion "
            "backend/database/migrations/20260722_001_finanzas_cxp_decisiones_pago.sql; "
            "no se registro la decision."
        ),
    )


def _cxp_require_queue_schema():
    if _cxp_queue_schema_ready():
        return
    raise HTTPException(
        status_code=409,
        detail=(
            "Falta la cola canonica dbo.Finanzas_CxP_PagosOrigenQueue. "
            "Revise y aplique la migracion "
            "backend/database/migrations/20260722_001_finanzas_cxp_decisiones_pago.sql; "
            "no se programo carga a origen."
        ),
    )


def _parse_cxp_factura_ref(factura_id: str):
    decoded = unquote(str(factura_id or "")).strip()
    payload = decoded[4:] if decoded.upper().startswith("CXP_") else decoded
    payload = payload.strip()

    if payload.isdigit():
        return "sync_id", int(payload), decoded

    lower = payload.lower()
    if len(lower) == 64 and all(ch in "0123456789abcdef" for ch in lower):
        return "hash", lower, decoded

    raise HTTPException(
        status_code=400,
        detail="Factura CxP no canonica. Use el identificador CXP_<id_sync> o CXP_<hash_origen>.",
    )


def _validar_fecha_corte(fecha_corte: Optional[str]) -> Optional[str]:
    if not fecha_corte:
        return None
    try:
        date.fromisoformat(str(fecha_corte))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="fecha_corte debe tener formato YYYY-MM-DD.") from exc
    return str(fecha_corte)


_CXP_SYNC_COLS_FULL = (
    "c.CxpSyncID, c.Fuente, c.UnidadNegocio, c.UnidadNegocioNombre, "
    "c.ProveedorID, c.ProveedorNombre, c.ProveedorRFC, c.TipoProveedor, "
    "c.TipoProveedorNombre, c.FolioEntrada, c.FolioFactura, c.Referencia, "
    "c.FechaEntrada, c.FechaVencimiento, c.DiasVencido, "
    "c.MontoOriginal, c.MontoPagado, c.Saldo, c.HashOrigen, c.FechaSync"
)
_CXP_SYNC_COLS_COMPACT = (
    "c.CxpSyncID, c.UnidadNegocio, c.UnidadNegocioNombre, "
    "c.ProveedorID, c.ProveedorNombre, c.ProveedorRFC, c.TipoProveedor, "
    "c.FolioEntrada, c.FolioFactura, c.FechaVencimiento, c.DiasVencido, "
    "c.Saldo, c.HashOrigen"
)


def _cxp_build_where(
    unidad_negocio_pk=None,
    tipo=None,
    solo_vencidas=False,
    proveedor_id=None,
    fecha_corte=None,
    unidades_permitidas=None,
    cxp_sync_id=None,
    cxp_sync_ids=None,
    hash_origen=None,
    hash_origenes=None,
):
    where = ["c.Activo=1", "c.Saldo>0", "ISNULL(c.EsDemo,0)=0"]
    params = []

    ref_conditions = []
    if cxp_sync_id is not None:
        ref_conditions.append("c.CxpSyncID=%s")
        params.append(int(cxp_sync_id))
    if cxp_sync_ids:
        ids = [int(v) for v in cxp_sync_ids if v is not None]
        if ids:
            placeholders = ",".join(["%s"] * len(ids))
            ref_conditions.append(f"c.CxpSyncID IN ({placeholders})")
            params.extend(ids)
    if hash_origen:
        ref_conditions.append("c.HashOrigen=%s")
        params.append(str(hash_origen))
    if hash_origenes:
        hashes = [str(v) for v in hash_origenes if v]
        if hashes:
            placeholders = ",".join(["%s"] * len(hashes))
            ref_conditions.append(f"c.HashOrigen IN ({placeholders})")
            params.extend(hashes)
    if ref_conditions:
        where.append("(" + " OR ".join(ref_conditions) + ")")

    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in ("todas", "all", ""):
        where.append("CONVERT(varchar(36), u.id) = %s")
        params.append(str(unidad_negocio_pk))
    elif unidades_permitidas is not None:
        allowed = [str(u) for u in unidades_permitidas if u]
        if allowed:
            placeholders = ",".join(["%s"] * len(allowed))
            where.append(f"CONVERT(varchar(36), u.id) IN ({placeholders})")
            params.extend(allowed)
        else:
            where.append("1=0")
    if tipo:
        where.append("c.TipoProveedor=%s")
        params.append(tipo)
    if proveedor_id:
        where.append("c.ProveedorID=%s")
        params.append(str(proveedor_id))
    fecha_corte_validada = _validar_fecha_corte(fecha_corte)
    if fecha_corte_validada:
        where.append("c.FechaEntrada <= %s")
        params.append(fecha_corte_validada)
    if solo_vencidas:
        where.append("c.DiasVencido>0")

    return where, params


def _cxp_rows_canonico(
    unidad_negocio_pk=None,
    tipo=None,
    solo_vencidas=False,
    proveedor_id=None,
    fecha_corte=None,
    unidades_permitidas=None,
    cxp_sync_id=None,
    cxp_sync_ids=None,
    hash_origen=None,
    hash_origenes=None,
    include_wide_columns: bool = True,
):
    where, params = _cxp_build_where(
        unidad_negocio_pk=unidad_negocio_pk,
        tipo=tipo,
        solo_vencidas=solo_vencidas,
        proveedor_id=proveedor_id,
        fecha_corte=fecha_corte,
        unidades_permitidas=unidades_permitidas,
        cxp_sync_id=cxp_sync_id,
        cxp_sync_ids=cxp_sync_ids,
        hash_origen=hash_origen,
        hash_origenes=hash_origenes,
    )

    sync_cols = _CXP_SYNC_COLS_FULL if include_wide_columns else _CXP_SYNC_COLS_COMPACT
    emp_select = (
        ", emp.EmpresaID AS EmpresaIDCanonica, emp.CodigoEmpresa AS EmpresaCodigoCanonico, "
        "emp.NombreEmpresa AS EmpresaNombreCanonico "
        if include_wide_columns
        else " "
    )
    emp_join = (
        "LEFT JOIN dbo.Sistema_Empresas emp "
        "  ON UPPER(LTRIM(RTRIM(emp.CodigoEmpresa))) = UPPER(LTRIM(RTRIM(u.codigo))) "
        " AND ISNULL(emp.Activo, 1) = 1 "
        if include_wide_columns
        else ""
    )
    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
    ):
        decision_select, decision_join = _cxp_decision_projection()
        fiscal_select, fiscal_join = _cxp_fiscal_projection()
        sql = (
            f"SELECT {sync_cols}, CONVERT(varchar(36), u.id) AS UnidadNegocioIDCanonica, "
            "u.codigo AS UnidadNegocioCodigoCanonico, u.nombre AS UnidadNegocioNombreCanonico"
            f"{emp_select}{decision_select} {fiscal_select} "
            "FROM dbo.Finanzas_CxP_Sync c "
            "INNER JOIN dbo.Unidades_Negocio u "
            "  ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo))) "
            " AND ISNULL(u.activo, 1) = 1 "
            f"{emp_join}{decision_join} {fiscal_join} "
            "WHERE " + " AND ".join(where) + " ORDER BY c.Saldo DESC, c.CxpSyncID ASC"
        )
        return _q(sql, tuple(params))


_DEFAULT_CXP_ROWS_CANONICO = _cxp_rows_canonico


def _cxp_row_for_ref(factura_id: str, unidades_permitidas=None):
    kind, value, decoded = _parse_cxp_factura_ref(factura_id)
    rows = _cxp_rows_canonico(
        unidades_permitidas=unidades_permitidas,
        cxp_sync_id=value if kind == "sync_id" else None,
        hash_origen=value if kind == "hash" else None,
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail="Factura CxP no encontrada en la fuente canonica o fuera de alcance RBAC.",
        )
    return rows[0], decoded


def _cxp_rows_for_refs(facturas_ids: List[str], unidades_permitidas=None):
    parsed = [_parse_cxp_factura_ref(fid) for fid in facturas_ids]
    sync_ids = sorted({value for kind, value, _ in parsed if kind == "sync_id"})
    hashes = sorted({value for kind, value, _ in parsed if kind == "hash"})
    rows = _cxp_rows_canonico(
        unidades_permitidas=unidades_permitidas,
        cxp_sync_ids=sync_ids,
        hash_origenes=hashes,
    )
    found_sync_ids = {int(row.get("CxpSyncID")) for row in rows if row.get("CxpSyncID") is not None}
    found_hashes = {str(row.get("HashOrigen") or "").lower() for row in rows if row.get("HashOrigen")}
    missing = [
        decoded
        for kind, value, decoded in parsed
        if (kind == "sync_id" and value not in found_sync_ids)
        or (kind == "hash" and value not in found_hashes)
    ]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=(
                "Una o mas facturas CxP no existen en la fuente canonica "
                f"o quedan fuera del alcance RBAC: {missing[:5]}"
            ),
        )
    return rows


def _get_cxp_usuario_id(current_user: Dict[str, Any]) -> Optional[int]:
    value = (
        current_user.get("_sql_usuario_id")
        or current_user.get("UsuarioID")
        or current_user.get("usuario_id")
    )
    if isinstance(value, bool):
        return None
    try:
        usuario_id = int(value)
    except (TypeError, ValueError):
        return None
    return usuario_id if usuario_id > 0 else None


def _normalizar_importe_decision(row: Dict[str, Any], data: "ActualizarDecisionPago") -> Decimal:
    try:
        saldo = Decimal(str(row.get("Saldo") or "0"))
    except InvalidOperation as exc:
        raise HTTPException(status_code=409, detail="Saldo canonico invalido para la factura CxP.") from exc

    if saldo <= 0:
        raise HTTPException(status_code=409, detail="La factura CxP no tiene saldo pendiente.")

    if not data.decision_pago:
        return Decimal("0.00")

    if data.importe_a_pagar is None:
        importe = saldo
    else:
        try:
            importe = Decimal(str(data.importe_a_pagar))
        except InvalidOperation as exc:
            raise HTTPException(status_code=400, detail="importe_a_pagar invalido.") from exc

    if importe <= 0:
        raise HTTPException(status_code=400, detail="importe_a_pagar debe ser mayor a cero.")
    if importe > saldo:
        raise HTTPException(status_code=400, detail="importe_a_pagar no puede exceder el saldo canonico.")

    return importe.quantize(Decimal("0.01"))


def _cxp_upsert_decision(row: Dict[str, Any], data: "ActualizarDecisionPago", current_user: Dict[str, Any]) -> Decimal:
    from modules.finanzas.payment_executor.producer import ProducerConflict, save_decision

    _cxp_require_queue_schema()
    importe = _normalizar_importe_decision(row, data)
    try:
        save_decision(
            hash_origen=str(row.get("HashOrigen") or "").strip().lower(),
            unidad=row.get("UnidadNegocioIDCanonica"),
            sync_id=int(row["CxpSyncID"]),
            expected_decision_id=row.get("DecisionPagoIDCanonica"),
            selected=data.decision_pago,
            amount=importe,
            actor_id=_get_cxp_usuario_id(current_user),
        )
    except ProducerConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return importe


def _cxp_decision_row_for_hash(hash_origen: str) -> Dict[str, Any]:
    rows = fetch_all_dict(
        """
        SELECT TOP 1
            DecisionPagoID,
            HashOrigen,
            CxpSyncID,
            CONVERT(varchar(36), UnidadNegocioID) AS UnidadNegocioID,
            DecisionPago,
            ImporteAPagar,
            UsuarioID,
            EstadoAutorizacion,
            Activo
        FROM dbo.Finanzas_CxP_DecisionesPago
        WHERE HashOrigen = %s
          AND Activo = 1
        ORDER BY DecisionPagoID DESC
        """,
        (hash_origen,),
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail="No existe decision canonica de pago para la CxP seleccionada.",
        )
    return rows[0]


CXP_AUTHORIZATION_TYPE_CODE = "AUT_TES_PAGOS"
CXP_AUTHORIZATION_ENTITY_NAME = "FINANZAS_CXP_DECISION_PAGO"


def _cxp_authorization_entity_id(
    decision: Dict[str, Any],
) -> str:
    decision_id = decision.get("DecisionPagoID")

    if decision_id is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "La decision de pago no tiene "
                "DecisionPagoID canonico."
            ),
        )

    return str(int(decision_id))


def _cxp_get_canonical_authorization(
    decision: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    entidad_id = _cxp_authorization_entity_id(decision)

    rows = fetch_all_dict(
        """
        SELECT TOP 2
            A.AutorizacionID,
            A.FolioAutorizacion,
            A.EstatusAutorizacion,
            A.ModoAutorizacion,
            A.NivelActual,
            A.NivelFinalRequerido,
            A.UsuarioSolicitanteID,
            A.Monto,
            A.FechaSolicitud,
            A.FechaResolucionFinal,
            A.UsuarioResolucionFinalID,
            A.EntidadNombre,
            A.EntidadID,
            A.FolioReferencia
        FROM dbo.Usuario_Autorizaciones AS A
        INNER JOIN dbo.Usuario_TiposAutorizacion AS TA
            ON TA.TipoAutorizacionID = A.TipoAutorizacionID
        WHERE TA.CodigoTipoAutorizacion = %s
          AND TA.Activo = 1
          AND A.EntidadNombre = %s
          AND A.EntidadID = %s
          AND A.Activo = 1
        ORDER BY A.AutorizacionID DESC;
        """,
        (
            CXP_AUTHORIZATION_TYPE_CODE,
            CXP_AUTHORIZATION_ENTITY_NAME,
            entidad_id,
        ),
    )

    if not rows:
        return None

    if len(rows) != 1:
        raise HTTPException(
            status_code=409,
            detail=(
                "Existe mas de una autorizacion activa "
                "para la decision de pago."
            ),
        )

    return rows[0]



def _cxp_authorization_visibility(
    decision: Dict[str, Any],
    current_user: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Resuelve visibilidad operativa de AUT_TES_PAGOS.

    FINANZAS_ADMINISTRAR no sustituye al autorizador asignado.
    La fuente de verdad es Usuario_AutorizacionesDetalle.
    """
    authorization = _cxp_get_canonical_authorization(decision)

    empty = {
        "autorizacion_id": None,
        "estado_autorizacion_canonica": None,
        "modo_autorizacion": None,
        "nivel_actual": None,
        "nivel_final_requerido": None,
        "usuario_autorizador_id": None,
        "nivel_autorizacion": None,
        "resultado_detalle": None,
        "es_autorizador_actual": False,
        "es_solicitante_actual": False,
        "bloqueo_segregacion_funciones": False,
        "autorizacion_desactualizada_monto": False,
        "puede_resolver_autorizacion": False,
    }

    if not authorization:
        return empty

    usuario_id = (
        _get_cxp_usuario_id(current_user)
        if current_user
        else None
    )

    autorizacion_id = authorization.get("AutorizacionID")

    if autorizacion_id is None:
        return {
            **empty,
            "estado_autorizacion_canonica":
                authorization.get("EstatusAutorizacion"),
            "modo_autorizacion":
                authorization.get("ModoAutorizacion"),
            "nivel_actual":
                authorization.get("NivelActual"),
            "nivel_final_requerido":
                authorization.get("NivelFinalRequerido"),
        }

    rows = fetch_all_dict(
        """
        SELECT
            D.UsuarioAutorizadorID,
            D.NivelAutorizacion,
            D.Resultado,
            D.Activo
        FROM dbo.Usuario_AutorizacionesDetalle AS D
        WHERE D.AutorizacionID = %s
          AND D.Activo = 1
        ORDER BY
            D.NivelAutorizacion ASC,
            D.AutorizacionDetalleID ASC;
        """,
        (int(autorizacion_id),),
    )

    user_row = None

    if usuario_id is not None:
        for detail in rows:
            if int(detail.get("UsuarioAutorizadorID") or 0) == int(usuario_id):
                user_row = detail
                break

    estado = str(
        authorization.get("EstatusAutorizacion") or ""
    ).upper()

    resultado = (
        str(user_row.get("Resultado") or "").upper()
        if user_row
        else None
    )

    solicitante_raw = authorization.get("UsuarioSolicitanteID")
    if solicitante_raw is None:
        solicitante_raw = decision.get("UsuarioID")
    try:
        solicitante_id = int(solicitante_raw) if solicitante_raw is not None else None
    except (TypeError, ValueError):
        solicitante_id = None

    es_solicitante = bool(
        usuario_id is not None
        and solicitante_id is not None
        and int(usuario_id) == int(solicitante_id)
    )
    bloqueo_sod = bool(user_row and es_solicitante)
    monto_desactualizado = bool(
        decision.get("ImporteAPagar") is not None
        and not _cxp_amount_matches_authorization(decision, authorization)
    )

    puede_resolver = bool(
        user_row
        and not es_solicitante
        and not monto_desactualizado
        and resultado == "PENDIENTE"
        and estado in ("PENDIENTE", "EN_PROCESO")
    )

    return {
        "autorizacion_id": autorizacion_id,
        "estado_autorizacion_canonica":
            authorization.get("EstatusAutorizacion"),
        "modo_autorizacion":
            authorization.get("ModoAutorizacion"),
        "nivel_actual":
            authorization.get("NivelActual"),
        "nivel_final_requerido":
            authorization.get("NivelFinalRequerido"),
        "usuario_autorizador_id": (
            user_row.get("UsuarioAutorizadorID")
            if user_row
            else None
        ),
        "nivel_autorizacion": (
            user_row.get("NivelAutorizacion")
            if user_row
            else None
        ),
        "resultado_detalle": resultado,
        "es_autorizador_actual": bool(user_row),
        "es_solicitante_actual": es_solicitante,
        "bloqueo_segregacion_funciones": bloqueo_sod,
        "autorizacion_desactualizada_monto": monto_desactualizado,
        "puede_resolver_autorizacion": puede_resolver,
    }


def _cxp_amount_matches_authorization(
    decision: Dict[str, Any],
    authorization: Dict[str, Any],
) -> bool:
    auth_monto = authorization.get("Monto")
    if auth_monto is None:
        return False
    try:
        expected = Decimal(str(decision.get("ImporteAPagar") or "0")).quantize(Decimal("0.01"))
        authorized = Decimal(str(auth_monto)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return False
    return expected > Decimal("0.00") and expected == authorized


def _cxp_invalidate_canonical_authorization(
    decision: Dict[str, Any],
    motivo: str = "Invalidada por cambio material o cancelacion de decision CxP",
) -> int:
    """Invalida autorizaciones activas previas para impedir que cubran cambios materiales."""
    entidad_id = _cxp_authorization_entity_id(decision)
    existing = _cxp_get_canonical_authorization(decision)
    if not existing:
        return 0
    autorizacion_id = int(existing["AutorizacionID"])
    _execute_cxp_write(
        """
        UPDATE dbo.Usuario_AutorizacionesDetalle
        SET Activo = 0,
            FechaModificacion = SYSUTCDATETIME()
        WHERE AutorizacionID = %s
          AND Activo = 1;
        """,
        (autorizacion_id,),
    )
    return _execute_cxp_write(
        """
        UPDATE dbo.Usuario_Autorizaciones
        SET EstatusAutorizacion = 'CANCELADA',
            Activo = 0,
            FechaModificacion = SYSUTCDATETIME()
        WHERE AutorizacionID = %s
          AND EntidadNombre = %s
          AND EntidadID = %s
          AND Activo = 1;
        """,
        (autorizacion_id, CXP_AUTHORIZATION_ENTITY_NAME, entidad_id),
    )


def _cxp_create_canonical_authorization(
    row: Dict[str, Any],
    decision: Dict[str, Any],
    current_user: Dict[str, Any],
) -> Dict[str, Any]:
    existing = _cxp_get_canonical_authorization(decision)

    if existing:
        existing_status = str(existing.get("EstatusAutorizacion") or "").strip().upper()
        if existing_status in ("PENDIENTE", "EN_PROCESO") and _cxp_amount_matches_authorization(decision, existing):
            return existing
        _cxp_invalidate_canonical_authorization(
            decision,
            motivo="Invalidada por modificacion material de decision CxP",
        )

    usuario_id = _get_cxp_usuario_id(current_user)

    unidad_id = str(
        row.get("UnidadNegocioIDCanonica") or ""
    ).strip()

    if not unidad_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "La factura no tiene UnidadNegocioID "
                "canonica resoluble."
            ),
        )

    try:
        importe = Decimal(
            str(decision.get("ImporteAPagar") or "0")
        )
    except InvalidOperation as exc:
        raise HTTPException(
            status_code=409,
            detail="Importe canonico de pago invalido.",
        ) from exc

    if importe <= 0:
        raise HTTPException(
            status_code=409,
            detail=(
                "La decision de pago no tiene importe "
                "mayor a cero."
            ),
        )

    decision_id = _cxp_authorization_entity_id(decision)

    folio_referencia = str(
        row.get("FolioFactura")
        or row.get("FolioEntrada")
        or decision_id
    ).strip()[:50]

    folio_autorizacion = (
        f"CXP-{decision_id}-{uuid4().hex[:8].upper()}"
    )[:30]

    justificacion = (
        "Autorizacion mancomunada de pago CxP "
        f"DecisionPagoID={decision_id}"
    )

    _execute_cxp_write(
        """
        DECLARE @AutorizacionID BIGINT;
        DECLARE @UnidadNegocioID UNIQUEIDENTIFIER;

        SET @UnidadNegocioID = CONVERT(
            UNIQUEIDENTIFIER,
            %s
        );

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
            folio_autorizacion,
            CXP_AUTHORIZATION_TYPE_CODE,
            CXP_AUTHORIZATION_ENTITY_NAME,
            decision_id,
            folio_referencia,
            usuario_id,
            str(importe),
            justificacion,
        ),
    )

    created = _cxp_get_canonical_authorization(decision)

    if not created:
        raise HTTPException(
            status_code=500,
            detail=(
                "La autorizacion fue creada pero no "
                "pudo resolverse posteriormente."
            ),
        )

    return created


def _cxp_resolve_canonical_authorization(
    decision: Dict[str, Any],
    autorizar: bool,
    comentario: Optional[str],
    current_user: Dict[str, Any],
) -> Dict[str, Any]:
    auth = _cxp_get_canonical_authorization(decision)

    if not auth:
        raise HTTPException(
            status_code=409,
            detail=(
                "La decision de pago no tiene una "
                "autorizacion canonica activa."
            ),
        )

    usuario_id = _get_cxp_usuario_id(current_user)
    solicitante_raw = auth.get("UsuarioSolicitanteID")
    if solicitante_raw is None:
        solicitante_raw = decision.get("UsuarioID")
    try:
        solicitante_id = int(solicitante_raw) if solicitante_raw is not None else None
    except (TypeError, ValueError):
        solicitante_id = None

    if usuario_id is not None and solicitante_id is not None and int(usuario_id) == int(solicitante_id):
        raise HTTPException(
            status_code=403,
            detail=(
                "Segregacion de funciones: el solicitante no puede "
                "autoautorizar ni resolver su propia decision de pago."
            ),
        )

    if not _cxp_amount_matches_authorization(decision, auth):
        raise HTTPException(
            status_code=409,
            detail=(
                "El importe de la decision cambio respecto a la autorizacion "
                "canonica activa; requiere nueva autorizacion."
            ),
        )

    resultado = (
        "AUTORIZADA"
        if autorizar
        else "RECHAZADA"
    )

    comentario_normalizado = (
        (comentario or "").strip()[:2000]
        or None
    )

    _execute_cxp_write(
        """
        EXEC dbo.sp_Usuario_ResolverAutorizacion
            @AutorizacionID = %s,
            @UsuarioAutorizadorID = %s,
            @Resultado = %s,
            @Comentarios = %s;
        """,
        (
            int(auth["AutorizacionID"]),
            usuario_id,
            resultado,
            comentario_normalizado,
        ),
    )

    refreshed = _cxp_get_canonical_authorization(decision)

    if not refreshed:
        raise HTTPException(
            status_code=500,
            detail=(
                "No fue posible recuperar la autorizacion "
                "despues de resolverla."
            ),
        )

    return refreshed


def _cxp_project_authorization_state(
    decision: Dict[str, Any],
    authorization: Dict[str, Any],
) -> str:
    auth_state = str(
        authorization.get("EstatusAutorizacion") or ""
    ).strip().upper()

    mapping = {
        "PENDIENTE": "PENDIENTE_AUTORIZACION",
        "EN_PROCESO": "PENDIENTE_AUTORIZACION",
        "AUTORIZADA": "AUTORIZADO",
        "RECHAZADA": "RECHAZADO",
    }

    projected = mapping.get(auth_state)

    if not projected:
        raise HTTPException(
            status_code=409,
            detail=(
                "Estado canonico de autorizacion no "
                f"proyectable: {auth_state!r}."
            ),
        )

    _execute_cxp_write(
        """
        UPDATE dbo.Finanzas_CxP_DecisionesPago
        SET
            EstadoAutorizacion = %s,
            FechaModificacion = SYSUTCDATETIME()
        WHERE DecisionPagoID = %s
          AND Activo = 1;
        """,
        (
            projected,
            int(decision["DecisionPagoID"]),
        ),
    )

    return projected


# LEGACY_DEPRECATED_CXP_AUTHORIZATION:
# Conservado temporalmente para rollback controlado.
def _cxp_update_autorizacion(
    decision: Dict[str, Any],
    autorizar: bool,
    comentario: Optional[str],
    current_user: Dict[str, Any],
) -> None:
    if not bool(decision.get("DecisionPago")):
        raise HTTPException(
            status_code=409,
            detail="La CxP no esta marcada para pago; no puede autorizarse.",
        )
    try:
        importe = Decimal(str(decision.get("ImporteAPagar") or "0"))
    except InvalidOperation as exc:
        raise HTTPException(status_code=409, detail="Importe canonico de pago invalido.") from exc
    if autorizar and importe <= 0:
        raise HTTPException(
            status_code=409,
            detail="La CxP no tiene importe a pagar mayor a cero.",
        )

    usuario_id = _get_cxp_usuario_id(current_user)
    comentario_normalizado = (comentario or "").strip()[:500] or None
    if autorizar:
        execute_sql(
            """
            UPDATE dbo.Finanzas_CxP_DecisionesPago
            SET
                EstadoAutorizacion = 'AUTORIZADO',
                AutorizadoPorUsuarioID = %s,
                FechaAutorizacion = SYSUTCDATETIME(),
                RechazadoPorUsuarioID = NULL,
                FechaRechazo = NULL,
                ComentarioAutorizacion = %s,
                FechaModificacion = SYSUTCDATETIME()
            WHERE DecisionPagoID = %s
              AND Activo = 1;
            """,
            (usuario_id, comentario_normalizado, int(decision["DecisionPagoID"])),
        )
        return

    execute_sql(
        """
        UPDATE dbo.Finanzas_CxP_DecisionesPago
        SET
            EstadoAutorizacion = 'RECHAZADO',
            AutorizadoPorUsuarioID = NULL,
            FechaAutorizacion = NULL,
            RechazadoPorUsuarioID = %s,
            FechaRechazo = SYSUTCDATETIME(),
            ComentarioAutorizacion = %s,
            FechaModificacion = SYSUTCDATETIME()
        WHERE DecisionPagoID = %s
          AND Activo = 1;
        """,
        (usuario_id, comentario_normalizado, int(decision["DecisionPagoID"])),
    )


def _cxp_enqueue_pago_origen(
    decision: Dict[str, Any],
    current_user: Dict[str, Any],
    fecha_programada: Optional[Any] = None,
) -> None:
    from modules.finanzas.payment_executor.producer import ProducerConflict, enqueue_decision

    _cxp_require_queue_schema()
    try:
        if fecha_programada is not None:
            enqueue_decision(
                decision=decision,
                actor_id=_get_cxp_usuario_id(current_user),
                fecha_programada=fecha_programada,
            )
        else:
            enqueue_decision(decision=decision, actor_id=_get_cxp_usuario_id(current_user))
    except ProducerConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


_EMPTY_AUTH_VISIBILITY = {
    "autorizacion_id": None,
    "estado_autorizacion_canonica": None,
    "modo_autorizacion": None,
    "nivel_actual": None,
    "nivel_final_requerido": None,
    "usuario_autorizador_id": None,
    "nivel_autorizacion": None,
    "resultado_detalle": None,
    "es_autorizador_actual": False,
    "es_solicitante_actual": False,
    "bloqueo_segregacion_funciones": False,
    "autorizacion_desactualizada_monto": False,
    "puede_resolver_autorizacion": False,
}


def _cxp_batch_authorization_visibility(
    rows: List[Dict[str, Any]],
    current_user: Optional[Dict[str, Any]],
) -> Dict[int, Dict[str, Any]]:
    """Batch-resolves AUT_TES_PAGOS visibility to prevent N+1 queries on selected facturas."""
    decisions_by_id: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        if bool(r.get("DecisionPagoCanonica")) and r.get("DecisionPagoIDCanonica"):
            did = int(r["DecisionPagoIDCanonica"])
            decisions_by_id[did] = {
                "DecisionPagoID": did,
                "ImporteAPagar": r.get("ImporteAPagarCanonico"),
            }
    if not decisions_by_id:
        return {}
    if fetch_all_dict is not _DEFAULT_FETCH_ALL_DICT:
        return {
            did: _cxp_authorization_visibility(dec, current_user)
            for did, dec in decisions_by_id.items()
        }

    entidad_ids = [str(did) for did in sorted(decisions_by_id)]
    ph = ",".join(["%s"] * len(entidad_ids))
    auth_rows = _q(
        f"""
        SELECT
            A.AutorizacionID,
            A.FolioAutorizacion,
            A.EstatusAutorizacion,
            A.ModoAutorizacion,
            A.NivelActual,
            A.NivelFinalRequerido,
            A.UsuarioSolicitanteID,
            A.Monto,
            A.EntidadID
        FROM dbo.Usuario_Autorizaciones AS A
        INNER JOIN dbo.Usuario_TiposAutorizacion AS TA
            ON TA.TipoAutorizacionID = A.TipoAutorizacionID
        WHERE TA.CodigoTipoAutorizacion = %s
          AND TA.Activo = 1
          AND A.EntidadNombre = %s
          AND A.EntidadID IN ({ph})
          AND A.Activo = 1
        ORDER BY A.AutorizacionID DESC;
        """,
        (CXP_AUTHORIZATION_TYPE_CODE, CXP_AUTHORIZATION_ENTITY_NAME, *entidad_ids),
    )
    auth_by_entity: Dict[str, List[Dict[str, Any]]] = {}
    for a in auth_rows:
        auth_by_entity.setdefault(str(a.get("EntidadID") or ""), []).append(a)

    valid_auth_ids: List[int] = []
    single_auth: Dict[int, Optional[Dict[str, Any]]] = {}
    for did in decisions_by_id:
        matched = auth_by_entity.get(str(did), [])
        if len(matched) > 1:
            raise HTTPException(
                status_code=409,
                detail="Existe mas de una autorizacion activa para la decision de pago.",
            )
        auth_obj = matched[0] if matched else None
        single_auth[did] = auth_obj
        if auth_obj and auth_obj.get("AutorizacionID") is not None:
            valid_auth_ids.append(int(auth_obj["AutorizacionID"]))

    details_by_auth: Dict[int, List[Dict[str, Any]]] = {}
    if valid_auth_ids:
        dph = ",".join(["%s"] * len(valid_auth_ids))
        det_rows = _q(
            f"""
            SELECT
                D.AutorizacionID,
                D.UsuarioAutorizadorID,
                D.NivelAutorizacion,
                D.Resultado,
                D.Activo
            FROM dbo.Usuario_AutorizacionesDetalle AS D
            WHERE D.AutorizacionID IN ({dph})
              AND D.Activo = 1
            ORDER BY D.NivelAutorizacion ASC, D.AutorizacionDetalleID ASC;
            """,
            tuple(valid_auth_ids),
        )
        for d in det_rows:
            details_by_auth.setdefault(int(d["AutorizacionID"]), []).append(d)

    usuario_id = _get_cxp_usuario_id(current_user) if current_user else None
    result_map: Dict[int, Dict[str, Any]] = {}
    for did, dec in decisions_by_id.items():
        authorization = single_auth.get(did)
        if not authorization:
            result_map[did] = dict(_EMPTY_AUTH_VISIBILITY)
            continue
        aid = authorization.get("AutorizacionID")
        if aid is None:
            result_map[did] = {
                **_EMPTY_AUTH_VISIBILITY,
                "estado_autorizacion_canonica": authorization.get("EstatusAutorizacion"),
                "modo_autorizacion": authorization.get("ModoAutorizacion"),
                "nivel_actual": authorization.get("NivelActual"),
                "nivel_final_requerido": authorization.get("NivelFinalRequerido"),
            }
            continue
        user_row = None
        if usuario_id is not None:
            for detail in details_by_auth.get(int(aid), []):
                if int(detail.get("UsuarioAutorizadorID") or 0) == int(usuario_id):
                    user_row = detail
                    break
        estado = str(authorization.get("EstatusAutorizacion") or "").upper()
        resultado = str(user_row.get("Resultado") or "").upper() if user_row else None
        solicitante_raw = authorization.get("UsuarioSolicitanteID")
        if solicitante_raw is None:
            solicitante_raw = dec.get("UsuarioID")
        try:
            solicitante_id = int(solicitante_raw) if solicitante_raw is not None else None
        except (TypeError, ValueError):
            solicitante_id = None
        es_solicitante = bool(
            usuario_id is not None and solicitante_id is not None and int(usuario_id) == int(solicitante_id)
        )
        bloqueo_sod = bool(user_row and es_solicitante)
        monto_desactualizado = bool(
            dec.get("ImporteAPagar") is not None
            and not _cxp_amount_matches_authorization(dec, authorization)
        )
        puede_resolver = bool(
            user_row
            and not es_solicitante
            and not monto_desactualizado
            and resultado == "PENDIENTE"
            and estado in ("PENDIENTE", "EN_PROCESO")
        )
        result_map[did] = {
            "autorizacion_id": aid,
            "estado_autorizacion_canonica": authorization.get("EstatusAutorizacion"),
            "modo_autorizacion": authorization.get("ModoAutorizacion"),
            "nivel_actual": authorization.get("NivelActual"),
            "nivel_final_requerido": authorization.get("NivelFinalRequerido"),
            "usuario_autorizador_id": user_row.get("UsuarioAutorizadorID") if user_row else None,
            "nivel_autorizacion": user_row.get("NivelAutorizacion") if user_row else None,
            "resultado_detalle": resultado,
            "es_autorizador_actual": bool(user_row),
            "es_solicitante_actual": es_solicitante,
            "bloqueo_segregacion_funciones": bloqueo_sod,
            "autorizacion_desactualizada_monto": monto_desactualizado,
            "puede_resolver_autorizacion": puede_resolver,
        }
    return result_map


def _cxp_factura_dict(r, current_user=None, auth_visibility_map=None):
    dias = int(r.get('DiasVencido') or 0)
    saldo = float(r.get('Saldo') or 0)
    monto_original = float(r.get('MontoOriginal') or 0)
    monto_pagado = float(r.get('MontoPagado') or 0)
    fe, fv = r.get('FechaEntrada'), r.get('FechaVencimiento')
    fecha_sync = r.get('FechaSync')
    decision = bool(r.get('DecisionPagoCanonica'))
    importe_decision = float(r.get('ImporteAPagarCanonico') or 0) if decision else 0.0
    hash_origen = str(r.get('HashOrigen') or '').strip()
    fecha_decision = r.get('FechaDecisionPago')
    estado_autorizacion = r.get('EstadoAutorizacionPago')
    if decision and not estado_autorizacion:
        estado_autorizacion = 'PENDIENTE_AUTORIZACION'
    cfdi_uuid = str(r.get('CFDIUUIDCanonico') or '').strip() or None
    estatus_fiscal_raw = str(r.get('EstatusFiscalCanonico') or '').strip()
    estado_fiscal = estatus_fiscal_raw or ('CFDI_VINCULADO' if cfdi_uuid else 'SIN_CFDI_VINCULADO')
    estado_financiero = 'VENCIDA' if dias > 0 else 'VIGENTE'
    moneda = str(r.get('Moneda') or 'MXN').strip().upper() or 'MXN'
    if decision and r.get("DecisionPagoIDCanonica"):
        did = int(r["DecisionPagoIDCanonica"])
        if auth_visibility_map is not None and did in auth_visibility_map:
            auth_vis = auth_visibility_map[did]
        else:
            auth_vis = _cxp_authorization_visibility(
                {"DecisionPagoID": did, "ImporteAPagar": r.get("ImporteAPagarCanonico")},
                current_user,
            )
    else:
        auth_vis = _EMPTY_AUTH_VISIBILITY
    return {
        "factura_id": f"CXP_{hash_origen or r.get('CxpSyncID')}",
        "factura_sync_id": r.get('CxpSyncID'),
        "proveedor_id": r.get('ProveedorID'),
        "proveedor_nombre": r.get('ProveedorNombre') or 'N/A',
        "proveedor_rfc": r.get('ProveedorRFC') or '',
        "tipo_proveedor": r.get('TipoProveedor') or 'X',
        "tipo_proveedor_nombre": r.get('TipoProveedorNombre') or 'OTROS',
        "empresa_id": r.get('EmpresaIDCanonica'),
        "empresa_codigo": r.get('EmpresaCodigoCanonico') or r.get('UnidadNegocioCodigoCanonico') or r.get('UnidadNegocio'),
        "empresa_nombre": r.get('EmpresaNombreCanonico') or r.get('UnidadNegocioNombreCanonico') or r.get('UnidadNegocioNombre'),
        "sucursal_id": r.get('UnidadNegocioCodigoCanonico') or r.get('UnidadNegocio'),
        "sucursal_nombre": r.get('UnidadNegocioNombreCanonico') or r.get('UnidadNegocioNombre'),
        "unidad_negocio_pk": r.get('UnidadNegocioIDCanonica'),
        "unidad_negocio_codigo": r.get('UnidadNegocioCodigoCanonico') or r.get('UnidadNegocio'),
        "folio_entrada": r.get('FolioEntrada') or '-',
        "folio_factura": r.get('FolioFactura') or '-',
        "fecha_entrada": str(fe)[:10] if fe else None,
        "fecha_vencimiento": str(fv)[:10] if fv else '-',
        "fecha_sync": str(fecha_sync)[:19] if fecha_sync else None,
        "referencia": r.get('Referencia') or '-',
        "dias_vencida": dias,
        "moneda": moneda,
        "importe_original": monto_original,
        "monto_pagado": monto_pagado,
        "tiene_pago_parcial": monto_pagado > 0 and saldo > 0,
        "saldo": saldo,
        "saldo_insoluto": saldo,
        "por_vencer": saldo if dias <= 0 else 0,
        "venc_1_30": saldo if 1 <= dias <= 30 else 0,
        "venc_31_60": saldo if 31 <= dias <= 60 else 0,
        "venc_61_90": saldo if 61 <= dias <= 90 else 0,
        "venc_91_plus": saldo if dias > 90 else 0,
        "estado_financiero": estado_financiero,
        "estado_fiscal": estado_fiscal,
        "documento_fiscal_id": r.get('DocumentoFiscalIDCanonico'),
        "cfdi_uuid": cfdi_uuid,
        "decision_pago": decision,
        "importe_a_pagar": importe_decision,
        "estado_autorizacion_pago": estado_autorizacion or 'SIN_DECISION',
        "requiere_autorizacion_pago": decision and estado_autorizacion != 'AUTORIZADO',
        "fecha_decision_pago": str(fecha_decision)[:19] if fecha_decision else None,
        "fuente": r.get('Fuente'),
        "autorizacion_id": auth_vis.get("autorizacion_id"),
        "estado_autorizacion_canonica": auth_vis.get("estado_autorizacion_canonica"),
        "modo_autorizacion": auth_vis.get("modo_autorizacion"),
        "nivel_actual": auth_vis.get("nivel_actual"),
        "nivel_final_requerido": auth_vis.get("nivel_final_requerido"),
        "usuario_autorizador_id": auth_vis.get("usuario_autorizador_id"),
        "nivel_autorizacion": auth_vis.get("nivel_autorizacion"),
        "resultado_detalle": auth_vis.get("resultado_detalle"),
        "es_autorizador_actual": bool(auth_vis.get("es_autorizador_actual", False)),
        "es_solicitante_actual": bool(auth_vis.get("es_solicitante_actual", False)),
        "bloqueo_segregacion_funciones": bool(auth_vis.get("bloqueo_segregacion_funciones", False)),
        "autorizacion_desactualizada_monto": bool(auth_vis.get("autorizacion_desactualizada_monto", False)),
        "puede_resolver_autorizacion": bool(auth_vis.get("puede_resolver_autorizacion", False)),
    }


def _build_proveedores_groups(facturas_slice, *, paginated: bool = False):
    nombres = {'A': 'ALIMENTOS', 'B': 'BEBIDAS', 'X': 'OTROS'}
    tipos = {}
    for f in facturas_slice:
        t = f['tipo_proveedor']
        if t not in tipos:
            group = {
                "proveedor_id": t,
                "proveedor_nombre": f"{t} - {nombres.get(t, 'OTROS')}",
                "proveedor_rfc": "",
                "cantidad_facturas": 0,
                "subtotal_importe": 0.0,
                "subtotal_pagado": 0.0,
                "subtotal_saldo": 0.0,
                "subtotal_a_pagar": 0.0,
                "cantidad_vencidas": 0,
                "facturas": [],
            }
            if paginated:
                group["alcance_subtotales"] = "PAGINA"
            tipos[t] = group
        g = tipos[t]
        g["facturas"].append(f)
        g["cantidad_facturas"] += 1
        g["subtotal_importe"] += f["importe_original"]
        g["subtotal_pagado"] += f["monto_pagado"]
        g["subtotal_saldo"] += f["saldo"]
        if f["decision_pago"]:
            g["subtotal_a_pagar"] += f["importe_a_pagar"]
        if f["dias_vencida"] > 0:
            g["cantidad_vencidas"] += 1
    for g in tipos.values():
        g["subtotal_importe"] = round(g["subtotal_importe"], 2)
        g["subtotal_pagado"] = round(g["subtotal_pagado"], 2)
        g["subtotal_saldo"] = round(g["subtotal_saldo"], 2)
        g["subtotal_a_pagar"] = round(g["subtotal_a_pagar"], 2)
    return [tipos[t] for t in ['A', 'B', 'X'] if t in tipos]


def _cxp_listar_sql_paginado(
    unidad_negocio_pk,
    tipo,
    solo_vencidas,
    solo_decision_pago,
    proveedor_id,
    fecha_corte,
    unidades_permitidas,
    current_user,
    p_num: int,
    p_size: int,
):
    where, params = _cxp_build_where(
        unidad_negocio_pk=unidad_negocio_pk,
        tipo=tipo,
        solo_vencidas=solo_vencidas,
        proveedor_id=proveedor_id,
        fecha_corte=fecha_corte,
        unidades_permitidas=unidades_permitidas,
    )
    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
    ):
        decision_ready = _cxp_decisiones_schema_ready()
        decision_select, decision_join = _cxp_decision_projection()
        fiscal_select, fiscal_join = _cxp_fiscal_projection()

        if solo_decision_pago:
            if decision_ready:
                where.append("ISNULL(d.DecisionPago, 0) = 1")
            else:
                where.append("1=0")

        where_sql = " AND ".join(where)
        base_from = (
            "FROM dbo.Finanzas_CxP_Sync c "
            "INNER JOIN dbo.Unidades_Negocio u "
            "  ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo))) "
            " AND ISNULL(u.activo, 1) = 1 "
            f"{decision_join} "
        )
        if decision_ready:
            dec_total_expr = (
                "ISNULL(SUM(CASE WHEN ISNULL(d.DecisionPago, 0) = 1 "
                "THEN CAST(ISNULL(d.ImporteAPagar, 0) AS DECIMAL(18,2)) ELSE 0 END), 0) AS total_a_pagar, "
                "ISNULL(SUM(CASE WHEN ISNULL(d.DecisionPago, 0) = 1 THEN 1 ELSE 0 END), 0) AS facturas_con_decision"
            )
        else:
            dec_total_expr = "CAST(0 AS DECIMAL(18,2)) AS total_a_pagar, 0 AS facturas_con_decision"

        agg_sql = (
            "SELECT "
            "COUNT_BIG(*) AS cantidad_facturas, "
            "ISNULL(SUM(CAST(c.Saldo AS DECIMAL(18,2))), 0) AS total_saldo, "
            "ISNULL(SUM(CAST(ISNULL(c.MontoOriginal, 0) AS DECIMAL(18,2))), 0) AS total_importe, "
            "ISNULL(SUM(CAST(ISNULL(c.MontoPagado, 0) AS DECIMAL(18,2))), 0) AS total_pagado, "
            "ISNULL(SUM(CASE WHEN ISNULL(c.DiasVencido, 0) > 0 THEN 1 ELSE 0 END), 0) AS cantidad_vencidas, "
            "ISNULL(SUM(CASE WHEN ISNULL(c.MontoPagado, 0) > 0 AND c.Saldo > 0 THEN 1 ELSE 0 END), 0) AS facturas_con_pago_parcial, "
            f"{dec_total_expr}, "
            "COUNT(DISTINCT NULLIF(LOWER(LTRIM(RTRIM(COALESCE("
            "NULLIF(LTRIM(RTRIM(CAST(c.ProveedorID AS NVARCHAR(200)))), N''), "
            "c.ProveedorNombre, N'')))), N'')) AS total_proveedores, "
            "MAX(c.FechaSync) AS ultima_sync "
            f"{base_from}WHERE {where_sql}"
        )
        agg_rows = _q(agg_sql, tuple(params))
        agg = agg_rows[0] if agg_rows else {}

        cat_sql = (
            "SELECT "
            "ISNULL(NULLIF(LTRIM(RTRIM(c.TipoProveedor)), ''), 'X') AS tipo_proveedor, "
            "COUNT_BIG(*) AS cantidad_facturas, "
            "ISNULL(SUM(CAST(c.Saldo AS DECIMAL(18,2))), 0) AS subtotal_saldo, "
            "ISNULL(SUM(CAST(ISNULL(c.MontoOriginal, 0) AS DECIMAL(18,2))), 0) AS subtotal_importe, "
            "ISNULL(SUM(CAST(ISNULL(c.MontoPagado, 0) AS DECIMAL(18,2))), 0) AS subtotal_pagado, "
            "ISNULL(SUM(CASE WHEN ISNULL(c.DiasVencido, 0) > 0 THEN 1 ELSE 0 END), 0) AS cantidad_vencidas, "
            f"{dec_total_expr} "
            f"{base_from}WHERE {where_sql} "
            "GROUP BY ISNULL(NULLIF(LTRIM(RTRIM(c.TipoProveedor)), ''), 'X')"
        )
        cat_rows = _q(cat_sql, tuple(params))

        cantidad_facturas = int(agg.get("cantidad_facturas") or 0)
        start = (p_num - 1) * p_size
        raw_rows: List[Dict[str, Any]] = []
        if cantidad_facturas > 0 and start < cantidad_facturas:
            emp_select = (
                ", emp.EmpresaID AS EmpresaIDCanonica, emp.CodigoEmpresa AS EmpresaCodigoCanonico, "
                "emp.NombreEmpresa AS EmpresaNombreCanonico "
            )
            emp_join = (
                "LEFT JOIN dbo.Sistema_Empresas emp "
                "  ON UPPER(LTRIM(RTRIM(emp.CodigoEmpresa))) = UPPER(LTRIM(RTRIM(u.codigo))) "
                " AND ISNULL(emp.Activo, 1) = 1 "
            )
            page_sql = (
                f"SELECT {_CXP_SYNC_COLS_FULL}, CONVERT(varchar(36), u.id) AS UnidadNegocioIDCanonica, "
                "u.codigo AS UnidadNegocioCodigoCanonico, u.nombre AS UnidadNegocioNombreCanonico"
                f"{emp_select}{decision_select} {fiscal_select} "
                "FROM dbo.Finanzas_CxP_Sync c "
                "INNER JOIN dbo.Unidades_Negocio u "
                "  ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo))) "
                " AND ISNULL(u.activo, 1) = 1 "
                f"{emp_join}{decision_join} {fiscal_join} "
                f"WHERE {where_sql} "
                "ORDER BY c.Saldo DESC, c.CxpSyncID ASC "
                "OFFSET %s ROWS FETCH NEXT %s ROWS ONLY"
            )
            raw_rows = _q(page_sql, tuple(params) + (start, p_size))
        auth_map = _cxp_batch_authorization_visibility(raw_rows, current_user)

    facturas_slice = [_cxp_factura_dict(r, current_user, auth_map) for r in raw_rows]
    provs = _build_proveedores_groups(facturas_slice, paginated=True)

    nombres = {'A': 'ALIMENTOS', 'B': 'BEBIDAS', 'X': 'OTROS'}
    cat_globals = {}
    cats_seen = set()
    for cr in cat_rows:
        t = str(cr.get("tipo_proveedor") or "X").strip() or "X"
        cats_seen.add(t)
        cat_globals[t] = {
            "categoria": f"{t} - {nombres.get(t, 'OTROS')}",
            "cantidad_facturas": int(cr.get("cantidad_facturas") or 0),
            "subtotal_importe": round(float(cr.get("subtotal_importe") or 0), 2),
            "subtotal_pagado": round(float(cr.get("subtotal_pagado") or 0), 2),
            "subtotal_saldo": round(float(cr.get("subtotal_saldo") or 0), 2),
            "subtotal_a_pagar": round(float(cr.get("total_a_pagar") or 0), 2),
            "cantidad_vencidas": int(cr.get("cantidad_vencidas") or 0),
        }

    ultima_sync_raw = agg.get("ultima_sync")
    ultima_sync = str(ultima_sync_raw)[:19] if ultima_sync_raw else None
    total_a_pagar = round(float(agg.get("total_a_pagar") or 0), 2)
    totales = {
        "total_saldo": round(float(agg.get("total_saldo") or 0), 2),
        "total_importe": round(float(agg.get("total_importe") or 0), 2),
        "total_pagado": round(float(agg.get("total_pagado") or 0), 2),
        "total_a_pagar": total_a_pagar,
        "total_decision_pago": total_a_pagar,
        "total_proveedores": int(agg.get("total_proveedores") or 0),
        "total_categorias": len([c for c in ['A', 'B', 'X'] if c in cats_seen]),
        "total_facturas": cantidad_facturas,
        "cantidad_facturas": cantidad_facturas,
        "cantidad_vencidas": int(agg.get("cantidad_vencidas") or 0),
        "facturas_con_pago_parcial": int(agg.get("facturas_con_pago_parcial") or 0),
        "facturas_con_decision": int(agg.get("facturas_con_decision") or 0),
        "ultima_sincronizacion": ultima_sync,
    }
    total_pages = max(1, (cantidad_facturas + p_size - 1) // p_size) if cantidad_facturas else 1
    paginacion = {
        "page": p_num,
        "page_size": p_size,
        "total_facturas": cantidad_facturas,
        "total_pages": total_pages,
        "returned_facturas": len(facturas_slice),
        "has_next": (start + p_size) < cantidad_facturas,
        "orden": "Saldo DESC, CxpSyncID ASC",
        "totales_alcance": "GLOBAL",
        "proveedores_subtotales_alcance": "PAGINA",
        "subtotales_globales_por_categoria": cat_globals,
    }
    return {
        "fuente": "CANONICO_EDARSAHUB",
        "proveedores": provs,
        "ultima_sincronizacion": ultima_sync,
        "total_facturas": cantidad_facturas,
        "totales": totales,
        "paginacion": paginacion,
    }


def _cxp_listar_canonico(
    unidad_negocio_pk,
    tipo,
    solo_vencidas,
    solo_decision_pago=False,
    proveedor_id=None,
    fecha_corte=None,
    unidades_permitidas=None,
    current_user=None,
    page: Optional[int] = None,
    page_size: Optional[int] = None,
):
    is_paginated = isinstance(page, int) or isinstance(page_size, int)
    if (
        is_paginated
        and _cxp_rows_canonico is _DEFAULT_CXP_ROWS_CANONICO
        and fetch_all_dict is _DEFAULT_FETCH_ALL_DICT
    ):
        p_num = max(1, int(page or 1))
        p_size = max(1, min(int(page_size or 200), 500))
        return _cxp_listar_sql_paginado(
            unidad_negocio_pk,
            tipo,
            solo_vencidas,
            solo_decision_pago,
            proveedor_id,
            fecha_corte,
            unidades_permitidas,
            current_user,
            p_num,
            p_size,
        )

    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
        enabled=(_cxp_rows_canonico is _DEFAULT_CXP_ROWS_CANONICO),
    ):
        raw_rows = _cxp_rows_canonico(
            unidad_negocio_pk,
            tipo,
            solo_vencidas,
            proveedor_id,
            fecha_corte,
            unidades_permitidas,
        )
        auth_map = _cxp_batch_authorization_visibility(raw_rows, current_user)
    facturas = [_cxp_factura_dict(r, current_user, auth_map) for r in raw_rows]
    if solo_decision_pago:
        facturas = [f for f in facturas if f["decision_pago"]]
    nombres = {'A': 'ALIMENTOS', 'B': 'BEBIDAS', 'X': 'OTROS'}
    unique_proveedores = set()
    ultima_sync = None
    tot_saldo = 0.0
    tot_importe = 0.0
    tot_pagado = 0.0
    tot_a_pagar = 0.0
    tot_vencidas = 0
    tot_parcial = 0
    tot_decision = 0
    cats_seen = set()
    cat_globals = {}
    for f in facturas:
        t = f['tipo_proveedor']
        cats_seen.add(t)
        tot_importe += f["importe_original"]
        tot_pagado += f["monto_pagado"]
        tot_saldo += f["saldo"]
        if t not in cat_globals:
            cat_globals[t] = {
                "categoria": f"{t} - {nombres.get(t, 'OTROS')}",
                "cantidad_facturas": 0,
                "subtotal_importe": 0.0,
                "subtotal_pagado": 0.0,
                "subtotal_saldo": 0.0,
                "subtotal_a_pagar": 0.0,
                "cantidad_vencidas": 0,
            }
        cg = cat_globals[t]
        cg["cantidad_facturas"] += 1
        cg["subtotal_importe"] += f["importe_original"]
        cg["subtotal_pagado"] += f["monto_pagado"]
        cg["subtotal_saldo"] += f["saldo"]
        if f["decision_pago"]:
            tot_a_pagar += f["importe_a_pagar"]
            tot_decision += 1
            cg["subtotal_a_pagar"] += f["importe_a_pagar"]
        if f["dias_vencida"] > 0:
            tot_vencidas += 1
            cg["cantidad_vencidas"] += 1
        if f["tiene_pago_parcial"]:
            tot_parcial += 1
        prov_key = str(f.get("proveedor_id") or f.get("proveedor_nombre") or "").strip().lower()
        if prov_key:
            unique_proveedores.add(prov_key)
        fsync = f.get("fecha_sync")
        if fsync and (ultima_sync is None or fsync > ultima_sync):
            ultima_sync = fsync
    for cg in cat_globals.values():
        cg["subtotal_importe"] = round(cg["subtotal_importe"], 2)
        cg["subtotal_pagado"] = round(cg["subtotal_pagado"], 2)
        cg["subtotal_saldo"] = round(cg["subtotal_saldo"], 2)
        cg["subtotal_a_pagar"] = round(cg["subtotal_a_pagar"], 2)
    cantidad_facturas = len(facturas)
    paginacion = None
    facturas_slice = facturas
    if is_paginated:
        p_num = max(1, int(page or 1))
        p_size = max(1, min(int(page_size or 200), 500))
        start = (p_num - 1) * p_size
        facturas_slice = facturas[start:start + p_size]
        total_pages = max(1, (cantidad_facturas + p_size - 1) // p_size) if cantidad_facturas else 1
        paginacion = {
            "page": p_num,
            "page_size": p_size,
            "total_facturas": cantidad_facturas,
            "total_pages": total_pages,
            "returned_facturas": len(facturas_slice),
            "has_next": (start + p_size) < cantidad_facturas,
            "orden": "Saldo DESC, CxpSyncID ASC",
            "totales_alcance": "GLOBAL",
            "proveedores_subtotales_alcance": "PAGINA",
            "subtotales_globales_por_categoria": cat_globals,
        }
    provs = _build_proveedores_groups(facturas_slice, paginated=is_paginated)
    total_a_pagar = round(tot_a_pagar, 2)
    totales = {
        "total_saldo": round(tot_saldo, 2),
        "total_importe": round(tot_importe, 2),
        "total_pagado": round(tot_pagado, 2),
        "total_a_pagar": total_a_pagar,
        "total_decision_pago": total_a_pagar,
        "total_proveedores": len(unique_proveedores),
        "total_categorias": len([c for c in ['A', 'B', 'X'] if c in cats_seen]),
        "total_facturas": cantidad_facturas,
        "cantidad_facturas": cantidad_facturas,
        "cantidad_vencidas": tot_vencidas,
        "facturas_con_pago_parcial": tot_parcial,
        "facturas_con_decision": tot_decision,
        "ultima_sincronizacion": ultima_sync,
    }
    out = {"fuente": "CANONICO_EDARSAHUB", "proveedores": provs,
           "ultima_sincronizacion": ultima_sync,
           "total_facturas": totales["cantidad_facturas"], "totales": totales}
    if paginacion is not None:
        out["paginacion"] = paginacion
    return out


def _cxp_resumen_canonico(
    unidad_negocio_pk,
    unidades_permitidas=None,
    tipo=None,
    solo_vencidas=False,
    solo_decision_pago=False,
    proveedor_id=None,
    fecha_corte=None,
):
    rows = _cxp_rows_canonico(
        unidad_negocio_pk,
        tipo=tipo,
        solo_vencidas=solo_vencidas,
        proveedor_id=proveedor_id,
        fecha_corte=fecha_corte,
        unidades_permitidas=unidades_permitidas,
    )
    if solo_decision_pago:
        rows = [r for r in rows if bool(r.get('DecisionPagoCanonica'))]
    b = {'c': [0, 0.0], 'v1': [0, 0.0], 'v2': [0, 0.0], 'v3': [0, 0.0], 'v4': [0, 0.0]}
    total = 0.0
    total_importe = 0.0
    total_pagado = 0.0
    n = 0
    n_parcial = 0
    total_decision = 0.0
    n_decision = 0
    unique_proveedores = set()
    ultima_sync = None
    for r in rows:
        s = float(r.get('Saldo') or 0); d = int(r.get('DiasVencido') or 0)
        if s <= 0:
            continue
        mp = float(r.get('MontoPagado') or 0)
        mo = float(r.get('MontoOriginal') or 0)
        n += 1
        total += s
        total_importe += mo
        total_pagado += mp
        if mp > 0:
            n_parcial += 1
        prov_key = str(r.get('ProveedorID') or r.get('ProveedorNombre') or '').strip().lower()
        if prov_key:
            unique_proveedores.add(prov_key)
        fsync = str(r.get('FechaSync'))[:19] if r.get('FechaSync') else None
        if fsync and (ultima_sync is None or fsync > ultima_sync):
            ultima_sync = fsync
        if bool(r.get('DecisionPagoCanonica')):
            total_decision += float(r.get('ImporteAPagarCanonico') or 0)
            n_decision += 1
        k = 'c' if d <= 0 else 'v1' if d <= 30 else 'v2' if d <= 60 else 'v3' if d <= 90 else 'v4'
        b[k][0] += 1; b[k][1] += s
    bk = lambda k: {"cantidad": b[k][0], "monto": round(b[k][1], 2)}
    return {"fuente": "CANONICO_EDARSAHUB",
            "ultima_sincronizacion": ultima_sync,
            "resumen": {"total_facturas": n, "total_proveedores": len(unique_proveedores),
                        "total_importe": round(total_importe, 2),
                        "total_pagado": round(total_pagado, 2),
                        "total_saldo": round(total, 2),
                        "facturas_con_pago_parcial": n_parcial,
                        "total_decision_pago": round(total_decision, 2),
                        "facturas_con_decision": n_decision,
                        "ultima_sincronizacion": ultima_sync},
            "antiguedad": {"corriente": bk('c'), "vencidas_1_30": bk('v1'), "vencidas_31_60": bk('v2'),
                           "vencidas_61_90": bk('v3'), "vencidas_90_plus": bk('v4'),
                           "total_facturas": n, "total_saldo": round(total, 2)}}


def _month_span_inclusive(fecha_inicio: date, fecha_fin: date) -> int:
    """Cantidad de meses calendario tocados por un rango inclusivo."""
    if fecha_fin < fecha_inicio:
        raise HTTPException(
            status_code=400,
            detail="fecha_referencia_fin no puede ser anterior a fecha_referencia_inicio.",
        )

    return (
        (fecha_fin.year - fecha_inicio.year) * 12
        + fecha_fin.month
        - fecha_inicio.month
        + 1
    )


def _decision_dashboard_period(
    fecha_referencia_inicio: Optional[str],
    fecha_referencia_fin: Optional[str],
):
    """
    Default: mes calendario anterior.

    El backend es autoridad del periodo efectivo; frontend no calcula
    el rango por su cuenta.
    """
    if bool(fecha_referencia_inicio) != bool(fecha_referencia_fin):
        raise HTTPException(
            status_code=400,
            detail=(
                "Debe enviar fecha_referencia_inicio y fecha_referencia_fin "
                "juntas, o ninguna para usar el mes anterior."
            ),
        )

    if fecha_referencia_inicio and fecha_referencia_fin:
        try:
            inicio = date.fromisoformat(fecha_referencia_inicio)
            fin = date.fromisoformat(fecha_referencia_fin)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Las fechas de referencia deben usar formato YYYY-MM-DD.",
            ) from exc
    else:
        hoy = date.today()
        primer_dia_mes_actual = hoy.replace(day=1)
        fin = primer_dia_mes_actual - timedelta(days=1)
        inicio = fin.replace(day=1)

    meses = _month_span_inclusive(inicio, fin)

    return inicio, fin, meses


def _decision_dashboard_compras(
    unidad_negocio_pk,
    unidades_permitidas,
    fecha_inicio: date,
    fecha_fin: date,
):
    """
    Compras históricas materializadas en EDARSAHUB.

    Fuente V1:
        dbo.Compras_Recepciones

    No LIVE, no MongoDB, no datos demo.
    """
    where = [
        "ISNULL(r.Activo, 1) = 1",
        "r.FechaRecepcion >= %s",
        "r.FechaRecepcion < DATEADD(DAY, 1, %s)",
    ]
    params = [
        fecha_inicio.isoformat(),
        fecha_fin.isoformat(),
    ]

    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in (
        "",
        "all",
        "todas",
    ):
        where.append("CONVERT(varchar(36), r.unidad_negocio_pk) = %s")
        params.append(str(unidad_negocio_pk))

    elif unidades_permitidas is not None:
        allowed = [
            str(value)
            for value in unidades_permitidas
            if value
        ]

        if allowed:
            placeholders = ",".join(["%s"] * len(allowed))
            where.append(
                "CONVERT(varchar(36), r.unidad_negocio_pk) "
                f"IN ({placeholders})"
            )
            params.extend(allowed)
        else:
            where.append("1=0")

    sql = (
        "SELECT "
        "  CONVERT(varchar(36), r.unidad_negocio_pk) AS unidad_negocio_pk, "
        "  u.codigo AS unidad_codigo, "
        "  u.nombre AS unidad_nombre, "
        "  COUNT_BIG(*) AS recepciones, "
        "  SUM(ISNULL(r.Total, 0)) AS total_compras "
        "FROM dbo.Compras_Recepciones r "
        "INNER JOIN dbo.Unidades_Negocio u "
        "  ON u.id = r.unidad_negocio_pk "
        " AND ISNULL(u.activo, 1) = 1 "
        "WHERE "
        + " AND ".join(where)
        + " GROUP BY r.unidad_negocio_pk, u.codigo, u.nombre "
          "ORDER BY total_compras DESC"
    )

    return _q(sql, tuple(params))


_DASHBOARD_PREFETCH_TABLES = (
    "dbo.Finanzas_Presupuestos",
    "dbo.Finanzas_CxP_DecisionesPago",
    "dbo.Finanzas_Cat_CuentasBancarias",
    "dbo.Finanzas_CxP_PagosOrigenQueue",
)


def _cxp_decision_dashboard_aggregates(
    unidad_negocio_pk,
    unidades_permitidas,
):
    """Agrega saldos, comprometido y autorizado por unidad directo en SQL."""
    where = ["c.Activo=1", "c.Saldo>0", "ISNULL(c.EsDemo,0)=0"]
    params = []
    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in ("todas", "all", ""):
        where.append("CONVERT(varchar(36), u.id) = %s")
        params.append(str(unidad_negocio_pk))
    elif unidades_permitidas is not None:
        allowed = [str(u) for u in unidades_permitidas if u]
        if allowed:
            placeholders = ",".join(["%s"] * len(allowed))
            where.append(f"CONVERT(varchar(36), u.id) IN ({placeholders})")
            params.extend(allowed)
        else:
            where.append("1=0")

    if _cxp_decisiones_schema_ready():
        dec_join = (
            "LEFT JOIN dbo.Finanzas_CxP_DecisionesPago d "
            "  ON d.HashOrigen = c.HashOrigen AND ISNULL(d.Activo, 1) = 1 "
        )
        comp_expr = (
            "SUM(CASE WHEN ISNULL(d.DecisionPago, 0) = 1 "
            "THEN COALESCE(NULLIF(d.ImporteAPagar, 0), c.Saldo, 0) ELSE 0 END) AS comprometido, "
            "SUM(CASE WHEN ISNULL(d.DecisionPago, 0) = 1 "
            "AND UPPER(ISNULL(d.EstadoAutorizacion, '')) = 'AUTORIZADO' "
            "THEN COALESCE(NULLIF(d.ImporteAPagar, 0), c.Saldo, 0) ELSE 0 END) AS autorizado "
        )
    else:
        dec_join = ""
        comp_expr = "CAST(0 AS decimal(18,2)) AS comprometido, CAST(0 AS decimal(18,2)) AS autorizado "

    sql = (
        "SELECT CONVERT(varchar(36), u.id) AS UnidadNegocioIDCanonica, "
        "SUM(ISNULL(c.Saldo, 0)) AS saldo_cxp, "
        f"{comp_expr}"
        "FROM dbo.Finanzas_CxP_Sync c "
        "INNER JOIN dbo.Unidades_Negocio u "
        "  ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo))) "
        " AND ISNULL(u.activo, 1) = 1 "
        f"{dec_join}"
        "WHERE " + " AND ".join(where) + " "
        "GROUP BY u.id"
    )
    return _q(sql, tuple(params))


def _decision_dashboard_canonico(
    unidad_negocio_pk,
    unidades_permitidas,
    fecha_referencia_inicio=None,
    fecha_referencia_fin=None,
):
    with shared_read_connection(
        fetch_fn=fetch_all_dict,
        default_fetch_fn=_DEFAULT_FETCH_ALL_DICT,
        prefetch_tables=_DASHBOARD_PREFETCH_TABLES,
        enabled=(_cxp_rows_canonico is _DEFAULT_CXP_ROWS_CANONICO),
    ):
        return _decision_dashboard_canonico_impl(
            unidad_negocio_pk,
            unidades_permitidas,
            fecha_referencia_inicio,
            fecha_referencia_fin,
        )


def _decision_dashboard_canonico_impl(
    unidad_negocio_pk,
    unidades_permitidas,
    fecha_referencia_inicio=None,
    fecha_referencia_fin=None,
):
    inicio, fin, meses = _decision_dashboard_period(
        fecha_referencia_inicio,
        fecha_referencia_fin,
    )

    compras_rows = _decision_dashboard_compras(
        unidad_negocio_pk,
        unidades_permitidas,
        inicio,
        fin,
    )

    compras_por_unidad = {}

    for row in compras_rows:
        unidad_id = str(row.get("unidad_negocio_pk") or "")
        total_periodo = float(row.get("total_compras") or 0)

        compras_por_unidad[unidad_id] = {
            "unidad_negocio_pk": unidad_id,
            "unidad_codigo": row.get("unidad_codigo"),
            "unidad_nombre": row.get("unidad_nombre"),
            "recepciones": int(row.get("recepciones") or 0),
            "compras_periodo": round(total_periodo, 2),
            "promedio_mensual_compras": round(
                total_periodo / meses,
                2,
            ),
        }

    comprometido_por_unidad = {}
    autorizado_por_unidad = {}
    saldo_por_unidad = {}

    if (
        _cxp_rows_canonico is _DEFAULT_CXP_ROWS_CANONICO
        and fetch_all_dict is _DEFAULT_FETCH_ALL_DICT
    ):
        for row in _cxp_decision_dashboard_aggregates(
            unidad_negocio_pk,
            unidades_permitidas,
        ):
            unidad_id = str(row.get("UnidadNegocioIDCanonica") or "")
            saldo_por_unidad[unidad_id] = float(row.get("saldo_cxp") or 0)
            comp_val = float(row.get("comprometido") or 0)
            if comp_val:
                comprometido_por_unidad[unidad_id] = comp_val
            aut_val = float(row.get("autorizado") or 0)
            if aut_val:
                autorizado_por_unidad[unidad_id] = aut_val
    else:
        cxp_rows = _cxp_rows_canonico(
            unidad_negocio_pk,
            unidades_permitidas=unidades_permitidas,
        )
        for row in cxp_rows:
            unidad_id = str(row.get("UnidadNegocioIDCanonica") or "")
            saldo = float(row.get("Saldo") or 0)
            saldo_por_unidad[unidad_id] = (
                saldo_por_unidad.get(unidad_id, 0.0) + saldo
            )
            if bool(row.get("DecisionPagoCanonica")):
                importe = float(row.get("ImporteAPagarCanonico") or saldo or 0)
                comprometido_por_unidad[unidad_id] = (
                    comprometido_por_unidad.get(unidad_id, 0.0) + importe
                )
                if str(row.get("EstadoAutorizacionPago") or "").upper() == "AUTORIZADO":
                    autorizado_por_unidad[unidad_id] = (
                        autorizado_por_unidad.get(unidad_id, 0.0) + importe
                    )

    all_units = set(compras_por_unidad)
    all_units.update(saldo_por_unidad)
    all_units.update(comprometido_por_unidad)
    all_units.update(autorizado_por_unidad)

    unidades = []

    for unidad_id in sorted(all_units):
        base = compras_por_unidad.get(
            unidad_id,
            {
                "unidad_negocio_pk": unidad_id,
                "unidad_codigo": None,
                "unidad_nombre": None,
                "recepciones": 0,
                "compras_periodo": 0.0,
                "promedio_mensual_compras": 0.0,
            },
        )

        limite = float(
            base["promedio_mensual_compras"]
            or 0
        )

        comprometido = float(
            comprometido_por_unidad.get(
                unidad_id,
                0.0,
            )
        )

        autorizado = float(
            autorizado_por_unidad.get(
                unidad_id,
                0.0,
            )
        )

        disponible = max(
            limite - comprometido,
            0.0,
        )

        utilizacion = (
            (comprometido / limite) * 100
            if limite > 0
            else None
        )

        unidades.append({
            **base,
            "saldo_cxp": round(
                saldo_por_unidad.get(
                    unidad_id,
                    0.0,
                ),
                2,
            ),
            "limite_pago": round(limite, 2),
            "comprometido": round(
                comprometido,
                2,
            ),
            "autorizado": round(
                autorizado,
                2,
            ),
            "disponible": round(
                disponible,
                2,
            ),
            "porcentaje_utilizado": (
                round(utilizacion, 2)
                if utilizacion is not None
                else None
            ),
            "excede_limite": (
                comprometido > limite
                if limite > 0
                else comprometido > 0
            ),
        })

    compras_periodo = sum(
        row["compras_periodo"]
        for row in unidades
    )
    limite_pago = sum(
        row["limite_pago"]
        for row in unidades
    )
    comprometido = sum(
        row["comprometido"]
        for row in unidades
    )
    autorizado = sum(
        row["autorizado"]
        for row in unidades
    )
    saldo_cxp = sum(
        row["saldo_cxp"]
        for row in unidades
    )

    disponible = max(
        limite_pago - comprometido,
        0.0,
    )

    porcentaje = (
        round(
            (comprometido / limite_pago) * 100,
            2,
        )
        if limite_pago > 0
        else None
    )

    from modules.finanzas.cxp_tesoreria_p1 import (
        get_disponibilidad_fondos,
        get_disponibilidad_presupuestal,
    )

    try:
        disponibilidad_presupuestal = get_disponibilidad_presupuestal(
            unidad_negocio_pk=unidad_negocio_pk,
            unidades_permitidas=unidades_permitidas,
        )
    except Exception:
        disponibilidad_presupuestal = {
            "fuente": "dbo.Finanzas_Presupuestos",
            "estado": "NO_VERIFICADO",
            "tiene_presupuesto_configurado": False,
            "resumen": {
                "presupuestado": 0.0,
                "ejecutado": 0.0,
                "comprometido_cxp": round(comprometido, 2),
                "disponible": 0.0,
                "porcentaje_uso": None,
                "excede_presupuesto": comprometido > 0,
            },
            "unidades": [],
        }

    try:
        disponibilidad_fondos = get_disponibilidad_fondos(
            unidad_negocio_pk=unidad_negocio_pk,
            unidades_permitidas=unidades_permitidas,
        )
    except Exception:
        disponibilidad_fondos = {
            "fuente": "dbo.Finanzas_Cat_CuentasBancarias + dbo.Finanzas_SaldosBancarios",
            "estado": "NO_VERIFICADO",
            "resumen": {
                "cuentas_activas": 0,
                "cuentas_con_saldo": 0,
                "saldo_bancario_vigente": 0.0,
                "programado_cola_cxp": 0.0,
                "fondos_disponibles_netos": 0.0,
                "fondos_suficientes": False,
            },
            "cuentas": [],
        }

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "fuente_compras": "dbo.Compras_Recepciones",
        "fuente_cxp": "dbo.Finanzas_CxP_Sync",
        "periodo_referencia": {
            "fecha_inicio": inicio.isoformat(),
            "fecha_fin": fin.isoformat(),
            "meses": meses,
            "default_mes_anterior": (
                not fecha_referencia_inicio
                and not fecha_referencia_fin
            ),
        },
        "resumen": {
            "compras_periodo": round(
                compras_periodo,
                2,
            ),
            "promedio_mensual_compras": round(
                limite_pago,
                2,
            ),
            "limite_pago": round(
                limite_pago,
                2,
            ),
            "saldo_cxp": round(
                saldo_cxp,
                2,
            ),
            "comprometido": round(
                comprometido,
                2,
            ),
            "autorizado": round(
                autorizado,
                2,
            ),
            "disponible": round(
                disponible,
                2,
            ),
            "porcentaje_utilizado": porcentaje,
            "excede_limite": (
                comprometido > limite_pago
                if limite_pago > 0
                else comprometido > 0
            ),
        },
        "disponibilidad_presupuestal": disponibilidad_presupuestal,
        "disponibilidad_fondos": disponibilidad_fondos,
        "unidades": unidades,
        "contrato": {
            "comprometido": (
                "Decisiones de pago activas CxP; "
                "todavia no equivale a pago bancario ejecutado."
            ),
            "limite": (
                "Promedio mensual de compras del periodo "
                "de referencia."
            ),
        },
    }



def _decision_dashboard_drilldown(
    unidad_negocio_pk,
    unidades_permitidas,
    fecha_referencia_inicio=None,
    fecha_referencia_fin=None,
    proveedor_id=None,
    limit=200,
):
    """
    Máximo detalle disponible actualmente:
    recepción/entrada individual de compra.

    No usa Compras_RecepcionesDetalle porque la tabla todavía
    no tiene cobertura operativa suficiente.
    """
    inicio, fin, meses = _decision_dashboard_period(
        fecha_referencia_inicio,
        fecha_referencia_fin,
    )

    where = [
        "ISNULL(r.Activo, 1) = 1",
        "r.FechaRecepcion >= %s",
        "r.FechaRecepcion < DATEADD(DAY, 1, %s)",
    ]

    params = [
        inicio.isoformat(),
        fin.isoformat(),
    ]

    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in (
        "",
        "all",
        "todas",
    ):
        where.append(
            "CONVERT(varchar(36), r.unidad_negocio_pk) = %s"
        )
        params.append(str(unidad_negocio_pk))

    elif unidades_permitidas is not None:
        allowed = [
            str(value)
            for value in unidades_permitidas
            if value
        ]

        if allowed:
            placeholders = ",".join(["%s"] * len(allowed))
            where.append(
                "CONVERT(varchar(36), r.unidad_negocio_pk) "
                f"IN ({placeholders})"
            )
            params.extend(allowed)
        else:
            where.append("1=0")

    if proveedor_id not in (None, ""):
        where.append(
            "CONVERT(varchar(100), r.ProveedorID) = %s"
        )
        params.append(str(proveedor_id))

    safe_limit = max(
        1,
        min(int(limit or 200), 500),
    )

    providers_sql = (
        "SELECT "
        " CONVERT(varchar(36), r.unidad_negocio_pk) AS unidad_negocio_pk, "
        " u.codigo AS unidad_codigo, "
        " u.nombre AS unidad_nombre, "
        " CONVERT(varchar(100), r.ProveedorID) AS proveedor_id, "
        " COALESCE(NULLIF(LTRIM(RTRIM(p.NombreComercial)), ''), "
        "          NULLIF(LTRIM(RTRIM(p.RazonSocial)), ''), "
        "          CONCAT('Proveedor ', CONVERT(varchar(100), r.ProveedorID))) "
        "     AS proveedor_nombre, "
        " COUNT_BIG(*) AS recepciones, "
        " SUM(ISNULL(r.Total, 0)) AS total_compras, "
        " AVG(CAST(ISNULL(r.Total, 0) AS decimal(18,2))) AS ticket_promedio "
        "FROM dbo.Compras_Recepciones r "
        "INNER JOIN dbo.Unidades_Negocio u "
        " ON u.id = r.unidad_negocio_pk "
        "AND ISNULL(u.activo, 1) = 1 "
        "LEFT JOIN dbo.Proveedor_Catalogo p "
        " ON p.ProveedorID = r.ProveedorID "
        "AND ISNULL(p.Activo, 1) = 1 "
        "WHERE "
        + " AND ".join(where)
        + " GROUP BY "
          "r.unidad_negocio_pk, u.codigo, u.nombre, r.ProveedorID, "
          "p.NombreComercial, p.RazonSocial "
          "ORDER BY total_compras DESC"
    )

    providers = fetch_all_dict(
        providers_sql,
        tuple(params),
    )

    receipts_sql = (
        f"SELECT TOP ({safe_limit}) "
        " CONVERT(varchar(36), r.unidad_negocio_pk) AS unidad_negocio_pk, "
        " u.codigo AS unidad_codigo, "
        " u.nombre AS unidad_nombre, "
        " CONVERT(varchar(100), r.ProveedorID) AS proveedor_id, "
        " COALESCE(NULLIF(LTRIM(RTRIM(p.NombreComercial)), ''), "
        "          NULLIF(LTRIM(RTRIM(p.RazonSocial)), ''), "
        "          CONCAT('Proveedor ', CONVERT(varchar(100), r.ProveedorID))) "
        "     AS proveedor_nombre, "
        " r.FolioRecepcion AS folio_recepcion, "
        " r.FechaRecepcion AS fecha_recepcion, "
        " ISNULL(r.Subtotal, 0) AS subtotal, "
        " ISNULL(r.ImpuestoTotal, 0) AS impuesto_total, "
        " ISNULL(r.Total, 0) AS total, "
        " r.EstatusRecepcionID AS estatus_recepcion_id, "
        " r.TieneIncidencias AS tiene_incidencias "
        "FROM dbo.Compras_Recepciones r "
        "INNER JOIN dbo.Unidades_Negocio u "
        " ON u.id = r.unidad_negocio_pk "
        "AND ISNULL(u.activo, 1) = 1 "
        "LEFT JOIN dbo.Proveedor_Catalogo p "
        " ON p.ProveedorID = r.ProveedorID "
        "AND ISNULL(p.Activo, 1) = 1 "
        "WHERE "
        + " AND ".join(where)
        + " ORDER BY r.FechaRecepcion DESC, r.FolioRecepcion DESC"
    )

    receipts = fetch_all_dict(
        receipts_sql,
        tuple(params),
    )

    total_periodo = sum(
        float(row.get("total_compras") or 0)
        for row in providers
    )

    return {
        "fuente": "CANONICO_EDARSAHUB",
        "fuente_compras": "dbo.Compras_Recepciones",
        "nivel_maximo": "RECEPCION_COMPRA",
        "detalle_producto_disponible": False,
        "periodo_referencia": {
            "fecha_inicio": inicio.isoformat(),
            "fecha_fin": fin.isoformat(),
            "meses": meses,
        },
        "filtros": {
            "unidad_negocio_pk": unidad_negocio_pk,
            "proveedor_id": proveedor_id,
        },
        "resumen": {
            "proveedores": len(providers),
            "recepciones_retornadas": len(receipts),
            "total_compras": round(total_periodo, 2),
        },
        "proveedores": [
            {
                "unidad_negocio_pk": str(
                    row.get("unidad_negocio_pk") or ""
                ),
                "unidad_codigo": row.get("unidad_codigo"),
                "unidad_nombre": row.get("unidad_nombre"),
                "proveedor_id": str(
                    row.get("proveedor_id") or ""
                ),
                "proveedor_nombre": (
                    row.get("proveedor_nombre")
                    or f"Proveedor {row.get('proveedor_id')}"
                ),
                "recepciones": int(
                    row.get("recepciones") or 0
                ),
                "total_compras": round(
                    float(row.get("total_compras") or 0),
                    2,
                ),
                "ticket_promedio": round(
                    float(row.get("ticket_promedio") or 0),
                    2,
                ),
            }
            for row in providers
        ],
        "recepciones": [
            {
                "unidad_negocio_pk": str(
                    row.get("unidad_negocio_pk") or ""
                ),
                "unidad_codigo": row.get("unidad_codigo"),
                "unidad_nombre": row.get("unidad_nombre"),
                "proveedor_id": str(
                    row.get("proveedor_id") or ""
                ),
                "proveedor_nombre": (
                    row.get("proveedor_nombre")
                    or f"Proveedor {row.get('proveedor_id')}"
                ),
                "folio_recepcion": row.get("folio_recepcion"),
                "fecha_recepcion": (
                    row.get("fecha_recepcion").isoformat()
                    if hasattr(
                        row.get("fecha_recepcion"),
                        "isoformat",
                    )
                    else str(
                        row.get("fecha_recepcion") or ""
                    )
                ),
                "subtotal": round(
                    float(row.get("subtotal") or 0),
                    2,
                ),
                "impuesto_total": round(
                    float(row.get("impuesto_total") or 0),
                    2,
                ),
                "total": round(
                    float(row.get("total") or 0),
                    2,
                ),
                "estatus_recepcion_id": row.get(
                    "estatus_recepcion_id"
                ),
                "tiene_incidencias": bool(
                    row.get("tiene_incidencias")
                ),
            }
            for row in receipts
        ],
    }



def _cxp_proveedores_canonico(unidad_negocio_pk, unidades_permitidas=None):
    rows = _cxp_rows_canonico(
        unidad_negocio_pk,
        unidades_permitidas=unidades_permitidas,
    )
    provs = {}
    for r in rows:
        pid = r.get('ProveedorID')
        if pid not in provs:
            provs[pid] = {"proveedor_id": pid, "proveedor_nombre": r.get('ProveedorNombre') or f"Proveedor {pid}",
                          "proveedor_rfc": r.get('ProveedorRFC') or '', "total_saldo": 0.0, "cantidad_facturas": 0}
        provs[pid]["total_saldo"] += float(r.get('Saldo') or 0)
        provs[pid]["cantidad_facturas"] += 1
    return {"fuente": "CANONICO_EDARSAHUB",
            "proveedores": sorted(provs.values(), key=lambda x: -x["total_saldo"])}


def _cxp_sucursales_canonico(unidades_permitidas=None):
    where = ["c.Activo=1", "c.Saldo>0", "ISNULL(c.EsDemo,0)=0"]
    params = []
    if unidades_permitidas is not None:
        allowed = [str(u) for u in unidades_permitidas if u]
        if allowed:
            placeholders = ",".join(["%s"] * len(allowed))
            where.append(f"CONVERT(varchar(36), u.id) IN ({placeholders})")
            params.extend(allowed)
        else:
            where.append("1=0")

    rows = fetch_all_dict(
        "SELECT CONVERT(varchar(36), u.id) unidad_negocio_pk, u.codigo, u.nombre, "
        "MAX(c.Fuente) fuente, COUNT(*) n, SUM(c.Saldo) saldo "
        "FROM dbo.Finanzas_CxP_Sync c "
        "INNER JOIN dbo.Unidades_Negocio u "
        "  ON UPPER(LTRIM(RTRIM(c.UnidadNegocio))) = UPPER(LTRIM(RTRIM(u.codigo))) "
        " AND ISNULL(u.activo, 1) = 1 "
        "WHERE " + " AND ".join(where) + " "
        "GROUP BY u.id, u.codigo, u.nombre ORDER BY saldo DESC",
        tuple(params),
    )
    return {"fuente": "CANONICO_EDARSAHUB",
            "sucursales": [{"SucursalID": r["unidad_negocio_pk"], "Nombre_Sucursal": r.get("nombre") or r["codigo"],
                            "unidad_negocio_pk": r["unidad_negocio_pk"], "codigo": r.get("codigo"),
                            "CantidadFacturas": int(r["n"] or 0), "SaldoTotal": float(r["saldo"] or 0),
                            "Sistema": r.get("fuente")} for r in rows]}

# ============================================================================
# SCHEMAS
# ============================================================================

class ActualizarDecisionPago(BaseModel):
    """Actualizar decisión de pago de una factura"""
    decision_pago: bool
    importe_a_pagar: Optional[float] = None

class ActualizarDecisionPagoMasivo(BaseModel):
    """Actualizar decisión de pago de múltiples facturas"""
    facturas_ids: List[str]  # CXP_<id_sync> o CXP_<hash_origen>
    decision_pago: bool

class AutorizarDecisionPago(BaseModel):
    """Autorizar o rechazar una decision de pago CxP."""
    autorizar: bool = True
    comentario: Optional[str] = None
    programar_envio_origen: bool = True
    fecha_programada: Optional[str] = None

# ============================================================================
# ENDPOINTS
# ============================================================================

def _parse_qvalue(raw_q: str) -> Optional[float]:
    val = raw_q.strip()
    if not val:
        return None
    try:
        q = float(val)
    except ValueError:
        return None
    if q < 0.0 or q > 1.0 or q != q:
        return None
    return q


def _accepts_gzip(accept_encoding: Optional[str]) -> bool:
    """Evaluate HTTP Accept-Encoding strictly per RFC 9110 (supports q=0, x-gzip, *, identity)."""
    if not isinstance(accept_encoding, str) or not accept_encoding.strip():
        return False
    gzip_q: Optional[float] = None
    wildcard_q: Optional[float] = None
    identity_q: Optional[float] = None
    for part in accept_encoding.split(","):
        item = part.strip()
        if not item:
            continue
        segments = [seg.strip() for seg in item.split(";")]
        coding = segments[0].lower()
        if not coding:
            continue
        q = 1.0
        valid = True
        for param in segments[1:]:
            if not param:
                continue
            if "=" not in param:
                valid = False
                break
            k, v = param.split("=", 1)
            if k.strip().lower() == "q":
                parsed = _parse_qvalue(v)
                if parsed is None:
                    valid = False
                    break
                q = parsed
        if not valid:
            continue
        if coding in ("gzip", "x-gzip"):
            gzip_q = q if gzip_q is None else max(gzip_q, q)
        elif coding == "*":
            wildcard_q = q if wildcard_q is None else max(wildcard_q, q)
        elif coding == "identity":
            identity_q = q if identity_q is None else max(identity_q, q)
    effective_gzip = gzip_q if gzip_q is not None else wildcard_q
    if effective_gzip is None or effective_gzip <= 0.0:
        return False
    if identity_q is not None and identity_q > effective_gzip:
        return False
    return True


@router.get("")
async def listar_facturas_pendientes(
    sucursal_id: Optional[str] = None,  # Deprecated: usar unidad_negocio_pk
    unidad_negocio_pk: Optional[str] = None,
    proveedor_id: Optional[str] = None,
    tipo_proveedor: Optional[str] = None,  # A=Alimentos, B=Bebidas, X=Otros
    fecha_corte: Optional[str] = None,  # YYYY-MM-DD
    solo_vencidas: bool = False,
    solo_decision_pago: bool = False,
    page: Optional[int] = Query(default=None, ge=1),
    page_size: Optional[int] = Query(default=None, ge=1, le=500),
    accept_encoding: Optional[str] = Header(default=None),
    current_user: Dict = Depends(get_current_user)
):
    """
    Listar facturas/cuentas pendientes de pago.
    
    Lee exclusivamente dbo.Finanzas_CxP_Sync y aplica RBAC por unidad_negocio_pk.

    Filtros: unidad/sucursal legacy, proveedor, tipo (A/B/X), fecha de corte, solo vencidas.
    Soporta paginación opcional (page/page_size) y compresión gzip cuando el cliente lo solicita.
    Agrupa por TIPO DE PROVEEDOR (A=Alimentos, B=Bebidas, X=Otros).
    """
    # === NO-LIVE: lee EXCLUSIVAMENTE de la tabla canónica Finanzas_CxP_Sync ===
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk or sucursal_id,
    )
    payload = _cxp_listar_canonico(
        unidad_pk,
        tipo_proveedor,
        solo_vencidas,
        solo_decision_pago,
        proveedor_id,
        fecha_corte,
        unidades_permitidas,
        current_user,
        page=page if isinstance(page, int) else None,
        page_size=page_size if isinstance(page_size, int) else None,
    )
    if _accepts_gzip(accept_encoding):
        def _json_default(v):
            if isinstance(v, Decimal):
                return int(v) if v == int(v) else float(v)
            return str(v)
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_json_default).encode("utf-8")
        return Response(
            content=gzip.compress(raw_bytes, compresslevel=6),
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
        )
    return payload

@router.get("/resumen")
async def get_resumen_cuentas_por_pagar(
    sucursal_id: Optional[str] = None,
    unidad_negocio_pk: Optional[str] = None,
    proveedor_id: Optional[str] = None,
    tipo_proveedor: Optional[str] = None,
    fecha_corte: Optional[str] = None,
    solo_vencidas: bool = False,
    solo_decision_pago: bool = False,
    current_user: Dict = Depends(get_current_user)
):
    """
    Resumen ejecutivo de cuentas por pagar reconciliado con los filtros activos.
    
    Lee exclusivamente dbo.Finanzas_CxP_Sync y aplica RBAC por unidad_negocio_pk.
    """
    # === NO-LIVE: lee EXCLUSIVAMENTE de la tabla canónica Finanzas_CxP_Sync ===
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk or sucursal_id,
    )
    return _cxp_resumen_canonico(
        unidad_pk,
        unidades_permitidas,
        tipo=tipo_proveedor,
        solo_vencidas=solo_vencidas,
        solo_decision_pago=solo_decision_pago,
        proveedor_id=proveedor_id,
        fecha_corte=fecha_corte,
    )

@router.get("/decision-dashboard")
async def get_decision_dashboard(
    unidad_negocio_pk: Optional[str] = None,
    fecha_referencia_inicio: Optional[str] = Query(
        default=None,
        description="Inicio del periodo histórico YYYY-MM-DD",
    ),
    fecha_referencia_fin: Optional[str] = Query(
        default=None,
        description="Fin del periodo histórico YYYY-MM-DD",
    ),
    aplicar_periodo_como_limite: bool = Query(
        default=False,
        description=(
            "Aplica el periodo solicitado como base efectiva "
            "del limite de pago. Requiere FINANZAS_ADMINISTRAR."
        ),
    ),
    current_user: Dict = Depends(get_current_user),
):
    """
    Tablero SQL-first de capacidad de pago.

    Default:
        mes calendario anterior.

    Un periodo alternativo solo puede sustituir el limite
    efectivo cuando aplicar_periodo_como_limite=True y el
    usuario posee FINANZAS_ADMINISTRAR.

    No LIVE, no MongoDB, no cálculos financieros en frontend.
    """
    require_any_finanzas_permission(
        current_user,
        (FINANZAS_VER,),
    )

    custom_period_requested = bool(
        fecha_referencia_inicio
        or fecha_referencia_fin
    )

    if aplicar_periodo_como_limite:
        if not (
            fecha_referencia_inicio
            and fecha_referencia_fin
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    "El override del limite requiere fecha de "
                    "inicio y fecha de fin."
                ),
            )

        require_any_finanzas_permission(
            current_user,
            (FINANZAS_ADMINISTRAR,),
        )

        effective_start = fecha_referencia_inicio
        effective_end = fecha_referencia_fin

    else:
        # El endpoint principal nunca cambia silenciosamente
        # el limite por recibir fechas alternativas.
        #
        # Los periodos alternativos sin override autorizado
        # pertenecen exclusivamente al endpoint drilldown.
        effective_start = None
        effective_end = None

    unidad_pk, unidades_permitidas = (
        resolve_finanzas_unit_filter(
            current_user,
            unidad_negocio_pk,
            permission_code=FINANZAS_VER,
        )
    )

    result = _decision_dashboard_canonico(
        unidad_pk,
        unidades_permitidas,
        effective_start,
        effective_end,
    )

    periodo = result.setdefault(
        "periodo_referencia",
        {},
    )

    periodo["es_override_efectivo"] = bool(
        aplicar_periodo_como_limite
    )

    periodo["requiere_autorizacion_override"] = True

    periodo["permiso_override_v1"] = (
        FINANZAS_ADMINISTRAR
    )

    periodo["periodo_alternativo_ignorado"] = bool(
        custom_period_requested
        and not aplicar_periodo_como_limite
    )

    return result



@router.get("/decision-dashboard/drilldown")
async def get_decision_dashboard_drilldown(
    unidad_negocio_pk: Optional[str] = None,
    proveedor_id: Optional[str] = None,
    fecha_referencia_inicio: Optional[str] = Query(
        default=None,
    ),
    fecha_referencia_fin: Optional[str] = Query(
        default=None,
    ),
    limit: int = Query(
        default=200,
        ge=1,
        le=500,
    ),
    current_user: Dict = Depends(get_current_user),
):
    """
    Drilldown del promedio histórico hasta entrada/recepción individual.

    SQL-first.
    No LIVE.
    No MongoDB.
    """
    require_any_finanzas_permission(
        current_user,
        (FINANZAS_VER,),
    )

    unidad_pk, unidades_permitidas = (
        resolve_finanzas_unit_filter(
            current_user,
            unidad_negocio_pk,
            permission_code=FINANZAS_VER,
        )
    )

    return _decision_dashboard_drilldown(
        unidad_pk,
        unidades_permitidas,
        fecha_referencia_inicio,
        fecha_referencia_fin,
        proveedor_id,
        limit,
    )



@router.get("/proveedores")
async def listar_proveedores_con_saldo(
    sucursal_id: Optional[str] = None,
    unidad_negocio_pk: Optional[str] = None,
    current_user: Dict = Depends(get_current_user)
):
    """Lista proveedores que tienen facturas pendientes - NO-LIVE (canónico)"""
    unidad_pk, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        unidad_negocio_pk or sucursal_id,
    )
    return _cxp_proveedores_canonico(
        unidad_pk,
        unidades_permitidas,
    )

@router.get("/sucursales")
async def listar_sucursales_cxp(
    include_hidden: bool = Query(default=False, description="Incluir sucursales ocultas"),
    current_user: Dict = Depends(get_current_user)
):
    """
    Lista sucursales con datos de CxP.
    
    Lee exclusivamente dbo.Finanzas_CxP_Sync y aplica RBAC por unidad_negocio_pk.
    """
    # === NO-LIVE: lee EXCLUSIVAMENTE de la tabla canónica Finanzas_CxP_Sync ===
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user)
    return _cxp_sucursales_canonico(unidades_permitidas)

@router.put("/{factura_id}/decision-pago")
async def actualizar_decision_pago(
    factura_id: str,
    data: ActualizarDecisionPago,
    current_user: Dict = Depends(get_current_user)
):
    """Actualizar decision de pago sobre la fuente canonica CxP."""
    permission = require_any_finanzas_permission(
        current_user,
        (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR),
    )
    _cxp_require_decisiones_schema()
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )
    row, factura_id_decoded = _cxp_row_for_ref(factura_id, unidades_permitidas)
    importe = _cxp_upsert_decision(row, data, current_user)

    from core.auditoria_helpers import registrar_auditoria_cxp

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion='EDIT',
        factura_id=factura_id_decoded,
        factura_folio=row.get('FolioFactura') or row.get('FolioEntrada'),
        sucursal_id=row.get('UnidadNegocioCodigoCanonico'),
        valor_anterior={
            'decision_pago': bool(row.get('DecisionPagoCanonica')),
            'importe_a_pagar': float(row.get('ImporteAPagarCanonico') or 0),
        },
        valor_nuevo={
            'decision_pago': data.decision_pago,
            'importe_a_pagar': float(importe),
            'unidad_negocio_pk': row.get('UnidadNegocioIDCanonica'),
            'estado_autorizacion_pago': 'PENDIENTE_AUTORIZACION' if data.decision_pago else 'CANCELADO',
        },
        motivo='Decision canonica de pago CxP',
    )

    refreshed, _ = _cxp_row_for_ref(factura_id, unidades_permitidas)

    authorization = None

    if data.decision_pago:
        refreshed_hash = str(
            refreshed.get("HashOrigen") or ""
        ).strip().lower()

        refreshed_decision = _cxp_decision_row_for_hash(
            refreshed_hash
        )

        authorization = _cxp_create_canonical_authorization(
            refreshed,
            refreshed_decision,
            current_user,
        )

        _cxp_project_authorization_state(
            refreshed_decision,
            authorization,
        )

        refreshed, _ = _cxp_row_for_ref(
            factura_id,
            unidades_permitidas,
        )
    else:
        refreshed_hash = str(
            refreshed.get("HashOrigen") or ""
        ).strip().lower()
        if refreshed_hash and refreshed.get("DecisionPagoIDCanonica") is not None:
            _cxp_invalidate_canonical_authorization(
                {"DecisionPagoID": refreshed.get("DecisionPagoIDCanonica")},
                motivo="Cancelacion de decision de pago CxP",
            )
            refreshed, _ = _cxp_row_for_ref(
                factura_id,
                unidades_permitidas,
            )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "factura_id": _cxp_factura_dict(refreshed, current_user)["factura_id"],
        "factura_sync_id": refreshed.get("CxpSyncID"),
        "decision_pago": data.decision_pago,
        "importe_a_pagar": float(importe),
        "autorizacion_id": (
            authorization.get("AutorizacionID")
            if authorization
            else None
        ),
        "estado_autorizacion_canonica": (
            authorization.get("EstatusAutorizacion")
            if authorization
            else None
        ),
        "factura": _cxp_factura_dict(refreshed, current_user),
    }


@router.post("/{factura_id}/decision-pago/autorizacion")
async def autorizar_decision_pago(
    factura_id: str,
    data: AutorizarDecisionPago,
    current_user: Dict = Depends(get_current_user)
):
    """
    Resuelve AUT_TES_PAGOS mediante el motor canonico.

    FINANZAS_ADMINISTRAR habilita el acceso al flujo,
    pero no reemplaza al autorizador asignado por matriz.
    """
    permission = require_any_finanzas_permission(
        current_user,
        (FINANZAS_ADMINISTRAR,),
    )

    _cxp_require_decisiones_schema()

    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )

    row, factura_id_decoded = _cxp_row_for_ref(
        factura_id,
        unidades_permitidas,
    )

    hash_origen = str(
        row.get("HashOrigen") or ""
    ).strip().lower()

    decision = _cxp_decision_row_for_hash(hash_origen)

    if not bool(decision.get("DecisionPago")):
        raise HTTPException(
            status_code=409,
            detail=(
                "La CxP no esta marcada para pago; "
                "no puede autorizarse."
            ),
        )

    authorization = _cxp_resolve_canonical_authorization(
        decision,
        data.autorizar,
        data.comentario,
        current_user,
    )

    projected_state = _cxp_project_authorization_state(
        decision,
        authorization,
    )

    should_enqueue = (
        projected_state == "AUTORIZADO"
        and bool(data.programar_envio_origen)
    )

    if should_enqueue:
        _cxp_require_queue_schema()

        refreshed_decision = _cxp_decision_row_for_hash(
            hash_origen
        )

        if not _cxp_amount_matches_authorization(refreshed_decision, authorization):
            raise HTTPException(
                status_code=409,
                detail="El importe de la decision cambio despues de autorizarse; no se programo el pago.",
            )

        fecha_prog_param = None
        if data.fecha_programada:
            try:
                parsed_fp = date.fromisoformat(str(data.fecha_programada)[:10])
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail="fecha_programada debe usar formato YYYY-MM-DD.",
                ) from exc
            if parsed_fp < date.today():
                raise HTTPException(
                    status_code=400,
                    detail="fecha_programada no puede ser anterior a hoy.",
                )
            from datetime import datetime as _dt
            fecha_prog_param = _dt(parsed_fp.year, parsed_fp.month, parsed_fp.day, 12, 0, 0)

        _cxp_enqueue_pago_origen(
            refreshed_decision,
            current_user,
            fecha_programada=fecha_prog_param,
        )

    from core.auditoria_helpers import registrar_auditoria_cxp

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion="EDIT",
        factura_id=factura_id_decoded,
        factura_folio=(
            row.get("FolioFactura")
            or row.get("FolioEntrada")
        ),
        sucursal_id=row.get(
            "UnidadNegocioCodigoCanonico"
        ),
        valor_anterior={
            "estado_autorizacion_pago":
                decision.get("EstadoAutorizacion"),
        },
        valor_nuevo={
            "autorizacion_id":
                authorization.get("AutorizacionID"),
            "estado_autorizacion_canonica":
                authorization.get("EstatusAutorizacion"),
            "estado_autorizacion_pago":
                projected_state,
            "programar_envio_origen":
                should_enqueue,
            "unidad_negocio_pk":
                row.get("UnidadNegocioIDCanonica"),
        },
        motivo=(
            "Resolucion AUT_TES_PAGOS mediante "
            "motor canonico de autorizaciones"
        ),
    )

    refreshed, _ = _cxp_row_for_ref(
        factura_id,
        unidades_permitidas,
    )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "factura_id":
            _cxp_factura_dict(refreshed, current_user)["factura_id"],
        "autorizacion_id":
            authorization.get("AutorizacionID"),
        "estado_autorizacion_canonica":
            authorization.get("EstatusAutorizacion"),
        "estado_autorizacion_pago":
            projected_state,
        "programar_envio_origen":
            should_enqueue,
        "factura":
            _cxp_factura_dict(refreshed, current_user),
    }


@router.put("/decision-pago-masivo")
async def actualizar_decision_pago_masivo(
    data: ActualizarDecisionPagoMasivo,
    current_user: Dict = Depends(get_current_user)
):
    """Actualizar decision de pago de multiples facturas canonicas CxP."""
    if not data.facturas_ids:
        raise HTTPException(status_code=400, detail="Debe seleccionar al menos una factura CxP.")

    permission = require_any_finanzas_permission(
        current_user,
        (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR),
    )
    _cxp_require_decisiones_schema()
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=permission["permission_code"],
    )
    rows = _cxp_rows_for_refs(data.facturas_ids, unidades_permitidas)

    actualizadas = 0
    monto_total = Decimal("0.00")
    for row in rows:
        importe = _cxp_upsert_decision(
            row,
            ActualizarDecisionPago(decision_pago=data.decision_pago),
            current_user,
        )
        row_hash = str(row.get("HashOrigen") or "").strip().lower()
        if row_hash:
            refreshed_decision = _cxp_decision_row_for_hash(row_hash)
            if data.decision_pago:
                authorization = _cxp_create_canonical_authorization(
                    row,
                    refreshed_decision,
                    current_user,
                )
                _cxp_project_authorization_state(
                    refreshed_decision,
                    authorization,
                )
            else:
                _cxp_invalidate_canonical_authorization(
                    refreshed_decision,
                    motivo="Cancelacion masiva de decision de pago CxP",
                )
        actualizadas += 1
        monto_total += importe

    from core.auditoria_helpers import registrar_auditoria_cxp

    await registrar_auditoria_cxp(
        current_user=current_user,
        accion='EDIT',
        factura_id=f'MASIVO_{len(data.facturas_ids)}',
        valor_nuevo={
            'decision_pago': data.decision_pago,
            'cantidad_facturas': actualizadas,
            'monto_total': float(monto_total),
        },
        motivo='Decision masiva canonica de pago CxP',
    )

    return {
        "success": True,
        "fuente": "CANONICO_EDARSAHUB",
        "actualizadas": actualizadas,
        "total_solicitadas": len(data.facturas_ids),
        "monto_total": float(monto_total),
    }


from modules.finanzas.cxp_tesoreria_p1 import router as _cxp_tesoreria_p1_router
from modules.finanzas.cxp_pagos_ciclo_p2 import router as _cxp_pagos_ciclo_p2_router
from modules.finanzas.cxp_conciliacion_integral import router as _cxp_conciliacion_integral_router


def _include_prefixed_subrouter(
    target_router: APIRouter,
    source_router: APIRouter,
) -> None:
    """Incluye un subrouter P2 sin duplicar el prefijo base del router padre."""
    base_prefix = target_router.prefix.rstrip("/")
    relative_router = APIRouter(tags=list(getattr(source_router, "tags", []) or []))
    for route in source_router.routes:
        rel_path = route.path
        if base_prefix and rel_path.startswith(base_prefix):
            rel_path = rel_path[len(base_prefix):] or "/"
        kwargs = {
            "methods": list(route.methods or []),
            "response_model": getattr(route, "response_model", None),
            "status_code": getattr(route, "status_code", None),
            "tags": list(getattr(route, "tags", []) or []),
            "dependencies": list(getattr(route, "dependencies", []) or []),
            "summary": getattr(route, "summary", None),
            "description": getattr(route, "description", None),
            "name": getattr(route, "name", None),
            "include_in_schema": getattr(route, "include_in_schema", True),
        }
        response_class = getattr(route, "response_class", None)
        if response_class is not None:
            kwargs["response_class"] = response_class
        relative_router.add_api_route(rel_path, route.endpoint, **kwargs)
    target_router.include_router(relative_router)


# IMPORTANTE: incluir subrouters /tesoreria, /ciclo y /conciliacion-integral ANTES del comodin /{factura_id}
router.include_router(_cxp_tesoreria_p1_router)
_include_prefixed_subrouter(router, _cxp_pagos_ciclo_p2_router)
_include_prefixed_subrouter(router, _cxp_conciliacion_integral_router)


@router.get("/{factura_id}")
async def get_factura_detalle(
    factura_id: str,
    current_user: Dict = Depends(get_current_user)
):
    """Obtener detalle de una factura desde la fuente canonica CxP."""
    _, unidades_permitidas = resolve_finanzas_unit_filter(
        current_user,
        permission_code=FINANZAS_VER,
    )
    row, _ = _cxp_row_for_ref(factura_id, unidades_permitidas)
    return {"fuente": "CANONICO_EDARSAHUB", "factura": _cxp_factura_dict(row, current_user)}
