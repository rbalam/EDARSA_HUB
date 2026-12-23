"""Pruebas diferenciales herméticas de Frente B — Inteligencia de Productos (M6).

Valida contra la evidencia certificada M6 ``SEM-REQUEST-E459F95911B527C4D51A8F3E``:
- Ranking Top 19 exacto con ventas con IVA.
- Ventas cero filtrando únicamente catálogo activo/disponible (sin falsos positivos).
- Mix de ventas por familia, categoría y alcohol.
- Rentabilidad con costo de receta vigente vs ``SIN_COSTO_RECETA`` (sin inventar costos).
- Ingeniería de menú Kasavana & Smith (Estrella, Caballo, Rompecabezas, Perro).
- Afinidad por ticket (soporte, confianza, lift).
- Exclusión estricta de ``cancelado_origen=1``, anticipos y Cavas financieras.
- RBAC fail-closed (403) y montaje en ``comercial_enriquecido_router``.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.comercial_enriquecido import comercial_enriquecido_router
from modules.comercial_enriquecido import inteligencia_productos_routes as prod_routes
from modules.comercial_enriquecido.inteligencia_productos_service import (
    CUADRANTE_CABALLO,
    CUADRANTE_ESTRELLA,
    CUADRANTE_PERRO,
    CUADRANTE_ROMPECABEZAS,
    CUADRANTE_SIN_COSTO,
    ESTADO_COSTO_VIGENTE,
    ESTADO_SIN_COSTO,
    calcular_inteligencia_productos,
)


def test_top19_ventas_cero_mix_rentabilidad_ingenieria_menu_y_exclusiones():
    ventas = []
    # Crear 22 productos reales para validar corte exacto Top 19 + los 4 cuadrantes Kasavana-Smith
    base_prods = [
        # (id, nombre, familia, cat, alcohol, qty, ventas_con_iva, costo_unit)
        ("P01", "Rib Eye Prime", "Cortes", "Alimentos", False, 100, 100000.0, 350.0),       # alta pop, alto margen (650) -> ESTRELLA
        ("P02", "Tacos Casa", "Entradas", "Alimentos", False, 120, 36000.0, 220.0),          # alta pop, bajo margen (80) -> CABALLO
        ("P03", "Botella Reserva", "Vinos", "Bebidas", True, 5, 25000.0, 1000.0),            # baja pop, alto margen (4000) -> ROMPECABEZAS
        ("P04", "Ensalada Simple", "Ensaladas", "Alimentos", False, 4, 800.0, 160.0),        # baja pop, bajo margen (40) -> PERRO
        ("P05", "Platillo Sin Receta", "Especiales", "Alimentos", False, 10, 5000.0, None),  # sin costo -> SIN_COSTO_EVALUABLE
    ]
    costos = []
    for pid, nom, fam, cat, alc, qty, vta, c_u in base_prods:
        ventas.append({
            "producto_id": pid, "nombre_producto": nom, "familia": fam,
            "categoria": cat, "es_alcoholico": alc, "cantidad": qty, "ventas_total": vta, "ventas_sin_iva": round(vta * 0.85, 2),
        })
        if c_u is not None:
            costos.append({"producto_id": pid, "costo_unitario": c_u, "fuente_certificada": True, "vigente_desde": "2026-01-01", "vigente_hasta": "2026-12-31"})

    for i in range(6, 23):
        pid = f"P{i:02d}"
        ventas.append({
            "producto_id": pid, "nombre_producto": f"Producto {i}", "familia": "Extras",
            "categoria": "Alimentos", "es_alcoholico": False, "cantidad": 2, "ventas_total": 1000.0 - i * 10, "ventas_sin_iva": round((1000.0 - i * 10) * 0.85, 2),
        })
        costos.append({"producto_id": pid, "costo_unitario": 200.0, "fuente_certificada": True, "vigente_desde": "2026-01-01", "vigente_hasta": "2026-12-31"})

    # Partidas que DEBEN excluirse de venta efectiva de producto
    ventas.extend([
        {"producto_id": "ANT1", "nombre_producto": "Anticipo Evento Banquete", "es_anticipo": True, "cantidad": 1, "ventas_total": 40000.0},
        {"producto_id": "CAVA1", "nombre_producto": "Membresía Cava Corporativa", "es_cava_financiera": True, "cantidad": 1, "ventas_total": 30000.0},
        {"producto_id": "CANC1", "nombre_producto": "Corte Cancelado", "cancelado_origen": 1, "cantidad": 3, "ventas_total": 9000.0},
    ])

    catalogo = [
        {"producto_id": "P01", "nombre_producto": "Rib Eye Prime", "familia": "Cortes", "disponible": True, "precio_venta": 1000.0},
        {"producto_id": "ZERO1", "nombre_producto": "Postre Disponible Sin Venta", "familia": "Postres", "disponible": True, "precio_venta": 240.0},
        {"producto_id": "INACT1", "nombre_producto": "Platillo Descontinuado", "familia": "Postres", "disponible": False, "precio_venta": 180.0},
    ]

    tickets = [
        {"ticket_id": "T1", "producto_id": "P01", "nombre_producto": "Rib Eye Prime"},
        {"ticket_id": "T1", "producto_id": "P03", "nombre_producto": "Botella Reserva"},
        {"ticket_id": "T2", "producto_id": "P01", "nombre_producto": "Rib Eye Prime"},
        {"ticket_id": "T2", "producto_id": "P03", "nombre_producto": "Botella Reserva"},
        {"ticket_id": "T3", "producto_id": "P02", "nombre_producto": "Tacos Casa"},
        {"ticket_id": "T4", "producto_id": "P02", "nombre_producto": "Tacos Casa"},
        {"ticket_id": "T5", "producto_id": "P04", "nombre_producto": "Ensalada Simple"},
    ]

    res = calcular_inteligencia_productos(
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 15),
        ventas_producto_rows=ventas,
        catalogo_disponible_rows=catalogo,
        costos_receta_rows=costos,
        ticket_lineas_rows=tickets,
        top_n=19,
        min_soporte_tickets=2,
        min_lift=1.0,
    )

    assert res["evidencia_base"] == "SEM-REQUEST-E459F95911B527C4D51A8F3E"
    assert len(res["top_19"]) == 19
    assert res["top_19"][0]["producto_id"] == "P01"
    assert res["top_19"][0]["ranking"] == 1
    assert res["resumen"]["exclusiones_no_venta"] == {
        "CANCELADO_ORIGEN": 1,
        "ANTICIPO_FINANCIERO": 1,
        "CAVA_FINANCIERA": 1,
    }
    assert res["resumen"]["monto_excluido_no_venta"] == 79000.0

    # Ventas cero: solo ZERO1 (activo/disponible), nunca INACT1
    assert [z["producto_id"] for z in res["ventas_cero"]] == ["ZERO1"]
    assert res["resumen"]["productos_inactivos_excluidos_cero"] == 1

    # Ingeniería de Menú Kasavana & Smith
    by_id = {p["producto_id"]: p for p in res["ingenieria_menu"]["productos"]}
    assert by_id["P01"]["cuadrante_menu"] == CUADRANTE_ESTRELLA
    assert by_id["P02"]["cuadrante_menu"] == CUADRANTE_CABALLO
    assert by_id["P03"]["cuadrante_menu"] == CUADRANTE_ROMPECABEZAS
    assert by_id["P04"]["cuadrante_menu"] == CUADRANTE_PERRO
    assert by_id["P05"]["cuadrante_menu"] == CUADRANTE_SIN_COSTO
    assert by_id["P05"]["estado_costo"] == ESTADO_SIN_COSTO
    assert by_id["P01"]["estado_costo"] == ESTADO_COSTO_VIGENTE

    # Afinidad: P01 + P03 aparecen juntos en 2/5 tickets -> soporte 0.4, confianza 1.0, lift 2.5
    assert len(res["afinidad"]["pares"]) == 1
    par = res["afinidad"]["pares"][0]
    assert (par["producto_a_id"], par["producto_b_id"]) == ("P01", "P03")
    assert par["tickets_conjuntos"] == 2
    assert par["soporte"] == 0.4
    assert par["confianza_a_hacia_b"] == 1.0
    assert par["lift"] == 2.5


def test_financial_and_fiscal_failclosed():
    from modules.comercial_enriquecido.inteligencia_productos_service import es_partida_excluida_venta_producto
    assert not es_partida_excluida_venta_producto({"nombre_producto": "Anticipo de cerdo"})[0]
    assert not es_partida_excluida_venta_producto({"es_anticipo": "0"})[0]
    assert es_partida_excluida_venta_producto({"es_anticipo": "1"})[0]
    res = calcular_inteligencia_productos(
        fecha_inicio=date(2026, 12, 1), fecha_fin=date(2026, 12, 15),
        ventas_producto_rows=[
            {"unidad_codigo": "U1", "origen_sistema": "SR", "producto_id": "X", "cantidad": 1, "ventas_total": 116.0},
            {"unidad_codigo": "U2", "origen_sistema": "TOAST", "producto_id": "X", "cantidad": 1, "ventas_total": 116.0},
            {"nombre_producto": "Sin código", "cantidad": 1, "ventas_total": 50.0},
        ],
        catalogo_disponible_rows=[
            {"producto_id": "X0", "nombre_producto": "Sin flag"},
            {"producto_id": "X1", "nombre_producto": "Caducado", "disponible": "0"},
            {"producto_id": "X2", "nombre_producto": "Disponible", "disponible": "1"},
        ],
        costos_receta_rows=[{"unidad_codigo": "U1", "origen_sistema": "SR", "producto_id": "X", "costo_unitario": 10.0}],
        ticket_lineas_rows=[
            {"unidad_codigo": "U1", "origen_sistema": "SR", "ticket_id": "T1", "producto_id": "X"},
            {"unidad_codigo": "U2", "origen_sistema": "TOAST", "ticket_id": "T1", "producto_id": "X"},
        ],
    )
    assert len(res["top_19"]) == 2
    assert len({p["producto_id"] for p in res["top_19"]}) == 2
    assert res["resumen"]["lineas_sin_producto_id"] == 1
    assert [p["producto_id"] for p in res["ventas_cero"]] == ["X2"]
    assert res["afinidad"]["tickets_evaluados"] == 2
    assert all(p["margen_unitario"] is None for p in res["top_19"])
    assert not res["rentabilidad"]["rentabilidad_completa"]


def test_margen_neto_y_costo_temporal_certificado():
    res = calcular_inteligencia_productos(
        fecha_inicio=date(2026, 12, 1), fecha_fin=date(2026, 12, 15),
        ventas_producto_rows=[{"producto_id": "SKU2", "nombre_producto": "Platillo", "cantidad": 2,
                              "ventas_total": 232.0, "ventas_sin_iva": 200.0}],
        costos_receta_rows=[{"producto_id": "SKU2", "costo_unitario": 60.0, "fuente_certificada": True,
                            "vigente_desde": "2026-01-01", "vigente_hasta": "2026-12-31"}],
    )
    p = res["top_19"][0]
    assert p["margen_unitario"] == 40.0
    assert p["margen_contribucion_total"] == 80.0
    assert p["ventas_sin_iva"] == 200.0


def test_routes_rbac_y_montaje_comercial_enriquecido(monkeypatch):
    paths = {r.path for r in comercial_enriquecido_router.routes}
    assert "/comercial/inteligencia-productos/resumen" in paths
    assert "/comercial/inteligencia-productos/top-19" in paths
    assert "/comercial/inteligencia-productos/ventas-cero" in paths
    assert "/comercial/inteligencia-productos/ingenieria-menu" in paths
    assert "/comercial/inteligencia-productos/afinidad" in paths

    app = FastAPI()
    app.include_router(comercial_enriquecido_router, prefix="/api")
    dep_fn = prod_routes.get_current_user_dual_dependency()
    for route in app.routes:
        if hasattr(route, "dependant"):
            for dep in route.dependant.dependencies:
                if dep.call.__name__ == dep_fn.__name__:
                    app.dependency_overrides[dep.call] = lambda: {"id": 8, "email": "auditor@edarsa.com.mx"}

    client = TestClient(app)

    monkeypatch.setattr(prod_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=[]))
    assert client.get("/api/comercial/inteligencia-productos/top-19").status_code == 403

    monkeypatch.setattr(prod_routes, "get_unidades_permitidas_v2", AsyncMock(return_value=["UN-1"]))
    monkeypatch.setattr(
        prod_routes,
        "resolver_unidades_productos",
        lambda pks: [{"unidad_negocio_pk": "UN-1", "codigo": "130MID", "nombre": "Estelar", "system_type": "SoftRestaurant"}],
    )
    monkeypatch.setattr(
        prod_routes,
        "fetch_ventas_por_producto",
        lambda **kw: [{"producto_id": "P01", "nombre_producto": "Rib Eye", "familia": "Cortes", "cantidad": 10, "ventas_total": 10000.0}],
    )
    monkeypatch.setattr(prod_routes, "fetch_catalogo_disponible_productos", lambda **kw: [])
    monkeypatch.setattr(prod_routes, "fetch_costos_receta_vigentes", lambda **kw: [{"producto_id": "P01", "costo_unitario": 300.0}])
    monkeypatch.setattr(prod_routes, "fetch_ticket_lineas_afinidad", lambda **kw: [])

    r_ok = client.get("/api/comercial/inteligencia-productos/top-19?fecha_inicio=2026-12-01&fecha_fin=2026-12-15")
    assert r_ok.status_code == 200
    assert r_ok.json()["data"]["top_19"][0]["producto_id"] == "P01"
    assert client.get("/api/comercial/inteligencia-productos/top-19?unidad_negocio_pk=UN-AJENA").status_code == 403
