"""Pruebas herméticas Bloque C: Conciliación Integral de 11 Dominios FINANZAS_CXP M4."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import importlib
import os
import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "hermetic-cxp-conciliacion-secret")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "hermetic.local")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "hermetic-placeholder")

mod = importlib.import_module("modules.finanzas.cxp_conciliacion_integral")


UNIT_A = "11111111-1111-1111-1111-111111111111"


def test_conciliacion_11_dominios_limpia_y_separacion_estados(monkeypatch):
    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "OBJECT_ID(" in s:
            return [{"ok": 1}]
        if "FROM DBO.COMPRAS_CONCILIACIONSAT" in s:
            return [{
                "ConciliacionSATID": 1, "DocumentoFiscalID": 10, "RecepcionCompraID": 5,
                "TotalCoincide": 1, "DiferenciaTotal": Decimal("0.00"), "UUIDDuplicado": 0,
                "XMLValido": 1, "FolioOrden": "OC-1", "TotalOrden": Decimal("1000.00"),
                "FolioRecepcion": "REC-1", "TotalRecepcion": Decimal("1000.00"),
                "TieneIncidencias": 0, "UUID": "UUID-1", "TotalCFDI": Decimal("1000.00"),
                "MetodoPago": "PUE", "EstatusSAT": "VIGENTE", "ProveedorNombre": "Prov A",
                "unidad_codigo": "U01",
            }]
        if "FROM DBO.COMPRAS_DOCUMENTOSFISCALES DF" in s:
            return [{
                "DocumentoFiscalID": 10, "UUID": "UUID-1", "Serie": "A", "Folio": "1",
                "MetodoPago": "PUE", "Total": Decimal("1000.00"), "EstatusSAT": "VIGENTE",
                "FechaEmision": date(2026, 11, 1), "ProveedorNombre": "Prov A",
                "unidad_codigo": "U01", "MontoPagado": Decimal("1000.00"),
                "UltimaFechaPago": date(2026, 11, 5), "TotalComplementado": Decimal("0.00"),
            }]
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE Q" in s:
            return [{
                "PagoOrigenQueueID": 50, "DecisionPagoID": 20, "ImporteAPagar": Decimal("1000.00"),
                "EstadoEnvio": "ENVIADO", "EstadoAutorizacion": "AUTORIZADA",
                "FolioFactura": "F-1", "ProveedorNombre": "Prov A", "SyncSaldo": Decimal("0.00"),
                "unidad_codigo": "U01", "MontoPagadoEfectivo": Decimal("1000.00"),
                "PagosCount": 1, "AutEstado": "AUTORIZADA",
            }]
        if "FROM DBO.FINANZAS_CXP_SYNC S" in s:
            return [{
                "CxpSyncID": 100, "FolioFactura": "F-1", "ProveedorNombre": "Prov A",
                "SyncOriginal": Decimal("1000.00"), "SyncSaldo": Decimal("0.00"),
                "FechaSync": date(2026, 12, 8), "unidad_codigo": "U01",
                "CuentaPorPagarID": 300, "CxpOriginal": Decimal("1000.00"),
                "CxpPagado": Decimal("1000.00"),
            }]
        if "FROM DBO.SYS_SCHEDULER_RUNTIMESTATE" in s:
            return [{"EstadoEjecucion": "ACTIVO"}]
        if "FROM DBO.FINANZAS_PRESUPUESTOS" in s:
            return [{
                "PresupuestoID": 1, "Categoria": "Insumos",
                "Monto_Presupuestado": Decimal("50000.00"),
                "Monto_Ejecutado": Decimal("10000.00"), "unidad_codigo": "U01",
            }]
        if "FROM DBO.FINANZAS_CAT_CUENTASBANCARIAS" in s:
            return [{
                "CuentaBancariaID": 1, "Alias": "BBVA", "NumeroCuenta": "0123456789",
                "Activo": 1, "SaldoFinal": Decimal("250000.00"), "FechaSaldo": date(2026, 12, 8),
            }]
        if "FROM DBO.COA_EXPEDIENTES" in s:
            return [{"ExpedienteID": 1, "TipoOperacionCodigo": "CXP", "EstadoCodigo": "CERRADO", "ReferenciaOperacion": "F-1", "unidad_codigo": "U01"}]
        if "FROM DBO.FINANZAS_AUDITORIAFINANCIERA" in s:
            return [{"TablaAfectada": "Finanzas_Pagos", "Accion": "CONFIRMAR", "FechaAccion": date(2026, 12, 8)}]
        return []

    monkeypatch.setattr(mod, "fetch_all_dict", fake_fetch)

    res = mod.get_conciliacion_integral_11_dominios(
        unidad_negocio_pk=UNIT_A,
        unidades_permitidas=[UNIT_A],
        hoy=date(2026, 12, 8),
    )
    assert res["resumen"]["total_dominios"] == 11
    assert res["resumen"]["dominios_conciliados"] == 11
    assert res["resumen"]["total_discrepancias"] == 0
    assert res["resumen"]["pagos_efectivos_confirmados"] == 1
    assert res["resumen"]["instrucciones_enviadas_no_efectivas"] == 0
    assert res["hallazgos"] == []


def test_conciliacion_detecta_instruccion_no_efectiva_y_discrepancias_multisistema(monkeypatch):
    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "OBJECT_ID(" in s:
            return [{"ok": 1}]
        if "FROM DBO.COMPRAS_CONCILIACIONSAT" in s:
            return [{
                "ConciliacionSATID": 2, "DocumentoFiscalID": 11, "RecepcionCompraID": 6,
                "TotalCoincide": 0, "DiferenciaTotal": Decimal("500.00"), "UUIDDuplicado": 0,
                "XMLValido": 1, "FolioOrden": "OC-2", "TotalOrden": Decimal("4000.00"),
                "FolioRecepcion": "REC-2", "TotalRecepcion": Decimal("4000.00"),
                "TieneIncidencias": 1, "UUID": "UUID-2", "TotalCFDI": Decimal("4500.00"),
                "MetodoPago": "PPD", "EstatusSAT": "VIGENTE", "ProveedorNombre": "=EVIL()",
                "unidad_codigo": "U01",
            }]
        if "FROM DBO.COMPRAS_DOCUMENTOSFISCALES DF" in s:
            return [{
                "DocumentoFiscalID": 11, "UUID": "UUID-2", "Serie": "A", "Folio": "2",
                "MetodoPago": "PPD", "Total": Decimal("4500.00"), "EstatusSAT": "VIGENTE",
                "FechaEmision": date(2026, 10, 1), "ProveedorNombre": "=EVIL()",
                "unidad_codigo": "U01", "MontoPagado": Decimal("4500.00"),
                "UltimaFechaPago": date(2026, 10, 15), "TotalComplementado": Decimal("0.00"),
            }]
        if "FROM DBO.FINANZAS_CXP_PAGOSORIGENQUEUE Q" in s:
            return [{
                "PagoOrigenQueueID": 51, "DecisionPagoID": 21, "ImporteAPagar": Decimal("3000.00"),
                "EstadoEnvio": "EN_PROCESO", "EstadoAutorizacion": "AUTORIZADA",
                "FolioFactura": "F-2", "ProveedorNombre": "=EVIL()", "SyncSaldo": Decimal("3000.00"),
                "unidad_codigo": "U01", "MontoPagadoEfectivo": Decimal("0.00"),
                "PagosCount": 0, "AutEstado": "AUTORIZADA",
            }]
        if "FROM DBO.FINANZAS_CXP_SYNC S" in s:
            return [{
                "CxpSyncID": 101, "FolioFactura": "F-2", "ProveedorNombre": "=EVIL()",
                "SyncOriginal": Decimal("3000.00"), "SyncSaldo": Decimal("3000.00"),
                "FechaSync": date(2026, 12, 8), "unidad_codigo": "U01",
                "CuentaPorPagarID": 301, "CxpOriginal": Decimal("3000.00"),
                "CxpPagado": Decimal("1000.00"),
            }]
        if "FROM DBO.SYS_SCHEDULER_RUNTIMESTATE" in s:
            return [{"EstadoEjecucion": "PAUSADO"}]
        if "FROM DBO.FINANZAS_PRESUPUESTOS" in s:
            return [{
                "PresupuestoID": 2, "Categoria": "Operacion",
                "Monto_Presupuestado": Decimal("1000.00"),
                "Monto_Ejecutado": Decimal("2500.00"), "unidad_codigo": "U01",
            }]
        if "FROM DBO.FINANZAS_CAT_CUENTASBANCARIAS" in s:
            return [{
                "CuentaBancariaID": 2, "Alias": "Santander", "NumeroCuenta": "9876543210",
                "Activo": 1, "SaldoFinal": Decimal("500.00"), "FechaSaldo": date(2026, 12, 8),
            }]
        if "FROM DBO.COA_EXPEDIENTES" in s:
            return [{"ExpedienteID": 2, "TipoOperacionCodigo": "CXP", "EstadoCodigo": "BLOQUEADO", "ReferenciaOperacion": "F-2", "unidad_codigo": "U01"}]
        if "FROM DBO.FINANZAS_AUDITORIAFINANCIERA" in s:
            return []
        return []

    monkeypatch.setattr(mod, "fetch_all_dict", fake_fetch)

    res = mod.get_conciliacion_integral_11_dominios(
        unidad_negocio_pk=UNIT_A,
        unidades_permitidas=[UNIT_A],
        hoy=date(2026, 12, 8),
    )
    codes = {h["codigo"] for h in res["hallazgos"]}
    assert "INSTRUCCION_SIN_CONFIRMACION_BANCARIA" in codes
    assert "PPD_COMPLEMENTO_VENCIDO" in codes
    assert "DESFASE_COMPRAS_VS_CFDI" in codes
    assert "DESFASE_RECEPCION_VS_CFDI" in codes
    assert "DESFASE_MPRO_VS_CXP" in codes
    assert "SCHEDULER_PAUSADO_O_OBSOLETO" in codes
    assert "DEFICIT_PRESUPUESTAL" in codes
    assert "COBERTURA_BANCARIA_INSUFICIENTE" in codes
    assert "EXPEDIENTE_COA_OBSERVADO" in codes

    # Regla crítica: instrucción EN_PROCESO no suma a pagos efectivos
    assert res["resumen"]["pagos_efectivos_confirmados"] == 0
    assert res["resumen"]["monto_pagos_efectivos"] == 0.0
    assert res["resumen"]["instrucciones_enviadas_no_efectivas"] == 1
    assert res["resumen"]["monto_instrucciones_no_efectivas"] == 3000.0

    # Exportación CSV sanitiza CSV injection (=EVIL() -> '=EVIL())
    csv_text = mod.render_conciliacion_csv(res)
    assert csv_text.startswith("\ufeff")
    assert "'=EVIL()" in csv_text
    assert ",=EVIL()," not in csv_text


def test_conciliacion_dominio_invalido_fail_closed():
    with pytest.raises(HTTPException) as exc:
        mod.get_conciliacion_integral_11_dominios(dominio_filtro="DOMINIO_INVENTADO")
    assert exc.value.status_code == 400



# CxP 360: inspect the isolated candidate without importing application services.
def _cxp360_tree(relative_path):
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = (root / relative_path).read_text(encoding="utf-8-sig")
    return ast.parse(source, filename=relative_path)


@pytest.mark.parametrize("module_path", [
    "modules/finanzas/cuentas_por_pagar.py",
    "routes/portal_proveedores_repository_sql.py",
])
def test_cxp360_shared_fiscal_sql_contract(module_path):
    import ast
    import re

    tree = _cxp360_tree(module_path)
    imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imports.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                   for alias in node.names)
    assert "core.sql_first.db" in imports
    literals = [node.value for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    names = set(re.findall(r"\b[a-z_][a-z_0-9]*\b", "\n".join(literals).lower()))
    required = {"compras_documentosfiscales", "compras_documentosfiscalesestatus",
                "compras_documentosfiscalesrelaciones", "compras_recepciones"}
    assert not required - names, (module_path, sorted(required - names))


@pytest.mark.parametrize("handler,service", [
    ("upload_invoice", "upload_cfdi_document"),
    ("upload_ppd_complement", "upload_ppd_complement_document"),
])
def test_cxp360_portal_upload_delegation(handler, service):
    import ast

    tree = _cxp360_tree("routes/portal_proveedores.py")
    handlers = [n for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == handler]
    assert len(handlers) == 1, handler
    calls = [n.func for stmt in handlers[0].body for n in ast.walk(stmt)
             if isinstance(n, ast.Call)]
    assert any(getattr(fn, "attr", None) == service or getattr(fn, "id", None) == service
               for fn in calls), (handler, service)


def test_cxp360_finance_has_no_duplicate_portal_writers():
    import ast

    tree = _cxp360_tree("modules/finanzas/cuentas_por_pagar.py")
    reserved = {"upload_cfdi_document", "upload_ppd_complement_document",
                "resolve_cfdi_identity"}
    duplicates = {node.name for node in ast.walk(tree)
                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.name in reserved}
    assert not duplicates, sorted(duplicates)
