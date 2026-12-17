"""Pruebas diferenciales herméticas de Frente C — Inteligencia Operativa (M4).

Valida contra la evidencia certificada M4 ``SEM-REQUEST-1ED6779569779E03735030A0``:
- Ranking de meseros (ventas con IVA, tickets, PAX, cheque promedio, consumo/persona, propinas).
- Distinción estricta ``MEDICION_DIRECTA`` vs ``PROXY_OPERATIVO`` vs ``DATO_AUSENTE``:
  * Venta sugestiva (recomendaciones directas vs proxy upsell vs ausente).
  * Rotación de mesas y estancia apertura->cierre.
  * Ocupación y RevPASH (fail-closed cuando falta capacidad instalada).
  * Productividad (horas RH directas vs turno POS proxy vs ausente).
- Control de incidencias operativas atribuido a meseros.
- RBAC fail-closed (403) y montaje en ``modules.comercial.get_router()`` junto
  con Control Operativo POS sin tocar ``fase2_operativo/router.py``.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.comercial import get_router as get_comercial_router
from modules.comercial import inteligencia_operativa_routes as op_routes
from modules.comercial.inteligencia_operativa_service import (
    CALIDAD_AUSENTE,
    CALIDAD_DIRECTA,
    CALIDAD_PROXY,
    calcular_inteligencia_operativa,
)


def test_inteligencia_operativa_medicion_directa_completa():
    res = calcular_inteligencia_operativa(
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 7),
        tickets_mesero_rows=[
            {"mesero_id": "M01", "mesero_nombre": "Ana López", "unidad_codigo": "130MID", "ventas_total": 40000.0, "tickets_total": 20, "pax_total": 80, "propinas_total": 4800.0},
            {"mesero_id": "M02", "mesero_nombre": "Luis Pérez", "unidad_codigo": "130MID", "ventas_total": 20000.0, "tickets_total": 10, "pax_total": 40, "propinas_total": 2000.0},
        ],
        recomendaciones_rows=[
            {"mesero_id": "M01", "recomendaciones_registradas": 20, "recomendaciones_aceptadas": 12},
            {"mesero_id": "M02", "recomendaciones_registradas": 10, "recomendaciones_aceptadas": 3},
        ],
        mesas_rows=[
            {
                "mesa_id": "10", "seccion_id": "TERRAZA", "ciclos": 6, "comensales": 24, "ventas_total": 24000.0,
                "apertura_mesa": "2026-12-01T13:00:00", "cierre_mesa": "2026-12-01T14:30:00",
            },
            {
                "mesa_id": "11", "seccion_id": "SALON", "ciclos": 4, "comensales": 16, "ventas_total": 16000.0,
                "apertura_mesa": "2026-12-01T14:00:00", "cierre_mesa": "2026-12-01T15:00:00",
            },
        ],
        capacidad_instalada_rows=[
            {"unidad_negocio_pk": "UN-1", "asientos_instalados": 50, "mesas_instaladas": 10, "horas_servicio_periodo": 10.0},
        ],
        asistencia_rh_rows=[
            {"mesero_id": "M01", "hora_entrada": "2026-12-01T12:00:00", "hora_salida": "2026-12-01T20:00:00"},
            {"mesero_id": "M02", "horas_trabajadas": 8.0},
        ],
        incidencias_rows=[
            {"mesero_id": "M02", "tipo_incidencia": "CANCELACIONES_PRODUCTOS", "impacto_economico": 1200.0},
            {"mesero_id": "M01", "tipo_incidencia": "DESCUENTOS", "impacto_economico": 600.0},
        ],
    )

    assert res["evidencia_base"] == "SEM-REQUEST-1ED6779569779E03735030A0"
    assert res["calidad_medicion"] == {
        "meseros_ventas": CALIDAD_DIRECTA,
        "venta_sugestiva": CALIDAD_DIRECTA,
        "rotacion_mesas": CALIDAD_DIRECTA,
        "estancia_promedio": CALIDAD_DIRECTA,
        "ocupacion_revpash": CALIDAD_DIRECTA,
        "productividad_horas": CALIDAD_DIRECTA,
        "control_incidencias": CALIDAD_DIRECTA,
    }
    assert res["meseros"][0]["mesero_id"] == "M01"
    assert res["meseros"][0]["cheque_promedio"] == 2000.0
    assert res["meseros"][0]["venta_por_hora"] == 5000.0
    assert res["venta_sugestiva"]["tasa_pct"] == 50.0  # 15 / 30
    assert res["rotacion_y_ocupacion"]["rotacion_mesas"] == 1.0  # 10 ciclos / 10 mesas
    assert res["rotacion_y_ocupacion"]["estancia_promedio_min"] == 75.0  # mean(90, 60)
    assert res["rotacion_y_ocupacion"]["revpash"] == 120.0  # 60000 / (50 * 10)
    assert res["rotacion_y_ocupacion"]["ocupacion_pct"] == 24.0  # 120 / 500 * 100
    assert res["productividad"]["venta_por_hora"] == 3750.0  # 60000 / 16
    assert res["control_incidencias"]["total_incidencias"] == 2
    assert res["control_incidencias"]["impacto_economico_total"] == 1800.0


def test_inteligencia_operativa_distingue_proxy_y_dato_ausente_sin_inventar():
    res = calcular_inteligencia_operativa(
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 7),
        tickets_mesero_rows=[
            {"mesero_id": "M01", "mesero_nombre": "Ana", "ventas_total": 10000.0, "tickets_total": 10, "pax_total": 20},
        ],
        lineas_upsell_rows=[
            {"ticket_id": "T1", "mesero_id": "M01", "familia": "Postres"},
            {"ticket_id": "T2", "mesero_id": "M01", "familia": "Cortes"},
        ],
        mesas_rows=[
            {"mesa_id": "1", "seccion_id": "SALON", "ciclos": 3, "comensales": 9, "ventas_total": 10000.0},
        ],
        capacidad_instalada_rows=[],
        asistencia_rh_rows=[],
        incidencias_rows=[],
    )

    assert res["venta_sugestiva"]["calidad"] == CALIDAD_PROXY
    assert res["venta_sugestiva"]["tasa_pct"] == 50.0
    assert res["rotacion_y_ocupacion"]["calidad_rotacion"] == CALIDAD_PROXY
    assert res["rotacion_y_ocupacion"]["calidad_estancia"] == CALIDAD_AUSENTE
    assert res["rotacion_y_ocupacion"]["estancia_promedio_min"] is None
    assert res["rotacion_y_ocupacion"]["calidad_revpash"] == CALIDAD_AUSENTE
    assert res["rotacion_y_ocupacion"]["revpash"] is None
    assert res["productividad"]["calidad"] == CALIDAD_AUSENTE
    assert res["productividad"]["venta_por_hora"] is None


def test_routes_rbac_y_montaje_frente_c_en_comercial_router(monkeypatch):
    com_router = get_comercial_router()
    paths = {r.path for r in com_router.routes}
    assert "/v2/comercial/operativa/resumen" in paths
    assert "/v2/comercial/operativa/meseros" in paths
    assert "/v2/comercial/operativa/venta-sugestiva" in paths
    assert "/v2/comercial/operativa/rotacion-ocupacion" in paths
    assert "/v2/comercial/operativa/productividad" in paths
    assert "/v2/comercial/operativa/incidencias" in paths
    # También monta Control Operativo POS bajo /v2 sin tocar fase2_operativo/router.py
    assert "/v2/operaciones/control-operativo/resumen" in paths

    app = FastAPI()
    app.include_router(com_router, prefix="/api")
    dep_fn = op_routes.get_current_user_dual_dependency()
    for route in app.routes:
        if hasattr(route, "dependant"):
            for dep in route.dependant.dependencies:
                if dep.call.__name__ == dep_fn.__name__:
                    app.dependency_overrides[dep.call] = lambda: {"id": 8, "email": "auditor@edarsa.com.mx"}

    client = TestClient(app)

    monkeypatch.setattr(op_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=[]))
    assert client.get("/api/v2/comercial/operativa/resumen").status_code == 403

    monkeypatch.setattr(op_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["UN-1"]))
    monkeypatch.setattr(
        op_routes,
        "resolver_unidades_operativas_comercial",
        lambda pks: [{"unidad_negocio_pk": "UN-1", "codigo": "130MID", "nombre": "Estelar"}],
    )
    monkeypatch.setattr(
        op_routes,
        "fetch_tickets_por_mesero",
        lambda **kw: [{"mesero_id": "M01", "mesero_nombre": "Ana", "ventas_total": 12000.0, "tickets_total": 6, "pax_total": 18}],
    )
    monkeypatch.setattr(op_routes, "fetch_lineas_upsell_operativa", lambda **kw: [])
    monkeypatch.setattr(op_routes, "fetch_mesas_operativa", lambda **kw: [])
    monkeypatch.setattr(op_routes, "fetch_capacidad_instalada_operativa", lambda **kw: [])
    monkeypatch.setattr(op_routes, "fetch_incidencias_operativas_periodo", lambda **kw: [])

    r_ok = client.get("/api/v2/comercial/operativa/resumen?fecha_inicio=2026-12-01&fecha_fin=2026-12-07")
    assert r_ok.status_code == 200
    assert r_ok.json()["data"]["meseros"][0]["mesero_id"] == "M01"
    assert client.get("/api/v2/comercial/operativa/resumen?unidad_negocio_pk=UN-AJENA").status_code == 403
