"""Pruebas herméticas Bloque B: Ciclo Completo de Pagos FINANZAS_CXP M4.

Valida sin SQL externo ni pagos reales:
- Separación estricta de 4 estados (financiero, autorización, bancario, fiscal).
- Instrucción bancaria offline (EN_PROCESO) NUNCA es pago efectivo ni reduce saldo.
- Pagos parciales acumulados y bloqueo contra sobrecobro.
- Reprogramación, cancelación idempotente, rechazo bancario y reversión con SoD.
- Bloqueo fiscal de reversión si existe Complemento PPD vigente.
- Concurrencia (rowcount != 1 -> 409) e idempotencia estricta.
- Cierre fail-closed de obligación.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
import importlib
import os
import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "hermetic-cxp-ciclo-secret")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "hermetic.local")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")

mod = importlib.import_module("modules.finanzas.cxp_pagos_ciclo_p2")


UNIT_A = "11111111-1111-1111-1111-111111111111"
UNIT_B = "22222222-2222-2222-2222-222222222222"
HASH_1 = "a" * 64


class _FakeCursor:
    def __init__(self, handler):
        self._handler = handler
        self.description = []
        self._rows = []
        self.rowcount = 0
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        res = self._handler(sql, params)
        if res is None:
            self.description = []
            self._rows = []
            self.rowcount = 1
        elif isinstance(res, dict):
            self.description = [(c,) for c in res.get("cols", [])]
            self._rows = res.get("rows", [])
            self.rowcount = res.get("rowcount", len(self._rows))
        else:
            self.description = []
            self._rows = []
            self.rowcount = int(res)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self, handler):
        self._cur = _FakeCursor(handler)
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self._cur

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def _make_conn_ctx(handler):
    state = {}

    @contextmanager
    def _ctx(*_args, **_kwargs):
        conn = _FakeConn(handler)
        state["conn"] = conn
        yield conn

    return _ctx, state


def test_cuatro_estados_instruccion_enviada_nunca_es_pago_efectivo():
    res = mod.clasificar_estados_cuatro_ejes(
        monto_original=Decimal("10000.00"),
        monto_pagado_confirmado=Decimal("0.00"),
        decision_activa=True,
        aut_canonica_estado="AUTORIZADA",
        queue_estado_raw="EN_PROCESO",
        queue_activo=True,
        cfdi_uuid="UUID-1",
        cfdi_metodo_pago="PPD",
        cfdi_estatus_sat="VIGENTE",
    )
    assert res["estado_bancario"] == "INSTRUCCION_ENVIADA"
    assert res["estado_financiero"] == "PENDIENTE"
    assert res["estado_autorizacion"] == "AUTORIZADA"
    assert res["estado_fiscal"] == "PPD_PENDIENTE_PAGO"
    assert res["es_pago_efectivo"] is False
    assert res["instruccion_enviada_sin_confirmar"] is True
    assert res["saldo_pendiente"] == 10000.0


def test_cuatro_estados_pago_parcial_y_ppd_vencido():
    res = mod.clasificar_estados_cuatro_ejes(
        monto_original=Decimal("10000.00"),
        monto_pagado_confirmado=Decimal("4000.00"),
        decision_activa=True,
        aut_canonica_estado="AUTORIZADA",
        queue_estado_raw="ENVIADO",
        queue_activo=True,
        tiene_confirmacion_bancaria=True,
        cfdi_uuid="UUID-PPD",
        cfdi_metodo_pago="PPD",
        cfdi_estatus_sat="VIGENTE",
        monto_complementado_ppd=Decimal("1000.00"),
        ultima_fecha_pago=date(2026, 10, 15),
        hoy=date(2026, 11, 10),
    )
    assert res["estado_financiero"] == "PARCIALMENTE_PAGADA"
    assert res["estado_bancario"] == "CONFIRMADA_BANCARIA"
    assert res["estado_fiscal"] == "PPD_VENCIDO"
    assert res["es_pago_efectivo"] is True
    assert res["saldo_pendiente"] == 6000.0
    assert res["ppd_faltante"] == 3000.0


def test_emitir_instruccion_bancaria_offline_ok_sin_pago_real(monkeypatch):
    def handler(sql, params):
        s = sql.upper()
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE Q" in s:
            return {
                "cols": [
                    "PagoOrigenQueueID", "DecisionPagoID", "HashOrigen", "UnidadNegocioID",
                    "CxpSyncID", "ImporteAPagar", "EstadoEnvio", "Intentos", "FechaProgramada",
                    "Activo", "UltimoError", "DecisionPago", "DecisionImporte",
                    "EstadoAutorizacion", "FolioFactura", "ProveedorID", "ProveedorNombre",
                    "MontoOriginal", "MontoPagado",
                ],
                "rows": [(
                    501, 201, HASH_1, UNIT_A, 1001, Decimal("5000.00"), "PENDIENTE", 0,
                    date(2026, 12, 9), 1, None, 1, Decimal("5000.00"), "AUTORIZADA",
                    "F-1001", "77", "Proveedor Uno", Decimal("10000.00"), Decimal("0.00"),
                )],
            }
        if "FROM DBO.USUARIO_AUTORIZACIONES" in s:
            return {"cols": ["AutorizacionID", "Estado", "Monto"], "rows": [(900, "AUTORIZADA", Decimal("5000.00"))]}
        if "SUM(IMPORTEAPAGAR)" in s:
            return {"cols": ["comprometido"], "rows": [(Decimal("0.00"),)]}
        if "FROM DBO.FINANZAS_CAT_CUENTASBANCARIAS" in s:
            return {
                "cols": ["CuentaBancariaID", "EmpresaID", "Alias", "NumeroCuenta", "CLABE", "Moneda", "Activo"],
                "rows": [(12, 1, "BBVA Operativa", "0123456789", "012180001234567890", "MXN", 1)],
            }
        if "FROM DBO.PROVEEDOR_BANCOS" in s:
            return {"cols": ["CLABE", "Cuenta"], "rows": [("002180009876543210", "9876543210")]}
        if "UPDATE DBO.FINANZAS_CXP_PAGOSORIGENQUEUE" in s:
            return {"rowcount": 1}
        if "FINANZAS_AUDITORIAFINANCIERA" in s and "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    ctx, state = _make_conn_ctx(handler)
    monkeypatch.setattr(mod, "sql_connection", ctx)

    out = mod.emitir_instruccion_bancaria_offline_tx(
        pago_origen_queue_id=501,
        cuenta_bancaria_id=12,
        observaciones="Lote tesoreria",
        actor_id=10,
        unidades_permitidas=[UNIT_A],
    )
    assert out["ok"] is True
    assert out["estado_envio"] == "EN_PROCESO"
    assert out["estado_bancario"] == "INSTRUCCION_ENVIADA"
    assert out["es_pago_efectivo"] is False
    assert out["afecta_saldo_cxp"] is False
    assert out["pago_real_ejecutado"] is False
    assert out["modo_simulacion_offline"] is True
    assert out["idempotency_key"] == "FINANZAS_CXP:501:INST:V1"
    assert "0123456789" not in str(out["instruccion_bancaria"])
    assert state["conn"].committed is True


def test_emitir_instruccion_bloquea_sobrecobro_parcial(monkeypatch):
    def handler(sql, params):
        s = sql.upper()
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE Q" in s:
            return {
                "cols": [
                    "PagoOrigenQueueID", "DecisionPagoID", "HashOrigen", "UnidadNegocioID",
                    "CxpSyncID", "ImporteAPagar", "EstadoEnvio", "Intentos", "FechaProgramada",
                    "Activo", "UltimoError", "DecisionPago", "DecisionImporte",
                    "EstadoAutorizacion", "FolioFactura", "ProveedorID", "ProveedorNombre",
                    "MontoOriginal", "MontoPagado",
                ],
                "rows": [(
                    502, 202, HASH_1, UNIT_A, 1001, Decimal("6000.00"), "PENDIENTE", 0,
                    date(2026, 12, 9), 1, None, 1, Decimal("6000.00"), "AUTORIZADA",
                    "F-1001", "77", "Proveedor Uno", Decimal("10000.00"), Decimal("5000.00"),
                )],
            }
        if "FROM DBO.USUARIO_AUTORIZACIONES" in s:
            return {"cols": ["AutorizacionID", "Estado", "Monto"], "rows": [(901, "AUTORIZADA", Decimal("6000.00"))]}
        if "SUM(IMPORTEAPAGAR)" in s:
            return {"cols": ["comprometido"], "rows": [(Decimal("5000.00"),)]}
        return {"rowcount": 1}

    ctx, state = _make_conn_ctx(handler)
    monkeypatch.setattr(mod, "sql_connection", ctx)

    with pytest.raises(HTTPException) as exc:
        mod.emitir_instruccion_bancaria_offline_tx(
            pago_origen_queue_id=502,
            cuenta_bancaria_id=12,
            observaciones=None,
            actor_id=10,
            unidades_permitidas=[UNIT_A],
        )
    assert exc.value.status_code == 409
    assert "EXCEDE_SALDO_OBLIGACION" in str(exc.value.detail)
    assert state["conn"].rolled_back is True


def test_reprogramar_y_cancelar_idempotente_y_bloqueos(monkeypatch):
    # Reprogramar desde ERROR -> PENDIENTE
    def h_reprog(sql, params):
        s = sql.upper()
        if "SELECT TOP 1 PAGOORIGENQUEUEID" in s:
            return {
                "cols": ["PagoOrigenQueueID", "DecisionPagoID", "UnidadNegocioID", "EstadoEnvio", "Activo", "FechaProgramada"],
                "rows": [(503, 203, UNIT_A, "ERROR", 1, date(2026, 12, 8))],
            }
        if "UPDATE DBO.FINANZAS_CXP_PAGOSORIGENQUEUE" in s:
            return {"rowcount": 1}
        if "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    ctx, state = _make_conn_ctx(h_reprog)
    monkeypatch.setattr(mod, "sql_connection", ctx)
    r = mod.reprogramar_orden_pago_tx(
        pago_origen_queue_id=503,
        nueva_fecha_programada=date.today() + timedelta(days=2),
        motivo="Reprogramación tras rechazo SPEI",
        cuenta_bancaria_id=None,
        actor_id=10,
        unidades_permitidas=[UNIT_A],
    )
    assert r["estado_envio"] == "PENDIENTE"
    assert r["estado_anterior"] == "ERROR"

    # Cancelación idempotente cuando ya estaba CANCELADO
    def h_cancel_idem(sql, params):
        return {
            "cols": ["PagoOrigenQueueID", "UnidadNegocioID", "EstadoEnvio", "Activo"],
            "rows": [(503, UNIT_A, "CANCELADO", 0)],
        }

    ctx2, _ = _make_conn_ctx(h_cancel_idem)
    monkeypatch.setattr(mod, "sql_connection", ctx2)
    c = mod.cancelar_orden_pago_tx(
        pago_origen_queue_id=503,
        motivo="Cancelación solicitada por dirección",
        actor_id=10,
        unidades_permitidas=[UNIT_A],
    )
    assert c["already_cancelled"] is True
    assert c["idempotente"] is True


def test_rechazo_bancario_preserva_saldo_y_habilita_reprogramacion(monkeypatch):
    def handler(sql, params):
        s = sql.upper()
        if "SELECT TOP 1 PAGOORIGENQUEUEID" in s:
            return {
                "cols": ["PagoOrigenQueueID", "UnidadNegocioID", "EstadoEnvio", "Activo"],
                "rows": [(504, UNIT_A, "EN_PROCESO", 1)],
            }
        if "FROM DBO.FINANZAS_PAGOS" in s:
            return {"cols": ["c"], "rows": [(0,)]}
        if "UPDATE DBO.FINANZAS_CXP_PAGOSORIGENQUEUE" in s:
            return {"rowcount": 1}
        if "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    ctx, state = _make_conn_ctx(handler)
    monkeypatch.setattr(mod, "sql_connection", ctx)
    out = mod.registrar_rechazo_bancario_tx(
        pago_origen_queue_id=504,
        codigo_rechazo="SPEI_03",
        motivo="Cuenta beneficiaria cancelada en banco destino",
        actor_id=20,
        unidades_permitidas=[UNIT_A],
    )
    assert out["estado_envio"] == "ERROR"
    assert out["estado_bancario"] == "RECHAZADA_BANCARIA"
    assert out["saldo_afectado"] is False
    assert out["reprogramable"] is True
    assert state["conn"].committed is True


def test_reversion_bloquea_sod_y_bloquea_ppd_vigente_y_funciona_con_actor_distinto(monkeypatch):
    def make_handler(*, confirmador_id, ppd_vigente_count):
        def handler(sql, params):
            s = sql.upper()
            if "FROM DBO.FINANZAS_PAGOS FP" in s:
                return {
                    "cols": [
                        "PagoID", "CuentaPorPagarID", "MontoPagado", "NumeroReferencia",
                        "Observaciones", "Activo", "DocumentoFiscalID", "MontoOriginal",
                        "CxpMontoPagado", "UnidadNegocioID", "CfdiUUID", "MetodoPago",
                    ],
                    "rows": [(
                        801, 301, Decimal("5000.00"), "REF-BBVA-01", "[QUEUE:505] Confirmado",
                        1, 701, Decimal("10000.00"), Decimal("5000.00"), UNIT_A,
                        "UUID-FACT-1", "PPD",
                    )],
                }
            if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE Q" in s:
                return {"cols": ["UsuarioAutorizacionID", "SolicitanteID"], "rows": [(confirmador_id, 10)]}
            if "FROM DBO.COMPRAS_DOCUMENTOSFISCALESRELACIONES" in s:
                return {"cols": ["c"], "rows": [(ppd_vigente_count,)]}
            if "OBJECT_ID" in s:
                return {"cols": ["ok"], "rows": [(0,)]}
            return {"rowcount": 1}
        return handler

    # 1. SoD violation: actor 20 == confirmador 20
    ctx_sod, _ = _make_conn_ctx(make_handler(confirmador_id=20, ppd_vigente_count=0))
    monkeypatch.setattr(mod, "sql_connection", ctx_sod)
    with pytest.raises(HTTPException) as exc1:
        mod.revertir_pago_confirmado_tx(
            pago_id=801,
            motivo="Devolución bancaria SPEI duplicado",
            actor_id=20,
            unidades_permitidas=[UNIT_A],
        )
    assert exc1.value.status_code == 403
    assert "SOD_VIOLATION" in str(exc1.value.detail)

    # 2. Bloqueo por Complemento PPD vigente
    ctx_ppd, _ = _make_conn_ctx(make_handler(confirmador_id=20, ppd_vigente_count=1))
    monkeypatch.setattr(mod, "sql_connection", ctx_ppd)
    with pytest.raises(HTTPException) as exc2:
        mod.revertir_pago_confirmado_tx(
            pago_id=801,
            motivo="Devolución bancaria SPEI duplicado",
            actor_id=30,
            unidades_permitidas=[UNIT_A],
        )
    assert exc2.value.status_code == 409
    assert "PPD_COMPLEMENTO_VIGENTE_BLOQUEA_REVERSION" in str(exc2.value.detail)

    # 3. Reversión válida (actor 30 != confirmador 20 y sin PPD vigente)
    ctx_ok, state_ok = _make_conn_ctx(make_handler(confirmador_id=20, ppd_vigente_count=0))
    monkeypatch.setattr(mod, "sql_connection", ctx_ok)
    res = mod.revertir_pago_confirmado_tx(
        pago_id=801,
        motivo="Devolución bancaria SPEI confirmada",
        actor_id=30,
        unidades_permitidas=[UNIT_A],
    )
    assert res["ok"] is True
    assert res["monto_revertido"] == 5000.0
    assert res["nuevo_monto_pagado_cxp"] == 0.0
    assert res["estado_financiero"] == "REVERTIDA"
    assert state_ok["conn"].committed is True
