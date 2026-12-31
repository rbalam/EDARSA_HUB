"""Pruebas P0 Rendimiento Macrolote B — Comercial V2, Operación en Curso, Contratos y Presupuestos.

Valida:
1. get_ventas_dia_abiertas usa agregación SQL OPENJSON por defecto (sin transferir
   detalle_abiertas_json) y conserva fallback/compatibilidad con include_detalle_json=True.
2. build_current_operation agrupa unidades con misma fecha operativa en 1 consulta batch
   cuando usa el lector canónico, preservando compatibilidad con lectores inyectados.
3. construir_contrato_periodo_interno consolida los 6 agregados/unidades en 1 consulta SQL
   con paridad exacta y respeta monkeypatches de pruebas existentes.
4. presupuestos_repository._execute_readonly_query reutiliza el pool SQL web centralizado.
5. Endpoints comerciales/operación/periodos delegan SQL bloqueante a asyncio.to_thread.
"""

from __future__ import annotations

import os
from datetime import date
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from modules.comercial_analytics import repository_operational as op_repo
from modules.comercial_analytics import routes as analytics_routes
from modules.comercial_v2 import periodos_routes
from modules.comercial_v2 import presupuestos_repository as pres_repo
from modules.comercial_v2 import repository_readonly as rr
from modules.comercial_v2.periodos import ModoPeriodo


def test_get_ventas_dia_abiertas_uses_sql_openjson_by_default(monkeypatch):
    queries = []

    def _fake_query(sql):
        queries.append(sql)
        return [
            {
                "id": 1,
                "unidad_negocio_pk": "130MID",
                "unidad_negocio_codigo": "130MID",
                "unidad_negocio_nombre": "130° MERIDA",
                "sistema_origen": "SOFTRESTAURANT",
                "fecha_operacion": date(2026, 12, 17),
                "ventas_abiertas": 150000.0,
                "tickets_abiertos": 30,
                "pax_abiertos": 80,
                "ventas_cerradas_dia": 0.0,
                "tickets_cerrados_dia": 0,
                "pax_cerrados_dia": 0,
                "total_estimado_dia": 150000.0,
                "propinas_abiertas": 12000.0,
                "propinas_cerradas_dia": 0.0,
                "propinas_total": 12000.0,
                "detalle_abiertas_json": None,
                "_ventas_dia_source": "DETALLE_ABIERTAS_JSON_MAS_CERRADAS_TOTAL_POS_COMPAT",
            }
        ]

    monkeypatch.setattr(rr, "_execute_readonly_query", _fake_query)
    monkeypatch.setattr(rr, "_resolver_unidades_abiertas", lambda u: ({"130MID"}, {"130MID": "pk-mid"}))

    rows = rr.get_ventas_dia_abiertas(date(2026, 12, 17), ["130MID"])
    assert len(rows) == 1
    assert rows[0]["unidad_negocio_pk"] == "pk-mid"
    assert rows[0]["total_estimado_dia"] == 150000.0
    assert "CROSS APPLY OPENJSON(l.sr_json)" in queries[0]
    assert "CAST(NULL AS NVARCHAR(1)) AS detalle_abiertas_json" in queries[0]


def test_build_current_operation_batches_same_date_with_default_reader(monkeypatch):
    calls = []

    def _fake_default_reader(op_date, units):
        calls.append((op_date.isoformat(), list(units)))
        return [
            {
                "unidad_negocio_codigo": u,
                "unidad_negocio_id": u,
                "unidad_negocio_nombre": f"Unit {u}",
                "fecha_operacion": op_date.isoformat(),
                "ventas_abiertas": 100.0,
                "ventas_cerradas_dia": 50.0,
                "propinas_abiertas": 10.0,
                "propinas_cerradas_dia": 5.0,
                "tickets_abiertos": 1,
                "tickets_cerrados_dia": 1,
                "pax_abiertos": 2,
                "pax_cerrados_dia": 2,
            }
            for u in units
        ]

    monkeypatch.setattr(op_repo, "get_ventas_dia_abiertas", _fake_default_reader)

    res = op_repo.build_current_operation(
        allowed_unit_codes=["U1", "U2", "U3"],
        date_resolver=lambda _u: date(2026, 12, 17),
    )
    # 1 sola consulta batch para las 3 unidades con misma fecha operativa
    assert calls == [("2026-12-17", ["U1", "U2", "U3"])]
    assert len(res["items"]) == 3
    assert res["totales"]["operacion_estimada"]["ventas"] == 450.0


def test_construir_contrato_periodo_consolidado_single_sql_roundtrip(monkeypatch):
    sql_calls = []

    def _fake_query(sql):
        sql_calls.append(sql)
        if "GROUP BY CAST(fecha_operacion AS DATE), unidad_negocio_id" in sql:
            return [
                {"fecha_operacion": date(2026, 12, 17), "unidad_negocio_id": "130MID", "ventas": 1000.0, "pax": 10, "cheques": 5},
                {"fecha_operacion": date(2026, 12, 16), "unidad_negocio_id": "130MID", "ventas": 800.0, "pax": 8, "cheques": 4},
                {"fecha_operacion": date(2025, 12, 17), "unidad_negocio_id": "130MID", "ventas": 500.0, "pax": 5, "cheques": 2},
            ]
        return [
            {"fecha_operacion": date(2026, 12, 10), "ventas_total": 900.0},
            {"fecha_operacion": date(2026, 12, 3), "ventas_total": 950.0},
        ]

    monkeypatch.setattr(periodos_routes, "_execute_readonly_query", _fake_query)

    contrato = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 17),
        fecha_fin=date(2026, 12, 17),
        fecha_corte_datos=date(2026, 12, 17),
        unidades=["130MID"],
    )
    # Solo 2 consultas SQL (1 consolidada para actual/inmediato/anual + 1 serie proyeccion) en lugar de 7
    assert len(sql_calls) == 2
    assert contrato["actual"]["ventas"] == 1000.0
    assert contrato["comparativos"]["inmediato"]["ventas"] == 800.0
    assert contrato["comparativos"]["inmediato"]["var_ventas"] == 25.0
    assert contrato["comparativos"]["anual"]["ventas"] == 500.0
    assert contrato["comparativos"]["anual"]["var_ventas"] == 100.0
    assert contrato["unidades_con_datos"]["actual"] == 1


def test_presupuestos_repository_uses_pooled_query_helper(monkeypatch):
    called = {}
    import core.db as core_db

    def _fake_exec(**kwargs):
        called.update(kwargs)
        return [{"ok": 1}]

    monkeypatch.setattr(core_db, "execute_sql_query_params", _fake_exec)
    rows = pres_repo._execute_readonly_query("SELECT 1 AS ok", ("x",))
    assert rows == [{"ok": 1}]
    assert called["context"] == "web"
    assert called["raise_on_error"] is True
    assert called["params"] == ("x",)


@pytest.mark.asyncio
async def test_analytics_and_periodos_routes_offload_to_threadpool(monkeypatch):
    offloaded = []
    orig_to_thread = analytics_routes.asyncio.to_thread

    async def _spy(fn, *args, **kwargs):
        offloaded.append(getattr(fn, "__name__", str(fn)))
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(analytics_routes.asyncio, "to_thread", _spy)
    monkeypatch.setattr(analytics_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["130MID"]))
    monkeypatch.setattr(analytics_routes, "build_current_operation", lambda allowed_unit_codes: {"items": [], "totales": {}})

    resp = await analytics_routes.commercial_current_operation(current_user={"UsuarioID": 1})
    assert resp["success"] is True

    monkeypatch.setattr(periodos_routes.asyncio, "to_thread", _spy)
    monkeypatch.setattr(periodos_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["130MID"]))
    monkeypatch.setattr(periodos_routes, "_consultar_periodos_disponibles", lambda unidades: {"anios": []})
    resp_disp = await periodos_routes.obtener_periodos_disponibles(unidad_negocio_pk=None, current_user={"UsuarioID": 1})
    assert resp_disp["success"] is True
    assert len(offloaded) == 2
