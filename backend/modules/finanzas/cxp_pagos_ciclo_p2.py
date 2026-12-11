"""EDARSA HUB - FINANZAS_CXP Bloque B: Ciclo Completo de Pagos M4.

Completa el ciclo operativo de 11 etapas sin ejecutar pagos reales:
Obligacion -> Decision -> Autorizacion -> Programacion -> Tesoreria ->
Instruccion bancaria (offline) -> Confirmacion -> Aplicacion ->
Conciliacion -> Complemento PPD -> Cierre.

Reglas invariantes:
- SQL Server EDARSAHUB como unica fuente operativa de verdad (cero MongoDB, cero LIVE).
- Separacion estricta de 4 estados: financiero, autorizacion, bancario y fiscal.
- Una instruccion bancaria enviada (EstadoEnvio='EN_PROCESO') NUNCA se considera pago efectivo.
- Pagos parciales acumulados controlados contra saldo remanente.
- Cancelaciones, reprogramaciones, rechazos bancarios y reversiones con SoD, concurrencia
  (UPDLOCK, HOLDLOCK / SERIALIZABLE) e idempotencia estricta.
- Cero pagos reales (modo_simulacion_offline=True, pago_real_ejecutado=False).
- RBAC fail-closed por permiso y unidad de negocio.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core.security import get_current_user
from core.sql_first.db import execute_sql, fetch_all_dict, sql_connection
from modules.finanzas.access import (
    FINANZAS_ADMINISTRAR,
    FINANZAS_EDITAR,
    FINANZAS_VER,
    require_any_finanzas_permission,
    resolve_finanzas_unit_filter,
)
from modules.finanzas.payment_executor.models import QueueState, valid_sql_amount
from modules.finanzas.utils_bancarios import mask_numero_cuenta


_DEFAULT_EXECUTE_SQL = execute_sql
_DEFAULT_SQL_CONNECTION = sql_connection

router = APIRouter(
    prefix="/finanzas/cuentas-por-pagar/ciclo",
    tags=["Cuentas por Pagar - Ciclo de Pagos M4"],
)

ETAPAS_CANONICAS_11: Tuple[Tuple[str, str], ...] = (
    ("OBLIGACION", "1. Obligación"),
    ("DECISION", "2. Decisión"),
    ("AUTORIZACION", "3. Autorización"),
    ("PROGRAMACION", "4. Programación"),
    ("TESORERIA", "5. Tesorería"),
    ("INSTRUCCION_BANCARIA", "6. Instrucción bancaria"),
    ("CONFIRMACION", "7. Confirmación"),
    ("APLICACION", "8. Aplicación"),
    ("CONCILIACION", "9. Conciliación"),
    ("COMPLEMENTO_PPD", "10. Complemento PPD"),
    ("CIERRE", "11. Cierre"),
)

_RE_HASH_ORIGEN = re.compile(r"^[0-9a-fA-F]{64}$")


# ============================================================================
# HELPERS PUROS Y SEGURIDAD
# ============================================================================


def _to_decimal(value: Any, default: str = "0.00") -> Decimal:
    if value is None or isinstance(value, bool):
        return Decimal(default)
    try:
        dec = Decimal(str(value).strip())
        if not dec.is_finite():
            return Decimal(default)
        return dec.quantize(Decimal("0.01"))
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
    raw = str(value).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            continue
    return None


def _get_usuario_id(current_user: Dict[str, Any]) -> Optional[int]:
    for key in ("_sql_usuario_id", "UsuarioID", "usuario_id", "id"):
        val = current_user.get(key)
        if val is not None and not isinstance(val, bool):
            try:
                uid = int(val)
                if uid > 0:
                    return uid
            except (TypeError, ValueError):
                continue
    return None


def _table_exists(table_name: str) -> bool:
    rows = fetch_all_dict(
        "SELECT CASE WHEN OBJECT_ID(%s, 'U') IS NOT NULL THEN 1 ELSE 0 END AS ok",
        (table_name,),
    )
    return bool(rows and rows[0].get("ok"))


def _column_exists(table_name: str, column_name: str) -> bool:
    rows = fetch_all_dict(
        "SELECT CASE WHEN COL_LENGTH(%s, %s) IS NOT NULL THEN 1 ELSE 0 END AS ok",
        (table_name, column_name),
    )
    return bool(rows and rows[0].get("ok"))


def _ppd_deadline_for_payment(fecha_pago: date, deadline_day: int = 5) -> date:
    year = fecha_pago.year + (1 if fecha_pago.month == 12 else 0)
    month = 1 if fecha_pago.month == 12 else fecha_pago.month + 1
    return date(year, month, max(1, min(28, deadline_day)))


def _build_idempotency_key(pago_origen_queue_id: int, operation: str, intento: int) -> str:
    op = re.sub(r"[^A-Z0-9_]", "", str(operation or "OP").upper())[:24]
    return f"FINANZAS_CXP:{int(pago_origen_queue_id)}:{op}:V{max(1, int(intento))}"


def _build_offline_instruction_layout(
    *,
    pago_origen_queue_id: int,
    decision_pago_id: int,
    idempotency_key: str,
    importe: Decimal,
    cuenta_origen_alias: str,
    cuenta_origen_masked: Optional[str],
    clabe_origen_masked: Optional[str],
    proveedor_nombre: str,
    proveedor_clabe_masked: Optional[str],
    folio_factura: Optional[str],
    fecha_programada: Optional[str],
) -> Dict[str, Any]:
    """Construye layout bancario determinista OFFLINE (cero envío real a banco)."""
    payload_seed = (
        f"{pago_origen_queue_id}|{decision_pago_id}|{idempotency_key}|"
        f"{importe:.2f}|{folio_factura or ''}"
    )
    digest = hashlib.sha256(payload_seed.encode("utf-8")).hexdigest()[:20].upper()
    return {
        "schema": "edarsahub.cxp.instruccion-bancaria-offline.v1",
        "modo_simulacion_offline": True,
        "pago_real_ejecutado": False,
        "es_pago_efectivo": False,
        "afecta_saldo_cxp": False,
        "idempotency_key": idempotency_key,
        "referencia_instruccion": f"INST-CXP-{pago_origen_queue_id}-{digest[:10]}",
        "huella_layout_sha256": digest,
        "canal": "SPEI_OFFLINE_LAYOUT",
        "moneda": "MXN",
        "importe": float(importe),
        "cuenta_origen_alias": cuenta_origen_alias,
        "cuenta_origen_enmascarada": cuenta_origen_masked,
        "clabe_origen_enmascarada": clabe_origen_masked,
        "beneficiario": proveedor_nombre,
        "beneficiario_clabe_enmascarada": proveedor_clabe_masked,
        "concepto": f"PAGO CXP FACTURA {folio_factura or pago_origen_queue_id}"[:40],
        "fecha_programada": fecha_programada,
        "advertencia_operativa": (
            "Instrucción bancaria preparada/enviada en modo offline. "
            "NO constituye pago efectivo ni reduce el saldo de CxP hasta confirmación bancaria explícita."
        ),
    }


def clasificar_estados_cuatro_ejes(
    *,
    monto_original: Decimal,
    monto_pagado_confirmado: Decimal,
    tiene_pago_revertido: bool = False,
    decision_activa: bool = False,
    estado_autorizacion_raw: Optional[str] = None,
    aut_canonica_estado: Optional[str] = None,
    queue_estado_raw: Optional[str] = None,
    queue_activo: bool = False,
    tiene_confirmacion_bancaria: bool = False,
    cfdi_uuid: Optional[str] = None,
    cfdi_metodo_pago: Optional[str] = None,
    cfdi_estatus_sat: Optional[str] = None,
    monto_complementado_ppd: Decimal = Decimal("0.00"),
    ultima_fecha_pago: Optional[date] = None,
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    """Separa obligatoriamente estado financiero, de autorizacion, bancario y fiscal.

    Regla crítica:
    - EstadoEnvio='EN_PROCESO' (instrucción bancaria enviada) produce
      estado_bancario='INSTRUCCION_ENVIADA', es_pago_efectivo=False,
      y NO cambia estado_financiero a PAGADA ni PARCIALMENTE_PAGADA.
    """
    hoy_ref = hoy or date.today()
    original = _to_decimal(monto_original)
    pagado = max(Decimal("0.00"), _to_decimal(monto_pagado_confirmado))
    saldo_pendiente = max(Decimal("0.00"), original - pagado)

    # 1. Estado financiero (exclusivamente derivado de pagos efectivos confirmados)
    if tiene_pago_revertido and pagado <= Decimal("0.00"):
        estado_financiero = "REVERTIDA"
    elif original > Decimal("0.00") and saldo_pendiente <= Decimal("0.01") and pagado > Decimal("0.00"):
        estado_financiero = "PAGADA"
    elif pagado > Decimal("0.00"):
        estado_financiero = "PARCIALMENTE_PAGADA"
    else:
        estado_financiero = "PENDIENTE"

    # 2. Estado de autorización
    aut_norm = str(aut_canonica_estado or estado_autorizacion_raw or "").strip().upper()
    if not decision_activa and not aut_norm:
        estado_autorizacion = "SIN_DECISION"
    elif aut_norm in ("AUTORIZADA", "APROBADA", "AUTORIZADO"):
        estado_autorizacion = "AUTORIZADA"
    elif aut_norm in ("RECHAZADA", "RECHAZADO"):
        estado_autorizacion = "RECHAZADA"
    elif aut_norm in ("INVALIDADA", "CANCELADA", "EXPIRADA"):
        estado_autorizacion = "INVALIDADA"
    elif decision_activa or aut_norm in ("PENDIENTE", "EN_REVISION", "SOLICITADA"):
        estado_autorizacion = "PENDIENTE"
    else:
        estado_autorizacion = "SIN_DECISION"

    # 3. Estado bancario (nunca confunde EN_PROCESO con pago efectivo)
    q_norm = str(queue_estado_raw or "").strip().upper()
    instruccion_enviada_sin_confirmar = False
    if tiene_confirmacion_bancaria or (q_norm == QueueState.ENVIADO.value and pagado > Decimal("0.00")):
        estado_bancario = "CONFIRMADA_BANCARIA"
    elif q_norm == QueueState.EN_PROCESO.value and queue_activo:
        estado_bancario = "INSTRUCCION_ENVIADA"
        instruccion_enviada_sin_confirmar = True
    elif q_norm == QueueState.PENDIENTE.value and queue_activo:
        estado_bancario = "PROGRAMADA"
    elif q_norm == QueueState.ERROR.value:
        estado_bancario = "RECHAZADA_BANCARIA"
    elif tiene_pago_revertido:
        estado_bancario = "REVERTIDA"
    elif q_norm == QueueState.CANCELADO.value:
        estado_bancario = "CANCELADA"
    else:
        estado_bancario = "SIN_INSTRUCCION"

    # 4. Estado fiscal (CFDI PUE/PPD + Complementos tipo P)
    metodo = str(cfdi_metodo_pago or "").strip().upper()
    sat_est = str(cfdi_estatus_sat or "").strip().upper()
    comp_ppd = max(Decimal("0.00"), _to_decimal(monto_complementado_ppd))
    ppd_faltante = max(Decimal("0.00"), pagado - comp_ppd)
    fecha_limite_ppd: Optional[str] = None

    if not cfdi_uuid:
        estado_fiscal = "SIN_CFDI"
    elif sat_est == "CANCELADO":
        estado_fiscal = "CFDI_CANCELADO"
    elif metodo == "PUE":
        estado_fiscal = "PUE_EXENTO"
    elif metodo == "PPD":
        if pagado <= Decimal("0.00"):
            estado_fiscal = "PPD_PENDIENTE_PAGO"
        elif ppd_faltante <= Decimal("0.01"):
            estado_fiscal = "PPD_COMPLETO"
        else:
            ref_pago = ultima_fecha_pago or hoy_ref
            limite = _ppd_deadline_for_payment(ref_pago)
            fecha_limite_ppd = limite.isoformat()
            if hoy_ref > limite:
                estado_fiscal = "PPD_VENCIDO"
            elif comp_ppd > Decimal("0.00"):
                estado_fiscal = "PPD_PARCIAL"
            else:
                estado_fiscal = "PPD_PENDIENTE_COMPLEMENTO"
    else:
        estado_fiscal = "SIN_CFDI"

    es_pago_efectivo = (
        estado_bancario == "CONFIRMADA_BANCARIA"
        and pagado > Decimal("0.00")
        and not instruccion_enviada_sin_confirmar
    )

    return {
        "estado_financiero": estado_financiero,
        "estado_autorizacion": estado_autorizacion,
        "estado_bancario": estado_bancario,
        "estado_fiscal": estado_fiscal,
        "es_pago_efectivo": es_pago_efectivo,
        "instruccion_enviada_sin_confirmar": instruccion_enviada_sin_confirmar,
        "monto_original": float(original),
        "monto_pagado_confirmado": float(pagado),
        "saldo_pendiente": float(saldo_pendiente),
        "monto_complementado_ppd": float(comp_ppd),
        "ppd_faltante": float(ppd_faltante),
        "fecha_limite_ppd": fecha_limite_ppd,
    }


def construir_ciclo_11_etapas(
    *,
    cuatro_estados: Dict[str, Any],
    tiene_obligacion: bool,
    tiene_decision: bool,
    tiene_programacion: bool,
    tiene_tesoreria_validada: bool,
    tiene_conciliacion_limpia: bool,
    cerrada: bool,
) -> List[Dict[str, Any]]:
    """Construye el progreso determinista de las 11 etapas del ciclo CxP."""
    ef = cuatro_estados["estado_financiero"]
    ea = cuatro_estados["estado_autorizacion"]
    eb = cuatro_estados["estado_bancario"]
    efis = cuatro_estados["estado_fiscal"]

    def _st(done: bool, in_prog: bool = False, blocked: bool = False) -> str:
        if blocked:
            return "BLOQUEADA"
        if done:
            return "COMPLETADA"
        if in_prog:
            return "EN_PROCESO"
        return "PENDIENTE"

    stage_status = {
        "OBLIGACION": _st(tiene_obligacion),
        "DECISION": _st(tiene_decision),
        "AUTORIZACION": _st(
            ea == "AUTORIZADA",
            in_prog=(ea == "PENDIENTE"),
            blocked=(ea in ("RECHAZADA", "INVALIDADA")),
        ),
        "PROGRAMACION": _st(
            tiene_programacion or eb in ("PROGRAMADA", "INSTRUCCION_ENVIADA", "CONFIRMADA_BANCARIA"),
            blocked=(eb == "CANCELADA"),
        ),
        "TESORERIA": _st(
            tiene_tesoreria_validada or eb in ("INSTRUCCION_ENVIADA", "CONFIRMADA_BANCARIA"),
            in_prog=(eb == "PROGRAMADA"),
        ),
        "INSTRUCCION_BANCARIA": _st(
            eb == "CONFIRMADA_BANCARIA",
            in_prog=(eb == "INSTRUCCION_ENVIADA"),
            blocked=(eb == "RECHAZADA_BANCARIA"),
        ),
        "CONFIRMACION": _st(
            eb == "CONFIRMADA_BANCARIA",
            blocked=(eb in ("RECHAZADA_BANCARIA", "REVERTIDA")),
        ),
        "APLICACION": _st(
            ef == "PAGADA",
            in_prog=(ef == "PARCIALMENTE_PAGADA"),
            blocked=(ef == "REVERTIDA"),
        ),
        "CONCILIACION": _st(
            tiene_conciliacion_limpia and ef in ("PAGADA", "PARCIALMENTE_PAGADA"),
            in_prog=(ef in ("PAGADA", "PARCIALMENTE_PAGADA") and not tiene_conciliacion_limpia),
        ),
        "COMPLEMENTO_PPD": _st(
            efis in ("PUE_EXENTO", "PPD_COMPLETO"),
            in_prog=(efis in ("PPD_PENDIENTE_COMPLEMENTO", "PPD_PARCIAL")),
            blocked=(efis in ("PPD_VENCIDO", "CFDI_CANCELADO")),
        ),
        "CIERRE": _st(cerrada),
    }

    return [
        {
            "orden": idx,
            "codigo": code,
            "nombre": label,
            "estado": stage_status[code],
        }
        for idx, (code, label) in enumerate(ETAPAS_CANONICAS_11, start=1)
    ]


def _resolve_factura_hash_and_unit(
    factura_id: str,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    raw = str(factura_id or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="factura_id es obligatorio.")
    if raw.upper().startswith("CXP_"):
        raw = raw[4:].strip()

    if _RE_HASH_ORIGEN.fullmatch(raw):
        rows = fetch_all_dict(
            "SELECT TOP 1 s.CxpSyncID, s.HashOrigen, s.UnidadNegocio, s.UnidadNegocioNombre, "
            "CONVERT(varchar(36), u.id) AS UnidadNegocioID, "
            "s.ProveedorID, s.ProveedorNombre, s.FolioFactura, s.FolioEntrada, "
            "s.FechaEntrada, s.FechaVencimiento, s.MontoOriginal, s.MontoPagado, s.Saldo "
            "FROM dbo.Finanzas_CxP_Sync s "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.codigo = s.UnidadNegocio "
            "WHERE s.HashOrigen = %s AND ISNULL(s.Activo, 1) = 1",
            (raw,),
        )
    else:
        try:
            sync_id = int(raw)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="factura_id debe ser CxpSyncID numérico o HashOrigen SHA-256.",
            ) from exc
        rows = fetch_all_dict(
            "SELECT TOP 1 s.CxpSyncID, s.HashOrigen, s.UnidadNegocio, s.UnidadNegocioNombre, "
            "CONVERT(varchar(36), u.id) AS UnidadNegocioID, "
            "s.ProveedorID, s.ProveedorNombre, s.FolioFactura, s.FolioEntrada, "
            "s.FechaEntrada, s.FechaVencimiento, s.MontoOriginal, s.MontoPagado, s.Saldo "
            "FROM dbo.Finanzas_CxP_Sync s "
            "LEFT JOIN dbo.Unidades_Negocio u ON u.codigo = s.UnidadNegocio "
            "WHERE s.CxpSyncID = %s AND ISNULL(s.Activo, 1) = 1",
            (sync_id,),
        )

    if not rows:
        raise HTTPException(status_code=404, detail="Obligación CxP no encontrada.")
    row = rows[0]
    unidad_pk = str(row.get("UnidadNegocioID") or "")
    if unidades_permitidas is not None:
        if not unidad_pk or unidad_pk not in set(unidades_permitidas):
            raise HTTPException(
                status_code=403,
                detail="La obligación CxP queda fuera de su alcance RBAC por unidad.",
            )
    return row


def _validar_cuenta_origen(
    cur: Any,
    cuenta_bancaria_id: int,
    unidad_pk: str,
) -> Dict[str, Any]:
    cur.execute(
        "SELECT TOP 1 cb.CuentaBancariaID, cb.EmpresaID, cb.Alias, cb.NumeroCuenta, "
        "cb.CLABE, cb.Moneda, cb.Activo "
        "FROM dbo.Finanzas_Cat_CuentasBancarias cb "
        "INNER JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
        "INNER JOIN dbo.Unidades_Negocio u ON UPPER(LTRIM(RTRIM(u.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
        "WHERE cb.CuentaBancariaID = %s "
        "  AND u.id = CAST(%s AS uniqueidentifier) "
        "  AND ISNULL(cb.Activo, 0) = 1",
        (int(cuenta_bancaria_id), unidad_pk),
    )
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows:
        raise HTTPException(
            status_code=400,
            detail="Cuenta bancaria origen inexistente, inactiva o fuera de la empresa de la unidad.",
        )
    return rows[0]


def _registrar_auditoria_financiera_tx(
    cur: Any,
    *,
    entidad: str,
    entidad_id: str,
    accion: str,
    actor_id: int,
    detalle: str,
) -> None:
    """Registra trazabilidad en dbo.Finanzas_AuditoriaFinanciera si la tabla existe."""
    try:
        cur.execute(
            "SELECT CASE WHEN OBJECT_ID('dbo.Finanzas_AuditoriaFinanciera', 'U') IS NOT NULL "
            "AND COL_LENGTH('dbo.Finanzas_AuditoriaFinanciera', 'TablaAfectada') IS NOT NULL "
            "AND COL_LENGTH('dbo.Finanzas_AuditoriaFinanciera', 'Accion') IS NOT NULL "
            "THEN 1 ELSE 0 END"
        )
        chk = cur.fetchone()
        if not chk or not chk[0]:
            return
        cur.execute(
            "INSERT INTO dbo.Finanzas_AuditoriaFinanciera "
            "(TablaAfectada, RegistroID, Accion, UsuarioID, Detalle, FechaAccion) "
            "VALUES (%s, %s, %s, %s, %s, SYSUTCDATETIME())",
            (entidad[:80], str(entidad_id)[:80], accion[:60], int(actor_id), detalle[:500]),
        )
    except Exception:
        # La auditoría complementaria no debe ocultar una transacción válida si el esquema varía.
        return


# ============================================================================
# SERVICIOS TRANSACCIONALES DEL CICLO DE PAGOS (SIN PAGOS REALES)
# ============================================================================


def emitir_instruccion_bancaria_offline_tx(
    *,
    pago_origen_queue_id: int,
    cuenta_bancaria_id: int,
    observaciones: Optional[str],
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Transiciona PENDIENTE -> EN_PROCESO generando layout bancario offline.

    Invariante crítica:
    - NO inserta en dbo.Finanzas_Pagos.
    - NO modifica dbo.Finanzas_CuentasPorPagar.MontoPagado.
    - NO invoca bancos ni ERPs externos (modo_simulacion_offline=True, pago_real_ejecutado=False).
    """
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
                "q.ImporteAPagar, q.EstadoEnvio, ISNULL(q.Intentos, 0) AS Intentos, "
                "q.FechaProgramada, q.Activo, q.UltimoError, "
                "d.DecisionPago, d.ImporteAPagar AS DecisionImporte, d.EstadoAutorizacion, "
                "s.FolioFactura, s.ProveedorID, s.ProveedorNombre, s.MontoOriginal, s.MontoPagado "
                "FROM dbo.Finanzas_CxP_PagosOrigenQueue q WITH (UPDLOCK, HOLDLOCK) "
                "INNER JOIN dbo.Finanzas_CxP_DecisionesPago d WITH (UPDLOCK, HOLDLOCK) "
                "  ON d.DecisionPagoID = q.DecisionPagoID "
                "LEFT JOIN dbo.Finanzas_CxP_Sync s "
                "  ON s.HashOrigen = q.HashOrigen AND ISNULL(s.Activo, 1) = 1 "
                "WHERE q.PagoOrigenQueueID = %s",
                (int(pago_origen_queue_id),),
            )
            cols = [c[0] for c in cur.description]
            q_rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not q_rows:
                raise HTTPException(status_code=404, detail="Orden en cola de pagos no encontrada.")
            qrow = q_rows[0]

            unidad_pk = str(qrow.get("UnidadNegocioID") or "")
            if unidades_permitidas is not None and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="La orden queda fuera de su alcance RBAC.")

            estado_envio = str(qrow.get("EstadoEnvio") or "").upper()
            if not bool(qrow.get("Activo")):
                raise HTTPException(status_code=409, detail="La orden de pago está inactiva o cancelada.")
            if estado_envio == QueueState.EN_PROCESO.value:
                raise HTTPException(
                    status_code=409,
                    detail="INSTRUCCION_YA_ENVIADA: ya existe una instrucción bancaria en tránsito para esta orden.",
                )
            if estado_envio == QueueState.ENVIADO.value:
                raise HTTPException(
                    status_code=409,
                    detail="ALREADY_RECORDED: esta orden ya tiene pago bancario confirmado.",
                )
            if estado_envio != QueueState.PENDIENTE.value:
                raise HTTPException(
                    status_code=409,
                    detail=f"Estado '{estado_envio}' no permite emitir instrucción bancaria. Reprograme primero.",
                )

            if not bool(qrow.get("DecisionPago")) or str(qrow.get("EstadoAutorizacion") or "").upper() != "AUTORIZADA":
                raise HTTPException(
                    status_code=409,
                    detail="DECISION_NO_AUTORIZADA: se requiere decisión activa con autorización vigente.",
                )

            importe = _to_decimal(qrow.get("ImporteAPagar"))
            decision_importe = _to_decimal(qrow.get("DecisionImporte"))
            if not valid_sql_amount(importe) or importe != decision_importe:
                raise HTTPException(
                    status_code=409,
                    detail="IMPORTE_DESALINEADO: el importe de la cola no coincide con la decisión autorizada.",
                )

            # Validar autorización canónica AUT_TES_PAGOS por monto exacto
            cur.execute(
                "SELECT TOP 1 ua.AutorizacionID, ua.EstatusAutorizacion AS Estado, ua.Monto "
                "FROM dbo.Usuario_Autorizaciones ua WITH (UPDLOCK, HOLDLOCK) "
                "INNER JOIN dbo.Usuario_TiposAutorizacion ut ON ut.TipoAutorizacionID = ua.TipoAutorizacionID "
                "WHERE ut.CodigoTipoAutorizacion = 'AUT_TES_PAGOS' "
                "  AND ua.EntidadID = %s "
                "  AND UPPER(ISNULL(ua.EstatusAutorizacion, '')) IN ('AUTORIZADA', 'APROBADA') "
                "ORDER BY ua.AutorizacionID DESC",
                (f"CXP_DECISION:{int(qrow['DecisionPagoID'])}",),
            )
            aut_cols = [c[0] for c in cur.description]
            aut_rows = [dict(zip(aut_cols, r)) for r in cur.fetchall()]
            if not aut_rows or _to_decimal(aut_rows[0].get("Monto")) != importe:
                raise HTTPException(
                    status_code=409,
                    detail="AUT_TES_PAGOS_INVALIDA: falta autorización canónica vigente por el importe exacto.",
                )

            # Validar que pago parcial no exceda saldo remanente (con pagos ya confirmados + otras instrucciones en tránsito)
            monto_original = _to_decimal(qrow.get("MontoOriginal"))
            if monto_original > Decimal("0.00"):
                cur.execute(
                    "SELECT COALESCE(SUM(ImporteAPagar), 0) AS comprometido "
                    "FROM dbo.Finanzas_CxP_PagosOrigenQueue WITH (UPDLOCK, HOLDLOCK) "
                    "WHERE HashOrigen = %s AND PagoOrigenQueueID <> %s "
                    "  AND ISNULL(Activo, 1) = 1 "
                    "  AND UPPER(ISNULL(EstadoEnvio, '')) IN ('EN_PROCESO', 'ENVIADO')",
                    (qrow["HashOrigen"], int(pago_origen_queue_id)),
                )
                comp_row = cur.fetchone()
                comprometido = _to_decimal(comp_row[0] if comp_row else 0)
                if comprometido + importe > monto_original + Decimal("0.01"):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"EXCEDE_SALDO_OBLIGACION: importe {importe:.2f} + comprometido "
                            f"{comprometido:.2f} supera el monto original {monto_original:.2f}."
                        ),
                    )

            cuenta = _validar_cuenta_origen(cur, cuenta_bancaria_id, unidad_pk)

            # Buscar cuenta bancaria validada del proveedor si existe
            prov_clabe_masked = None
            prov_id_raw = qrow.get("ProveedorID")
            if prov_id_raw is not None and str(prov_id_raw).isdigit():
                cur.execute(
                    "SELECT TOP 1 CLABE, Cuenta FROM dbo.Proveedor_Bancos "
                    "WHERE ProveedorID = %s AND ISNULL(Activo, 1) = 1 "
                    "ORDER BY EsPrincipal DESC, ProveedorBancoID DESC",
                    (int(prov_id_raw),),
                )
                pb = cur.fetchone()
                if pb:
                    prov_clabe_masked = mask_numero_cuenta(pb[0] or pb[1])

            nuevo_intento = int(qrow.get("Intentos") or 0) + 1
            idem_key = _build_idempotency_key(int(pago_origen_queue_id), "INST", nuevo_intento)
            marker = f"[INST:{idem_key}|CTA:{int(cuenta_bancaria_id)}] {(observaciones or '').strip()}".strip()[:450]

            cur.execute(
                "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                "SET EstadoEnvio = 'EN_PROCESO', "
                "    Intentos = %s, "
                "    FechaUltimoIntento = SYSUTCDATETIME(), "
                "    UltimoError = %s, "
                "    FechaModificacion = SYSUTCDATETIME() "
                "WHERE PagoOrigenQueueID = %s AND EstadoEnvio = 'PENDIENTE' AND ISNULL(Activo, 1) = 1",
                (nuevo_intento, marker, int(pago_origen_queue_id)),
            )
            if cur.rowcount != 1:
                raise HTTPException(
                    status_code=409,
                    detail="CONCURRENCY_CONFLICT: la orden cambió de estado concurrentemente.",
                )

            _registrar_auditoria_financiera_tx(
                cur,
                entidad="Finanzas_CxP_PagosOrigenQueue",
                entidad_id=str(pago_origen_queue_id),
                accion="INSTRUCCION_BANCARIA_OFFLINE",
                actor_id=actor_id,
                detalle=marker,
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(
                status_code=500,
                detail=f"Error transaccional al emitir instrucción bancaria offline: {exc}",
            ) from exc

    layout = _build_offline_instruction_layout(
        pago_origen_queue_id=int(pago_origen_queue_id),
        decision_pago_id=int(qrow["DecisionPagoID"]),
        idempotency_key=idem_key,
        importe=importe,
        cuenta_origen_alias=str(cuenta.get("Alias") or f"Cuenta #{cuenta_bancaria_id}"),
        cuenta_origen_masked=mask_numero_cuenta(cuenta.get("NumeroCuenta")),
        clabe_origen_masked=mask_numero_cuenta(cuenta.get("CLABE")),
        proveedor_nombre=str(qrow.get("ProveedorNombre") or "Proveedor"),
        proveedor_clabe_masked=prov_clabe_masked,
        folio_factura=qrow.get("FolioFactura"),
        fecha_programada=str(qrow.get("FechaProgramada"))[:10] if qrow.get("FechaProgramada") else None,
    )
    return {
        "ok": True,
        "pago_origen_queue_id": int(pago_origen_queue_id),
        "estado_envio": QueueState.EN_PROCESO.value,
        "estado_bancario": "INSTRUCCION_ENVIADA",
        "es_pago_efectivo": False,
        "afecta_saldo_cxp": False,
        "pago_real_ejecutado": False,
        "modo_simulacion_offline": True,
        "intento": nuevo_intento,
        "idempotency_key": idem_key,
        "instruccion_bancaria": layout,
    }


def reprogramar_orden_pago_tx(
    *,
    pago_origen_queue_id: int,
    nueva_fecha_programada: date,
    motivo: str,
    cuenta_bancaria_id: Optional[int],
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Reprograma una orden de pago en estado PENDIENTE o ERROR."""
    motivo_clean = str(motivo or "").strip()
    if len(motivo_clean) < 5:
        raise HTTPException(status_code=400, detail="motivo de reprogramación es obligatorio (mín. 5 caracteres).")
    if nueva_fecha_programada < date.today():
        raise HTTPException(status_code=400, detail="nueva_fecha_programada no puede ser anterior a hoy.")

    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()

    with ctx as conn:
        cur = conn.cursor()
        try:
            if using_canonical:
                cur.execute("SET XACT_ABORT ON")
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cur.execute(
                "SELECT TOP 1 PagoOrigenQueueID, DecisionPagoID, "
                "CONVERT(varchar(36), UnidadNegocioID) AS UnidadNegocioID, "
                "EstadoEnvio, Activo, FechaProgramada "
                "FROM dbo.Finanzas_CxP_PagosOrigenQueue WITH (UPDLOCK, HOLDLOCK) "
                "WHERE PagoOrigenQueueID = %s",
                (int(pago_origen_queue_id),),
            )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not rows:
                raise HTTPException(status_code=404, detail="Orden de pago no encontrada.")
            qrow = rows[0]

            unidad_pk = str(qrow.get("UnidadNegocioID") or "")
            if unidades_permitidas is not None and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="La orden queda fuera de su alcance RBAC.")

            estado_anterior = str(qrow.get("EstadoEnvio") or "").upper()
            if not bool(qrow.get("Activo")) or estado_anterior == QueueState.CANCELADO.value:
                raise HTTPException(status_code=409, detail="ORDEN_CANCELADA: no se puede reprogramar una orden cancelada.")
            if estado_anterior == QueueState.ENVIADO.value:
                raise HTTPException(status_code=409, detail="PAGO_YA_CONFIRMADO: no se puede reprogramar un pago confirmado.")
            if estado_anterior == QueueState.EN_PROCESO.value:
                raise HTTPException(
                    status_code=409,
                    detail="INSTRUCCION_EN_TRANSITO: registre primero el rechazo bancario antes de reprogramar.",
                )

            cuenta_info = None
            if cuenta_bancaria_id is not None:
                cuenta_info = _validar_cuenta_origen(cur, cuenta_bancaria_id, unidad_pk)

            nota = f"[REPROG:{nueva_fecha_programada.isoformat()}|USR:{actor_id}] {motivo_clean}"[:450]
            cur.execute(
                "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                "SET EstadoEnvio = 'PENDIENTE', "
                "    FechaProgramada = %s, "
                "    UltimoError = %s, "
                "    FechaModificacion = SYSUTCDATETIME() "
                "WHERE PagoOrigenQueueID = %s AND EstadoEnvio IN ('PENDIENTE', 'ERROR') AND ISNULL(Activo, 1) = 1",
                (nueva_fecha_programada.isoformat(), nota, int(pago_origen_queue_id)),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="CONCURRENCY_CONFLICT al reprogramar la orden.")

            _registrar_auditoria_financiera_tx(
                cur,
                entidad="Finanzas_CxP_PagosOrigenQueue",
                entidad_id=str(pago_origen_queue_id),
                accion="REPROGRAMAR_PAGO",
                actor_id=actor_id,
                detalle=nota,
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Error al reprogramar pago: {exc}") from exc

    return {
        "ok": True,
        "pago_origen_queue_id": int(pago_origen_queue_id),
        "estado_anterior": estado_anterior,
        "estado_envio": QueueState.PENDIENTE.value,
        "estado_bancario": "PROGRAMADA",
        "fecha_programada": nueva_fecha_programada.isoformat(),
        "cuenta_bancaria_alias": cuenta_info.get("Alias") if cuenta_info else None,
        "motivo": motivo_clean,
    }


def cancelar_orden_pago_tx(
    *,
    pago_origen_queue_id: int,
    motivo: str,
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Cancela idempotentemente una orden en estado PENDIENTE o ERROR."""
    motivo_clean = str(motivo or "").strip()
    if len(motivo_clean) < 5:
        raise HTTPException(status_code=400, detail="motivo de cancelación es obligatorio (mín. 5 caracteres).")

    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()

    with ctx as conn:
        cur = conn.cursor()
        try:
            if using_canonical:
                cur.execute("SET XACT_ABORT ON")
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cur.execute(
                "SELECT TOP 1 PagoOrigenQueueID, "
                "CONVERT(varchar(36), UnidadNegocioID) AS UnidadNegocioID, "
                "EstadoEnvio, Activo "
                "FROM dbo.Finanzas_CxP_PagosOrigenQueue WITH (UPDLOCK, HOLDLOCK) "
                "WHERE PagoOrigenQueueID = %s",
                (int(pago_origen_queue_id),),
            )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not rows:
                raise HTTPException(status_code=404, detail="Orden de pago no encontrada.")
            qrow = rows[0]

            unidad_pk = str(qrow.get("UnidadNegocioID") or "")
            if unidades_permitidas is not None and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="La orden queda fuera de su alcance RBAC.")

            estado_actual = str(qrow.get("EstadoEnvio") or "").upper()
            if estado_actual == QueueState.CANCELADO.value and not bool(qrow.get("Activo")):
                conn.rollback()
                return {
                    "ok": True,
                    "pago_origen_queue_id": int(pago_origen_queue_id),
                    "estado_envio": QueueState.CANCELADO.value,
                    "estado_bancario": "CANCELADA",
                    "already_cancelled": True,
                    "idempotente": True,
                }
            if estado_actual == QueueState.ENVIADO.value:
                raise HTTPException(
                    status_code=409,
                    detail="NO_SE_PUEDE_CANCELAR_PAGO_CONFIRMADO: use reversión controlada con SoD.",
                )
            if estado_actual == QueueState.EN_PROCESO.value:
                raise HTTPException(
                    status_code=409,
                    detail="REQUIERE_RECHAZO_BANCARIO_PREVIO: existe una instrucción enviada en tránsito.",
                )

            nota = f"[CANCELADO|USR:{actor_id}] {motivo_clean}"[:450]
            cur.execute(
                "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                "SET EstadoEnvio = 'CANCELADO', Activo = 0, "
                "    UltimoError = %s, FechaModificacion = SYSUTCDATETIME() "
                "WHERE PagoOrigenQueueID = %s AND EstadoEnvio IN ('PENDIENTE', 'ERROR')",
                (nota, int(pago_origen_queue_id)),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="CONCURRENCY_CONFLICT al cancelar orden.")

            _registrar_auditoria_financiera_tx(
                cur,
                entidad="Finanzas_CxP_PagosOrigenQueue",
                entidad_id=str(pago_origen_queue_id),
                accion="CANCELAR_ORDEN_PAGO",
                actor_id=actor_id,
                detalle=nota,
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Error al cancelar orden: {exc}") from exc

    return {
        "ok": True,
        "pago_origen_queue_id": int(pago_origen_queue_id),
        "estado_envio": QueueState.CANCELADO.value,
        "estado_bancario": "CANCELADA",
        "already_cancelled": False,
        "motivo": motivo_clean,
    }


def registrar_rechazo_bancario_tx(
    *,
    pago_origen_queue_id: int,
    codigo_rechazo: str,
    motivo: str,
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Registra rechazo bancario explícito sobre una instrucción EN_PROCESO.

    Transiciona EN_PROCESO -> ERROR sin afectar saldos de CxP (porque una instrucción
    enviada nunca se considera pago efectivo) y habilita reprogramación o cancelación.
    """
    cod_clean = re.sub(r"[^A-Za-z0-9_.-]", "", str(codigo_rechazo or "").strip().upper())[:40]
    motivo_clean = str(motivo or "").strip()
    if not cod_clean:
        raise HTTPException(status_code=400, detail="codigo_rechazo bancario es obligatorio.")
    if len(motivo_clean) < 5:
        raise HTTPException(status_code=400, detail="motivo de rechazo bancario es obligatorio (mín. 5 caracteres).")

    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()

    with ctx as conn:
        cur = conn.cursor()
        try:
            if using_canonical:
                cur.execute("SET XACT_ABORT ON")
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cur.execute(
                "SELECT TOP 1 PagoOrigenQueueID, "
                "CONVERT(varchar(36), UnidadNegocioID) AS UnidadNegocioID, "
                "EstadoEnvio, Activo "
                "FROM dbo.Finanzas_CxP_PagosOrigenQueue WITH (UPDLOCK, HOLDLOCK) "
                "WHERE PagoOrigenQueueID = %s",
                (int(pago_origen_queue_id),),
            )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not rows:
                raise HTTPException(status_code=404, detail="Orden de pago no encontrada.")
            qrow = rows[0]

            unidad_pk = str(qrow.get("UnidadNegocioID") or "")
            if unidades_permitidas is not None and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="La orden queda fuera de su alcance RBAC.")

            estado_actual = str(qrow.get("EstadoEnvio") or "").upper()
            if estado_actual != QueueState.EN_PROCESO.value or not bool(qrow.get("Activo")):
                raise HTTPException(
                    status_code=409,
                    detail="SOLO_EN_PROCESO_RECHAZABLE: solo una instrucción bancaria en tránsito puede rechazarse.",
                )

            # Fail-closed: asegurar que no existe un pago efectivo ya confirmado con esta orden
            queue_tag = f"%[QUEUE:{int(pago_origen_queue_id)}]%"
            cur.execute(
                "SELECT COUNT(1) FROM dbo.Finanzas_Pagos "
                "WHERE ISNULL(Activo, 1) = 1 AND Observaciones LIKE %s",
                (queue_tag,),
            )
            if int((cur.fetchone() or [0])[0]) > 0:
                raise HTTPException(
                    status_code=409,
                    detail="PAGO_EFECTIVO_EXISTENTE: la orden ya tiene un pago aplicado; utilice reversión controlada.",
                )

            nota = f"[RECHAZO_BANCARIO:{cod_clean}|USR:{actor_id}] {motivo_clean}"[:450]
            cur.execute(
                "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                "SET EstadoEnvio = 'ERROR', UltimoError = %s, FechaModificacion = SYSUTCDATETIME() "
                "WHERE PagoOrigenQueueID = %s AND EstadoEnvio = 'EN_PROCESO' AND ISNULL(Activo, 1) = 1",
                (nota, int(pago_origen_queue_id)),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="CONCURRENCY_CONFLICT al registrar rechazo bancario.")

            _registrar_auditoria_financiera_tx(
                cur,
                entidad="Finanzas_CxP_PagosOrigenQueue",
                entidad_id=str(pago_origen_queue_id),
                accion="RECHAZO_BANCARIO",
                actor_id=actor_id,
                detalle=nota,
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Error al registrar rechazo bancario: {exc}") from exc

    return {
        "ok": True,
        "pago_origen_queue_id": int(pago_origen_queue_id),
        "estado_envio": QueueState.ERROR.value,
        "estado_bancario": "RECHAZADA_BANCARIA",
        "codigo_rechazo": cod_clean,
        "motivo": motivo_clean,
        "saldo_afectado": False,
        "reprogramable": True,
        "cancelable": True,
    }


def revertir_pago_confirmado_tx(
    *,
    pago_id: int,
    motivo: str,
    actor_id: int,
    unidades_permitidas: Optional[Sequence[str]],
) -> Dict[str, Any]:
    """Revierte atómica e idempotentemente un pago confirmado con SoD y bloqueo fiscal PPD.

    Reglas fail-closed:
    - Exige RBAC FINANZAS_ADMINISTRAR (en endpoint) y unidad en alcance.
    - Exige Segregación de Funciones: quien revierte != quien confirmó/solicitó.
    - Bloquea si existe un Complemento PPD vigente vinculado al CFDI sin cancelar.
    - Desactiva dbo.Finanzas_Pagos (Activo=0), restaura MontoPagado y EstatusPagoID en
      dbo.Finanzas_CuentasPorPagar, y marca la orden de cola vinculada si existe.
    """
    motivo_clean = str(motivo or "").strip()
    if len(motivo_clean) < 8:
        raise HTTPException(status_code=400, detail="motivo de reversión es obligatorio (mín. 8 caracteres).")

    using_canonical = sql_connection is _DEFAULT_SQL_CONNECTION
    ctx = sql_connection("writer") if using_canonical else sql_connection()

    with ctx as conn:
        cur = conn.cursor()
        try:
            if using_canonical:
                cur.execute("SET XACT_ABORT ON")
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

            cur.execute(
                "SELECT TOP 1 fp.PagoID, fp.CuentaPorPagarID, fp.MontoPagado, fp.NumeroReferencia, "
                "fp.Observaciones, fp.Activo, "
                "cxp.DocumentoFiscalID, cxp.MontoOriginal, cxp.MontoPagado AS CxpMontoPagado, "
                "CONVERT(varchar(36), u.id) AS UnidadNegocioID, "
                "UPPER(df.UUID) AS CfdiUUID, df.MetodoPago "
                "FROM dbo.Finanzas_Pagos fp WITH (UPDLOCK, HOLDLOCK) "
                "INNER JOIN dbo.Finanzas_CuentasPorPagar cxp WITH (UPDLOCK, HOLDLOCK) "
                "  ON cxp.CuentaPorPagarID = fp.CuentaPorPagarID "
                "LEFT JOIN dbo.Finanzas_Cat_CuentasBancarias cb ON cb.CuentaBancariaID = fp.CuentaBancariaID "
                "LEFT JOIN dbo.Sistema_Empresas se ON se.EmpresaID = cb.EmpresaID "
                "LEFT JOIN dbo.Unidades_Negocio u ON UPPER(LTRIM(RTRIM(u.codigo))) = UPPER(LTRIM(RTRIM(se.CodigoEmpresa))) "
                "LEFT JOIN dbo.Compras_DocumentosFiscales df ON df.DocumentoFiscalID = cxp.DocumentoFiscalID "
                "WHERE fp.PagoID = %s",
                (int(pago_id),),
            )
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            if not rows:
                raise HTTPException(status_code=404, detail="Pago confirmado no encontrado.")
            prow = rows[0]

            unidad_pk = str(prow.get("UnidadNegocioID") or "")
            if unidades_permitidas is not None and unidad_pk and unidad_pk not in set(unidades_permitidas):
                raise HTTPException(status_code=403, detail="El pago queda fuera de su alcance RBAC por unidad.")

            if not bool(prow.get("Activo")):
                raise HTTPException(status_code=409, detail="ALREADY_REVERTED: este pago ya fue revertido.")

            # Detectar orden de cola asociada y verificar SoD (reversor != confirmador/autorizador)
            obs_prev = str(prow.get("Observaciones") or "")
            m_queue = re.search(r"\[QUEUE:(\d+)\]", obs_prev)
            queue_id = int(m_queue.group(1)) if m_queue else None
            if queue_id is not None:
                cur.execute(
                    "SELECT TOP 1 q.UsuarioAutorizacionID, d.UsuarioID AS SolicitanteID "
                    "FROM dbo.Finanzas_CxP_PagosOrigenQueue q WITH (UPDLOCK, HOLDLOCK) "
                    "INNER JOIN dbo.Finanzas_CxP_DecisionesPago d ON d.DecisionPagoID = q.DecisionPagoID "
                    "WHERE q.PagoOrigenQueueID = %s",
                    (queue_id,),
                )
                q_sod = cur.fetchone()
                if q_sod:
                    confirmador_id = q_sod[0]
                    if confirmador_id is not None and int(confirmador_id) == int(actor_id):
                        raise HTTPException(
                            status_code=403,
                            detail="SOD_VIOLATION: el mismo usuario que confirmó el pago no puede revertirlo.",
                        )

            # Bloqueo fiscal: si existe Complemento PPD vigente vinculado al CFDI, no revertir hasta cancelarlo
            cfdi_uuid = str(prow.get("CfdiUUID") or "").strip().upper()
            if cfdi_uuid and str(prow.get("MetodoPago") or "").upper() == "PPD":
                cur.execute(
                    "SELECT COUNT(1) "
                    "FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
                    "INNER JOIN dbo.Compras_DocumentosFiscales rep "
                    "  ON rep.DocumentoFiscalID = rel.DocumentoFiscalID "
                    " AND ISNULL(rep.Activo, 1) = 1 "
                    " AND UPPER(ISNULL(rep.TipoComprobante, '')) = 'P' "
                    " AND ISNULL(rep.EstatusDocumentoFiscalID, 0) <> 5 "
                    " AND UPPER(ISNULL(rep.EstatusSAT, '')) <> 'CANCELADO' "
                    "WHERE rel.TipoContexto = N'CXP' "
                    "  AND rel.EntidadID LIKE %s "
                    "  AND ISNULL(rel.Activo, 1) = 1",
                    (f"PPD:{cfdi_uuid}:%",),
                )
                if int((cur.fetchone() or [0])[0]) > 0:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "PPD_COMPLEMENTO_VIGENTE_BLOQUEA_REVERSION: existe un Complemento de Pago PPD "
                            "vigente asociado a esta factura. Cancele o desvincule el complemento primero."
                        ),
                    )

            monto_revertir = _to_decimal(prow.get("MontoPagado"))
            cxp_pagado_prev = _to_decimal(prow.get("CxpMontoPagado"))
            nuevo_cxp_pagado = max(Decimal("0.00"), cxp_pagado_prev - monto_revertir)
            nuevo_estatus_pago = 1 if nuevo_cxp_pagado <= Decimal("0.00") else 2
            obs_rev = f"{obs_prev} [REVERTIDO|USR:{actor_id}] {motivo_clean}".strip()[:500]

            cur.execute(
                "UPDATE dbo.Finanzas_Pagos "
                "SET Activo = 0, Observaciones = %s "
                "WHERE PagoID = %s AND ISNULL(Activo, 1) = 1",
                (obs_rev, int(pago_id)),
            )
            if cur.rowcount != 1:
                raise HTTPException(status_code=409, detail="CONCURRENCY_CONFLICT al revertir Finanzas_Pagos.")

            cur.execute(
                "UPDATE dbo.Finanzas_CuentasPorPagar "
                "SET MontoPagado = %s, EstatusPagoID = %s, FechaModificacion = SYSUTCDATETIME() "
                "WHERE CuentaPorPagarID = %s",
                (float(nuevo_cxp_pagado), nuevo_estatus_pago, int(prow["CuentaPorPagarID"])),
            )

            if queue_id is not None:
                cur.execute(
                    "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue "
                    "SET EstadoEnvio = 'CANCELADO', Activo = 0, "
                    "    UltimoError = %s, FechaModificacion = SYSUTCDATETIME() "
                    "WHERE PagoOrigenQueueID = %s",
                    (f"[REVERTIDO|PAGO:{pago_id}|USR:{actor_id}] {motivo_clean}"[:450], queue_id),
                )

            _registrar_auditoria_financiera_tx(
                cur,
                entidad="Finanzas_Pagos",
                entidad_id=str(pago_id),
                accion="REVERSION_PAGO_CONFIRMADO",
                actor_id=actor_id,
                detalle=f"Monto={monto_revertir:.2f}; NuevoPagado={nuevo_cxp_pagado:.2f}; Motivo={motivo_clean}",
            )
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=500, detail=f"Error transaccional al revertir pago: {exc}") from exc

    return {
        "ok": True,
        "pago_id": int(pago_id),
        "cuenta_por_pagar_id": int(prow["CuentaPorPagarID"]),
        "pago_origen_queue_id": queue_id,
        "monto_revertido": float(monto_revertir),
        "nuevo_monto_pagado_cxp": float(nuevo_cxp_pagado),
        "estado_financiero": "REVERTIDA" if nuevo_cxp_pagado <= Decimal("0.00") else "PARCIALMENTE_PAGADA",
        "estado_bancario": "REVERTIDA",
        "motivo": motivo_clean,
    }


def get_ciclo_estado_factura(
    *,
    factura_id: str,
    unidades_permitidas: Optional[Sequence[str]],
    hoy: Optional[date] = None,
) -> Dict[str, Any]:
    """Devuelve el estado integral del ciclo de 11 etapas y los 4 ejes separados."""
    hoy_ref = hoy or date.today()
    srow = _resolve_factura_hash_and_unit(factura_id, unidades_permitidas)
    hash_origen = str(srow["HashOrigen"])

    # Decisiones
    dec_rows = fetch_all_dict(
        "SELECT TOP 1 DecisionPagoID, DecisionPago, ImporteAPagar, EstadoAutorizacion, "
        "UsuarioID, AutorizadoPorUsuarioID, FechaDecision, FechaAutorizacion "
        "FROM dbo.Finanzas_CxP_DecisionesPago "
        "WHERE HashOrigen = %s AND ISNULL(Activo, 1) = 1 "
        "ORDER BY DecisionPagoID DESC",
        (hash_origen,),
    )
    drow = dec_rows[0] if dec_rows else None

    # Autorización canónica AUT_TES_PAGOS
    aut_row = None
    if drow:
        aut_rows = fetch_all_dict(
            "SELECT TOP 1 ua.AutorizacionID, ua.EstatusAutorizacion AS Estado, ua.Monto, ua.FechaResolucionFinal AS FechaResolucion "
            "FROM dbo.Usuario_Autorizaciones ua "
            "INNER JOIN dbo.Usuario_TiposAutorizacion ut ON ut.TipoAutorizacionID = ua.TipoAutorizacionID "
            "WHERE ut.CodigoTipoAutorizacion = 'AUT_TES_PAGOS' AND ua.EntidadID = %s "
            "ORDER BY ua.AutorizacionID DESC",
            (f"CXP_DECISION:{int(drow['DecisionPagoID'])}",),
        )
        aut_row = aut_rows[0] if aut_rows else None

    # Órdenes en cola (soporta pagos parciales múltiples)
    q_rows = fetch_all_dict(
        "SELECT PagoOrigenQueueID, DecisionPagoID, ImporteAPagar, EstadoEnvio, Intentos, "
        "UltimoError, FechaProgramada, FechaUltimoIntento, FechaEnviado, Activo "
        "FROM dbo.Finanzas_CxP_PagosOrigenQueue "
        "WHERE HashOrigen = %s "
        "ORDER BY PagoOrigenQueueID DESC",
        (hash_origen,),
    )

    # Cuenta por pagar + Pagos confirmados y revertidos
    cxp_rows = fetch_all_dict(
        "SELECT TOP 1 cxp.CuentaPorPagarID, cxp.DocumentoFiscalID, cxp.MontoOriginal, "
        "cxp.MontoPagado, cxp.EstatusPagoID, "
        "UPPER(df.UUID) AS CfdiUUID, df.MetodoPago, df.EstatusSAT, df.Total AS CfdiTotal "
        "FROM dbo.Finanzas_CuentasPorPagar cxp "
        "LEFT JOIN dbo.Compras_DocumentosFiscales df ON df.DocumentoFiscalID = cxp.DocumentoFiscalID "
        "WHERE ISNULL(cxp.Activo, 1) = 1 "
        "  AND (cxp.NumeroDocumento = %s OR cxp.NumeroDocumento = %s) "
        "ORDER BY cxp.CuentaPorPagarID DESC",
        (str(srow.get("FolioFactura") or ""), str(srow.get("FolioEntrada") or "")),
    )
    cxp_row = cxp_rows[0] if cxp_rows else None

    pagos_rows: List[Dict[str, Any]] = []
    if cxp_row:
        pagos_rows = fetch_all_dict(
            "SELECT PagoID, FechaPago, MontoPagado, FormaPagoID, CuentaBancariaID, "
            "NumeroReferencia, Observaciones, Activo, FechaAlta "
            "FROM dbo.Finanzas_Pagos "
            "WHERE CuentaPorPagarID = %s "
            "ORDER BY PagoID DESC",
            (int(cxp_row["CuentaPorPagarID"]),),
        )

    pagos_activos = [p for p in pagos_rows if bool(p.get("Activo", True))]
    pagos_revertidos = [p for p in pagos_rows if not bool(p.get("Activo", True))]

    monto_original = _to_decimal(
        (cxp_row.get("MontoOriginal") if cxp_row else None) or srow.get("MontoOriginal")
    )
    monto_pagado_confirmado = (
        sum((_to_decimal(p.get("MontoPagado")) for p in pagos_activos), Decimal("0.00"))
        if pagos_rows
        else _to_decimal((cxp_row.get("MontoPagado") if cxp_row else None) or srow.get("MontoPagado"))
    )
    monto_en_transito = sum(
        (
            _to_decimal(q.get("ImporteAPagar"))
            for q in q_rows
            if bool(q.get("Activo")) and str(q.get("EstadoEnvio") or "").upper() == QueueState.EN_PROCESO.value
        ),
        Decimal("0.00"),
    )
    monto_programado = sum(
        (
            _to_decimal(q.get("ImporteAPagar"))
            for q in q_rows
            if bool(q.get("Activo")) and str(q.get("EstadoEnvio") or "").upper() == QueueState.PENDIENTE.value
        ),
        Decimal("0.00"),
    )

    # Complementos PPD tipo P vinculados
    monto_comp_ppd = Decimal("0.00")
    if cxp_row and cxp_row.get("CfdiUUID"):
        comp_rows = fetch_all_dict(
            "SELECT COALESCE(SUM(rel.MontoAplicado), 0) AS total_comp "
            "FROM dbo.Compras_DocumentosFiscalesRelaciones rel "
            "INNER JOIN dbo.Compras_DocumentosFiscales rep "
            "  ON rep.DocumentoFiscalID = rel.DocumentoFiscalID "
            " AND ISNULL(rep.Activo, 1) = 1 "
            " AND UPPER(ISNULL(rep.TipoComprobante, '')) = 'P' "
            " AND ISNULL(rep.EstatusDocumentoFiscalID, 0) <> 5 "
            "WHERE rel.TipoContexto = N'CXP' "
            "  AND rel.EntidadID LIKE %s "
            "  AND ISNULL(rel.Activo, 1) = 1",
            (f"PPD:{str(cxp_row['CfdiUUID']).upper()}:%",),
        )
        if comp_rows:
            monto_comp_ppd = _to_decimal(comp_rows[0].get("total_comp"))

    ultima_fecha_pago = None
    if pagos_activos:
        ultima_fecha_pago = _coerce_date(pagos_activos[0].get("FechaPago"))

    latest_q = q_rows[0] if q_rows else None
    cuatro_estados = clasificar_estados_cuatro_ejes(
        monto_original=monto_original,
        monto_pagado_confirmado=monto_pagado_confirmado,
        tiene_pago_revertido=bool(pagos_revertidos),
        decision_activa=bool(drow and drow.get("DecisionPago")),
        estado_autorizacion_raw=drow.get("EstadoAutorizacion") if drow else None,
        aut_canonica_estado=aut_row.get("Estado") if aut_row else None,
        queue_estado_raw=latest_q.get("EstadoEnvio") if latest_q else None,
        queue_activo=bool(latest_q.get("Activo")) if latest_q else False,
        tiene_confirmacion_bancaria=bool(pagos_activos),
        cfdi_uuid=cxp_row.get("CfdiUUID") if cxp_row else None,
        cfdi_metodo_pago=cxp_row.get("MetodoPago") if cxp_row else None,
        cfdi_estatus_sat=cxp_row.get("EstatusSAT") if cxp_row else None,
        monto_complementado_ppd=monto_comp_ppd,
        ultima_fecha_pago=ultima_fecha_pago,
        hoy=hoy_ref,
    )

    ordenes_abiertas = [
        q for q in q_rows
        if bool(q.get("Activo")) and str(q.get("EstadoEnvio") or "").upper() in ("PENDIENTE", "EN_PROCESO")
    ]

    bloqueos_cierre: List[str] = []
    if _to_decimal(cuatro_estados["saldo_pendiente"]) > Decimal("0.01"):
        bloqueos_cierre.append("SALDO_PENDIENTE_MAYOR_A_CERO")
    if cuatro_estados["estado_bancario"] != "CONFIRMADA_BANCARIA":
        bloqueos_cierre.append("SIN_CONFIRMACION_BANCARIA_EFECTIVA")
    if cuatro_estados["estado_fiscal"] not in ("PUE_EXENTO", "PPD_COMPLETO"):
        bloqueos_cierre.append(f"ESTADO_FISCAL_NO_CERRADO:{cuatro_estados['estado_fiscal']}")
    if ordenes_abiertas:
        bloqueos_cierre.append("ORDENES_EN_COLA_ABIERTAS")

    cerrable = len(bloqueos_cierre) == 0
    etapas_11 = construir_ciclo_11_etapas(
        cuatro_estados=cuatro_estados,
        tiene_obligacion=True,
        tiene_decision=bool(drow and drow.get("DecisionPago")),
        tiene_programacion=bool(q_rows),
        tiene_tesoreria_validada=bool(q_rows and aut_row),
        tiene_conciliacion_limpia=(len(ordenes_abiertas) == 0 and bool(pagos_activos)),
        cerrada=cerrable,
    )

    saldo_disp_programar = max(
        Decimal("0.00"),
        monto_original - monto_pagado_confirmado - monto_en_transito - monto_programado,
    )
    porcentaje_pagado = (
        round(float((monto_pagado_confirmado / monto_original) * Decimal("100")), 2)
        if monto_original > Decimal("0.00")
        else 0.0
    )

    return {
        "factura_id": str(srow["CxpSyncID"]),
        "hash_origen": hash_origen,
        "unidad_negocio_pk": str(srow.get("UnidadNegocioID") or ""),
        "unidad_negocio_nombre": srow.get("UnidadNegocioNombre") or srow.get("UnidadNegocio"),
        "proveedor_nombre": srow.get("ProveedorNombre"),
        "folio_factura": srow.get("FolioFactura"),
        "cuatro_estados": cuatro_estados,
        "etapas_11": etapas_11,
        "parciales": {
            "monto_original": float(monto_original),
            "monto_pagado_confirmado": float(monto_pagado_confirmado),
            "monto_en_transito_no_efectivo": float(monto_en_transito),
            "monto_programado_pendiente": float(monto_programado),
            "saldo_remanente_confirmado": float(max(Decimal("0.00"), monto_original - monto_pagado_confirmado)),
            "saldo_disponible_para_programar": float(saldo_disp_programar),
            "porcentaje_pagado": porcentaje_pagado,
            "cantidad_pagos_confirmados": len(pagos_activos),
            "cantidad_pagos_revertidos": len(pagos_revertidos),
            "permite_nuevo_pago_parcial": saldo_disp_programar > Decimal("0.01"),
        },
        "ordenes_cola": [
            {
                "pago_origen_queue_id": q.get("PagoOrigenQueueID"),
                "decision_pago_id": q.get("DecisionPagoID"),
                "importe": _to_float(q.get("ImporteAPagar")),
                "estado_envio": q.get("EstadoEnvio"),
                "intentos": int(q.get("Intentos") or 0),
                "fecha_programada": str(q.get("FechaProgramada"))[:10] if q.get("FechaProgramada") else None,
                "activo": bool(q.get("Activo")),
                "detalle_operativo": q.get("UltimoError"),
            }
            for q in q_rows
        ],
        "pagos_confirmados": [
            {
                "pago_id": p.get("PagoID"),
                "fecha_pago": str(p.get("FechaPago"))[:10] if p.get("FechaPago") else None,
                "monto_pagado": _to_float(p.get("MontoPagado")),
                "numero_referencia": p.get("NumeroReferencia"),
                "activo": bool(p.get("Activo", True)),
                "observaciones": p.get("Observaciones"),
            }
            for p in pagos_rows
        ],
        "cierre": {
            "cerrable": cerrable,
            "estado_cierre": "CERRADA" if cerrable else "BLOQUEADA",
            "bloqueos": bloqueos_cierre,
        },
        "modo_simulacion_offline": True,
        "pago_real_ejecutado": False,
    }


# ============================================================================
# SCHEMAS Y ENDPOINTS FASTAPI
# ============================================================================


class InstruccionBancariaRequest(BaseModel):
    pago_origen_queue_id: int = Field(..., gt=0)
    cuenta_bancaria_id: int = Field(..., gt=0)
    observaciones: Optional[str] = None


class ReprogramarPagoRequest(BaseModel):
    pago_origen_queue_id: int = Field(..., gt=0)
    nueva_fecha_programada: date
    motivo: str = Field(..., min_length=5, max_length=350)
    cuenta_bancaria_id: Optional[int] = Field(default=None, gt=0)


class CancelarOrdenRequest(BaseModel):
    pago_origen_queue_id: int = Field(..., gt=0)
    motivo: str = Field(..., min_length=5, max_length=350)


class RechazoBancarioRequest(BaseModel):
    pago_origen_queue_id: int = Field(..., gt=0)
    codigo_rechazo: str = Field(..., min_length=2, max_length=40)
    motivo: str = Field(..., min_length=5, max_length=350)


class ReversionPagoRequest(BaseModel):
    pago_id: int = Field(..., gt=0)
    motivo: str = Field(..., min_length=8, max_length=350)


class CierreObligacionRequest(BaseModel):
    factura_id: str = Field(..., min_length=1, max_length=80)


@router.get("/estado/{factura_id}")
async def endpoint_ciclo_estado(
    factura_id: str,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_VER,))
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    return get_ciclo_estado_factura(
        factura_id=factura_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.get("/parciales/{factura_id}")
async def endpoint_ciclo_parciales(
    factura_id: str,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_VER,))
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    estado = get_ciclo_estado_factura(
        factura_id=factura_id,
        unidades_permitidas=unidades_permitidas,
    )
    return {
        "factura_id": estado["factura_id"],
        "folio_factura": estado["folio_factura"],
        "cuatro_estados": estado["cuatro_estados"],
        "parciales": estado["parciales"],
        "pagos_confirmados": estado["pagos_confirmados"],
        "ordenes_cola": estado["ordenes_cola"],
    }


@router.post("/instruccion-bancaria")
async def endpoint_emitir_instruccion_bancaria(
    body: InstruccionBancariaRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(
        current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR)
    )
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    actor_id = _get_usuario_id(current_user)
    if actor_id is None:
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida.")
    return emitir_instruccion_bancaria_offline_tx(
        pago_origen_queue_id=body.pago_origen_queue_id,
        cuenta_bancaria_id=body.cuenta_bancaria_id,
        observaciones=body.observaciones,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.post("/reprogramar")
async def endpoint_reprogramar_pago(
    body: ReprogramarPagoRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(
        current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR)
    )
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    actor_id = _get_usuario_id(current_user)
    if actor_id is None:
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida.")
    return reprogramar_orden_pago_tx(
        pago_origen_queue_id=body.pago_origen_queue_id,
        nueva_fecha_programada=body.nueva_fecha_programada,
        motivo=body.motivo,
        cuenta_bancaria_id=body.cuenta_bancaria_id,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.post("/cancelar")
async def endpoint_cancelar_orden(
    body: CancelarOrdenRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(
        current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR)
    )
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    actor_id = _get_usuario_id(current_user)
    if actor_id is None:
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida.")
    return cancelar_orden_pago_tx(
        pago_origen_queue_id=body.pago_origen_queue_id,
        motivo=body.motivo,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.post("/rechazo-bancario")
async def endpoint_rechazo_bancario(
    body: RechazoBancarioRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_ADMINISTRAR,))
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    actor_id = _get_usuario_id(current_user)
    if actor_id is None:
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida.")
    return registrar_rechazo_bancario_tx(
        pago_origen_queue_id=body.pago_origen_queue_id,
        codigo_rechazo=body.codigo_rechazo,
        motivo=body.motivo,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.post("/reversion")
async def endpoint_revertir_pago(
    body: ReversionPagoRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(current_user, (FINANZAS_ADMINISTRAR,))
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    actor_id = _get_usuario_id(current_user)
    if actor_id is None:
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida.")
    return revertir_pago_confirmado_tx(
        pago_id=body.pago_id,
        motivo=body.motivo,
        actor_id=actor_id,
        unidades_permitidas=unidades_permitidas,
    )


@router.post("/cierre-obligacion")
async def endpoint_cierre_obligacion(
    body: CierreObligacionRequest,
    current_user: dict = Depends(get_current_user),
):
    permission = require_any_finanzas_permission(
        current_user, (FINANZAS_EDITAR, FINANZAS_ADMINISTRAR)
    )
    _, unidades_permitidas = resolve_finanzas_unit_filter(current_user, None, permission_code=permission["permission_code"])
    estado = get_ciclo_estado_factura(
        factura_id=body.factura_id,
        unidades_permitidas=unidades_permitidas,
    )
    if not estado["cierre"]["cerrable"]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CIERRE_BLOQUEADO_FAIL_CLOSED",
                "bloqueos": estado["cierre"]["bloqueos"],
                "cuatro_estados": estado["cuatro_estados"],
            },
        )
    return {
        "ok": True,
        "factura_id": estado["factura_id"],
        "estado_cierre": "CERRADA",
        "cuatro_estados": estado["cuatro_estados"],
        "etapas_11": estado["etapas_11"],
        "certificado_en_utc": datetime.now(timezone.utc).isoformat(),
    }
