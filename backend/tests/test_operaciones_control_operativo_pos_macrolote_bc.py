"""Pruebas herméticas de Macrolotes B + C — Control Operativo POS y Homologación SR / MPRO / Toast."""

from __future__ import annotations

import json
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

from modules.fase2_operativo import control_operativo_routes as routes_mod
from modules.fase2_operativo.control_operativo_homologation import (
    KPI_CODES,
    construir_resumen_control_operativo,
    homologar_filas_detalle_pos,
    homologar_ordenes_toast_sync_sales,
)
from modules.comercial import get_router as get_comercial_router

CATALOGO_UNIDADES = [
    {
        "codigo": "130MID",
        "nombre": "130° MERIDA",
        "unidad_negocio_pk": "pk-mid",
        "sistema_origen": "SOFTRESTAURANT",
        "server_id": "srv-mid",
        "sucursal_origen_id": "130_MERIDA",
        "activo": True,
    },
    {
        "codigo": "130QRO",
        "nombre": "130° QUERETARO",
        "unidad_negocio_pk": "pk-qro",
        "sistema_origen": "MPRO",
        "server_id": "srv-mpro-shared",
        "sucursal_origen_id": "0021",
        "activo": True,
    },
    {
        "codigo": "ORIGEN",
        "nombre": "ORIGEN",
        "unidad_negocio_pk": "pk-ori",
        "sistema_origen": "MPRO",
        "server_id": "srv-mpro-shared",
        "sucursal_origen_id": "0023",
        "activo": True,
    },
    {
        "codigo": "TOAST_DEMO",
        "nombre": "TOAST UNIT",
        "unidad_negocio_pk": "pk-tst",
        "sistema_origen": "TOAST_POS",
        "server_id": "srv-toast",
        "sucursal_origen_id": "TST01",
        "activo": True,
    },
]


def test_softrestaurant_homologa_cortesia_sin_doble_conteo_descuento_reapertura_devolucion_y_precio():
    rows = [
        # Cortesía 100% -> debe contar SOLO como cortesia, NO como descuento
        {
            "unidad_negocio_id": "130MID",
            "unidad_negocio_nombre": "130° MERIDA",
            "sistema_origen": "SOFTRESTAURANT",
            "fecha_operacion": "2026-12-10",
            "fecha_hora": "2026-12-10T15:00:00",
            "numero_ticket": "SR-100",
            "producto_nombre": "Rib Eye",
            "cantidad": 1,
            "precio_unitario": 850.0,
            "importe_bruto": 850.0,
            "importe_neto": 0.0,
            "descuento": 850.0,
            "descuento_pct": 100.0,
            "tipo_descuento_descripcion": "100% INCIDENCIAS PLATILLOS",
            "cancelado_origen": False,
            "estado_origen": "ACTIVO",
            "vendedor_nombre": "Carlos Mesero",
            "ticket_impresiones": 3,
            "ticket_total": 1200.0,
        },
        # Descuento parcial 20% -> descuento (NO cortesía)
        {
            "unidad_negocio_id": "130MID",
            "unidad_negocio_nombre": "130° MERIDA",
            "sistema_origen": "SOFTRESTAURANT",
            "fecha_operacion": "2026-12-10",
            "fecha_hora": "2026-12-10T16:00:00",
            "numero_ticket": "SR-101",
            "producto_nombre": "Vino Tinto",
            "cantidad": 1,
            "precio_unitario": 1000.0,
            "importe_bruto": 1000.0,
            "importe_neto": 800.0,
            "descuento": 200.0,
            "descuento_pct": 20.0,
            "tipo_descuento_descripcion": "SOCIO VIP",
            "cancelado_origen": False,
            "estado_origen": "ACTIVO",
            "vendedor_nombre": "Ana Mesera",
            "ticket_impresiones": 1,
        },
        # Devolución (cantidad negativa)
        {
            "unidad_negocio_id": "130MID",
            "unidad_negocio_nombre": "130° MERIDA",
            "sistema_origen": "SOFTRESTAURANT",
            "fecha_operacion": "2026-12-10",
            "fecha_hora": "2026-12-10T17:00:00",
            "numero_ticket": "SR-102",
            "producto_nombre": "Postre",
            "cantidad": -1,
            "precio_unitario": 180.0,
            "importe_bruto": -180.0,
            "importe_neto": -180.0,
            "descuento": 0.0,
            "descuento_pct": 0.0,
            "cancelado_origen": False,
            "estado_origen": "ACTIVO",
            "partida_comentario": "Devolución por demora",
            "vendedor_nombre": "Ana Mesera",
        },
        # Modificación de precio (precio_unitario * cantidad != importe_bruto sin descuento)
        {
            "unidad_negocio_id": "130MID",
            "unidad_negocio_nombre": "130° MERIDA",
            "sistema_origen": "SOFTRESTAURANT",
            "fecha_operacion": "2026-12-10",
            "fecha_hora": "2026-12-10T18:00:00",
            "numero_ticket": "SR-103",
            "producto_nombre": "Corte Especial",
            "cantidad": 2,
            "precio_unitario": 500.0,
            "importe_bruto": 900.0,
            "importe_neto": 900.0,
            "descuento": 0.0,
            "descuento_pct": 0.0,
            "cancelado_origen": False,
            "estado_origen": "ACTIVO",
            "partida_comentario": "Cambio precio autorizado gerente",
            "vendedor_nombre": "Luis",
        },
    ]
    eventos = homologar_filas_detalle_pos(rows)
    por_tipo = {}
    for e in eventos:
        por_tipo.setdefault(e["tipo_kpi"], []).append(e)

    assert len(por_tipo["cortesias"]) == 1
    assert por_tipo["cortesias"][0]["impacto_economico"] == 850.0
    assert len(por_tipo["descuentos"]) == 1
    assert por_tipo["descuentos"][0]["impacto_economico"] == 200.0
    assert len(por_tipo["reaperturas"]) == 1
    assert por_tipo["reaperturas"][0]["subtipo_fuente"] == "REIMPRESION_CUENTA"
    assert len(por_tipo["devoluciones"]) == 1
    assert por_tipo["devoluciones"][0]["impacto_economico"] == 180.0
    assert len(por_tipo["modificaciones_precio"]) == 1
    assert por_tipo["modificaciones_precio"][0]["impacto_economico"] == 100.0


def test_mpro_distingue_cancelacion_producto_vs_cuenta_con_trazabilidad_autorizador():
    rows = [
        # Ticket MPRO-1: 1 partida activa + 1 cancelada -> cancelaciones_productos
        {
            "unidad_negocio_id": "ORIGEN",
            "unidad_negocio_nombre": "ORIGEN",
            "sistema_origen": "MPRO",
            "fecha_operacion": "2026-12-11",
            "numero_ticket": "MPRO-1",
            "producto_nombre": "Taco",
            "cantidad": 2,
            "precio_unitario": 100.0,
            "importe_bruto": 200.0,
            "importe_neto": 200.0,
            "cancelado_origen": False,
            "estado_origen": "AC",
            "vendedor_nombre": "Pedro",
        },
        {
            "unidad_negocio_id": "ORIGEN",
            "unidad_negocio_nombre": "ORIGEN",
            "sistema_origen": "MPRO",
            "fecha_operacion": "2026-12-11",
            "numero_ticket": "MPRO-1",
            "producto_nombre": "Coctel",
            "cantidad": 1,
            "precio_unitario": 220.0,
            "importe_bruto": 220.0,
            "importe_neto": 0.0,
            "cancelado_origen": True,
            "estado_origen": "CA",
            "partida_oper_baja": "GERENTE_MPRO",
            "partida_comentario_cancelacion": "Error de captura",
            "vendedor_nombre": "Pedro",
        },
        # Ticket MPRO-2: todas las partidas canceladas + ticket_oper_baja -> cancelaciones_cuentas
        {
            "unidad_negocio_id": "ORIGEN",
            "unidad_negocio_nombre": "ORIGEN",
            "sistema_origen": "MPRO",
            "fecha_operacion": "2026-12-11",
            "numero_ticket": "MPRO-2",
            "producto_nombre": "Botella",
            "cantidad": 1,
            "precio_unitario": 1500.0,
            "importe_bruto": 1500.0,
            "importe_neto": 0.0,
            "cancelado_origen": True,
            "estado_origen": "CA",
            "ticket_oper_baja": "SUPERVISOR_CAJA",
            "ticket_fecha_baja": "2026-12-11T21:00:00",
            "partida_comentario_cancelacion": "Mesa cancelada",
            "ticket_total": 1500.0,
            "vendedor_nombre": "Pedro",
        },
    ]
    eventos = homologar_filas_detalle_pos(rows)
    tipos = {e["tipo_kpi"]: e for e in eventos}
    assert "cancelaciones_productos" in tipos
    assert tipos["cancelaciones_productos"]["usuario_autorizador"] == "GERENTE_MPRO"
    assert tipos["cancelaciones_productos"]["motivo"] == "Error de captura"
    assert tipos["cancelaciones_productos"]["impacto_economico"] == 220.0

    assert "cancelaciones_cuentas" in tipos
    assert tipos["cancelaciones_cuentas"]["usuario_autorizador"] == "SUPERVISOR_CAJA"
    assert tipos["cancelaciones_cuentas"]["impacto_economico"] == 1500.0


def test_toast_sync_sales_homologa_voided_refunded_modified_comp_descuento_y_precio():
    toast_rows = [
        {
            "id": "t1",
            "IdTransaccion": "TST:abc123",
            "UnidadNegocio": "TOAST_DEMO",
            "branch": "TST01",
            "NumeroTicket": "T-900",
            "FechaHora": "2026-12-12T19:00:00",
            "status": "VOIDED",
            "MontoTotal": 640.0,
            "items": json.dumps({"server_name": "Elena", "approved_by": "MgrToast", "void_reason": "Duplicate"}),
        },
        {
            "id": "t2",
            "IdTransaccion": "TST:def456",
            "UnidadNegocio": "TOAST_DEMO",
            "branch": "TST01",
            "NumeroTicket": "T-901",
            "FechaHora": "2026-12-12T20:00:00",
            "status": "PARTIALLY_REFUNDED",
            "MontoTotal": 1200.0,
            "items": json.dumps({
                "server_name": "Marco",
                "approved_by": "MgrToast",
                "is_refunded": True,
                "monto_devuelto_total": 350.0,
                "refund_reason": "Guest complaint",
                "items": [
                    {"name": "Steak", "quantity": 1, "original_price": 700.0, "unit_price": 600.0, "price_change_reason": "Manager comp price"},
                    {"name": "Dessert", "quantity": 1, "gross_amount": 150.0, "discount_amount": 150.0, "is_comp": True, "discount_reason": "Birthday"},
                ],
            }),
        },
        {
            "id": "t3",
            "IdTransaccion": "TST:ghi789",
            "UnidadNegocio": "TOAST_DEMO",
            "branch": "TST01",
            "NumeroTicket": "T-902",
            "FechaHora": "2026-12-12T21:00:00",
            "status": "MODIFIED",
            "MontoTotal": 500.0,
            "items": json.dumps({"server_name": "Marco", "descuentos_total": 50.0, "discount_reason": "Loyalty"}),
        },
    ]
    eventos = homologar_ordenes_toast_sync_sales(toast_rows)
    tipos = {e["tipo_kpi"] for e in eventos}
    assert {"cancelaciones_cuentas", "devoluciones", "modificaciones_precio", "cortesias", "reaperturas", "descuentos"} <= tipos
    assert all(e["sistema_origen"] == "TOAST_POS" for e in eventos)


def test_resumen_control_operativo_calcula_impacto_y_sin_base_ventas_retorna_none():
    eventos = [
        {"tipo_kpi": "cortesias", "unidad_negocio_codigo": "130MID", "sistema_origen": "SOFTRESTAURANT", "usuario_operador": "Carlos", "motivo": "VIP", "impacto_economico": 500.0},
        {"tipo_kpi": "descuentos", "unidad_negocio_codigo": "ORIGEN", "sistema_origen": "MPRO", "usuario_operador": "Pedro", "motivo": "Promo", "impacto_economico": 250.0},
    ]
    res = construir_resumen_control_operativo(
        eventos=eventos,
        ventas_por_unidad={"130MID": 50_000.0, "ORIGEN": 25_000.0},
        unidades_catalogo=CATALOGO_UNIDADES[:3],
        fecha_inicio="2026-12-08",
        fecha_fin="2026-12-14",
    )
    assert len(res["kpis"]) == len(KPI_CODES)
    assert res["totales"]["impacto_economico_total"] == 750.0
    assert res["totales"]["impacto_sobre_ventas_pct"] == 1.0
    assert len(res["matriz_homologacion_fuentes"]) == 3

    res_sin_ventas = construir_resumen_control_operativo(
        eventos=eventos,
        ventas_por_unidad={},
        unidades_catalogo=CATALOGO_UNIDADES[:3],
        fecha_inicio="2026-12-08",
        fecha_fin="2026-12-14",
    )
    assert res_sin_ventas["totales"]["impacto_sobre_ventas_pct"] is None


def test_rbac_mpro_servidor_compartido_aisla_origen_sin_fugar_130qro():
    ctx_origen = SimpleNamespace(
        tiene_acceso_global=False,
        permisos=["OPERACIONES_VER"],
        servers_ids=["srv-mpro-shared"],
        sucursales_por_server={"srv-mpro-shared": ["0023"]},
    )
    assert routes_mod.resolver_unidades_desde_contexto_operativo(ctx_origen, CATALOGO_UNIDADES) == ["ORIGEN"]

    ctx_sin_permiso = SimpleNamespace(
        tiene_acceso_global=False,
        permisos=["SOLO_RH_VER"],
        servers_ids=["srv-mid"],
        sucursales_por_server={"srv-mid": ["130_MERIDA"]},
    )
    assert routes_mod.resolver_unidades_desde_contexto_operativo(ctx_sin_permiso, CATALOGO_UNIDADES) == []


@pytest.mark.asyncio
async def test_ruta_eventos_paginacion_filtros_y_rbac_403(monkeypatch):
    monkeypatch.setattr(
        routes_mod,
        "_obtener_unidades_autorizadas_operativo",
        AsyncMock(side_effect=HTTPException(status_code=403, detail="Denegado")),
    )
    with pytest.raises(HTTPException) as exc:
        await routes_mod.listar_eventos_control_operativo(
            fecha_inicio=date(2026, 12, 8),
            fecha_fin=date(2026, 12, 14),
            tipo_kpi=None,
            unidad_negocio_pk=None,
            sistema_origen=None,
            usuario=None,
            motivo=None,
            numero_ticket=None,
            page=1,
            page_size=25,
            current_user={"_sql_usuario_id": 999},
        )
    assert exc.value.status_code == 403

    # Con usuario autorizado y filtros
    monkeypatch.setattr(
        routes_mod,
        "_obtener_unidades_autorizadas_operativo",
        AsyncMock(return_value=[CATALOGO_UNIDADES[0]]),
    )
    monkeypatch.setattr(
        routes_mod,
        "_cargar_eventos_homologados",
        lambda **kw: [
            {"evento_id": "1", "tipo_kpi": "descuentos", "usuario_operador": "Ana", "usuario_autorizador": "Mgr", "motivo": "Socio VIP", "impacto_economico": 100.0},
            {"evento_id": "2", "tipo_kpi": "cortesias", "usuario_operador": "Luis", "usuario_autorizador": "Mgr", "motivo": "Incidencia", "impacto_economico": 300.0},
        ],
    )
    resp = await routes_mod.listar_eventos_control_operativo(
        fecha_inicio=date(2026, 12, 8),
        fecha_fin=date(2026, 12, 14),
        tipo_kpi="descuentos",
        unidad_negocio_pk=None,
        sistema_origen=None,
        usuario="ana",
        motivo="vip",
        numero_ticket=None,
        page=1,
        page_size=10,
        current_user={"_sql_usuario_id": 9},
    )
    assert resp["success"] is True
    assert resp["data"]["total"] == 1
    assert resp["data"]["eventos"][0]["evento_id"] == "1"


def test_router_comercial_monta_endpoints_control_operativo_sin_colision_fase2():
    paths = {r.path for r in get_comercial_router().routes}
    assert "/v2/operaciones/control-operativo/resumen" in paths
    assert "/v2/operaciones/control-operativo/eventos" in paths
    assert "/v2/operaciones/control-operativo/trazabilidad/{numero_ticket}" in paths
    assert "/v2/operaciones/control-operativo/homologacion-fuentes" in paths
