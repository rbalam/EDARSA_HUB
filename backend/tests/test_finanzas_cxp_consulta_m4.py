import asyncio
import importlib

import pytest
from fastapi import HTTPException


SAMPLE_ROWS = [
    {
        "CxpSyncID": 101,
        "HashOrigen": "a" * 64,
        "ProveedorID": "P1",
        "ProveedorNombre": "Proveedor Alimentos Uno",
        "ProveedorRFC": "PAU010101AA1",
        "TipoProveedor": "A",
        "TipoProveedorNombre": "ALIMENTOS",
        "UnidadNegocio": "ORIGEN",
        "UnidadNegocioNombre": "ORIGEN",
        "UnidadNegocioIDCanonica": "23CA0B76-6580-4874-BA9B-672B122CA197",
        "UnidadNegocioCodigoCanonico": "ORIGEN",
        "UnidadNegocioNombreCanonico": "ORIGEN",
        "EmpresaIDCanonica": 1,
        "EmpresaCodigoCanonico": "ORIGEN",
        "EmpresaNombreCanonico": "ORIGEN",
        "FolioEntrada": "ENT-101",
        "FolioFactura": "FAC-101",
        "FechaEntrada": "2026-11-01",
        "FechaVencimiento": "2026-11-15",
        "FechaSync": "2026-12-04 04:30:06",
        "Referencia": "REF-101",
        "DiasVencido": 23,
        "MontoOriginal": 1000.0,
        "MontoPagado": 250.0,
        "Saldo": 750.0,
        "Fuente": "MPRO",
        "DecisionPagoCanonica": 0,
        "ImporteAPagarCanonico": 0.0,
        "DecisionPagoIDCanonica": None,
        "FechaDecisionPago": None,
        "EstadoAutorizacionPago": "SIN_DECISION",
        "DocumentoFiscalIDCanonico": None,
        "CFDIUUIDCanonico": None,
        "EstatusFiscalCanonico": None,
    },
    {
        "CxpSyncID": 102,
        "HashOrigen": "b" * 64,
        "ProveedorID": "P2",
        "ProveedorNombre": "Proveedor Bebidas Dos",
        "ProveedorRFC": "PBD010101BB2",
        "TipoProveedor": "B",
        "TipoProveedorNombre": "BEBIDAS",
        "UnidadNegocio": "130QRO",
        "UnidadNegocioNombre": "130 QUERETARO",
        "UnidadNegocioIDCanonica": "9BC05CED-6B2B-4A0A-AA90-CE649B78E12C",
        "UnidadNegocioCodigoCanonico": "130QRO",
        "UnidadNegocioNombreCanonico": "130 QUERETARO",
        "EmpresaIDCanonica": 2,
        "EmpresaCodigoCanonico": "130QRO",
        "EmpresaNombreCanonico": "130 QRO",
        "FolioEntrada": "ENT-102",
        "FolioFactura": "FAC-102",
        "FechaEntrada": "2026-11-25",
        "FechaVencimiento": "2026-12-20",
        "FechaSync": "2026-12-04 04:30:06",
        "Referencia": "REF-102",
        "DiasVencido": 0,
        "MontoOriginal": 500.0,
        "MontoPagado": 0.0,
        "Saldo": 500.0,
        "Fuente": "MPRO",
        "DecisionPagoCanonica": 1,
        "ImporteAPagarCanonico": 300.0,
        "DecisionPagoIDCanonica": None,
        "FechaDecisionPago": "2026-12-04 05:00:00",
        "EstadoAutorizacionPago": "PENDIENTE_AUTORIZACION",
        "DocumentoFiscalIDCanonico": 55,
        "CFDIUUIDCanonico": "12345678-1234-1234-1234-123456789012",
        "EstatusFiscalCanonico": "DESCARGADO_XML_PDF",
    },
]


def _load_cxp(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "hermetic-cxp-consulta-secret")
    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "hermetic.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "HRLectura")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")
    return importlib.import_module("modules.finanzas.cuentas_por_pagar")


def _filter_sample_rows(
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
    rows = list(SAMPLE_ROWS)
    if unidad_negocio_pk and str(unidad_negocio_pk).lower() not in ("todas", "all", ""):
        rows = [r for r in rows if r["UnidadNegocioIDCanonica"] == str(unidad_negocio_pk)]
    elif unidades_permitidas is not None:
        allowed = {str(u) for u in unidades_permitidas}
        rows = [r for r in rows if r["UnidadNegocioIDCanonica"] in allowed]
    if tipo:
        rows = [r for r in rows if r["TipoProveedor"] == tipo]
    if proveedor_id:
        rows = [r for r in rows if str(r["ProveedorID"]) == str(proveedor_id)]
    if fecha_corte:
        rows = [r for r in rows if str(r["FechaEntrada"]) <= str(fecha_corte)]
    if solo_vencidas:
        rows = [r for r in rows if int(r["DiasVencido"]) > 0]
    if cxp_sync_id is not None:
        rows = [r for r in rows if int(r["CxpSyncID"]) == int(cxp_sync_id)]
    if hash_origen:
        rows = [r for r in rows if str(r["HashOrigen"]).lower() == str(hash_origen).lower()]
    return rows


def test_consulta_cxp_reconciles_totals_partial_payments_and_filters_with_resumen(monkeypatch):
    cxp = _load_cxp(monkeypatch)
    monkeypatch.setattr(cxp, "_cxp_rows_canonico", _filter_sample_rows)
    monkeypatch.setattr(
        cxp,
        "resolve_finanzas_unit_filter",
        lambda current_user, requested=None, permission_code=cxp.FINANZAS_VER: (requested, None),
    )

    user = {"_sql_usuario_id": 8, "email": "ricardo@edarsa.com.mx"}
    listado = asyncio.run(
        cxp.listar_facturas_pendientes(
            proveedor_id="P1",
            fecha_corte="2026-11-10",
            solo_vencidas=True,
            current_user=user,
        )
    )
    resumen = asyncio.run(
        cxp.get_resumen_cuentas_por_pagar(
            proveedor_id="P1",
            fecha_corte="2026-11-10",
            solo_vencidas=True,
            current_user=user,
        )
    )

    assert listado["totales"]["total_facturas"] == 1
    assert listado["totales"]["total_proveedores"] == 1
    assert listado["totales"]["total_importe"] == 1000.0
    assert listado["totales"]["total_pagado"] == 250.0
    assert listado["totales"]["total_saldo"] == 750.0
    assert listado["totales"]["facturas_con_pago_parcial"] == 1
    assert listado["ultima_sincronizacion"] == "2026-12-04 04:30:06"

    # Resumen must reconcile 100% with the filtered list
    assert resumen["resumen"]["total_facturas"] == listado["totales"]["total_facturas"]
    assert resumen["resumen"]["total_saldo"] == listado["totales"]["total_saldo"]
    assert resumen["resumen"]["total_pagado"] == listado["totales"]["total_pagado"]
    assert resumen["resumen"]["total_importe"] == listado["totales"]["total_importe"]
    assert resumen["antiguedad"]["vencidas_1_30"]["monto"] == 750.0
    assert resumen["antiguedad"]["total_saldo"] == 750.0

    factura = listado["proveedores"][0]["facturas"][0]
    assert factura["empresa_nombre"] == "ORIGEN"
    assert factura["monto_pagado"] == 250.0
    assert factura["saldo_insoluto"] == 750.0
    assert factura["tiene_pago_parcial"] is True
    assert factura["moneda"] == "MXN"
    assert factura["estado_financiero"] == "VENCIDA"
    assert factura["estado_fiscal"] == "SIN_CFDI_VINCULADO"


def test_consulta_cxp_separates_fiscal_and_financial_states_and_counts_unique_suppliers(monkeypatch):
    cxp = _load_cxp(monkeypatch)
    monkeypatch.setattr(cxp, "_cxp_rows_canonico", _filter_sample_rows)
    monkeypatch.setattr(
        cxp,
        "resolve_finanzas_unit_filter",
        lambda current_user, requested=None, permission_code=cxp.FINANZAS_VER: (requested, None),
    )

    listado = asyncio.run(cxp.listar_facturas_pendientes(current_user={"_sql_usuario_id": 8}))
    assert listado["totales"]["total_proveedores"] == 2
    assert listado["totales"]["total_facturas"] == 2
    assert listado["totales"]["total_saldo"] == 1250.0
    assert listado["totales"]["total_pagado"] == 250.0

    bebidas = next(g for g in listado["proveedores"] if g["proveedor_id"] == "B")
    f2 = bebidas["facturas"][0]
    assert f2["estado_financiero"] == "VIGENTE"
    assert f2["estado_autorizacion_pago"] == "PENDIENTE_AUTORIZACION"
    assert f2["estado_fiscal"] == "DESCARGADO_XML_PDF"
    assert f2["cfdi_uuid"] == "12345678-1234-1234-1234-123456789012"
    assert f2["documento_fiscal_id"] == 55


def test_consulta_cxp_enforces_rbac_and_multi_company_unit_isolation(monkeypatch):
    cxp = _load_cxp(monkeypatch)
    monkeypatch.setattr(cxp, "_cxp_rows_canonico", _filter_sample_rows)

    def denied_filter(current_user, requested=None, permission_code=cxp.FINANZAS_VER):
        raise HTTPException(status_code=403, detail="El usuario no tiene el permiso requerido: FINANZAS_VER.")

    monkeypatch.setattr(cxp, "resolve_finanzas_unit_filter", denied_filter)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(cxp.listar_facturas_pendientes(current_user={"_sql_usuario_id": 99}))
    assert exc.value.status_code == 403

    # Restricted user only sees ORIGEN unit (23CA0B76-...), never 130QRO
    monkeypatch.setattr(
        cxp,
        "resolve_finanzas_unit_filter",
        lambda current_user, requested=None, permission_code=cxp.FINANZAS_VER: (
            None,
            ["23CA0B76-6580-4874-BA9B-672B122CA197"],
        ),
    )
    scoped_list = asyncio.run(cxp.listar_facturas_pendientes(current_user={"_sql_usuario_id": 15}))
    scoped_resumen = asyncio.run(cxp.get_resumen_cuentas_por_pagar(current_user={"_sql_usuario_id": 15}))
    assert scoped_list["totales"]["total_facturas"] == 1
    assert scoped_list["totales"]["total_saldo"] == 750.0
    assert scoped_resumen["resumen"]["total_saldo"] == 750.0

    # Detail endpoint fails closed (404) for invoice in another company/unit
    with pytest.raises(HTTPException) as out_of_scope:
        asyncio.run(cxp.get_factura_detalle("CXP_102", current_user={"_sql_usuario_id": 15}))
    assert out_of_scope.value.status_code == 404

    # Detail endpoint succeeds for invoice inside authorized unit
    detail = asyncio.run(cxp.get_factura_detalle("CXP_101", current_user={"_sql_usuario_id": 15}))
    assert detail["factura"]["factura_sync_id"] == 101
    assert detail["factura"]["monto_pagado"] == 250.0
