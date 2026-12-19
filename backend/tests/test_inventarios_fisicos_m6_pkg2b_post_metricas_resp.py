"""Pruebas herméticas P0 para Inventarios Físicos M6 — Métricas de Responsabilidad Económica (Posterior a PKG2B).

Valida en memoria (cero SQL compartido, cero LIVE, cero Producción):
1. ResponsabilidadRepository.obtener_metricas_globales y listar_con_filtros fallan cerrado cuando server_ids=[].
2. obtener_metricas_globales hidrata MetadatosJSON (monto_propuesto_mxn, faltantes_valor_mxn, sobrantes_valor_mxn)
   y cuenta calculos_exceden_minimo EXCLUSIVAMENTE cuando excede_minimo=True (corrige bug "$sum: 1" y $0.00).
3. ResponsabilidadService.obtener_metricas_dashboard y _obtener_top_sucursales:
   - Eliminan pipeline MongoDB $cond / $monto_propuesto_mxn roto en SQLBaseRepository.
   - Manejan Decimal y None sin TypeError.
   - Aplican aislamiento estricto multiempresa y MPRO shared-server (ORIGEN vs 130QRO) sobre resumen,
     workflows_en_revision_financiera, top_sucursales y ultimos_calculos.
4. GET /api/v2/responsabilidad/metricas exige require_explicit_permission("RESPONSABILIDAD_VER"),
   propaga HTTPException (sin convertir 403 en 500) y aplica filtro de unidad/alcance del usuario.
"""

from __future__ import annotations

import inspect
import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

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

from modules.fase2_operativo.repositories.responsabilidad_repository import ResponsabilidadRepository
from modules.fase2_operativo.routes import responsabilidad_routes as resp_routes
from modules.fase2_operativo.services.responsabilidad_service import ResponsabilidadService


class FakeSQLCursor:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self._rows = list(rows)

    def sort(self, field: str, direction: int = -1):
        self._rows.sort(key=lambda r: str(r.get(field) or ""), reverse=(direction < 0))
        return self

    def skip(self, n: int):
        self._rows = self._rows[int(n or 0):]
        return self

    def limit(self, n: int):
        self._rows = self._rows[:int(n)] if n else self._rows
        return self

    def __iter__(self):
        return iter(self._rows)


class FakeSQLRepo:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = list(rows)
        self.aggregate_called = False

    def find(self, filtro: Optional[Dict[str, Any]] = None):
        filtro = filtro or {}
        out = []
        for row in self.rows:
            ok = True
            for k, v in filtro.items():
                if isinstance(v, dict) and "$in" in v:
                    if row.get(k) not in v["$in"]:
                        ok = False
                elif row.get(k) != v:
                    ok = False
            if ok:
                out.append(dict(row))
        return FakeSQLCursor(out)

    def count_documents(self, filtro: Optional[Dict[str, Any]] = None) -> int:
        return len(list(self.find(filtro)))

    def aggregate(self, pipeline):
        self.aggregate_called = True
        raise AssertionError("No debe invocar aggregate MongoDB con $cond/$monto_propuesto_mxn en SQL")


SAMPLE_ROWS = [
    {
        "id": "R-1",
        "workflow_id": "WF-ORIGEN-1",
        "server_id": "srv-mpro-shared",
        "sucursal_id": "ORIGEN",
        "estado": "CALCULADO",
        "excede_minimo": True,
        "monto_total": None,
        "fecha_calculo": datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        "metadatos": {
            "monto_propuesto_mxn": Decimal("1500.50"),
            "faltantes_valor_mxn": Decimal("1500.50"),
            "sobrantes_valor_mxn": Decimal("200.00"),
        },
    },
    {
        "id": "R-2",
        "workflow_id": "WF-ORIGEN-2",
        "server_id": "srv-mpro-shared",
        "sucursal_id": "ORIGEN",
        "estado": "CALCULADO",
        "excede_minimo": False,
        "monto_total": None,
        "fecha_calculo": datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc),
        "metadatos": {
            "monto_propuesto_mxn": Decimal("100.25"),
            "faltantes_valor_mxn": Decimal("100.25"),
            "sobrantes_valor_mxn": Decimal("50.00"),
        },
    },
    {
        "id": "R-3",
        "workflow_id": "WF-QRO-1",
        "server_id": "srv-mpro-shared",
        "sucursal_id": "130QRO",
        "estado": "PROPUESTO",
        "excede_minimo": True,
        "monto_total": None,
        "fecha_calculo": datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        "metadatos": {
            "monto_propuesto_mxn": Decimal("3200.00"),
            "faltantes_valor_mxn": Decimal("3200.00"),
            "sobrantes_valor_mxn": Decimal("0.00"),
        },
    },
]

UNITS = [
    {"unidad_negocio_pk": "UNI-ORIGEN", "codigo": "ORIGEN", "nombre": "Restaurante Origen", "server_id": "srv-mpro-shared", "sucursal_origen_id": "0023"},
    {"unidad_negocio_pk": "UNI-QRO", "codigo": "130QRO", "nombre": "La 130 QRO", "server_id": "srv-mpro-shared", "sucursal_origen_id": "0024"},
]


def _make_repo(rows: List[Dict[str, Any]]) -> ResponsabilidadRepository:
    repo = object.__new__(ResponsabilidadRepository)
    repo.table_name = "Operativo_ResponsabilidadEconomica"
    repo._sql_repo = FakeSQLRepo(rows)
    return repo


@pytest.mark.asyncio
async def test_repo_metricas_globales_hydrates_metadata_counts_excede_minimo_and_fail_closed_empty():
    repo = _make_repo(SAMPLE_ROWS)

    # 1. Fail-closed si server_ids == []
    empty_metrics = await repo.obtener_metricas_globales(server_ids=[])
    assert empty_metrics["total_calculos"] == 0
    assert empty_metrics["total_monto_propuesto"] == 0.0
    assert empty_metrics["calculos_exceden_minimo"] == 0

    empty_list = await repo.listar_con_filtros(server_ids=[])
    assert empty_list == {"items": [], "total": 0}

    # 2. Globales hidratadas desde MetadatosJSON (NO $0.00 y NO cuenta R-2 en excede_minimo)
    m = await repo.obtener_metricas_globales(server_ids=None)
    assert m["total_calculos"] == 3
    assert m["calculos_exceden_minimo"] == 2
    assert m["total_monto_propuesto"] == pytest.approx(4800.75, rel=1e-4)
    assert m["total_faltantes_valor"] == pytest.approx(4800.75, rel=1e-4)
    assert m["total_sobrantes_valor"] == pytest.approx(250.0, rel=1e-4)


@pytest.mark.asyncio
async def test_service_metricas_dashboard_isolates_mpro_shared_server_and_avoids_broken_cond(monkeypatch):
    from modules.fase2_operativo import access as op_access

    monkeypatch.setattr(op_access.UnidadesService, "get_all", classmethod(lambda cls, **kw: UNITS))
    monkeypatch.setattr(op_access, "get_allowed_unidad_pks", lambda user, perms: ["UNI-ORIGEN"])

    class FakeWorkflowRepo:
        def __init__(self) -> None:
            self.wfs = [
                {"id": "WF-ORIGEN-1", "server_id": "srv-mpro-shared", "sucursal_id": "ORIGEN", "estado_workflow": "EN_REVISION_FINANCIERA"},
                {"id": "WF-ORIGEN-2", "server_id": "srv-mpro-shared", "sucursal_id": "ORIGEN", "estado_workflow": "CALCULADO"},
                {"id": "WF-QRO-1", "server_id": "srv-mpro-shared", "sucursal_id": "130QRO", "estado_workflow": "EN_REVISION_FINANCIERA"},
            ]

        async def get_by_id(self, wid: str):
            return next((w for w in self.wfs if w["id"] == wid), None)

        def find(self, filtro: Optional[Dict[str, Any]] = None):
            estado = (filtro or {}).get("estado_workflow")
            rows = [w for w in self.wfs if (not estado or w["estado_workflow"] == estado)]
            return FakeSQLCursor(rows)

        def count_documents(self, filtro: Optional[Dict[str, Any]] = None) -> int:
            return len(list(self.find(filtro)))

    svc = object.__new__(ResponsabilidadService)
    svc.responsabilidad_repo = _make_repo(SAMPLE_ROWS)
    svc.workflow_repo = FakeWorkflowRepo()

    res = await svc.obtener_metricas_dashboard(
        current_user={"id": "U-ORIGEN", "email": "origen@edarsa.com.mx"},
        permission_code="RESPONSABILIDAD_VER",
    )
    # Solo ORIGEN (R-1 y R-2); 130QRO (R-3, $3200) queda 100% excluido
    assert res["resumen"]["total_calculos"] == 2
    assert res["resumen"]["monto_total_propuesto_mxn"] == 1600.75
    assert res["resumen"]["total_faltantes_mxn"] == 1600.75
    assert res["resumen"]["total_sobrantes_mxn"] == 250.0
    assert res["resumen"]["calculos_exceden_minimo"] == 1
    assert res["resumen"]["workflows_en_revision_financiera"] == 1
    assert len(res["top_sucursales"]) == 1
    assert res["top_sucursales"][0]["sucursal_id"] == "ORIGEN"
    assert res["top_sucursales"][0]["monto_total_mxn"] == 1600.75
    assert res["top_sucursales"][0]["calculos_exceden_minimo"] == 1
    assert all(it["sucursal_id"] == "ORIGEN" for it in res["ultimos_calculos"])
    assert svc.responsabilidad_repo._sql_repo.aggregate_called is False


def test_route_metricas_uses_explicit_rbac_and_propagates_http_exception():
    src = inspect.getsource(resp_routes.obtener_metricas)
    assert 'require_explicit_permission("RESPONSABILIDAD_VER")' in src
    assert "except HTTPException:" in src
    assert "current_user=current_user" in src
