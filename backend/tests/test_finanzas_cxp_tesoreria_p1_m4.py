"""Pruebas herméticas FINANZAS_CXP P1 M4 (Tesorería de Obligaciones CxP).

Cubre los 12 controles P1 sin DDL/DML en SQL compartido, sin MongoDB y sin pagos reales:
1. Disponibilidad presupuestal (dbo.Finanzas_Presupuestos)
2. Disponibilidad de fondos (dbo.Finanzas_Cat_CuentasBancarias + dbo.Finanzas_SaldosBancarios)
3. Priorización de obligaciones (backend authoritative)
4. Cuentas bancarias autorizadas (enmascaramiento y alcance por unidad)
5. Programación de pagos (dbo.Finanzas_CxP_PagosOrigenQueue + producer.schedule_queued_payment)
6. Excepciones financieras y solicitud canónica AUT_TES_PAGOS
7. Confirmación efectiva de pagos (RBAC FINANZAS_ADMINISTRAR + SoD + monto exacto + idempotencia)
8. Conciliación 3 vías (bancaria, financiera y fiscal PPD Pagos 2.0)
9. Integración Scheduler (solo lectura + pausa canónica dbo.Sys_Scheduler_RuntimeState fail-closed)
10. Trazabilidad integral de factura CxP
11. Seguridad RBAC (403 fail-closed por permiso y unidad)
12. Separación de rutas /tesoreria/* respecto a /{factura_id} y separación Tesorería Ingresos vs CxP
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from modules.finanzas.payment_executor import producer as prod

UNIT_A = "00000000-0000-0000-0000-000000000001"
UNIT_B = "00000000-0000-0000-0000-000000000002"
HASH_1 = "1" * 64
HASH_2 = "2" * 64


@pytest.fixture
def cxp_p1(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-cxp-p1-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    return importlib.import_module("modules.finanzas.cxp_tesoreria_p1")


@pytest.fixture
def cxp_router_mod(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-cxp-p1-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    return importlib.import_module("modules.finanzas.cuentas_por_pagar")


def test_disponibilidad_presupuestal_fail_closed_when_unconfigured_and_available_when_configured(
    monkeypatch, cxp_p1
):
    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)

    # Caso 1: sin presupuesto configurado + compromiso activo => SIN_PRESUPUESTO_CONFIGURADO / excede
    def fake_fetch_empty(sql, params=None):
        if "Finanzas_Presupuestos" in sql:
            return []
        if "Finanzas_CxP_DecisionesPago" in sql:
            return [
                {
                    "unidad_negocio_pk": UNIT_A,
                    "unidad_codigo": "ORIGEN",
                    "unidad_nombre": "ORIGEN",
                    "comprometido_cxp": Decimal("12000.00"),
                    "autorizado_cxp": Decimal("5000.00"),
                }
            ]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch_empty)
    res_empty = cxp_p1.get_disponibilidad_presupuestal(UNIT_A, None, anio=2026, mes=12)
    assert res_empty["estado"] == "SIN_PRESUPUESTO_CONFIGURADO"
    assert res_empty["tiene_presupuesto_configurado"] is False
    assert res_empty["resumen"]["excede_presupuesto"] is True
    assert res_empty["resumen"]["comprometido_cxp"] == 12000.0

    # Caso 2: presupuesto configurado suficiente
    def fake_fetch_ok(sql, params=None):
        if "Finanzas_Presupuestos" in sql:
            return [
                {
                    "unidad_negocio_pk": UNIT_A,
                    "unidad_codigo": "ORIGEN",
                    "unidad_nombre": "ORIGEN",
                    "partidas": 3,
                    "presupuestado": Decimal("100000.00"),
                    "ejecutado": Decimal("20000.00"),
                }
            ]
        if "Finanzas_CxP_DecisionesPago" in sql:
            return [
                {
                    "unidad_negocio_pk": UNIT_A,
                    "unidad_codigo": "ORIGEN",
                    "unidad_nombre": "ORIGEN",
                    "comprometido_cxp": Decimal("30000.00"),
                    "autorizado_cxp": Decimal("15000.00"),
                }
            ]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch_ok)
    res_ok = cxp_p1.get_disponibilidad_presupuestal(UNIT_A, None, anio=2026, mes=12)
    assert res_ok["estado"] == "DISPONIBLE"
    assert res_ok["tiene_presupuesto_configurado"] is True
    assert res_ok["resumen"]["disponible"] == 50000.0
    assert res_ok["resumen"]["porcentaje_uso"] == 50.0
    assert res_ok["resumen"]["excede_presupuesto"] is False


def test_disponibilidad_fondos_masks_accounts_and_detects_insufficient_or_stale(monkeypatch, cxp_p1):
    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)
    hoy = date.today()

    def fake_fetch(sql, params=None):
        if "Finanzas_Cat_CuentasBancarias" in sql:
            return [
                {
                    "CuentaBancariaID": 11,
                    "EmpresaID": 1,
                    "BancoID": 1,
                    "Alias": "BBVA Operativa",
                    "Moneda": "MXN",
                    "NumeroCuenta": "0123456789012345",
                    "CLABE": "012180001234567890",
                    "EsCuentaPrincipal": 1,
                    "Activo": 1,
                    "NombreBanco": "BBVA México",
                    "BancoNombreCorto": "BBVA",
                    "CodigoEmpresa": "ORIGEN",
                    "NombreEmpresa": "ORIGEN SA",
                    "unidad_negocio_pk": UNIT_A,
                    "unidad_codigo": "ORIGEN",
                    "unidad_nombre": "ORIGEN",
                    "SaldoBancarioID": 500,
                    "FechaSaldo": hoy - timedelta(days=5),
                    "SaldoFinal": Decimal("25000.00"),
                    "FuenteDatos": "MANUAL",
                }
            ]
        if "Finanzas_CxP_PagosOrigenQueue" in sql:
            return [{"total_programado": Decimal("30000.00"), "ordenes": 2}]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch)
    res = cxp_p1.get_disponibilidad_fondos(UNIT_A, None)
    assert res["estado"] == "INSUFICIENTE"
    assert res["resumen"]["fondos_suficientes"] is False
    assert res["resumen"]["fondos_disponibles_netos"] == -5000.0
    assert res["resumen"]["cuentas_desactualizadas"] == 1
    cuenta = res["cuentas"][0]
    assert "0123456789012345" not in (cuenta["numero_cuenta_enmascarado"] or "")
    assert "012180001234567890" not in (cuenta["clabe_enmascarada"] or "")
    assert cuenta["numero_cuenta_enmascarado"].endswith("2345")
    assert cuenta["alerta_desactualizada"] is True
    assert cuenta["autorizada_para_pago"] is True


def test_priorizacion_obligaciones_orders_critica_first_and_flags_blockers(monkeypatch, cxp_p1):
    import modules.finanzas.cuentas_por_pagar as cxp_mod

    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)
    monkeypatch.setattr(
        cxp_mod,
        "_cxp_rows_canonico",
        lambda **_kw: [
            {
                "CxpSyncID": 1,
                "HashOrigen": HASH_1,
                "UnidadNegocioIDCanonica": UNIT_A,
                "UnidadNegocioCodigoCanonico": "ORIGEN",
                "UnidadNegocioNombreCanonico": "ORIGEN",
                "ProveedorID": "P1",
                "ProveedorNombre": "Proveedor Normal",
                "ProveedorRFC": "AAA010101AAA",
                "TipoProveedor": "A",
                "FolioFactura": "F-1",
                "FechaVencimiento": (date.today() + timedelta(days=20)).isoformat(),
                "DiasVencido": 0,
                "Saldo": Decimal("5000.00"),
                "DecisionPagoCanonica": 0,
                "EstadoAutorizacionPago": "SIN_DECISION",
                "CFDIUUIDCanonico": "11111111-1111-1111-1111-111111111111",
            },
            {
                "CxpSyncID": 2,
                "HashOrigen": HASH_2,
                "UnidadNegocioIDCanonica": UNIT_A,
                "UnidadNegocioCodigoCanonico": "ORIGEN",
                "UnidadNegocioNombreCanonico": "ORIGEN",
                "ProveedorID": "P2",
                "ProveedorNombre": "Proveedor Critico",
                "ProveedorRFC": "BBB010101BBB",
                "TipoProveedor": "B",
                "FolioFactura": "F-2",
                "FechaVencimiento": (date.today() - timedelta(days=75)).isoformat(),
                "DiasVencido": 75,
                "Saldo": Decimal("25000.00"),
                "DecisionPagoCanonica": 1,
                "DecisionPagoIDCanonica": 88,
                "ImporteAPagarCanonico": Decimal("25000.00"),
                "EstadoAutorizacionPago": "AUTORIZADO",
                "CFDIUUIDCanonico": "22222222-2222-2222-2222-222222222222",
            },
        ],
    )
    monkeypatch.setattr(
        cxp_p1,
        "fetch_all_dict",
        lambda sql, params=None: [{"rfc": "BBB010101BBB"}] if "Proveedor_CuentasBancarias" in sql else [],
    )
    monkeypatch.setattr(
        cxp_p1,
        "get_disponibilidad_fondos",
        lambda _u, _p: {
            "estado": "SUFICIENTE",
            "resumen": {"fondos_disponibles_netos": 100000.0},
            "cuentas": [],
        },
    )
    monkeypatch.setattr(
        cxp_p1,
        "get_disponibilidad_presupuestal",
        lambda _u, _p: {
            "tiene_presupuesto_configurado": True,
            "unidades": [{"unidad_negocio_pk": UNIT_A, "disponible": 100000.0}],
        },
    )

    res = cxp_p1.get_obligaciones_priorizadas(UNIT_A, None)
    assert res["resumen"]["total_obligaciones"] == 2
    assert res["resumen"]["por_prioridad"]["CRITICA"] == 1
    assert res["resumen"]["por_prioridad"]["NORMAL"] == 1
    assert res["obligaciones"][0]["folio_factura"] == "F-2"
    assert res["obligaciones"][0]["prioridad"] == "CRITICA"
    assert res["obligaciones"][0]["elegible_programacion"] is True
    assert res["obligaciones"][1]["elegible_programacion"] is False
    assert "CUENTA_PROVEEDOR_NO_VALIDADA" in res["obligaciones"][1]["bloqueos_financieros"]


def test_programar_pago_blocks_without_funds_or_exception_and_succeeds_with_authorized_exception(
    monkeypatch, cxp_p1, cxp_router_mod
):
    scheduled_calls = []

    monkeypatch.setattr(cxp_p1, "require_any_finanzas_permission", lambda _u, _p: {"permission_code": cxp_p1.FINANZAS_EDITAR})
    monkeypatch.setattr(cxp_p1, "resolve_finanzas_unit_filter", lambda _u, **_kw: (None, [UNIT_A]))
    monkeypatch.setattr(cxp_router_mod, "_cxp_require_decisiones_schema", lambda: None)
    monkeypatch.setattr(cxp_router_mod, "_cxp_require_queue_schema", lambda: None)
    monkeypatch.setattr(
        cxp_router_mod,
        "_cxp_row_for_ref",
        lambda _fid, _u: (
            {
                "CxpSyncID": 10,
                "HashOrigen": HASH_1,
                "UnidadNegocioIDCanonica": UNIT_A,
                "UnidadNegocioCodigoCanonico": "ORIGEN",
                "FolioFactura": "FAC-10",
            },
            f"CXP_{HASH_1}",
        ),
    )
    monkeypatch.setattr(
        cxp_router_mod,
        "_cxp_decision_row_for_hash",
        lambda _h: {
            "DecisionPagoID": 501,
            "HashOrigen": HASH_1,
            "CxpSyncID": 10,
            "UnidadNegocioID": UNIT_A,
            "DecisionPago": 1,
            "ImporteAPagar": Decimal("15000.00"),
            "EstadoAutorizacion": "AUTORIZADO",
        },
    )
    monkeypatch.setattr(
        cxp_router_mod,
        "_cxp_get_canonical_authorization",
        lambda _d: {"AutorizacionID": 900, "EstatusAutorizacion": "AUTORIZADA", "Monto": Decimal("15000.00")},
    )
    monkeypatch.setattr(
        cxp_p1,
        "get_disponibilidad_presupuestal",
        lambda *_a, **_kw: {"tiene_presupuesto_configurado": False, "resumen": {"excede_presupuesto": True}},
    )
    monkeypatch.setattr(
        cxp_p1,
        "get_disponibilidad_fondos",
        lambda *_a, **_kw: {"estado": "SIN_SALDOS_VIGENTES", "resumen": {}},
    )
    monkeypatch.setattr(prod, "schedule_queued_payment", lambda **kw: scheduled_calls.append(kw))

    import core.auditoria_helpers as audit_mod
    async def _noop(**_kw):
        return True
    monkeypatch.setattr(audit_mod, "registrar_auditoria_cxp", _noop)

    target_day = (date.today() + timedelta(days=2)).isoformat()

    # 1. Sin excepción autorizada -> 409 fail-closed
    monkeypatch.setattr(cxp_p1, "_verificar_excepcion_autorizada", lambda _eid, _did: False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            cxp_p1.endpoint_programar_pago(
                cxp_p1.ProgramarPagoRequest(factura_id=f"CXP_{HASH_1}", fecha_programada=target_day),
                current_user={"_sql_usuario_id": 8},
            )
        )
    assert exc.value.status_code == 409
    assert "PRESUPUESTO_NO_CONFIGURADO" in exc.value.detail
    assert scheduled_calls == []

    # 2. Con excepción autorizada -> programa en cola sin ejecutar pago real
    monkeypatch.setattr(cxp_p1, "_verificar_excepcion_autorizada", lambda eid, did: eid == 777 and did == 501)
    res = asyncio.run(
        cxp_p1.endpoint_programar_pago(
            cxp_p1.ProgramarPagoRequest(
                factura_id=f"CXP_{HASH_1}",
                fecha_programada=target_day,
                excepcion_autorizada_id=777,
            ),
            current_user={"_sql_usuario_id": 8},
        )
    )
    assert res["success"] is True
    assert res["excepcion_autorizada_aplicada"] is True
    assert res["ejecucion_bancaria_real"] is False
    assert len(scheduled_calls) == 1


def test_confirmacion_pago_enforces_sod_idempotency_and_commits_atomically(monkeypatch, cxp_p1):
    monkeypatch.setattr(cxp_p1, "_column_exists", lambda _t, _c: False)

    def _make_fake_conn(solicitante_id=10, already_exists=False, has_cxp_header=True):
        conn = Mock()
        cur = conn.cursor.return_value
        executed = []
        state = {"stage": 0}

        def execute(sql, params=None):
            executed.append((sql, params))
            if "FROM dbo.Finanzas_CxP_PagosOrigenQueue q" in sql:
                cur.description = [
                    ("PagoOrigenQueueID",), ("DecisionPagoID",), ("HashOrigen",),
                    ("UnidadNegocioID",), ("CxpSyncID",), ("ImporteAPagar",),
                    ("EstadoEnvio",), ("Intentos",), ("Activo",), ("DecisionPago",),
                    ("DecisionImporte",), ("SolicitanteID",), ("EstadoAutorizacion",),
                    ("FolioFactura",), ("FolioEntrada",), ("ProveedorID",), ("ProveedorNombre",),
                ]
                cur.fetchall.return_value = [(
                    50, 501, HASH_1, UNIT_A, 10, Decimal("2500.00"),
                    "PENDIENTE", 0, 1, 1, Decimal("2500.00"), solicitante_id, "AUTORIZADO",
                    "FAC-50", "ENT-50", "99", "Prov SA",
                )]
            elif "FROM dbo.Usuario_Autorizaciones A" in sql:
                cur.description = [("AutorizacionID",), ("EstatusAutorizacion",), ("Monto",)]
                cur.fetchall.return_value = [(900, "AUTORIZADA", Decimal("2500.00"))]
            elif "FROM dbo.Finanzas_Cat_CuentasBancarias cb" in sql:
                cur.description = [("CuentaBancariaID",), ("Activo",), ("unidad_pk",)]
                cur.fetchall.return_value = [(11, 1, UNIT_A)]
            elif "FROM dbo.Global_Cat_FormaPagoSAT" in sql:
                cur.description = [("FormaPagoID",)]
                cur.fetchall.return_value = [(3,)]
            elif "FROM dbo.Finanzas_Pagos" in sql:
                cur.description = [("PagoID",)]
                cur.fetchall.return_value = [(888,)] if already_exists else []
            elif "FROM dbo.Finanzas_CuentasPorPagar cxp" in sql:
                cur.description = [("CuentaPorPagarID",), ("MontoOriginal",), ("MontoPagado",)]
                cur.fetchall.return_value = (
                    [(300, Decimal("2500.00"), Decimal("0.00"))] if has_cxp_header else []
                )
            elif "INSERT INTO dbo.Finanzas_Pagos" in sql:
                cur.fetchall.return_value = [(901,)]
            elif "UPDATE dbo.Finanzas_CuentasPorPagar" in sql or "UPDATE dbo.Finanzas_CxP_PagosOrigenQueue" in sql:
                cur.rowcount = 1
            state["stage"] += 1

        cur.execute.side_effect = execute

        @contextmanager
        def factory(*_a, **_kw):
            yield conn

        return conn, factory, executed

    # 1. SoD violation: actor == solicitante -> 403
    conn_sod, factory_sod, _ = _make_fake_conn(solicitante_id=10)
    monkeypatch.setattr(cxp_p1, "sql_connection", factory_sod)
    with pytest.raises(HTTPException) as exc_sod:
        cxp_p1.confirmar_pago_efectivo_tx(
            pago_origen_queue_id=50,
            cuenta_bancaria_id=11,
            forma_pago_id=3,
            fecha_pago=date.today(),
            numero_referencia="SPEI-12345",
            monto_confirmado=Decimal("2500.00"),
            observaciones="Confirmacion prueba",
            actor_id=10,
            unidades_permitidas=[UNIT_A],
        )
    assert exc_sod.value.status_code == 403
    conn_sod.rollback.assert_called_once()

    # 2. Idempotency violation: pago already exists -> 409 ALREADY_RECORDED
    conn_dup, factory_dup, _ = _make_fake_conn(solicitante_id=10, already_exists=True)
    monkeypatch.setattr(cxp_p1, "sql_connection", factory_dup)
    with pytest.raises(HTTPException) as exc_dup:
        cxp_p1.confirmar_pago_efectivo_tx(
            pago_origen_queue_id=50,
            cuenta_bancaria_id=11,
            forma_pago_id=3,
            fecha_pago=date.today(),
            numero_referencia="SPEI-12345",
            monto_confirmado=Decimal("2500.00"),
            observaciones="Duplicado",
            actor_id=22,
            unidades_permitidas=[UNIT_A],
        )
    assert exc_dup.value.status_code == 409
    assert "ALREADY_RECORDED" in exc_dup.value.detail
    conn_dup.rollback.assert_called_once()

    # 3. Missing canonical Finanzas_CuentasPorPagar header -> 409 fail-closed (no synthetic rows)
    conn_noh, factory_noh, _ = _make_fake_conn(solicitante_id=10, has_cxp_header=False)
    monkeypatch.setattr(cxp_p1, "sql_connection", factory_noh)
    with pytest.raises(HTTPException) as exc_noh:
        cxp_p1.confirmar_pago_efectivo_tx(
            pago_origen_queue_id=50,
            cuenta_bancaria_id=11,
            forma_pago_id=3,
            fecha_pago=date.today(),
            numero_referencia="SPEI-12345",
            monto_confirmado=Decimal("2500.00"),
            observaciones="Sin CxP",
            actor_id=22,
            unidades_permitidas=[UNIT_A],
        )
    assert exc_noh.value.status_code == 409
    conn_noh.rollback.assert_called_once()

    # 4. Happy path: different actor, exact amount, valid account & SAT method -> commits cleanly
    conn_ok, factory_ok, executed_ok = _make_fake_conn(solicitante_id=10)
    monkeypatch.setattr(cxp_p1, "sql_connection", factory_ok)
    res_ok = cxp_p1.confirmar_pago_efectivo_tx(
        pago_origen_queue_id=50,
        cuenta_bancaria_id=11,
        forma_pago_id=3,
        fecha_pago=date.today(),
        numero_referencia="SPEI-998877",
        monto_confirmado=Decimal("2500.00"),
        observaciones="Liquidación autorizada",
        actor_id=22,
        unidades_permitidas=[UNIT_A],
    )
    assert res_ok["pago_id"] == 901
    assert res_ok["estatus_pago_id"] == 3
    assert res_ok["estado_envio"] == "ENVIADO"
    assert res_ok["ejecucion_bancaria_real"] is False
    conn_ok.commit.assert_called_once()
    assert any("INSERT INTO dbo.Finanzas_Pagos" in s for s, _ in executed_ok)


def test_conciliacion_3_vias_detects_financial_bank_and_ppd_fiscal_discrepancies(monkeypatch, cxp_p1):
    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)
    monkeypatch.setattr(
        cxp_p1,
        "listar_programacion_pagos",
        lambda *_a, **_kw: {
            "ordenes": [
                {
                    "pago_origen_queue_id": 1,
                    "factura_id": f"CXP_{HASH_1}",
                    "folio_factura": "F-ERR",
                    "proveedor_nombre": "Prov Error",
                    "unidad_codigo": "ORIGEN",
                    "importe_programado": 5000.0,
                    "saldo_sync": 5000.0,
                    "estado_envio": "ERROR",
                    "estado_autorizacion": "AUTORIZADO",
                    "activo": True,
                }
            ]
        },
    )

    def fake_fetch(sql, params=None):
        if "FROM dbo.Compras_DocumentosFiscales df" in sql:
            return [
                {
                    "DocumentoFiscalID": 40,
                    "UUID": "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
                    "Serie": "A",
                    "Folio": "100",
                    "MetodoPago": "PPD",
                    "Total": Decimal("3000.00"),
                    "EstatusSAT": "NO_VERIFICADO_SAT",
                    "FechaEmision": date.today() - timedelta(days=45),
                    "ProveedorNombre": "Prov Fiscal",
                    "MontoPagado": Decimal("3000.00"),
                    "UltimaFechaPago": date.today() - timedelta(days=40),
                    "TotalComplementado": Decimal("0.00"),
                    "CantidadComplementos": 0,
                }
            ]
        if "FROM dbo.Finanzas_Pagos fp" in sql:
            return [
                {
                    "PagoID": 7,
                    "CuentaPorPagarID": 100,
                    "FechaPago": date.today() - timedelta(days=40),
                    "MontoPagado": Decimal("3000.00"),
                    "CuentaBancariaID": 11,
                    "NumeroReferencia": "",
                    "Observaciones": "",
                    "CuentaAlias": "BBVA",
                    "NumeroCuenta": "9999888877776666",
                    "CuentaActiva": 1,
                    "unidad_codigo": "ORIGEN",
                }
            ]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch)
    res = cxp_p1.get_conciliacion_integral(UNIT_A, None, solo_discrepancias=True)
    assert res["resumen"]["financiera_discrepancias"] == 1
    assert res["resumen"]["bancaria_discrepancias"] == 1
    assert res["resumen"]["fiscal_discrepancias"] == 1
    assert "ORDEN_EN_ERROR" in res["financiera"][0]["discrepancias"]
    assert "SIN_REFERENCIA_BANCARIA" in res["bancaria"][0]["discrepancias"]
    assert "PPD_COMPLEMENTO_VENCIDO" in res["fiscal"][0]["discrepancias"]
    assert res["fiscal"][0]["sat_vigencia_verificada"] is False


def test_scheduler_estado_uses_canonical_runtime_state_and_fail_closed(monkeypatch, cxp_p1):
    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)
    now_str = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")

    def fake_fetch(sql, params=None):
        if "Sys_Scheduler_RuntimeState" in sql:
            return [{"IsPaused": 0, "PauseReason": None, "UpdatedAtUtc": now_str}]
        if "Finanzas_CxP_Sync" in sql:
            return [{"filas_activas": 3124, "ultima_sync": now_str}]
        if "Sistema_SyncPOS_Bitacora" in sql:
            return [
                {
                    "bitacora_id": 10385,
                    "estado": "OK",
                    "mensaje": "CxP: SR=1125 MPRO=1999 persistidas=3124",
                    "lineas": 3124,
                    "fecha_inicio": now_str,
                    "fecha_fin": now_str,
                }
            ]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch)
    res = cxp_p1.get_scheduler_estado_cxp()
    assert res["job_id"] == "sync_cxp_facturas"
    assert res["pausa_administrativa"] is False
    assert res["frescura_ok"] is True
    assert res["filas_sincronizadas"] == 3124

    # Fallo de lectura de pausa administrativa -> fail-closed (frescura_ok=False)
    def fake_fetch_err(sql, params=None):
        if "Sys_Scheduler_RuntimeState" in sql:
            raise RuntimeError("DB timeout")
        return fake_fetch(sql, params)

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch_err)
    res_err = cxp_p1.get_scheduler_estado_cxp()
    assert res_err["pausa_administrativa"] is None
    assert res_err["pausa_estado"] == "ERROR_LECTURA_FAIL_CLOSED"
    assert res_err["frescura_ok"] is False


def test_trazabilidad_factura_returns_complete_chain(monkeypatch, cxp_p1, cxp_router_mod):
    monkeypatch.setattr(cxp_p1, "_table_exists", lambda _t: True)
    monkeypatch.setattr(
        cxp_router_mod,
        "_cxp_row_for_ref",
        lambda _fid, _u: (
            {
                "CxpSyncID": 10,
                "HashOrigen": HASH_1,
                "UnidadNegocioIDCanonica": UNIT_A,
                "UnidadNegocioCodigoCanonico": "ORIGEN",
                "UnidadNegocioNombreCanonico": "ORIGEN",
                "FolioFactura": "FAC-10",
                "Saldo": Decimal("1000.00"),
                "MontoOriginal": Decimal("1000.00"),
                "MontoPagado": Decimal("0.00"),
                "DecisionPagoCanonica": 1,
                "DecisionPagoIDCanonica": 501,
                "ImporteAPagarCanonico": Decimal("1000.00"),
                "EstadoAutorizacionPago": "AUTORIZADO",
                "CFDIUUIDCanonico": "11111111-1111-1111-1111-111111111111",
                "DocumentoFiscalIDCanonico": 77,
            },
            f"CXP_{HASH_1}",
        ),
    )
    monkeypatch.setattr(cxp_router_mod, "_cxp_authorization_visibility", lambda _d, _u: {"autorizacion_id": 900})

    def fake_fetch(sql, params=None):
        if "Finanzas_CxP_DecisionesPago" in sql:
            return [{"DecisionPagoID": 501, "DecisionPago": 1, "ImporteAPagar": Decimal("1000.00"), "UsuarioID": 8, "EstadoAutorizacion": "AUTORIZADO", "Activo": 1}]
        if "Usuario_Autorizaciones" in sql:
            return [{"AutorizacionID": 900, "FolioAutorizacion": "CXP-501-ABCD", "EntidadNombre": "FINANZAS_CXP_DECISION_PAGO", "EntidadID": "501", "EstatusAutorizacion": "AUTORIZADA", "ModoAutorizacion": "MANCOMUNADA", "Monto": Decimal("1000.00"), "UsuarioSolicitanteID": 8, "Activo": 1}]
        if "Finanzas_CxP_PagosOrigenQueue" in sql:
            return [{"PagoOrigenQueueID": 50, "DecisionPagoID": 501, "ImporteAPagar": Decimal("1000.00"), "EstadoEnvio": "PENDIENTE", "Intentos": 0, "Activo": 1}]
        if "Finanzas_Pagos" in sql:
            return []
        if "Compras_DocumentosFiscalesRelaciones" in sql:
            return [{"DocumentoFiscalID": 77, "UUID": "11111111-1111-1111-1111-111111111111", "TipoComprobante": "I", "MetodoPago": "PPD", "Total": Decimal("1000.00"), "MontoAplicado": Decimal("1000.00"), "EstatusAplicacion": "PENDIENTE", "EstatusSAT": "NO_VERIFICADO_SAT"}]
        return []

    monkeypatch.setattr(cxp_p1, "fetch_all_dict", fake_fetch)
    res = cxp_p1.get_trazabilidad_factura(f"CXP_{HASH_1}", [UNIT_A], {"_sql_usuario_id": 8})
    chain = res["cadena_trazabilidad"]
    assert len(chain["decisiones"]) == 1
    assert len(chain["autorizaciones"]) == 1
    assert len(chain["cola_programacion"]) == 1
    assert len(chain["documentos_fiscales"]) == 1


def test_route_ordering_places_tesoreria_before_wildcard_factura_id(cxp_router_mod):
    paths = [getattr(r, "path", "") for r in cxp_router_mod.router.routes]
    idx_disp = paths.index("/finanzas/cuentas-por-pagar/tesoreria/disponibilidad")
    idx_wild = paths.index("/finanzas/cuentas-por-pagar/{factura_id}")
    assert idx_disp < idx_wild
    assert "/finanzas/cuentas-por-pagar/tesoreria/programacion" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/priorizacion" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/cuentas-autorizadas" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/excepciones" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/confirmacion-pago" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/conciliacion" in paths
    assert "/finanzas/cuentas-por-pagar/tesoreria/scheduler-estado" in paths


def test_rbac_blocks_unprivileged_user_on_p1_endpoints(monkeypatch, cxp_p1):
    def deny(*_a, **_kw):
        raise HTTPException(status_code=403, detail="Permiso denegado")

    monkeypatch.setattr(cxp_p1, "resolve_finanzas_unit_filter", deny)
    monkeypatch.setattr(cxp_p1, "require_any_finanzas_permission", deny)
    monkeypatch.setattr(cxp_p1, "require_finanzas_permission", deny)

    for coro in [
        cxp_p1.endpoint_disponibilidad(current_user={"_sql_usuario_id": 99}),
        cxp_p1.endpoint_scheduler_estado(current_user={"_sql_usuario_id": 99}),
        cxp_p1.endpoint_confirmar_pago_efectivo(
            cxp_p1.ConfirmarPagoEfectivoRequest(
                pago_origen_queue_id=1,
                cuenta_bancaria_id=1,
                forma_pago_id=3,
                fecha_pago=date.today().isoformat(),
                numero_referencia="REF-1",
                monto_confirmado=Decimal("100.00"),
            ),
            current_user={"_sql_usuario_id": 99},
        ),
    ]:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(coro)
        assert exc.value.status_code == 403


def test_finanzas_dashboard_scope_and_permissions_contract():
    root = Path(__file__).resolve().parents[2] / "frontend/src"
    page = (root / "pages/Finanzas.js").read_text(encoding="utf-8")
    panel = (root / "components/finanzas/FinanzasDashboard.jsx").read_text(encoding="utf-8")
    assert "const canView = allowed('FINANZAS_VER')" in page
    assert "finanzasPermissions.canView" in page and "retryPermissions()" in page
    assert "setPermissionFailure(true)" in page and "controller.abort()" in page
    assert "seq !== dashboardRequest.current" in page
    assert "dashboardResult?.scope === dashboardScope" in page
    assert "Number.isFinite(Number(value))" in panel
    assert "finanzas-sin-corte" in panel and "loading || !dashboard || !complete" in panel


def test_frontend_separates_tesoreria_ingresos_from_tesoreria_cxp():
    root = Path(__file__).resolve().parents[2]
    finanzas_page = (root / "frontend/src/pages/Finanzas.js").read_text(encoding="utf-8")
    assert "Tesorería Ingresos (Cuadres Z)" in finanzas_page
    assert "tesoreria-cxp" in finanzas_page
    assert "Tesorería CxP" in finanzas_page
    assert "FinanzasTesoreriaCxP" in finanzas_page
