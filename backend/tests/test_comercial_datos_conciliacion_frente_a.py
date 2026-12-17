"""Pruebas diferenciales herméticas de Frente A — Datos y Conciliación Comercial.

Cubre:
- Ventas reales canónicas (``ventas_total`` con IVA) vs presupuesto, detalle POS,
  anticipos financieros, Cavas (sin doble conteo), aplicaciones delivery y
  homologación SoftRestaurant / MPRO / Toast POS.
- Exclusión estricta de ``cancelado_origen=1``, anticipos y cargas financieras
  de Cava de la venta efectiva.
- RBAC fail-closed (403 sin unidades o unidad fuera de alcance).
- Montaje de ``presupuestos_router`` y ``conciliacion_datos_router`` en
  ``get_comercial_v2_router()`` sin romper rutas existentes.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.comercial_v2 import get_comercial_v2_router
from modules.comercial_v2 import conciliacion_datos_routes as conc_routes
from modules.comercial_v2.conciliacion_datos_service import (
    CANAL_RAPPI,
    CANAL_UBER_EATS,
    CLASIFICACION_ANTICIPO_FINANCIERO,
    CLASIFICACION_APP_DELIVERY,
    CLASIFICACION_CANCELADO_EXCLUIDO,
    CLASIFICACION_CAVA_FINANCIERA,
    CLASIFICACION_VENTA_EFECTIVA,
    ESTADO_BRECHA_CRITICA,
    ESTADO_CONCILIADO,
    MOTOR_MPRO,
    MOTOR_SOFT,
    MOTOR_TOAST,
    clasificar_movimiento_comercial,
    conciliar_datos_comerciales,
    normalizar_motor_pos,
)


def _unidades_fixture():
    return [
        {"unidad_negocio_pk": "UN-SR-1", "codigo": "130MID", "nombre": "Estelar Mid", "system_type": "SoftRestaurant"},
        {"unidad_negocio_pk": "UN-MPRO-1", "codigo": "130QRO", "nombre": "Origen QRO", "system_type": "MPRO"},
        {"unidad_negocio_pk": "UN-TOAST-1", "codigo": "DH01", "nombre": "DogHaus 1", "system_type": "toast"},
    ]


def test_normalizar_motor_pos_y_clasificacion_separa_venta_efectiva_de_anticipos_y_cavas():
    assert normalizar_motor_pos("SoftRestaurant 10") == MOTOR_SOFT
    assert normalizar_motor_pos("mpro_local") == MOTOR_MPRO
    assert normalizar_motor_pos("Toast-POS") == MOTOR_TOAST

    c_venta = clasificar_movimiento_comercial({"nombre_producto": "Rib Eye 400g", "importe_con_iva": 980.0})
    assert c_venta["clasificacion"] == CLASIFICACION_VENTA_EFECTIVA
    assert c_venta["es_venta_efectiva"] is True

    c_ant = clasificar_movimiento_comercial({"nombre_producto": "Anticipo Evento Privado", "importe_con_iva": 15000.0})
    assert c_ant["clasificacion"] == CLASIFICACION_ANTICIPO_FINANCIERO
    assert c_ant["es_venta_efectiva"] is False

    c_cava = clasificar_movimiento_comercial({"nombre_producto": "Membresía Cava Corporativa Anual", "importe_con_iva": 25000.0})
    assert c_cava["clasificacion"] == CLASIFICACION_CAVA_FINANCIERA
    assert c_cava["es_venta_efectiva"] is False

    c_app = clasificar_movimiento_comercial({"nombre_producto": "Burger Clasica", "canal": "Uber Eats", "importe_con_iva": 340.0})
    assert c_app["clasificacion"] == CLASIFICACION_APP_DELIVERY
    assert c_app["es_venta_efectiva"] is True
    assert c_app["canal"] == CANAL_UBER_EATS

    c_canc = clasificar_movimiento_comercial({"nombre_producto": "Vino Tinto", "cancelado_origen": 1, "importe_con_iva": 1200.0})
    assert c_canc["clasificacion"] == CLASIFICACION_CANCELADO_EXCLUIDO
    assert c_canc["es_venta_efectiva"] is False


def test_conciliacion_integral_sin_doble_conteo_y_paridad_multimotor():
    res = conciliar_datos_comerciales(
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 15),
        unidades_catalogo=_unidades_fixture(),
        kpis_diarios_rows=[
            {"unidad_negocio_pk": "UN-SR-1", "ventas_total": 100000.0, "tickets_total": 100, "pax_total": 250},
            {"unidad_negocio_pk": "UN-MPRO-1", "ventas_total": 50000.0, "tickets_total": 50, "pax_total": 100},
            {"unidad_negocio_pk": "UN-TOAST-1", "ventas_total": 20000.0, "tickets_total": 40, "pax_total": 80},
        ],
        movimientos_detalle_rows=[
            {"unidad_codigo": "130MID", "nombre_producto": "Corte Prime", "importe_con_iva": 85000.0},
            {"unidad_codigo": "130MID", "nombre_producto": "Combo Delivery", "canal": "Uber Eats", "importe_con_iva": 15000.0},
            {"unidad_codigo": "130MID", "nombre_producto": "Anticipo Evento Fin de Año", "importe_con_iva": 30000.0},
            {"unidad_codigo": "130MID", "nombre_producto": "Recarga Cava Socio", "importe_con_iva": 12000.0},
            {"unidad_codigo": "130MID", "nombre_producto": "Botella Cancelada", "cancelado_origen": 1, "importe_con_iva": 5000.0},
            {"unidad_codigo": "130QRO", "nombre_producto": "Platillo Casa", "importe_con_iva": 50000.0},
            {"unidad_codigo": "DH01", "nombre_producto": "Hot Dog", "forma_pago": "Rappi", "importe_con_iva": 14000.0},
        ],
        cava_cargos_rows=[
            {"unidad_negocio_pk": "UN-SR-1", "monto": 12000.0},
        ],
        presupuestos_por_unidad={"UN-SR-1": 125000.0, "UN-MPRO-1": 50000.0, "UN-TOAST-1": 25000.0},
        comisiones_app_pct={CANAL_UBER_EATS: 25.0},
    )

    g = res["resumen_global"]
    assert g["ventas_reales_canonicas"] == 170000.0
    assert g["venta_efectiva_detalle"] == 164000.0
    assert g["anticipos_financieros_excluidos"] == 30000.0
    assert g["cavas_financieras_pos_excluidas"] == 12000.0
    assert g["cavas_cargos_sql_referencia"] == 12000.0
    assert g["venta_aplicaciones_delivery"] == 29000.0
    assert g["cancelado_excluido"] == 5000.0
    assert g["presupuesto_periodo"] == 200000.0
    assert g["cumplimiento_presupuesto_pct"] == 85.0
    assert g["cheque_promedio"] == round(170000.0 / 190, 2)
    assert g["consumo_por_persona"] == round(170000.0 / 430, 2)

    by_code = {u["unidad_codigo"]: u for u in res["por_unidad"]}
    assert by_code["130MID"]["conciliacion"]["estado"] == ESTADO_CONCILIADO
    assert by_code["130QRO"]["conciliacion"]["estado"] == ESTADO_CONCILIADO
    assert by_code["DH01"]["conciliacion"]["estado"] == ESTADO_BRECHA_CRITICA
    assert by_code["DH01"]["conciliacion"]["diferencia_mxn"] == -6000.0

    apps = {a["canal"]: a for a in res["aplicaciones_delivery"]}
    assert apps[CANAL_UBER_EATS]["comision_estimada"] == 3750.0
    assert apps[CANAL_UBER_EATS]["neto_liquidable_estimado"] == 11250.0
    assert apps[CANAL_RAPPI]["estado_comision"] == "NO_CONFIGURADA"
    assert apps[CANAL_RAPPI]["comision_estimada"] is None

    tipos_alerta = {a["tipo"] for a in res["alertas"]}
    assert "BRECHA_CONCILIACION_VENTAS" in tipos_alerta
    assert "REVISION_DOBLE_CONTEO_CAVA" in tipos_alerta


def test_routes_rbac_fail_closed_y_montaje_en_comercial_v2(monkeypatch):
    app = FastAPI()
    v2_router = get_comercial_v2_router()
    paths = {r.path for r in v2_router.routes}
    assert "/comercial/presupuestos/resumen" in paths
    assert "/comercial/conciliacion/resumen" in paths
    assert "/comercial/conciliacion/anticipos-cavas" in paths
    assert "/comercial/conciliacion/aplicaciones" in paths
    assert "/comercial/conciliacion/homologacion-pos" in paths

    app.include_router(v2_router, prefix="/api/v2")
    dep_fn = conc_routes.get_current_user_dual_dependency()
    # Override all dependencies that resolve the user
    for route in app.routes:
        if hasattr(route, "dependant"):
            for dep in route.dependant.dependencies:
                if dep.call.__name__ == dep_fn.__name__:
                    app.dependency_overrides[dep.call] = lambda: {"id": 8, "email": "auditor@edarsa.com.mx"}

    client = TestClient(app)

    # 1. Fail-closed: usuario sin unidades -> 403
    monkeypatch.setattr(conc_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=[]))
    r_denied = client.get("/api/v2/comercial/conciliacion/resumen?fecha_inicio=2026-12-01&fecha_fin=2026-12-15")
    assert r_denied.status_code == 403

    # 2. Usuario con unidad autorizada -> 200 y unidad ajena -> 403
    monkeypatch.setattr(conc_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["UN-SR-1"]))
    monkeypatch.setattr(conc_routes, "resolver_unidades_catalogo", lambda pks: [_unidades_fixture()[0]])
    monkeypatch.setattr(
        conc_routes,
        "fetch_kpis_canonicos_periodo",
        lambda **kw: [{"unidad_negocio_pk": "UN-SR-1", "ventas_total": 10000.0, "tickets_total": 20, "pax_total": 40}],
    )
    monkeypatch.setattr(
        conc_routes,
        "fetch_movimientos_detalle_conciliacion",
        lambda **kw: [{"unidad_codigo": "130MID", "nombre_producto": "Platillo", "importe_con_iva": 10000.0}],
    )
    monkeypatch.setattr(conc_routes, "fetch_cava_cargos_periodo", lambda **kw: [])
    monkeypatch.setattr(conc_routes, "fetch_presupuesto_agregado_periodo", lambda **kw: {"UN-SR-1": 12000.0})

    r_ok = client.get("/api/v2/comercial/conciliacion/resumen?fecha_inicio=2026-12-01&fecha_fin=2026-12-15")
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["success"] is True
    assert body["data"]["resumen_global"]["ventas_reales_canonicas"] == 10000.0
    assert body["data"]["resumen_global"]["conciliacion"]["estado"] == ESTADO_CONCILIADO

    r_other = client.get("/api/v2/comercial/conciliacion/resumen?unidad_negocio_pk=UN-AJENA")
    assert r_other.status_code == 403

    r_bad_dates = client.get("/api/v2/comercial/conciliacion/resumen?fecha_inicio=2026-12-20&fecha_fin=2026-12-01")
    assert r_bad_dates.status_code == 422
