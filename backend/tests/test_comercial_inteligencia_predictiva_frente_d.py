"""Pruebas diferenciales herméticas de Frente D — Inteligencia Predictiva (M5).

Valida contra la evidencia certificada M5 ``SEM-REQUEST-6ABED079E52C57E0105CE92A``:
- Reutilización del motor canónico ``proyectar_mes_por_dia_semana`` (sin extrapolación 31/8).
- Walk-forward backtesting out-of-sample Champion/Challenger (MAPE, WAPE, MASE, Bias).
- Honestidad de precisión: meta <= 5% solo se marca cumplida con evidencia real suficiente.
- Intervalos de predicción P10/P50/P90 calibrados desde residuales empíricos.
- Explicabilidad de factores externos (CANIRAC, ocupación hotelera, calendario especial)
  y reporte fail-closed ``NO_DISPONIBLE`` cuando faltan datos.
- Simulación what-if determinista sin mutar SQL.
- Alertas predictivas y trazabilidad de recomendaciones.
- RBAC fail-closed (403) y montaje en ``modules.comercial_analytics.routes.router``.
"""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.comercial_analytics import routes as analytics_routes
from modules.comercial_analytics import predictive_intelligence_routes as pred_routes
from modules.comercial_analytics.predictive_intelligence_service import (
    ESTADO_FACTOR_NO_DISPONIBLE,
    ESTADO_FACTOR_OBSERVADO,
    MODELO_CHAMPION_DOW,
    construir_inteligencia_predictiva,
    ejecutar_walk_forward_backtest,
    simular_escenario_what_if,
)


def _serie_estacional_estable(dias: int = 35):
    """Genera serie estacional determinista por día de la semana (lunes..domingo)."""
    base_dow = [10000.0, 11000.0, 12000.0, 14000.0, 22000.0, 26000.0, 18000.0]
    inicio = date(2026, 11, 1)
    rows = []
    for i in range(dias):
        d = inicio + timedelta(days=i)
        ruido = 1.0 + (0.01 if i % 2 == 0 else -0.01)
        rows.append({"fecha_operacion": d.isoformat(), "ventas_total": round(base_dow[d.weekday()] * ruido, 2)})
    return rows


def test_backtesting_champion_challenger_intervalos_y_factores_externos():
    serie = _serie_estacional_estable(40)
    respaldo = serie[:30]
    mes_actual = serie[30:]
    ventas_reales = sum(r["ventas_total"] for r in mes_actual)
    fechas_pend = [date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 13)]

    res = construir_inteligencia_predictiva(
        fecha_corte=date(2026, 12, 10),
        ventas_reales_acumuladas=ventas_reales,
        fechas_pendientes=fechas_pend,
        historico_mes=mes_actual,
        historico_respaldo=respaldo,
        presupuesto_objetivo=ventas_reales + 120000.0,
        factores_externos={
            "canirac_delta_pct": 4.0,
            "ocupacion_hotelera_delta_pp": 6.0,
            "calendario_especial_impacto_pct": None,
        },
    )

    assert res["evidencia_base"] == "SEM-REQUEST-6ABED079E52C57E0105CE92A"
    bt = res["backtesting"]
    assert bt["estado"] == "EVALUADO"
    assert bt["observaciones_evaluadas"] >= 20
    assert bt["meta_cumplida_con_evidencia"] is True
    assert bt["modelos"][MODELO_CHAMPION_DOW]["wape_pct"] < 5.0
    assert bt["modelos"][MODELO_CHAMPION_DOW]["mase"] is not None

    # Intervalos empíricos calibrados (P10 <= P50 <= P90)
    iv = res["pronostico"]["intervalo_prediccion"]
    assert iv["calibracion"] == "CALIBRADO_EMPIRICO"
    assert iv["p10"] is not None and iv["p90"] is not None
    assert iv["p10"] <= iv["p50"] <= iv["p90"]

    # Explicabilidad de factores externos: 2 observados + 1 no disponible (sin inventar)
    ext = res["factores_externos"]
    assert ext["factores_observados"] == 2
    assert ext["factores_no_disponibles"] == 1
    estados = {c["factor"]: c["estado"] for c in ext["contribuciones"]}
    assert estados["canirac_indice_sectorial"] == ESTADO_FACTOR_OBSERVADO
    assert estados["ocupacion_hotelera_plaza"] == ESTADO_FACTOR_OBSERVADO
    assert estados["calendario_especial_eventos"] == ESTADO_FACTOR_NO_DISPONIBLE

    # Alertas y recomendaciones trazables
    codigos_alerta = {a["codigo"] for a in res["alertas"]}
    assert "FACTORES_EXTERNOS_PARCIALES" in codigos_alerta
    assert "PROYECCION_P90_BAJO_PRESUPUESTO" in codigos_alerta or "BRECHA_PRONOSTICO_VS_PRESUPUESTO" in codigos_alerta
    assert len(res["recomendaciones"]) >= 2
    assert all(r["recomendacion_id"].startswith("REC-") for r in res["recomendaciones"])


def test_backtesting_insuficiente_no_declara_meta_cumplida():
    bt = ejecutar_walk_forward_backtest([
        {"fecha_operacion": "2026-12-01", "ventas_total": 10000.0},
        {"fecha_operacion": "2026-12-02", "ventas_total": 11000.0},
    ])
    assert bt["estado"] == "INSUFICIENTE_HISTORICO"
    assert bt["meta_cumplida_con_evidencia"] is False


def test_simulacion_what_if_determinista_sin_mutacion():
    sim = simular_escenario_what_if(
        ventas_reales_acumuladas=100000.0,
        ventas_pendientes_base=50000.0,
        tickets_base=200,
        pax_base=500,
        delta_precio_pct=10.0,
        elasticidad_precio=-0.30,
        delta_pax_pct=5.0,
        delta_ocupacion_hotelera_pp=4.0,
        dias_pendientes_totales=10,
        dias_cierre_adicionales=1,
    )
    assert sim["solo_simulacion_sin_mutacion_sql"] is True
    assert sim["escenario_base"]["proyeccion_total_base"] == 150000.0
    assert sim["escenario_simulado"]["proyeccion_total_simulada"] > 100000.0
    assert sim["escenario_simulado"]["ventas_pendientes_simuladas"] > 0.0


def test_routes_rbac_y_montaje_en_comercial_analytics(monkeypatch):
    paths = {r.path for r in analytics_routes.router.routes}
    assert "/comercial/analytics/predictivo/resumen" in paths
    assert "/comercial/analytics/predictivo/pronostico" in paths
    assert "/comercial/analytics/predictivo/backtesting" in paths
    assert "/comercial/analytics/predictivo/factores-externos" in paths
    assert "/comercial/analytics/predictivo/simular" in paths
    assert "/comercial/analytics/predictivo/alertas" in paths
    assert "/comercial/analytics/predictivo/recomendaciones" in paths

    app = FastAPI()
    app.include_router(analytics_routes.router, prefix="/api/v2")
    dep_fn = pred_routes.get_current_user_dual_dependency()
    for route in app.routes:
        if hasattr(route, "dependant"):
            for dep in route.dependant.dependencies:
                if dep.call.__name__ == dep_fn.__name__:
                    app.dependency_overrides[dep.call] = lambda: {"id": 8, "email": "auditor@edarsa.com.mx"}

    client = TestClient(app)

    monkeypatch.setattr(pred_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=[]))
    assert client.get("/api/v2/comercial/analytics/predictivo/resumen").status_code == 403

    monkeypatch.setattr(pred_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["UN-1"]))
    monkeypatch.setattr(
        pred_routes,
        "resolver_unidades_predictivo",
        lambda pks: [{"unidad_negocio_pk": "UN-1", "codigo": "130MID", "nombre": "Estelar"}],
    )
    monkeypatch.setattr(
        pred_routes,
        "fetch_serie_diaria_ventas_canonicas",
        lambda **kw: _serie_estacional_estable(35),
    )
    monkeypatch.setattr(
        pred_routes,
        "fetch_factores_externos_observados",
        lambda **kw: {
            "canirac_delta_pct": 2.5,
            "ocupacion_hotelera_delta_pp": None,
            "calendario_especial_impacto_pct": None,
        },
    )

    r_ok = client.get("/api/v2/comercial/analytics/predictivo/resumen?anio=2026&mes=12")
    assert r_ok.status_code == 200
    assert r_ok.json()["success"] is True

    r_sim = client.post(
        "/api/v2/comercial/analytics/predictivo/simular",
        json={"anio": 2026, "mes": 12, "delta_precio_pct": 5.0, "delta_pax_pct": 3.0},
    )
    assert r_sim.status_code == 200
    assert r_sim.json()["data"]["solo_simulacion_sin_mutacion_sql"] is True

    assert client.get("/api/v2/comercial/analytics/predictivo/resumen?unidad_negocio_pk=UN-AJENA").status_code == 403
