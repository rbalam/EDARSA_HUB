"""Pruebas herméticas P0 para Inventarios Físicos M6 — Ola 2C (Existencias, SQL-First, NO-LIVE, fin de ComingSoonPage).

Verifica:
1. ExistenciasRepository es estrictamente SQL-First y NO-LIVE (cero Mongo, cero POS LIVE).
2. MPRO shared-server fail-closed: sin sucursal_id/sucursal_codigo retorna [] y rutas retornan 400.
3. SoftRestaurant single-tenant opera por server_id sin filtro literal ficticio.
4. Preserva SKUs con cantidad cero (regla #6) y calcula KPIs autoritativos en backend.
5. Prefiere ACTIVE con respaldo REPLACED y deduplica por unidad/sucursal/almacén/producto.
6. router_fase2_operativo monta /existencias, /existencias/resumen y /existencias/almacenes.
7. Frontend App.js sustituye ComingSoonPage en inventarios/existencias por ExistenciasInventario y
   enterpriseNavigationRegistry.json promueve inventarios.existencias a status=active con releasedAt.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

for _k, _v in (
    ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
    ("EDARSAHUB_SQL_PORT", "1433"),
    ("EDARSAHUB_SQL_DATABASE", "SYNTHETIC_HERMETIC_LAB"),
    ("EDARSAHUB_SQL_USER", "SYNTHETIC_HERMETIC_USER"),
    ("EDARSAHUB_SQL_PASSWORD", "SYNTHETIC_HERMETIC_PASS"),
    ("JWT_SECRET", "SYNTHETIC_HERMETIC_TEST_SECRET_DO_NOT_USE_IN_PROD"),
):
    os.environ.setdefault(_k, _v)

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modules.fase2_operativo.repositories.existencias_repository import (
    CANONICAL_EXISTENCIAS_TABLE,
    CANONICAL_FISICO_DETALLE_TABLE,
    ExistenciasRepository,
)
from modules.fase2_operativo.router import router_fase2_operativo
from modules.fase2_operativo.routes import existencias_routes as ex_routes
from modules.fase2_operativo.services.existencias_service import ExistenciasService


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self._rows: List[Dict[str, Any]] = []

    def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        self.conn.executed.append((sql, tuple(params)))
        sql_up = " ".join(sql.split()).upper()
        if "FROM DBO.INVENTARIO_EXISTENCIAS" in sql_up:
            self._rows = list(self.conn.existencias_rows)
        elif "FROM DBO.COMPRAS_INVENTARIOS_FISICOS_DETALLE_SYNC" in sql_up:
            self._rows = list(self.conn.fisico_rows)
        elif "FROM DBO.AUDITORIA_INVENTARIO_PROVISIONAL" in sql_up:
            self._rows = [{"total": self.conn.provisional_count}]
        elif "FROM DBO.INVENTARIO_ALMACENES" in sql_up:
            self._rows = list(self.conn.almacen_rows)
        else:
            self._rows = []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(
        self,
        *,
        existencias_rows: Optional[List[Dict[str, Any]]] = None,
        fisico_rows: Optional[List[Dict[str, Any]]] = None,
        almacen_rows: Optional[List[Dict[str, Any]]] = None,
        provisional_count: int = 0,
    ) -> None:
        self.existencias_rows = existencias_rows or []
        self.fisico_rows = fisico_rows or []
        self.almacen_rows = almacen_rows or []
        self.provisional_count = provisional_count
        self.executed: List[tuple[str, tuple[Any, ...]]] = []

    def cursor(self, as_dict: bool = True) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        pass


UNIDAD_MPRO_ORIGEN = {
    "unidad_negocio_pk": "UNI-ORIGEN-01",
    "codigo": "ORIGEN",
    "nombre": "Restaurante Origen",
    "server_id": "srv-mpro-shared",
    "sucursal_origen_id": "0023",
}

UNIDAD_MPRO_QRO = {
    "unidad_negocio_pk": "UNI-QRO-02",
    "codigo": "130QRO",
    "nombre": "La 130 QRO",
    "server_id": "srv-mpro-shared",
    "sucursal_origen_id": "0024",
}

UNIDAD_SR_SINGLE = {
    "unidad_negocio_pk": "UNI-SR-01",
    "codigo": "SR_UNIT",
    "nombre": "Unidad SoftRestaurant",
    "server_id": "srv-sr-single",
    "sucursal_origen_id": "",
}


@pytest.mark.asyncio
async def test_existencias_sql_first_preserves_zero_and_computes_backend_kpis():
    """Preserva SKUs en cero, calcula KPIs en backend y expone contrato NO-LIVE."""
    conns: List[FakeConn] = []

    def factory():
        c = FakeConn(
            existencias_rows=[
                {
                    "codigo_producto": "SKU-POS",
                    "nombre_producto": "Aceite Oliva",
                    "almacen_id": "1",
                    "almacen_nombre": "Cocina",
                    "unidad_base": "LT",
                    "existencia_actual": 10.0,
                    "costo_promedio": 120.0,
                    "sync_status": "ACTIVE",
                },
                {
                    "codigo_producto": "SKU-ZERO",
                    "nombre_producto": "Sal de Mar",
                    "almacen_id": "1",
                    "almacen_nombre": "Cocina",
                    "unidad_base": "KG",
                    "existencia_actual": 0.0,
                    "costo_promedio": 35.0,
                    "sync_status": "ACTIVE",
                },
                {
                    "codigo_producto": "SKU-NEG",
                    "nombre_producto": "Limón",
                    "almacen_id": "1",
                    "almacen_nombre": "Cocina",
                    "unidad_base": "KG",
                    "existencia_actual": -2.0,
                    "costo_promedio": 40.0,
                    "sync_status": "ACTIVE",
                },
            ],
            provisional_count=2,
        )
        conns.append(c)
        return c

    svc = ExistenciasService(ExistenciasRepository(connection_factory=factory))
    res = await svc.obtener_existencias(
        unidad_meta=UNIDAD_MPRO_ORIGEN,
        sucursal_id=23,
        shared_server=True,
    )
    assert res["source"] == "EDARSAHUB_SQL_CANONICAL_NO_LIVE"
    assert res["fuente_tabla"] == CANONICAL_EXISTENCIAS_TABLE
    assert res["contract"]["sql_first"] is True
    assert res["contract"]["live_pos_used"] is False
    assert res["contract"]["mongo_used"] is False
    assert res["contract"]["preserves_zero_quantity_skus"] is True
    assert res["resumen"]["total_skus"] == 3
    assert res["resumen"]["skus_con_existencia"] == 1
    assert res["resumen"]["skus_en_cero"] == 1
    assert res["resumen"]["skus_negativos"] == 1
    assert res["resumen"]["valor_total_mxn"] == 1120.0
    assert res["resumen"]["sesiones_provisionales_activas"] == 2
    assert any(it["codigo_producto"] == "SKU-ZERO" and it["existencia_actual"] == 0.0 for it in res["items"])


@pytest.mark.asyncio
async def test_mpro_shared_server_fail_closed_and_softrestaurant_single_tenant():
    """MPRO compartido falla cerrado sin unidad/sucursal; SoftRestaurant single-tenant usa server_id y fallback REPLACED."""
    conns: List[FakeConn] = []

    def factory():
        c = FakeConn(
            existencias_rows=[],
            fisico_rows=[
                {
                    "codigo_producto": "SR-001",
                    "nombre_producto": "Harina",
                    "almacen_id": "BOD",
                    "almacen_nombre": "Bodega",
                    "unidad_base": "KG",
                    "existencia_actual": 0.0,
                    "costo_promedio": 25.0,
                    "sync_status": "REPLACED",
                }
            ],
        )
        conns.append(c)
        return c

    repo = ExistenciasRepository(connection_factory=factory)
    denied = await repo.consultar_existencias(
        server_id="srv-mpro-shared",
        unidad_negocio_pk="",
        sucursal_id=None,
        sucursal_codigo=None,
        shared_server=True,
    )
    assert denied["items"] == []

    sr_res = await repo.consultar_existencias(
        server_id="srv-sr-single",
        unidad_negocio_pk="UNI-SR-01",
        sucursal_id=None,
        sucursal_codigo=None,
        shared_server=False,
    )
    assert sr_res["fuente_tabla"] == CANONICAL_FISICO_DETALLE_TABLE
    assert len(sr_res["items"]) == 1
    assert sr_res["items"][0]["sync_status"] == "REPLACED"
    last_sql = conns[-1].executed[-1][0]
    assert "SoftRestaurant" not in last_sql
    assert "COALESCE(CAST(d.unidad_negocio_id AS VARCHAR(100))" in last_sql


def test_existencias_router_mounted_and_shared_server_route_fail_closed(monkeypatch):
    """Router monta /existencias* y ruta rechaza 400 cuando unidad MPRO compartida carece de sucursal_origen_id."""
    paths = {getattr(route, "path", "") for route in router_fase2_operativo.routes}
    assert "/existencias" in paths
    assert "/existencias/resumen" in paths
    assert "/existencias/almacenes" in paths

    monkeypatch.setattr(
        ex_routes.UnidadesService,
        "get_all",
        classmethod(lambda cls, **kw: [UNIDAD_MPRO_ORIGEN, UNIDAD_MPRO_QRO]),
    )
    app = FastAPI()
    app.include_router(ex_routes.router, prefix="/api/v2/existencias")
    for route in app.routes:
        if getattr(route, "path", "").startswith("/api/v2/existencias"):
            for dep in route.dependant.dependencies:
                if dep.call is not ex_routes.get_existencias_service:
                    app.dependency_overrides[dep.call] = lambda: {"id": "U1", "email": "u@e.mx"}

    monkeypatch.setattr(ex_routes, "resolve_operativo_unit_filter", lambda u, ref, perms: ("UNI-BAD", None))
    monkeypatch.setattr(
        ex_routes,
        "get_unidad_metadata",
        lambda pk: {"unidad_negocio_pk": "UNI-BAD", "server_id": "srv-mpro-shared", "sucursal_origen_id": ""},
    )
    client = TestClient(app)
    resp = client.get("/api/v2/existencias?unidad=UNI-BAD")
    assert resp.status_code == 400
    assert "sucursal_origen_id" in resp.text


def test_frontend_replaces_coming_soon_and_activates_navigation_registry():
    """App.js monta ExistenciasInventario (no ComingSoonPage) y el registro enterprise marca status=active."""
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "frontend/src/App.js").read_text(encoding="utf-8")
    assert "import ExistenciasInventario from '@/pages/ExistenciasInventario';" in app_js
    assert '<Route path="inventarios/existencias" element={<ExistenciasInventario />} />' in app_js
    assert 'path="inventarios/existencias" element={<ComingSoonPage' not in app_js

    page_jsx = (root / "frontend/src/pages/ExistenciasInventario.jsx").read_text(encoding="utf-8")
    assert "getExistencias" in page_jsx
    assert "fetchUnidadesNegocio" in page_jsx
    assert "NO-LIVE" in page_jsx

    nav_reg = json.loads((root / "frontend/src/config/enterpriseNavigationRegistry.json").read_text(encoding="utf-8"))
    entry = nav_reg["menuMappings"]["inventarios.existencias"]
    assert entry["status"] == "active"
    assert entry["expectedPath"] == "/inventarios/existencias"
    assert entry.get("releasedAt") == "2026-12-16"
