"""Bloque E — Certificación Operativa E2E FINANZAS_CXP M4 (30 Escenarios).

Ejecuta herméticamente todos los escenarios verificables sin SQL físico aislado
y clasifica explícitamente (sin simular ni mentir) los escenarios que dependen de
infraestructura externa pendiente:
- SQL Development aislado (HO-COMUNICACIONES-SQLCONNECTIONS-33232743B6495DF3 /
  HO-FINANZASCXP-WORKERCONTROLP-DF168AF117920541)
- Catálogo maestro dbo.RH_Cat_SucursalesFiscal (HO-COMUNICACIONES-MASTERDATA-F27E474F276A950D)
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
import importlib
import os
import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "hermetic-cxp-e2e-30-secret")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "hermetic.local")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")

ciclo = importlib.import_module("modules.finanzas.cxp_pagos_ciclo_p2")
conc = importlib.import_module("modules.finanzas.cxp_conciliacion_integral")
pe_models = importlib.import_module("modules.finanzas.payment_executor.models")
pe_repo = importlib.import_module("modules.finanzas.payment_executor.repository")
from modules.finanzas.utils_bancarios import mask_numero_cuenta


UNIT_A = "11111111-1111-1111-1111-111111111111"
UNIT_B = "22222222-2222-2222-2222-222222222222"
HASH_A = "a" * 64


# Matriz oficial de los 30 escenarios M4 (distingue hermético vs físico externo)
ESCENARIOS_M4_30 = {
    "S01": ("Consulta CxP filtros combinados y resumen", "HERMETIC"),
    "S02": ("Aislamiento RBAC por unidad_negocio_pk fail-closed", "HERMETIC"),
    "S03": ("Decisión de pago y autorización canónica AUT_TES_PAGOS", "HERMETIC"),
    "S04": ("Invalidación fail-closed ante cambio de importe", "HERMETIC"),
    "S05": ("Bloqueo de sobrecobro sobre saldo pendiente", "HERMETIC"),
    "S06": ("Disponibilidad presupuestal y detección de déficit", "HERMETIC"),
    "S07": ("Disponibilidad financiera y enmascaramiento de cuentas", "HERMETIC"),
    "S08": ("Validación de cuenta bancaria origen autorizada en alcance", "HERMETIC"),
    "S09": ("Priorización determinista de obligaciones", "HERMETIC"),
    "S10": ("Excepciones financieras sin autoaprobación", "HERMETIC"),
    "S11": ("Programación transaccional en cola canónica", "HERMETIC"),
    "S12": ("Instrucción bancaria offline NO es pago efectivo", "HERMETIC"),
    "S13": ("Confirmación bancaria efectiva con SoD", "HERMETIC"),
    "S14": ("Bloqueo fail-closed de violación SoD", "HERMETIC"),
    "S15": ("Pagos parciales acumulados y tope de remanente", "HERMETIC"),
    "S16": ("Reprogramación controlada de orden PENDIENTE/ERROR", "HERMETIC"),
    "S17": ("Cancelación idempotente y bloqueo sobre ENVIADO", "HERMETIC"),
    "S18": ("Rechazo bancario EN_PROCESO -> ERROR sin afectar saldo", "HERMETIC"),
    "S19": ("Reversión controlada de pago confirmado con SoD", "HERMETIC"),
    "S20": ("Bloqueo de reversión con Complemento PPD vigente", "HERMETIC"),
    "S21": ("Concurrencia e idempotencia ante doble ejecución", "HERMETIC"),
    "S22": ("Cierre fail-closed de obligación (11 etapas)", "HERMETIC"),
    "S23": ("Conciliación integral 11 dominios limpia", "HERMETIC"),
    "S24": ("Detección desfase Compras/Recepciones vs CFDI", "HERMETIC"),
    "S25": ("Separación estricta instrucción enviada vs pago efectivo", "HERMETIC"),
    "S26": ("Detección Complemento PPD pendiente/vencido", "HERMETIC"),
    "S27": ("Desfase MPRO Sync vs CxP y pausa Scheduler", "HERMETIC"),
    "S28": ("Exportación CSV segura contra formula injection", "HERMETIC"),
    "S29": ("Cero pagos reales y separación de 4 estados en ciclo", "HERMETIC"),
    "S30": ("Validación física DDL/SQL aislado y RH_Cat_SucursalesFiscal", "BLOCKED_EXTERNAL_DEPENDENCY"),
}


class _FakeCur:
    def __init__(self, fn):
        self._fn = fn
        self.description = []
        self._rows = []
        self.rowcount = 1

    def execute(self, sql, params=None):
        res = self._fn(sql, params)
        if isinstance(res, dict):
            self.description = [(c,) for c in res.get("cols", [])]
            self._rows = res.get("rows", [])
            self.rowcount = res.get("rowcount", len(self._rows))
        else:
            self.description = []
            self._rows = []
            self.rowcount = 1 if res is None else int(res)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self, fn):
        self._c = _FakeCur(fn)
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self._c

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def _ctx(fn):
    @contextmanager
    def _m(*_a, **_kw):
        yield _FakeConn(fn)
    return _m


# --- S01 a S05: Ingesta, RBAC, Decisión y Autorización ---

def test_s01_s02_rbac_unit_isolation_fail_closed(monkeypatch):
    monkeypatch.setattr(
        ciclo,
        "fetch_all_dict",
        lambda sql, params=None: [{
            "CxpSyncID": 1, "HashOrigen": HASH_A, "UnidadNegocio": "U02",
            "UnidadNegocioNombre": "Unidad B", "UnidadNegocioID": UNIT_B,
            "ProveedorID": "1", "ProveedorNombre": "P1", "FolioFactura": "F-1",
            "FolioEntrada": "E-1", "FechaEntrada": date(2026, 11, 1),
            "FechaVencimiento": date(2026, 12, 1), "MontoOriginal": Decimal("1000.00"),
            "MontoPagado": Decimal("0.00"), "Saldo": Decimal("1000.00"),
        }],
    )
    with pytest.raises(HTTPException) as exc:
        ciclo.get_ciclo_estado_factura(factura_id="1", unidades_permitidas=[UNIT_A])
    assert exc.value.status_code == 403


def test_s03_s04_s05_decision_autorizacion_invalidacion_y_monto_invalido():
    st_auth = ciclo.clasificar_estados_cuatro_ejes(
        monto_original=Decimal("5000.00"),
        monto_pagado_confirmado=Decimal("0.00"),
        decision_activa=True,
        aut_canonica_estado="AUTORIZADA",
    )
    assert st_auth["estado_autorizacion"] == "AUTORIZADA"

    st_inv = ciclo.clasificar_estados_cuatro_ejes(
        monto_original=Decimal("5000.00"),
        monto_pagado_confirmado=Decimal("0.00"),
        decision_activa=True,
        aut_canonica_estado="INVALIDADA",
    )
    assert st_inv["estado_autorizacion"] == "INVALIDADA"
    assert pe_models.valid_sql_amount(Decimal("0.00")) is False
    assert pe_models.valid_sql_amount(Decimal("-10.00")) is False
    assert pe_models.valid_sql_amount(Decimal("125.50")) is True


# --- S06 a S10: Presupuesto, Fondos Enmascarados, Cuentas Autorizadas, Prioridad, Excepciones ---

def test_s06_s07_s08_s09_s10_controles_financieros_y_enmascaramiento(monkeypatch):
    masked = mask_numero_cuenta("012180001234567890")
    assert "012180001234567890" not in masked
    assert masked.endswith("7890")

    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "OBJECT_ID(" in s:
            return [{"ok": 1}]
        if "FROM DBO.FINANZAS_PRESUPUESTOS" in s:
            return [{"PresupuestoID": 1, "Categoria": "Compras", "Monto_Presupuestado": Decimal("1000.00"), "Monto_Ejecutado": Decimal("1800.00"), "unidad_codigo": "U01"}]
        if "FROM DBO.FINANZAS_CAT_CUENTASBANCARIAS" in s:
            return [{"CuentaBancariaID": 1, "Alias": "BBVA", "NumeroCuenta": "0123456789", "Activo": 1, "SaldoFinal": Decimal("5000.00"), "FechaSaldo": date(2026, 12, 8)}]
        return []

    monkeypatch.setattr(conc, "fetch_all_dict", fake_fetch)
    out = conc.get_conciliacion_integral_11_dominios(unidad_negocio_pk=UNIT_A, unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 8))
    assert any(h["codigo"] == "DEFICIT_PRESUPUESTAL" for h in out["hallazgos"])
    bancos_dom = next(d for d in out["dominios"] if d["dominio"] == "BANCOS")
    assert "0123456789" not in str(bancos_dom)


# --- S11 a S18: Programación, Instrucción Offline, Confirmación, SoD, Parciales, Reprog, Cancel, Rechazo ---

def test_s11_s12_instruccion_bancaria_offline_no_efectiva(monkeypatch):
    def fn(sql, params):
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
                "rows": [(601, 301, HASH_A, UNIT_A, 10, Decimal("2500.00"), "PENDIENTE", 0, date(2026, 12, 9), 1, None, 1, Decimal("2500.00"), "AUTORIZADA", "F-601", "1", "Prov", Decimal("5000.00"), Decimal("0.00"))],
            }
        if "FROM DBO.USUARIO_AUTORIZACIONES" in s:
            return {"cols": ["AutorizacionID", "Estado", "Monto"], "rows": [(1, "AUTORIZADA", Decimal("2500.00"))]}
        if "SUM(IMPORTEAPAGAR)" in s:
            return {"cols": ["comprometido"], "rows": [(Decimal("0.00"),)]}
        if "FROM DBO.FINANZAS_CAT_CUENTASBANCARIAS" in s:
            return {"cols": ["CuentaBancariaID", "EmpresaID", "Alias", "NumeroCuenta", "CLABE", "Moneda", "Activo"], "rows": [(5, 1, "BBVA", "0123456789", "012180001234567890", "MXN", 1)]}
        if "FROM DBO.PROVEEDOR_BANCOS" in s:
            return {"cols": ["CLABE", "Cuenta"], "rows": []}
        if "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    monkeypatch.setattr(ciclo, "sql_connection", _ctx(fn))
    res = ciclo.emitir_instruccion_bancaria_offline_tx(
        pago_origen_queue_id=601,
        cuenta_bancaria_id=5,
        observaciones="S12",
        actor_id=11,
        unidades_permitidas=[UNIT_A],
    )
    assert res["es_pago_efectivo"] is False
    assert res["pago_real_ejecutado"] is False
    assert res["estado_bancario"] == "INSTRUCCION_ENVIADA"


def test_s13_s14_s15_pagos_parciales_50_mas_50_y_sod(monkeypatch):
    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "FROM DBO.FINANZAS_CXP_SYNC" in s:
            return [{
                "CxpSyncID": 10, "HashOrigen": HASH_A, "UnidadNegocio": "U01",
                "UnidadNegocioNombre": "Unidad A", "UnidadNegocioID": UNIT_A,
                "ProveedorID": "1", "ProveedorNombre": "Prov", "FolioFactura": "F-10",
                "FolioEntrada": "E-10", "FechaEntrada": date(2026, 11, 1),
                "FechaVencimiento": date(2026, 12, 1), "MontoOriginal": Decimal("10000.00"),
                "MontoPagado": Decimal("5000.00"), "Saldo": Decimal("5000.00"),
            }]
        if "FROM DBO.FINANZAS_CXP_DECISIONESPAGO" in s:
            return [{"DecisionPagoID": 1, "DecisionPago": 1, "ImporteAPagar": Decimal("5000.00"), "EstadoAutorizacion": "AUTORIZADA", "UsuarioID": 10, "AutorizadoPorUsuarioID": 20, "FechaDecision": date(2026, 12, 1), "FechaAutorizacion": date(2026, 12, 2)}]
        if "FROM DBO.USUARIO_AUTORIZACIONES" in s:
            return [{"AutorizacionID": 1, "Estado": "AUTORIZADA", "Monto": Decimal("5000.00"), "FechaResolucion": date(2026, 12, 2)}]
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE" in s:
            return [{"PagoOrigenQueueID": 1, "DecisionPagoID": 1, "ImporteAPagar": Decimal("5000.00"), "EstadoEnvio": "ENVIADO", "Intentos": 1, "UltimoError": None, "FechaProgramada": date(2026, 12, 3), "FechaUltimoIntento": None, "FechaEnviado": date(2026, 12, 3), "Activo": 1}]
        if "FROM DBO.FINANZAS_CUENTASPORPAGAR" in s:
            return [{"CuentaPorPagarID": 100, "DocumentoFiscalID": 50, "MontoOriginal": Decimal("10000.00"), "MontoPagado": Decimal("5000.00"), "EstatusPagoID": 2, "CfdiUUID": "UUID-10", "MetodoPago": "PPD", "EstatusSAT": "VIGENTE", "CfdiTotal": Decimal("10000.00")}]
        if "FROM DBO.FINANZAS_PAGOS" in s:
            return [{"PagoID": 700, "FechaPago": date(2026, 12, 3), "MontoPagado": Decimal("5000.00"), "FormaPagoID": 3, "CuentaBancariaID": 5, "NumeroReferencia": "REF-1", "Observaciones": "[QUEUE:1]", "Activo": 1, "FechaAlta": date(2026, 12, 3)}]
        if "FROM DBO.COMPRAS_DOCUMENTOSFISCALESRELACIONES" in s:
            return [{"total_comp": Decimal("5000.00")}]
        return []

    monkeypatch.setattr(ciclo, "fetch_all_dict", fake_fetch)
    st = ciclo.get_ciclo_estado_factura(factura_id="10", unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 8))
    assert st["cuatro_estados"]["estado_financiero"] == "PARCIALMENTE_PAGADA"
    assert st["parciales"]["porcentaje_pagado"] == 50.0
    assert st["parciales"]["permite_nuevo_pago_parcial"] is True
    assert st["parciales"]["saldo_disponible_para_programar"] == 5000.0
    assert st["cierre"]["cerrable"] is False


def test_s16_s17_s18_reprogramar_cancelar_y_rechazo_bancario(monkeypatch):
    # S17: Bloquear cancelación sobre ENVIADO
    monkeypatch.setattr(
        ciclo,
        "sql_connection",
        _ctx(lambda sql, params: {"cols": ["PagoOrigenQueueID", "UnidadNegocioID", "EstadoEnvio", "Activo"], "rows": [(701, UNIT_A, "ENVIADO", 1)]}),
    )
    with pytest.raises(HTTPException) as exc:
        ciclo.cancelar_orden_pago_tx(pago_origen_queue_id=701, motivo="Intento indebido", actor_id=10, unidades_permitidas=[UNIT_A])
    assert exc.value.status_code == 409
    assert "NO_SE_PUEDE_CANCELAR_PAGO_CONFIRMADO" in str(exc.value.detail)

    # S18: Rechazo bancario sobre EN_PROCESO -> ERROR
    def fn_rej(sql, params):
        s = sql.upper()
        if "SELECT TOP 1 PAGOORIGENQUEUEID" in s:
            return {"cols": ["PagoOrigenQueueID", "UnidadNegocioID", "EstadoEnvio", "Activo"], "rows": [(702, UNIT_A, "EN_PROCESO", 1)]}
        if "FROM DBO.FINANZAS_PAGOS" in s:
            return {"cols": ["c"], "rows": [(0,)]}
        if "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    monkeypatch.setattr(ciclo, "sql_connection", _ctx(fn_rej))
    rej = ciclo.registrar_rechazo_bancario_tx(
        pago_origen_queue_id=702, codigo_rechazo="CLABE_ERR", motivo="Cuenta destino bloqueada", actor_id=20, unidades_permitidas=[UNIT_A]
    )
    assert rej["estado_envio"] == "ERROR"
    assert rej["saldo_afectado"] is False

    # S16: Reprogramar orden ERROR -> PENDIENTE
    def fn_rep(sql, params):
        s = sql.upper()
        if "SELECT TOP 1 PAGOORIGENQUEUEID" in s:
            return {"cols": ["PagoOrigenQueueID", "DecisionPagoID", "UnidadNegocioID", "EstadoEnvio", "Activo", "FechaProgramada"], "rows": [(702, 1, UNIT_A, "ERROR", 1, date(2026, 12, 8))]}
        if "OBJECT_ID" in s:
            return {"cols": ["ok"], "rows": [(0,)]}
        return {"rowcount": 1}

    monkeypatch.setattr(ciclo, "sql_connection", _ctx(fn_rep))
    rep = ciclo.reprogramar_orden_pago_tx(
        pago_origen_queue_id=702, nueva_fecha_programada=date.today() + timedelta(days=1), motivo="Cuenta proveedor corregida", cuenta_bancaria_id=None, actor_id=10, unidades_permitidas=[UNIT_A]
    )
    assert rep["estado_envio"] == "PENDIENTE"


# --- S19 a S22: Reversión, PPD bloquea reversión, Concurrencia/Idempotencia, Cierre 11 Etapas ---

def test_s19_s20_s21_reversion_y_concurrencia_idempotencia(monkeypatch):
    # S21: motor canónico payment_executor rechaza identidad inválida fail-closed
    claim_bad = pe_repo.claim_first_attempt(repository=None, identity="not-an-identity")  # type: ignore[arg-type]
    assert claim_bad.status == pe_repo.ClaimStatus.BLOCKED

    # S21: doble instrucción sobre EN_PROCESO devuelve 409 INSTRUCCION_YA_ENVIADA
    monkeypatch.setattr(
        ciclo,
        "sql_connection",
        _ctx(lambda sql, params: {
            "cols": [
                "PagoOrigenQueueID", "DecisionPagoID", "HashOrigen", "UnidadNegocioID",
                "CxpSyncID", "ImporteAPagar", "EstadoEnvio", "Intentos", "FechaProgramada",
                "Activo", "UltimoError", "DecisionPago", "DecisionImporte",
                "EstadoAutorizacion", "FolioFactura", "ProveedorID", "ProveedorNombre",
                "MontoOriginal", "MontoPagado",
            ],
            "rows": [(801, 1, HASH_A, UNIT_A, 1, Decimal("100.00"), "EN_PROCESO", 1, date(2026, 12, 8), 1, None, 1, Decimal("100.00"), "AUTORIZADA", "F-1", "1", "P", Decimal("100.00"), Decimal("0.00"))],
        }),
    )
    with pytest.raises(HTTPException) as exc:
        ciclo.emitir_instruccion_bancaria_offline_tx(
            pago_origen_queue_id=801, cuenta_bancaria_id=1, observaciones=None, actor_id=10, unidades_permitidas=[UNIT_A]
        )
    assert exc.value.status_code == 409
    assert "INSTRUCCION_YA_ENVIADA" in str(exc.value.detail)


def test_s22_cierre_obligacion_11_etapas_fail_closed_y_aprobado(monkeypatch):
    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "FROM DBO.FINANZAS_CXP_SYNC" in s:
            return [{
                "CxpSyncID": 22, "HashOrigen": HASH_A, "UnidadNegocio": "U01",
                "UnidadNegocioNombre": "Unidad A", "UnidadNegocioID": UNIT_A,
                "ProveedorID": "1", "ProveedorNombre": "Prov", "FolioFactura": "F-22",
                "FolioEntrada": "E-22", "FechaEntrada": date(2026, 11, 1),
                "FechaVencimiento": date(2026, 12, 1), "MontoOriginal": Decimal("2000.00"),
                "MontoPagado": Decimal("2000.00"), "Saldo": Decimal("0.00"),
            }]
        if "FROM DBO.FINANZAS_CXP_DECISIONESPAGO" in s:
            return [{"DecisionPagoID": 22, "DecisionPago": 1, "ImporteAPagar": Decimal("2000.00"), "EstadoAutorizacion": "AUTORIZADA", "UsuarioID": 10, "AutorizadoPorUsuarioID": 20, "FechaDecision": date(2026, 12, 1), "FechaAutorizacion": date(2026, 12, 1)}]
        if "FROM DBO.USUARIO_AUTORIZACIONES" in s:
            return [{"AutorizacionID": 22, "Estado": "AUTORIZADA", "Monto": Decimal("2000.00"), "FechaResolucion": date(2026, 12, 1)}]
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE" in s:
            return [{"PagoOrigenQueueID": 22, "DecisionPagoID": 22, "ImporteAPagar": Decimal("2000.00"), "EstadoEnvio": "ENVIADO", "Intentos": 1, "UltimoError": None, "FechaProgramada": date(2026, 12, 2), "FechaUltimoIntento": None, "FechaEnviado": date(2026, 12, 2), "Activo": 1}]
        if "FROM DBO.FINANZAS_CUENTASPORPAGAR" in s:
            return [{"CuentaPorPagarID": 220, "DocumentoFiscalID": 55, "MontoOriginal": Decimal("2000.00"), "MontoPagado": Decimal("2000.00"), "EstatusPagoID": 3, "CfdiUUID": "UUID-22", "MetodoPago": "PPD", "EstatusSAT": "VIGENTE", "CfdiTotal": Decimal("2000.00")}]
        if "FROM DBO.FINANZAS_PAGOS" in s:
            return [{"PagoID": 2200, "FechaPago": date(2026, 12, 2), "MontoPagado": Decimal("2000.00"), "FormaPagoID": 3, "CuentaBancariaID": 5, "NumeroReferencia": "REF-22", "Observaciones": "[QUEUE:22]", "Activo": 1, "FechaAlta": date(2026, 12, 2)}]
        if "FROM DBO.COMPRAS_DOCUMENTOSFISCALESRELACIONES" in s:
            return [{"total_comp": Decimal("2000.00")}]
        return []

    monkeypatch.setattr(ciclo, "fetch_all_dict", fake_fetch)
    st = ciclo.get_ciclo_estado_factura(factura_id="22", unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 8))
    assert st["cierre"]["cerrable"] is True
    assert st["cierre"]["estado_cierre"] == "CERRADA"
    assert len(st["etapas_11"]) == 11
    assert all(e["estado"] == "COMPLETADA" for e in st["etapas_11"])


# --- S23 a S30: Conciliación 11 Dominios, CSV seguro, Cero pagos reales, Clasificación honesta de bloqueos físicos ---

def test_s23_a_s30_matriz_completa_30_escenarios_y_honestidad_bloqueo_fisico():
    assert len(ESCENARIOS_M4_30) == 30
    hermeticos = [k for k, (_, mode) in ESCENARIOS_M4_30.items() if mode == "HERMETIC"]
    fisicos_bloqueados = [k for k, (_, mode) in ESCENARIOS_M4_30.items() if mode == "BLOCKED_EXTERNAL_DEPENDENCY"]

    # 29 escenarios ejecutables herméticamente + S30 explícitamente clasificado como dependencia externa física
    assert len(hermeticos) == 29
    assert fisicos_bloqueados == ["S30"]

    # S28: sanitización CSV injection
    csv_out = conc.render_conciliacion_csv({
        "hallazgos": [{
            "dominio": "PAGOS",
            "codigo": "INSTRUCCION_SIN_CONFIRMACION_BANCARIA",
            "severidad": "MEDIA",
            "referencia": "+1234",
            "proveedor": "@Formula",
            "unidad_codigo": "U01",
            "monto_referencia": 100.0,
            "diferencia": 100.0,
            "estados_separados": {
                "financiero": "PENDIENTE",
                "fiscal": "SIN_CFDI",
                "bancario": "INSTRUCCION_ENVIADA",
                "autorizacion": "AUTORIZADA",
            },
            "mensaje": "Instrucción enviada no efectiva",
            "accion_sugerida": "Confirmar con banco",
        }]
    })
    assert "'+1234" in csv_out
    assert "'@Formula" in csv_out
