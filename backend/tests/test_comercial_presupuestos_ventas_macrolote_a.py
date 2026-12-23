"""Pruebas herméticas de Macrolote A — Presupuestos de Ventas (Comercial V2 + Finanzas + Calendario)."""

from __future__ import annotations

import os
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from modules.comercial_v2 import get_comercial_v2_router
from modules.comercial_v2 import presupuestos_repository as repo_mod
from modules.comercial_v2 import presupuestos_routes as routes_mod
from modules.comercial_v2.presupuestos_service import (
    UmbralesAlertaPresupuesto,
    calcular_cumplimiento_pct,
    calcular_desviacion,
    calcular_resumen_presupuestos_ventas,
    clasificar_estado_cumplimiento,
    distribuir_presupuesto_mensual_diario,
    evaluar_alertas_presupuesto,
)


def test_distribucion_diaria_respeta_dias_cerrados_y_reconcilia_centavos():
    # Solo lunes a viernes (0..4); sábados/domingos y festivo en descanso deben quedar en $0
    descanso = date(2026, 11, 2)  # Lunes
    dist = distribuir_presupuesto_mensual_diario(
        anio=2026,
        mes=11,
        presupuesto_mensual=100_000.00,
        dias_operativos_semana=[0, 1, 2, 3, 4],
        pesos_dia_semana={0: 100.0, 1: 110.0, 2: 120.0, 3: 130.0, 4: 200.0},
        dias_descanso=[descanso],
    )
    assert len(dist) == 30
    assert dist[descanso]["es_operativo"] is False
    assert dist[descanso]["presupuesto_diario"] == 0.0
    # Sábado 2026-11-07 cerrado -> 0
    assert dist[date(2026, 11, 7)]["presupuesto_diario"] == 0.0
    # Viernes debe recibir mayor presupuesto que lunes por peso histórico
    assert dist[date(2026, 11, 6)]["presupuesto_diario"] > dist[date(2026, 11, 9)]["presupuesto_diario"]
    # Suma exacta al centavo
    assert round(sum(v["presupuesto_diario"] for v in dist.values()), 2) == 100_000.00


def test_distribucion_diaria_sin_pesos_historicos_usa_uniforme_dias_operativos():
    dist = distribuir_presupuesto_mensual_diario(
        anio=2026,
        mes=2,
        presupuesto_mensual=28_000.00,
        dias_operativos_semana=[0, 1, 2, 3, 4, 5, 6],
        pesos_dia_semana=None,
    )
    assert len(dist) == 28
    assert dist[date(2026, 2, 1)]["metodo_distribucion"] == "UNIFORME_DIAS_OPERATIVOS"
    assert dist[date(2026, 2, 1)]["presupuesto_diario"] == 1000.0
    assert round(sum(v["presupuesto_diario"] for v in dist.values()), 2) == 28_000.00


def test_cero_presupuesto_no_inventa_falso_cero_pct():
    assert calcular_cumplimiento_pct(50000.0, 0.0) is None
    monto, pct = calcular_desviacion(50000.0, 0.0)
    assert monto == 50000.0
    assert pct is None
    assert clasificar_estado_cumplimiento(None) == "SIN_PRESUPUESTO"


def test_clasificacion_umbrales_y_alertas_critica_y_ritmo_alto():
    assert clasificar_estado_cumplimiento(80.0) == "CRITICA"
    assert clasificar_estado_cumplimiento(90.0) == "ATENCION"
    assert clasificar_estado_cumplimiento(98.5) == "EN_META"
    assert clasificar_estado_cumplimiento(108.0) == "SOBRE_META"

    bloque = {
        "etiqueta": "2026-12",
        "presupuesto_periodo": 3_000_000.0,
        "cumplimiento_pct": 78.0,
        "desviacion_monto": -300_000.0,
        "meta_diaria_requerida": 250_000.0,
        "promedio_diario_actual": 120_000.0,
        "dias_operativos_restantes": 10,
    }
    alertas = evaluar_alertas_presupuesto(
        bloque=bloque,
        alcance="UNIDAD",
        unidad_codigo="CIENFUEGOS",
        unidad_nombre="CIENFUEGOS",
        umbrales=UmbralesAlertaPresupuesto(),
    )
    codigos = {a["codigo"] for a in alertas}
    assert "CUMPLIMIENTO_CRITICO" in codigos
    assert "RITMO_REQUERIDO_ALTO" in codigos


def test_resumen_integral_diario_mensual_acumulado_anual_y_proyeccion():
    unidades = [
        {"codigo": "130MID", "nombre": "130° MERIDA", "unidad_negocio_pk": "pk-mid"},
        {"codigo": "ORIGEN", "nombre": "ORIGEN", "unidad_negocio_pk": "pk-ori"},
    ]
    # Mes abierto dic 2026 al corte 2026-12-10
    presupuestos = {
        ("130MID", 2026, 12): 3_100_000.0,
        ("ORIGEN", 2026, 12): 1_550_000.0,
        ("130MID", 2026, 11): 3_000_000.0,
        ("ORIGEN", 2026, 11): 1_500_000.0,
    }
    ventas = {}
    for d in range(1, 11):
        ventas[("130MID", date(2026, 12, d))] = 110_000.0
        ventas[("ORIGEN", date(2026, 12, d))] = 40_000.0
        ventas[("130MID", date(2025, 12, d))] = 100_000.0
        ventas[("ORIGEN", date(2025, 12, d))] = 45_000.0

    res = calcular_resumen_presupuestos_ventas(
        unidades=unidades,
        fecha_referencia=date(2026, 12, 10),
        fecha_inicio_acumulado=date(2026, 12, 1),
        fecha_fin_acumulado=date(2026, 12, 31),
        presupuestos_mensuales=presupuestos,
        ventas_diarias_cerradas=ventas,
        ventas_dia_abiertas={"130MID": (date(2026, 12, 10), 120_000.0)},
        horarios_operativos={"130MID": [0, 1, 2, 3, 4, 5, 6], "ORIGEN": [0, 1, 2, 3, 4, 5, 6]},
        pesos_historicos_dow={},
    )
    cons_m = res["consolidado"]["mensual"]
    # 130MID: 9*110k + 120k (overlay dia abierto) = 1,110,000; ORIGEN: 10*40k = 400,000 -> total 1,510,000
    assert cons_m["ventas_reales"] == 1_510_000.0
    assert cons_m["presupuesto_periodo"] == 4_650_000.0
    assert cons_m["presupuesto_al_corte"] == 1_500_000.0
    assert cons_m["cumplimiento_pct"] == 100.7
    assert cons_m["dias_operativos_restantes"] == 21
    assert cons_m["meta_restante"] == 3_140_000.0
    assert cons_m["proyeccion"]["ventas_proyectadas"] > 1_510_000.0
    assert cons_m["comparativos"]["anio_anterior"]["ventas_total"] == 1_450_000.0
    assert len(res["serie_diaria"]) == 31
    assert len(res["por_unidad"]) == 2
    assert res["consolidado"]["diario"]["ventas_reales"] == 160_000.0
    assert res["consolidado"]["anual"]["presupuesto_periodo"] == 9_150_000.0


def test_finanzas_presupuestos_precedencia_categoria_ventas(monkeypatch):
    fake_rows = [
        {"unidad_pk": "pk-1", "Anio": 2026, "Mes": 12, "categoria": "VENTAS", "monto": 2_000_000.0},
        {"unidad_pk": "pk-1", "Anio": 2026, "Mes": 12, "categoria": "OTROS INGRESOS", "monto": 500_000.0},
        {"unidad_pk": "pk-2", "Anio": 2026, "Mes": 12, "categoria": "OPERACION", "monto": 800_000.0},
    ]
    monkeypatch.setattr(repo_mod, "_execute_readonly_query", lambda q, p=None: fake_rows)
    res = repo_mod.get_presupuestos_mensuales_finanzas(
        unidades=[
            {"codigo": "CIENFUEGOS", "unidad_negocio_pk": "pk-1"},
            {"codigo": "ESTELAR", "unidad_negocio_pk": "pk-2"},
        ],
        anios=[2026],
    )
    # pk-1 tiene Categoria='VENTAS' -> prioriza $2M sin duplicar OTROS INGRESOS
    assert res[("CIENFUEGOS", 2026, 12)] == 2_000_000.0
    # pk-2 no tiene Categoria='VENTAS' -> usa suma de Ingreso activo ($800k)
    assert res[("ESTELAR", 2026, 12)] == 800_000.0


@pytest.mark.asyncio
async def test_rbac_usuario_sin_unidades_falla_cerrado_403(monkeypatch):
    monkeypatch.setattr(routes_mod, "get_unidades_permitidas_v2", AsyncMock(return_value=[]))
    with pytest.raises(HTTPException) as exc:
        await routes_mod.obtener_resumen_presupuestos(
            fecha_inicio=date(2026, 12, 1),
            fecha_fin=date(2026, 12, 15),
            anio=None,
            mes=None,
            unidad_negocio_pk=None,
            incluir_dia_actual=True,
            current_user={"_sql_usuario_id": 999, "email": "sin.permiso@edarsa.mx"},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_rbac_usuario_pide_unidad_ajena_falla_cerrado_403(monkeypatch):
    monkeypatch.setattr(routes_mod, "get_unidades_permitidas_v2", AsyncMock(return_value=["ORIGEN"]))
    monkeypatch.setattr(
        routes_mod,
        "resolver_unidades_catalogo",
        lambda cods: [{"codigo": "ORIGEN", "nombre": "ORIGEN", "unidad_negocio_pk": "pk-ori"}],
    )
    monkeypatch.setattr(routes_mod.UnidadesService, "resolver_codigo", staticmethod(lambda x: "130QRO"))
    with pytest.raises(HTTPException) as exc:
        await routes_mod.obtener_resumen_presupuestos(
            fecha_inicio=date(2026, 12, 1),
            fecha_fin=date(2026, 12, 15),
            anio=None,
            mes=None,
            unidad_negocio_pk="pk-qro",
            incluir_dia_actual=True,
            current_user={"_sql_usuario_id": 50, "email": "solo.origen@edarsa.mx"},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_put_presupuesto_mensual_rechaza_solo_lectura_y_acepta_editor(monkeypatch):
    body = routes_mod.PresupuestoMensualUpsertRequest(
        unidad_negocio_pk="pk-mid",
        anio=2026,
        mes=12,
        monto_presupuestado=4_500_000.0,
    )
    monkeypatch.setattr(routes_mod, "_puede_editar_presupuesto", AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as exc:
        await routes_mod.guardar_presupuesto_mensual(
            body=body,
            current_user={"_sql_usuario_id": 9, "email": "david.ricardez@cienfuegos.mx"},
        )
    assert exc.value.status_code == 403

    monkeypatch.setattr(routes_mod, "_puede_editar_presupuesto", AsyncMock(return_value=True))
    monkeypatch.setattr(routes_mod, "get_unidades_permitidas_v2", AsyncMock(return_value=["130MID"]))
    monkeypatch.setattr(
        routes_mod,
        "resolver_unidades_catalogo",
        lambda cods: [{"codigo": "130MID", "nombre": "130° MERIDA", "unidad_negocio_pk": "pk-mid"}],
    )
    monkeypatch.setattr(routes_mod.UnidadesService, "resolver_codigo", staticmethod(lambda x: "130MID"))
    monkeypatch.setattr(
        routes_mod,
        "upsert_presupuesto_mensual_finanzas",
        lambda **kw: {"presupuesto_id": 42, "action": "CREATED", **kw},
    )
    resp = await routes_mod.guardar_presupuesto_mensual(
        body=body,
        current_user={"_sql_usuario_id": 1, "email": "ricardo@edarsa.com.mx"},
    )
    assert resp["success"] is True
    assert resp["data"]["presupuesto_id"] == 42
    assert resp["data"]["unidad_codigo"] == "130MID"


def test_router_comercial_v2_monta_endpoints_presupuestos():
    router = get_comercial_v2_router()
    paths = {r.path for r in router.routes}
    assert "/comercial/presupuestos/resumen" in paths
    assert "/comercial/presupuestos/serie-diaria" in paths
    assert "/comercial/presupuestos/alertas" in paths
    assert "/comercial/presupuestos/mensual" in paths
