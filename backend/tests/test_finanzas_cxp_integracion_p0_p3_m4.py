"""Regresión integrada P0+P1+P2+P3 FINANZAS_CXP M4 y guardián físico S30.

Valida conjuntamente:
- Montaje completo de rutas CxP en cuentas_por_pagar.router sin doble prefijo y antes de /{factura_id}.
- Aislamiento RBAC por permiso efectivo (FINANZAS_VER vs FINANZAS_EDITAR vs FINANZAS_ADMINISTRAR).
- Paridad de identificadores CXP_<id>, <id> numérico y HashOrigen SHA-256 en ciclo P2.
- Alineación estricta de columnas SQL con el esquema real de EDARSAHUB.
- Guardián fail-closed para ejecución física S30 (bloquea EDARSAHUB compartida y Producción).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import time
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "hermetic-cxp-p0-p3-m4-secret")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "hermetic.local")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "SYNTH_ISOLATED")
os.environ.setdefault("EDARSAHUB_SQL_USER", "synth")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "synth")

from core.security import get_current_user
from modules.finanzas import (
    cuentas_por_pagar as cxp,
    cxp_conciliacion_integral as conc,
    cxp_pagos_ciclo_p2 as ciclo,
    cxp_tesoreria_p1 as p1,
)

UNIT_A = "11111111-1111-4111-8111-111111111111"
HASH_A = "b" * 64


def evaluate_s30_physical_readiness(
    *,
    environment: str,
    target_database: str,
    accredited_isolated_dev: bool,
    sucursales_fiscal_rows: int,
) -> dict:
    """Guardián fail-closed del escenario físico S30: nunca ejecuta contra EDARSAHUB o Producción."""
    env_norm = str(environment or "").strip().upper()
    db_norm = str(target_database or "").strip().upper()
    blockers = []
    if "PROD" in env_norm:
        blockers.append("PRODUCTION_ENV_FORBIDDEN")
    if not db_norm or db_norm == "EDARSAHUB":
        blockers.append("SHARED_EDARSAHUB_DB_FORBIDDEN")
    if not accredited_isolated_dev:
        blockers.append("ISOLATED_DEV_SQL_NOT_ACCREDITED")
    if int(sucursales_fiscal_rows or 0) <= 0:
        blockers.append("RH_CAT_SUCURSALES_FISCAL_EMPTY")
    return {
        "ready": len(blockers) == 0,
        "status": "READY_FOR_PHYSICAL_S30" if not blockers else "BLOCKED_EXTERNAL_DEPENDENCY",
        "blockers": blockers,
        "production_touched": False,
    }


def test_p3_all_cxp_routes_mounted_without_double_prefix_before_wildcard():
    paths = [r.path for r in cxp.router.routes]
    double_prefixed = [
        p for p in paths if "/finanzas/cuentas-por-pagar/finanzas/cuentas-por-pagar" in p
    ]
    assert double_prefixed == []
    wildcard_idx = paths.index("/finanzas/cuentas-por-pagar/{factura_id}")
    required_p2 = [
        "/finanzas/cuentas-por-pagar/ciclo/estado/{factura_id}",
        "/finanzas/cuentas-por-pagar/ciclo/parciales/{factura_id}",
        "/finanzas/cuentas-por-pagar/ciclo/instruccion-bancaria",
        "/finanzas/cuentas-por-pagar/ciclo/reprogramar",
        "/finanzas/cuentas-por-pagar/ciclo/cancelar",
        "/finanzas/cuentas-por-pagar/ciclo/rechazo-bancario",
        "/finanzas/cuentas-por-pagar/ciclo/reversion",
        "/finanzas/cuentas-por-pagar/ciclo/cierre-obligacion",
        "/finanzas/cuentas-por-pagar/conciliacion-integral",
        "/finanzas/cuentas-por-pagar/conciliacion-integral/export",
    ]
    for route_path in required_p2:
        assert route_path in paths, f"Falta ruta P2 montada: {route_path}"
        assert paths.index(route_path) < wildcard_idx


def test_p2_rbac_unit_filter_uses_effective_write_permission_code(monkeypatch):
    seen_calls = []

    def fake_require_any(current_user, codes):
        return {
            "permission_code": list(codes)[0],
            "permitido": True,
            "restriccion_sucursal": True,
            "usuario_id": 88,
        }

    def fake_resolve_unit(current_user, unidad_ref=None, permission_code="FINANZAS_VER"):
        seen_calls.append({"user_id": current_user.get("usuario_id"), "permission_code": permission_code})
        return None, [UNIT_A]

    monkeypatch.setattr(ciclo, "require_any_finanzas_permission", fake_require_any)
    monkeypatch.setattr(ciclo, "resolve_finanzas_unit_filter", fake_resolve_unit)
    monkeypatch.setattr(
        ciclo,
        "emitir_instruccion_bancaria_offline_tx",
        lambda **kw: {"ok": True, "modo_simulacion_offline": True, "pago_real_ejecutado": False, "unidades": kw["unidades_permitidas"]},
    )
    monkeypatch.setattr(conc, "require_any_finanzas_permission", fake_require_any)
    monkeypatch.setattr(conc, "resolve_finanzas_unit_filter", fake_resolve_unit)
    monkeypatch.setattr(
        conc,
        "get_conciliacion_integral_11_dominios",
        lambda **kw: {"resumen": {"total_dominios": 11}, "dominios": [], "hallazgos": []},
    )

    app = FastAPI()
    app.include_router(cxp.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"usuario_id": 88, "_sql_usuario_id": 88, "email": "operador@edarsa.local"}
    client = TestClient(app)

    r_post = client.post(
        "/api/finanzas/cuentas-por-pagar/ciclo/instruccion-bancaria",
        json={"pago_origen_queue_id": 10, "cuenta_bancaria_id": 5},
    )
    assert r_post.status_code == 200
    assert r_post.json()["pago_real_ejecutado"] is False
    assert seen_calls[-1] == {"user_id": 88, "permission_code": "FINANZAS_EDITAR"}

    r_get = client.get("/api/finanzas/cuentas-por-pagar/conciliacion-integral")
    assert r_get.status_code == 200
    assert seen_calls[-1] == {"user_id": 88, "permission_code": "FINANZAS_VER"}


def test_p2_ciclo_accepts_cxp_prefix_numeric_and_hash_parity(monkeypatch):
    def fake_fetch(sql, params=None):
        s = sql.upper()
        if "FROM DBO.FINANZAS_CXP_SYNC" in s:
            return [{
                "CxpSyncID": 566745,
                "HashOrigen": HASH_A,
                "UnidadNegocio": "ORIGEN",
                "UnidadNegocioNombre": "Origen",
                "UnidadNegocioID": UNIT_A,
                "ProveedorID": "10",
                "ProveedorNombre": "Proveedor Demo",
                "FolioFactura": "F-566745",
                "FolioEntrada": "E-566745",
                "FechaEntrada": date(2026, 12, 1),
                "FechaVencimiento": date(2026, 12, 15),
                "MontoOriginal": Decimal("1000.00"),
                "MontoPagado": Decimal("0.00"),
                "Saldo": Decimal("1000.00"),
            }]
        return []

    monkeypatch.setattr(ciclo, "fetch_all_dict", fake_fetch)
    t0 = time.perf_counter()
    r_num = ciclo.get_ciclo_estado_factura(factura_id="566745", unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 9))
    r_cxp = ciclo.get_ciclo_estado_factura(factura_id="CXP_566745", unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 9))
    r_hash = ciclo.get_ciclo_estado_factura(factura_id=HASH_A, unidades_permitidas=[UNIT_A], hoy=date(2026, 12, 9))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert r_num["factura_id"] == r_cxp["factura_id"] == r_hash["factura_id"] == "566745"
    assert len(r_cxp["etapas_11"]) == 11
    assert elapsed_ms < 500.0


def test_p1_p2_sql_canonical_column_contracts_against_edarsahub_schema():
    conc_src = Path(conc.__file__).read_text(encoding="utf-8")
    ciclo_src = Path(ciclo.__file__).read_text(encoding="utf-8")
    p1_src = Path(p1.__file__).read_text(encoding="utf-8")

    assert "u.unidad_negocio_pk" not in conc_src
    assert "u.unidad_negocio_pk" not in ciclo_src
    assert "u.empresa_id" not in ciclo_src
    assert "u.sucursal_id" not in ciclo_src
    assert "ut.Codigo = 'AUT_TES_PAGOS'" not in conc_src
    assert "ut.Codigo = 'AUT_TES_PAGOS'" not in ciclo_src
    assert "JobName = 'sync_cxp_facturas'" not in p1_src
    assert "PausadoAdministrativo" in p1_src
    assert "PausadoAdministrativo" in conc_src


def test_s30_physical_readiness_guard_fails_closed_against_shared_edarsahub():
    blocked_shared = evaluate_s30_physical_readiness(
        environment="PREVIEW",
        target_database="EDARSAHUB",
        accredited_isolated_dev=False,
        sucursales_fiscal_rows=0,
    )
    assert blocked_shared["ready"] is False
    assert blocked_shared["status"] == "BLOCKED_EXTERNAL_DEPENDENCY"
    assert "SHARED_EDARSAHUB_DB_FORBIDDEN" in blocked_shared["blockers"]
    assert "ISOLATED_DEV_SQL_NOT_ACCREDITED" in blocked_shared["blockers"]
    assert "RH_CAT_SUCURSALES_FISCAL_EMPTY" in blocked_shared["blockers"]
    assert blocked_shared["production_touched"] is False

    blocked_prod = evaluate_s30_physical_readiness(
        environment="PRODUCTION",
        target_database="EDARSAHUB_QA",
        accredited_isolated_dev=True,
        sucursales_fiscal_rows=5,
    )
    assert blocked_prod["ready"] is False
    assert "PRODUCTION_ENV_FORBIDDEN" in blocked_prod["blockers"]

    ready_isolated = evaluate_s30_physical_readiness(
        environment="DEVELOPMENT",
        target_database="EDARSAHUB_DEV_ISOLATED",
        accredited_isolated_dev=True,
        sucursales_fiscal_rows=5,
    )
    assert ready_isolated["ready"] is True
    assert ready_isolated["status"] == "READY_FOR_PHYSICAL_S30"
    assert ready_isolated["production_touched"] is False


def test_m4_perf_optimizations_preserve_equivalence_and_eliminate_redundant_calls(monkeypatch):
    import asyncio
    import gzip
    import json

    sample_rows = [
        {
            "CxpSyncID": 101,
            "HashOrigen": "a" * 64,
            "ProveedorID": "P1",
            "ProveedorNombre": "Prov Uno",
            "ProveedorRFC": "XAXX010101000",
            "TipoProveedor": "A",
            "TipoProveedorNombre": "ALIMENTOS",
            "UnidadNegocio": "U01",
            "UnidadNegocioIDCanonica": "11111111-1111-1111-1111-111111111111",
            "UnidadNegocioCodigoCanonico": "U01",
            "UnidadNegocioNombreCanonico": "Unidad 1",
            "FolioEntrada": "E1",
            "FolioFactura": "F1",
            "FechaVencimiento": "2026-11-01",
            "DiasVencido": 10,
            "MontoOriginal": 1000.0,
            "MontoPagado": 200.0,
            "Saldo": 800.0,
            "DecisionPagoCanonica": 0,
            "ImporteAPagarCanonico": 0.0,
            "EstadoAutorizacionPago": "SIN_DECISION",
        },
        {
            "CxpSyncID": 102,
            "HashOrigen": "b" * 64,
            "ProveedorID": "P2",
            "ProveedorNombre": "Prov Dos",
            "ProveedorRFC": "XEXX010101000",
            "TipoProveedor": "B",
            "TipoProveedorNombre": "BEBIDAS",
            "UnidadNegocio": "U01",
            "UnidadNegocioIDCanonica": "11111111-1111-1111-1111-111111111111",
            "UnidadNegocioCodigoCanonico": "U01",
            "UnidadNegocioNombreCanonico": "Unidad 1",
            "FolioEntrada": "E2",
            "FolioFactura": "F2",
            "FechaVencimiento": "2026-12-20",
            "DiasVencido": 0,
            "MontoOriginal": 500.0,
            "MontoPagado": 0.0,
            "Saldo": 500.0,
            "DecisionPagoCanonica": 0,
            "ImporteAPagarCanonico": 0.0,
            "EstadoAutorizacionPago": "SIN_DECISION",
        },
    ]
    monkeypatch.setattr(cxp, "_cxp_rows_canonico", lambda *a, **kw: sample_rows)
    monkeypatch.setattr(cxp, "resolve_finanzas_unit_filter", lambda *a, **kw: (None, None))

    full = asyncio.run(cxp.listar_facturas_pendientes(current_user={"_sql_usuario_id": 8}))
    paged = asyncio.run(
        cxp.listar_facturas_pendientes(page=1, page_size=1, current_user={"_sql_usuario_id": 8})
    )
    assert full["totales"] == paged["totales"]
    assert paged["paginacion"]["total_facturas"] == 2
    assert paged["paginacion"]["returned_facturas"] == 1
    assert paged["paginacion"]["has_next"] is True

    gz_resp = asyncio.run(
        cxp.listar_facturas_pendientes(accept_encoding="gzip, deflate", current_user={"_sql_usuario_id": 8})
    )
    assert gz_resp.headers.get("Content-Encoding") == "gzip"
    decoded = json.loads(gzip.decompress(gz_resp.body).decode("utf-8"))
    assert decoded == full

    # Verify evaluar_excepciones_financieras does NOT compute presupuesto/fondos twice
    calls = {"pres": 0, "fondos": 0}
    def _fake_pres(*a, **kw):
        calls["pres"] += 1
        return {"periodo": {"anio": 2026, "mes": 12}, "tiene_presupuesto_configurado": False, "resumen": {"excede_presupuesto": False}, "unidades": []}
    def _fake_fondos(*a, **kw):
        calls["fondos"] += 1
        return {"estado": "SUFICIENTE", "max_dias_antiguedad_saldo": 3, "resumen": {"fondos_disponibles_netos": 10000.0, "cuentas_desactualizadas": 0}, "cuentas": []}
    monkeypatch.setattr(p1, "get_disponibilidad_presupuestal", _fake_pres)
    monkeypatch.setattr(p1, "get_disponibilidad_fondos", _fake_fondos)
    monkeypatch.setattr(p1, "listar_programacion_pagos", lambda *a, **kw: {"ordenes": []})
    monkeypatch.setattr(p1, "fetch_all_dict", lambda sql, params=None: [{"ok": 0}] if "OBJECT_ID" in sql else [])
    p1.evaluar_excepciones_financieras(None, None)
    assert calls["pres"] == 1
    assert calls["fondos"] == 1
