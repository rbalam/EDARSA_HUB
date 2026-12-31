"""Pruebas de regresión M0 Comercial Recovery R4.

Valida:
1. Aislamiento fail-closed en `comercial_v2_dashboard` de unidades no-POS SQL
   (ej. DOGHAUS_MERIDA ENTERPRISE / API_LOCAL) reutilizando resolvers canónicos
   (`CorporateFilterService`, `UnidadesService`, `core.system_type_utils`,
   `core.connections.pos_runtime_resolver._is_sql_data_source`).
2. Preservación estricta fail-closed (HTTP 503 FECHA_OPERACION_NO_DISPONIBLE)
   para unidades POS SQL (SoftRestaurant/MPRO), unidades desconocidas o corruptas,
   y consultas exclusivas de unidades sin fecha operativa.
3. Propagación de `sin_configuracion_turnos` en `repository_operational`.
4. Identificación explícita de comparativos intradía parcial vs jornada completa
   cerrada en `periodos.py` y `periodos_routes.py`, preservando etiquetas canónicas.
5. Contratos frontend en `commercialPeriodContract.js` y `TableroEjecutivo.js`
   (alineación de `PresupuestoVentasPanel` con el selector, aislamiento de errores
   en carga inicial, desbloqueo de cambio de filtros, cache STALE por periodo y
   preservación de orden KPI-First).
"""
from __future__ import annotations

import asyncio
import os
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from modules.comercial_analytics import repository_operational as op_repo
from modules.comercial_v2 import periodos as periodos_mod
from modules.comercial_v2 import periodos_routes as periodos_routes_mod
from modules.comercial_v2 import routes as cv2_routes

ROOT = Path(__file__).resolve().parents[2]


def _catalog_fixture() -> dict[str, dict]:
    return {
        "130MID": {
            "unidad_negocio_pk": "pk-130mid",
            "codigo": "130MID",
            "nombre": "130° MERIDA",
            "system_type": "SoftRestaurant",
            "sistema": "SoftRestaurant",
            "tipo_conexion": "DATA_SOURCE",
        },
        "130QRO": {
            "unidad_negocio_pk": "pk-130qro",
            "codigo": "130QRO",
            "nombre": "130° QUERETARO",
            "system_type": "MPRO",
            "sistema": "MPRO",
            "tipo_conexion": "DATA_SOURCE",
        },
        "DOGHAUS_MERIDA": {
            "unidad_negocio_pk": "6cf84f45-3b33-4cca-aa92-ccb444c09b9b",
            "codigo": "DOGHAUS_MERIDA",
            "nombre": "DOGHAUS MERIDA",
            "system_type": "ENTERPRISE",
            "sistema": "ENTERPRISE",
        },
        "API_UNIT": {
            "unidad_negocio_pk": "pk-api-unit",
            "codigo": "API_UNIT",
            "nombre": "UNIDAD API",
            "system_type": "API_LOCAL",
            "sistema": "API_LOCAL",
            "tipo_conexion": "API_LOCAL",
        },
        "CORRUPT_UNIT": {
            "unidad_negocio_pk": "pk-corrupt",
            "codigo": "CORRUPT_UNIT",
            "nombre": "UNIDAD CORRUPTA",
            "system_type": "TYPO_DESCONOCIDO",
            "sistema": "TYPO_DESCONOCIDO",
        },
    }


def _patch_canonical_catalog(monkeypatch, catalog: dict[str, dict]) -> None:
    by_pk = {v["unidad_negocio_pk"]: v for v in catalog.values()}

    def _get_by_codigo(code):
        if not code:
            return None
        return catalog.get(str(code).strip().upper())

    def _get_by_pk(pk):
        if not pk:
            return None
        return by_pk.get(str(pk).strip())

    def _resolver_unidad(val):
        u = _get_by_codigo(val) or _get_by_pk(val)
        if not u:
            return {"pk": None, "codigo": None, "nombre": str(val or "")}
        return {"pk": u["unidad_negocio_pk"], "codigo": u["codigo"], "nombre": u["nombre"]}

    monkeypatch.setattr(cv2_routes.UnidadesService, "get_by_codigo", staticmethod(_get_by_codigo))
    monkeypatch.setattr(cv2_routes.UnidadesService, "get_by_pk", staticmethod(_get_by_pk))
    monkeypatch.setattr(cv2_routes.CorporateFilterService, "resolver_unidad", staticmethod(_resolver_unidad))


def test_es_unidad_no_pos_sql_aislable_reutiliza_resolvers_canonicos_fail_closed(monkeypatch):
    _patch_canonical_catalog(monkeypatch, _catalog_fixture())

    assert cv2_routes._es_unidad_no_pos_sql_aislable("DOGHAUS_MERIDA") is True
    assert cv2_routes._es_unidad_no_pos_sql_aislable("6cf84f45-3b33-4cca-aa92-ccb444c09b9b") is True
    assert cv2_routes._es_unidad_no_pos_sql_aislable("API_UNIT") is True

    # Fail-closed: POS SQL, desconocidas o corruptas nunca se aíslan
    assert cv2_routes._es_unidad_no_pos_sql_aislable("130MID") is False
    assert cv2_routes._es_unidad_no_pos_sql_aislable("130QRO") is False
    assert cv2_routes._es_unidad_no_pos_sql_aislable("U2") is False
    assert cv2_routes._es_unidad_no_pos_sql_aislable("CORRUPT_UNIT") is False
    assert cv2_routes._es_unidad_no_pos_sql_aislable("") is False


def test_dashboard_aisla_doghaus_sin_derribar_unidades_pos_y_mantiene_503_en_pos(monkeypatch):
    _patch_canonical_catalog(monkeypatch, _catalog_fixture())

    async def _unidades_permitidas(_user):
        return ["130MID", "130QRO", "DOGHAUS_MERIDA"]

    monkeypatch.setattr(cv2_routes, "get_unidades_permitidas_v2", _unidades_permitidas)
    monkeypatch.setattr(cv2_routes, "_resolver_unidad_codigo_runtime", lambda u: u)
    monkeypatch.setattr(
        cv2_routes,
        "_resolver_fechas_operativas_comercial",
        lambda _u: (
            {"130MID": date(2026, 12, 28), "130QRO": date(2026, 12, 28)},
            ["DOGHAUS_MERIDA"],
        ),
    )

    captured_scopes = []

    def _fake_agregados(fi, ff, unidades, meses, excluir_dia_operativo_actual=True):
        captured_scopes.append(("agregados", list(unidades)))
        return {
            "ventas_total": 300000.0,
            "propinas_total": 30000.0,
            "tickets_total": 100,
            "pax_total": 250,
            "total_registros": 2,
            "total_unidades": 2,
            "total_dias": 1,
        }

    def _fake_por_unidad(fi, ff, unidades, meses, excluir_dia_operativo_actual=True):
        captured_scopes.append(("por_unidad", list(unidades)))
        return [
            {
                "unidad_negocio_pk": "130MID",
                "unidad_negocio_codigo": "130MID",
                "unidad_negocio_nombre": "130° MERIDA",
                "sistema_origen": "SoftRestaurant",
                "ventas_total": 180000.0,
                "propinas_total": 18000.0,
                "tickets_total": 60,
                "pax_total": 150,
                "dias": 1,
                "fecha_min": date(2026, 12, 23),
                "fecha_max": date(2026, 12, 23),
            },
            {
                "unidad_negocio_pk": "130QRO",
                "unidad_negocio_codigo": "130QRO",
                "unidad_negocio_nombre": "130° QUERETARO",
                "sistema_origen": "MPRO",
                "ventas_total": 120000.0,
                "propinas_total": 12000.0,
                "tickets_total": 40,
                "pax_total": 100,
                "dias": 1,
                "fecha_min": date(2026, 12, 23),
                "fecha_max": date(2026, 12, 23),
            },
        ]

    monkeypatch.setattr(cv2_routes, "get_kpis_diarios_agregados", _fake_agregados)
    monkeypatch.setattr(cv2_routes, "get_kpis_por_unidad", _fake_por_unidad)
    monkeypatch.setattr(cv2_routes, "get_ventas_dia_abiertas", lambda _f, _u: [])
    monkeypatch.setattr(cv2_routes, "_get_variaciones_comparativas", lambda *a, **kw: {})
    monkeypatch.setattr(
        cv2_routes,
        "_calcular_totales_variaciones",
        lambda totales, fi, ff, fmax, unidades: (
            captured_scopes.append(("totales_var", list(unidades))) or dict(totales)
        ),
    )

    resp = asyncio.run(
        cv2_routes.comercial_v2_dashboard(
            fecha_inicio=date(2026, 12, 23),
            fecha_fin=date(2026, 12, 23),
            unidad_negocio_pk=None,
            meses=None,
            current_user={"id": "TEST"},
        )
    )
    assert resp.success is True
    assert resp.data["totales"]["ventas_total"] == 300000.0
    assert resp.data["filtros_aplicados"]["unidades"] == ["130MID", "130QRO"]
    assert resp.data["filtros_aplicados"]["unidades_sin_fecha_operativa_aisladas"] == ["DOGHAUS_MERIDA"]
    assert all("DOGHAUS_MERIDA" not in scope for _, scope in captured_scopes)

    # Si únicamente se solicita DOGHAUS_MERIDA (sin unidades operativas) -> fail-closed 503
    async def _solo_doghaus(_user):
        return ["DOGHAUS_MERIDA"]

    monkeypatch.setattr(cv2_routes, "get_unidades_permitidas_v2", _solo_doghaus)
    monkeypatch.setattr(
        cv2_routes,
        "_resolver_fechas_operativas_comercial",
        lambda _u: ({}, ["DOGHAUS_MERIDA"]),
    )
    with pytest.raises(HTTPException) as exc_solo:
        asyncio.run(
            cv2_routes.comercial_v2_dashboard(
                fecha_inicio=date(2026, 12, 23),
                fecha_fin=date(2026, 12, 23),
                unidad_negocio_pk=None,
                meses=None,
                current_user={"id": "TEST"},
            )
        )
    assert exc_solo.value.status_code == 503
    assert exc_solo.value.detail["error"] == "FECHA_OPERACION_NO_DISPONIBLE"

    # Si falta una unidad POS SQL (130QRO) -> fail-closed 503
    monkeypatch.setattr(cv2_routes, "get_unidades_permitidas_v2", _unidades_permitidas)
    monkeypatch.setattr(
        cv2_routes,
        "_resolver_fechas_operativas_comercial",
        lambda _u: ({"130MID": date(2026, 12, 28)}, ["130QRO", "DOGHAUS_MERIDA"]),
    )
    with pytest.raises(HTTPException) as exc_pos:
        asyncio.run(
            cv2_routes.comercial_v2_dashboard(
                fecha_inicio=date(2026, 12, 23),
                fecha_fin=date(2026, 12, 23),
                unidad_negocio_pk=None,
                meses=None,
                current_user={"id": "TEST"},
            )
        )
    assert exc_pos.value.status_code == 503
    assert exc_pos.value.detail["unidades_sin_fecha_operativa"] == ["130QRO"]


def test_repository_operational_propaga_sin_configuracion_turnos(monkeypatch):
    def _fake_window(code):
        return SimpleNamespace(
            fecha_operacion=date(2026, 12, 28),
            metodo_fecha_operacion="FALLBACK_DIA_ACTUAL" if code == "DOGHAUS_MERIDA" else "TURNO_ACTIVO",
            turno_operativo_codigo="FUERA_HORARIO" if code == "DOGHAUS_MERIDA" else "MATUTINO",
            timestamp_consulta=datetime(2026, 12, 28, 18, 0),
            alertas=["SIN_CONFIGURACION_TURNOS"] if code == "DOGHAUS_MERIDA" else [],
        )

    monkeypatch.setattr(op_repo, "get_operational_window", _fake_window)
    res = op_repo.build_current_operation(
        allowed_unit_codes=["130MID", "DOGHAUS_MERIDA"],
        sales_reader=lambda _d, _u: [],
    )
    by_unit = {it["unidad_negocio_id"]: it for it in res["items"]}
    assert by_unit["DOGHAUS_MERIDA"].get("sin_configuracion_turnos") is True
    assert by_unit["130MID"].get("sin_configuracion_turnos") is None


def test_periodos_identifica_comparativo_intradia_vs_jornada_completa(monkeypatch):
    etiquetas = periodos_mod.resolver_etiquetas(periodos_mod.ModoPeriodo.VENTAS_DIA)
    assert etiquetas.comparativo_inmediato == "vs Día Ant."
    assert etiquetas.comparativo_anual == "vs Día Año Ant."
    assert "intradía parcial" in etiquetas.tooltip_inmediato.lower()
    assert "jornada completa cerrada" in etiquetas.tooltip_anual.lower()

    monkeypatch.setattr(
        periodos_routes_mod,
        "_consultar_agregado",
        lambda **kw: {
            "ventas": 100000.0,
            "pax": 100,
            "cheques": 50,
            "pax_promedio": 1000.0,
            "cheque_promedio": 2000.0,
            "dias": 1,
            "unidades_con_datos": 5,
        },
    )
    monkeypatch.setattr(
        periodos_routes_mod,
        "_consultar_unidades_con_datos",
        lambda **kw: ["130MID"],
    )
    monkeypatch.setattr(
        periodos_routes_mod,
        "_consultar_ventas_diarias",
        lambda **kw: [],
    )

    contrato_dia = periodos_routes_mod.construir_contrato_periodo_interno(
        modo=periodos_mod.ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 28),
        fecha_fin=date(2026, 12, 28),
        unidades=["130MID"],
    )
    assert contrato_dia["periodos"]["comparativo_intradia_vs_jornada_completa"] is True
    assert contrato_dia["comparativos"]["comparativo_intradia_vs_jornada_completa"] is True
    assert contrato_dia["comparativos"]["base_comparativa"] == "JORNADA_COMPLETA_CERRADA"

    contrato_cerrado = periodos_routes_mod.construir_contrato_periodo_interno(
        modo=periodos_mod.ModoPeriodo.MENSUAL,
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 23),
        fecha_corte_datos=date(2026, 12, 23),
        unidades=["130MID"],
    )
    assert contrato_cerrado["periodos"]["comparativo_intradia_vs_jornada_completa"] is False
    assert contrato_cerrado["comparativos"]["base_comparativa"] == "PERIODO_EQUIVALENTE_CERRADO"


def test_frontend_contracts_tablero_ejecutivo_y_presupuesto_scope():
    contract_src = (ROOT / "frontend/src/pages/commercialPeriodContract.js").read_text(encoding="utf-8")
    tablero_src = (ROOT / "frontend/src/pages/TableroEjecutivo.js").read_text(encoding="utf-8")

    assert "export const construirAlcancePresupuesto" in contract_src
    assert "comparativo_intradia_vs_jornada_completa" in contract_src
    assert "base_comparativa" in contract_src

    assert "construirAlcancePresupuesto(temporalSelection, data)" in tablero_src
    assert "hasMountedRef" in tablero_src
    assert 'data-testid="tablero-kpis-error-card"' in tablero_src
    assert "tablero_kpi_stale_cache_v1" in tablero_src
    assert "sin_configuracion_turnos" in tablero_src
    assert "comparativo_intradia_vs_jornada_completa" in tablero_src
    # Preserva orden KPI-First y ausencia de setData(null) directo
    assert "setData(null)" not in tablero_src
    idx_totales = tablero_src.index("{/* TOTALES - Vista Ejecutiva Grande */}")
    idx_unidades = tablero_src.index("{/* Grid de Unidades - Clickeables */}")
    idx_loading = tablero_src.index("{/* Loading State - Solo mostrar spinner si NO hay datos */}")
    idx_presupuesto = tablero_src.index("<PresupuestoVentasPanel")
    assert idx_totales < idx_unidades < idx_loading < idx_presupuesto
