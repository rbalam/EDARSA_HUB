"""Pruebas de contrato y reconciliación — Tablero Ejecutivo KPI-First + PresupuestoVentasPanel.

Valida:
1. Reubicación KPI-First: TOTALES -> Unidades -> PresupuestoVentasPanel.
2. Preservación íntegra de contenido presupuestal (4 horizontes, alertas, tabla por unidad,
   edición RBAC) y propiedad de solicitudes AbortController.
3. Carga no bloqueante: deferLoad en frontend y asyncio.to_thread en backend.
4. Reconciliación canónica de ventas entre tarjetas KPI y presupuestos:
   - Día Operativo (build_current_operation + overlay intradía + política de corte).
   - Acumulado Cerrado / Rango de Fechas (Comercial_KPIs_Diarios_v2 + fecha_corte sin día abierto).
   - Histórico un mes y multi-mes discontinuo (periodos YYYY-MM).
5. Seguridad RBAC fail-closed y validación estricta de parámetros.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from modules.comercial_v2 import presupuestos_repository as repo_mod
from modules.comercial_v2 import presupuestos_routes as routes_mod
from modules.comercial_v2.presupuestos_service import calcular_resumen_presupuestos_ventas

ROOT = Path(__file__).resolve().parents[2]
TABLERO_PATH = ROOT / "frontend/src/pages/TableroEjecutivo.js"
PANEL_PATH = ROOT / "frontend/src/components/comercial/PresupuestoVentasPanel.jsx"


def test_tablero_ejecutivo_reubica_presupuestos_debajo_de_kpis_y_unidades():
    src = TABLERO_PATH.read_text(encoding="utf-8")
    idx_totales = src.index("{/* TOTALES - Vista Ejecutiva Grande */}")
    idx_unidades = src.index("{/* Grid de Unidades - Clickeables */}")
    idx_loading = src.index("{/* Loading State - Solo mostrar spinner si NO hay datos */}")
    idx_presupuesto = src.index("<PresupuestoVentasPanel")

    assert idx_totales < idx_unidades < idx_loading < idx_presupuesto
    assert 'data-testid="tablero-unidades-section"' in src
    assert 'data-testid="tablero-presupuestos-section"' in src
    assert "deferLoad={loading && !data}" in src
    assert "fechaCorte={presupuestoScope.fechaCorte}" in src
    assert "incluirDiaActual={presupuestoScope.incluirDiaActual}" in src
    assert "periodos={presupuestoScope.periodos}" in src
    assert '<TabsContent value="comercial" className="space-y-4">' in src


def test_presupuesto_panel_conserva_contenido_y_no_bloquea_kpis():
    src = PANEL_PATH.read_text(encoding="utf-8")
    # 4 horizontes canónicos intactos
    for key in ("'diario'", "'mensual'", "'acumulado'", "'anual'"):
        assert key in src
    # Elementos clave preservados
    assert 'data-testid="presupuesto-ventas-panel"' in src
    assert 'data-testid="presupuesto-alertas"' in src
    assert 'data-testid="presupuesto-btn-recargar"' in src
    assert "Real Mes" in src
    assert "Presupuesto Mes" in src
    assert "Meta Diaria Rest." in src
    assert "puedeEditar" in src
    assert "Guardar en Finanzas" in src
    # Reconciliación de contratos + carga diferida
    assert "params.fecha_corte = fechaCorte;" in src
    assert "params.incluir_dia_actual = false;" in src
    assert "params.periodos =" in src
    assert "if (!deferLoad)" in src


def test_repositorio_presupuestos_usa_tabla_cerrada_y_operacion_canonica(monkeypatch):
    captured_sql = []

    def _fake_query(sql, params=None):
        captured_sql.append(sql)
        return [
            {"codigo": "130MID", "fecha_operacion": date(2026, 12, 16), "ventas_total": 100000.0},
        ]

    monkeypatch.setattr(repo_mod, "_execute_readonly_query", _fake_query)
    ventas_map, _, _ = repo_mod.get_ventas_diarias_y_pesos(
        codigos=["130MID"],
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 31),
        fecha_referencia=date(2026, 12, 16),
    )
    assert ventas_map[("130MID", date(2026, 12, 16))] == 100000.0
    assert captured_sql and "dbo.Comercial_KPIs_Diarios_v2" in captured_sql[0]
    assert "vw_Comercial_KPIs_Diarios_v2_Runtime" not in captured_sql[0]
    assert "ISNULL(activo, 1) = 1" in captured_sql[0]
    assert "ISNULL(es_demo, 0) = 0" in captured_sql[0]

    # Operación vigente debe delegar a build_current_operation (no lectura cruda paralela)
    import modules.comercial_analytics.repository_operational as op_mod

    monkeypatch.setattr(
        op_mod,
        "build_current_operation",
        lambda allowed_unit_codes: {
            "items": [
                {
                    "unidad_negocio_id": "130MID",
                    "fecha_operacion": "2026-12-17",
                    "operacion_estimada": {"ventas": 148937.0},
                },
                {
                    "unidad_negocio_id": "CIENFUEGOS",
                    "fecha_operacion": "2026-12-17",
                    "operacion_estimada": {"ventas": 284213.0},
                },
            ]
        },
    )
    abiertas = repo_mod.get_ventas_dia_abiertas_mapa(["130MID", "CIENFUEGOS"])
    assert abiertas == {
        "130MID": (date(2026, 12, 17), 148937.0),
        "CIENFUEGOS": (date(2026, 12, 17), 284213.0),
    }


def test_reconciliacion_dia_operativo_post_corte_preserva_mensual_y_iguala_kpi_dia():
    unidades = [
        {"codigo": "130MID", "nombre": "130° MERIDA", "unidad_negocio_pk": "pk-mid"},
    ]
    ventas_cerradas = {
        ("130MID", date(2026, 12, 16)): 200_000.0,
        ("130MID", date(2026, 12, 17)): 250_000.0,
    }
    # Caso madrugada post-corte: build_current_operation muestra solo abiertas ($5,000) para 2026-12-17
    ventas_abiertas = {
        "130MID": (date(2026, 12, 17), 5_000.0),
    }
    res = calcular_resumen_presupuestos_ventas(
        unidades=unidades,
        fecha_referencia=date(2026, 12, 17),
        fecha_inicio_acumulado=date(2026, 12, 1),
        fecha_fin_acumulado=date(2026, 12, 31),
        presupuestos_mensuales={("130MID", 2026, 12): 3_100_000.0},
        ventas_diarias_cerradas=ventas_cerradas,
        ventas_dia_abiertas=ventas_abiertas,
        horarios_operativos={"130MID": [0, 1, 2, 3, 4, 5, 6]},
        pesos_historicos_dow={},
        incluir_dia_actual=True,
    )
    # Diario iguala exactamente a build_current_operation ($5,000), sin contaminar mensual ($450,000 cerradas)
    assert res["consolidado"]["diario"]["ventas_reales"] == 5_000.0
    assert res["consolidado"]["mensual"]["ventas_reales"] == 450_000.0


def test_reconciliacion_rango_cerrado_y_periodos_discontinuos():
    unidades = [
        {"codigo": "ORIGEN", "nombre": "ORIGEN", "unidad_negocio_pk": "pk-ori"},
    ]
    ventas_cerradas = {
        ("ORIGEN", date(2026, 1, 15)): 100_000.0,
        ("ORIGEN", date(2026, 2, 15)): 999_999.0,  # Mes NO seleccionado
        ("ORIGEN", date(2026, 3, 15)): 150_000.0,
        ("ORIGEN", date(2026, 12, 16)): 160_000.0,
        ("ORIGEN", date(2026, 12, 17)): 90_000.0,
    }
    # 1. Acumulado cerrado con fecha_corte 2026-12-16 excluye 2026-12-17
    res_cerrado = calcular_resumen_presupuestos_ventas(
        unidades=unidades,
        fecha_referencia=date(2026, 12, 16),
        fecha_inicio_acumulado=date(2026, 12, 1),
        fecha_fin_acumulado=date(2026, 12, 17),
        presupuestos_mensuales={("ORIGEN", 2026, 12): 3_100_000.0},
        ventas_diarias_cerradas=ventas_cerradas,
        ventas_dia_abiertas={"ORIGEN": (date(2026, 12, 17), 180_000.0)},
        horarios_operativos={"ORIGEN": [0, 1, 2, 3, 4, 5, 6]},
        pesos_historicos_dow={},
        incluir_dia_actual=False,
    )
    assert res_cerrado["consolidado"]["acumulado"]["ventas_reales"] == 160_000.0
    assert res_cerrado["consolidado"]["mensual"]["ventas_reales"] == 160_000.0
    assert res_cerrado["contrato_ventas"]["incluir_dia_actual"] is False
    assert res_cerrado["contrato_ventas"]["fecha_corte_aplicada"] == "2026-12-16"

    # 2. Periodos históricos discontinuos (2026-01 y 2026-03) no suman febrero
    res_disc = calcular_resumen_presupuestos_ventas(
        unidades=unidades,
        fecha_referencia=date(2026, 3, 31),
        fecha_inicio_acumulado=date(2026, 1, 1),
        fecha_fin_acumulado=date(2026, 3, 31),
        presupuestos_mensuales={
            ("ORIGEN", 2026, 1): 1_000_000.0,
            ("ORIGEN", 2026, 2): 2_000_000.0,
            ("ORIGEN", 2026, 3): 1_500_000.0,
        },
        ventas_diarias_cerradas=ventas_cerradas,
        ventas_dia_abiertas={},
        horarios_operativos={"ORIGEN": [0, 1, 2, 3, 4, 5, 6]},
        pesos_historicos_dow={},
        incluir_dia_actual=False,
        meses_acumulado=[(2026, 1), (2026, 3)],
    )
    assert res_disc["consolidado"]["acumulado"]["ventas_reales"] == 250_000.0
    assert res_disc["consolidado"]["acumulado"]["presupuesto_periodo"] == 2_500_000.0
    assert res_disc["contrato_ventas"]["periodos_filtrados"] == ["2026-01", "2026-03"]


@pytest.mark.asyncio
async def test_ruta_presupuestos_usa_threadpool_fecha_operativa_y_valida_periodos(monkeypatch):
    # Validación fail-closed de periodos inválidos
    with pytest.raises(HTTPException) as exc_bad:
        await routes_mod.obtener_resumen_presupuestos(
            fecha_inicio=date(2026, 1, 1),
            fecha_fin=date(2026, 3, 31),
            anio=None,
            mes=None,
            unidad_negocio_pk=None,
            incluir_dia_actual=False,
            fecha_corte=date(2026, 3, 31),
            periodos="2026-13",
            current_user={"_sql_usuario_id": 1, "email": "admin@synth.local"},
        )
    assert exc_bad.value.status_code == 400

    # Verifica que _construir_payload_presupuestos usa asyncio.to_thread y fecha operativa canónica
    to_thread_called = {"called": False}
    orig_to_thread = routes_mod.asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        to_thread_called["called"] = True
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(routes_mod.asyncio, "to_thread", _spy_to_thread)
    monkeypatch.setattr(routes_mod, "get_unidades_permitidas_v2", AsyncMock(return_value=["130MID"]))
    monkeypatch.setattr(
        routes_mod,
        "resolver_unidades_catalogo",
        lambda cods: [{"codigo": "130MID", "nombre": "130° MERIDA", "unidad_negocio_pk": "pk-mid"}],
    )
    monkeypatch.setattr(routes_mod, "_puede_editar_presupuesto", AsyncMock(return_value=False))
    monkeypatch.setattr(routes_mod, "get_presupuestos_mensuales_finanzas", lambda **kw: {("130MID", 2026, 12): 3_100_000.0})
    monkeypatch.setattr(routes_mod, "get_horarios_operativos_unidades", lambda cods: {"130MID": [0, 1, 2, 3, 4, 5, 6]})
    monkeypatch.setattr(routes_mod, "get_calendario_laboral", lambda f1, f2: ([], []))
    monkeypatch.setattr(
        routes_mod,
        "get_ventas_diarias_y_pesos",
        lambda **kw: ({("130MID", date(2026, 12, 16)): 120_000.0}, {}, {}),
    )
    # Fecha operativa = 2026-12-17 aunque reloj civil sea otro día
    monkeypatch.setattr(
        routes_mod,
        "get_ventas_dia_abiertas_mapa",
        lambda cods: {"130MID": (date(2026, 12, 17), 148_937.0)},
    )

    resp = await routes_mod.obtener_resumen_presupuestos(
        fecha_inicio=None,
        fecha_fin=None,
        anio=None,
        mes=None,
        unidad_negocio_pk=None,
        incluir_dia_actual=True,
        fecha_corte=None,
        periodos=None,
        current_user={"_sql_usuario_id": 1, "email": "viewer@synth.local"},
    )
    assert to_thread_called["called"] is True
    assert resp["success"] is True
    assert resp["data"]["fecha_referencia"] == "2026-12-17"
    assert resp["data"]["consolidado"]["diario"]["ventas_reales"] == 148_937.0
    assert resp["data"]["consolidado"]["mensual"]["ventas_reales"] == 268_937.0
    assert resp["data"]["permisos"]["puede_editar"] is False
