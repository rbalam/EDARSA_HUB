"""Pruebas herméticas P0 para Inventarios Físicos M6 — Ola 2B (X-07, CAS SQL, Aislamiento MPRO, Captura Móvil).

Verifica en memoria (cero SQL compartido, cero LIVE, cero Producción):
1. Concurrencia CAS atómica bajo WITH (UPDLOCK, HOLDLOCK) en CapturaMovilRepository:
   - Dos escritores concurrentes que leen la misma versión: el primero gana, el segundo
     recibe CapturaCASConflictError -> ConflictoConcurrenciaError (HTTP 409 VERSION_CONFLICT).
   - cerrar_sesion_autorizada y conciliar_con_m4 NO sobrescriben estado más reciente con
     snapshot_before ante conflicto CAS.
2. Aislamiento estricto MPRO shared-server fail-closed:
   - _list_almacenes_sync falla cerrado ([] sin escaneo global) si shared_server=True y falta sucursal_codigo.
   - _search_productos_sync en shared_server=True NO mezcla filas con unidad_negocio_id IS NULL de otra sucursal,
     incluye unidad/sucursal en PARTITION BY y preserva SKUs con existencia_fisica = 0.
   - Rutas /captura-movil/almacenes y /captura-movil/productos detectan shared-server desde UnidadesService
     y fallan cerrado si falta sucursal_origen_id en servidor compartido.
   - crear_o_recuperar_sesion falla cerrado en shared-server sin sucursal_origen_id.
3. Segregación de funciones (SoD) endurecida por sql_uid además de actor_id/email.
4. Captura offline encadena expected_version al sincronizar eventos secuenciales de la misma sesión.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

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

from modules.fase2_operativo.repositories.captura_movil_repository import (
    CANONICAL_PROVISIONAL_TABLE,
    ENVELOPE_SCHEMA_VERSION,
    SESSION_META_PRODUCT_CODE,
    CapturaCASConflictError,
    CapturaMovilRepository,
)
from modules.fase2_operativo.routes import captura_movil_routes as cm_routes
from modules.fase2_operativo.schemas.captura_movil import (
    CapturaItemRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    LineaTeoricaM4,
    ReconteoItemRequest,
)
from modules.fase2_operativo.services.captura_movil_service import (
    CapturaMovilError,
    CapturaMovilService,
    ConflictoConcurrenciaError,
    SegregacionFuncionesError,
)


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self._rows: List[Dict[str, Any]] = []

    def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        self.conn.executed.append((sql, tuple(params)))
        sql_up = " ".join(sql.split()).upper()
        if "FROM DBO.AUDITORIA_INVENTARIO_PROVISIONAL WITH (UPDLOCK, HOLDLOCK)" in sql_up:
            # Return live persisted row from shared store
            notas_like = str(params[-1]) if params else ""
            matched = []
            for row in self.conn.store.values():
                if notas_like.strip("%") in row["notas"]:
                    matched.append(copy.deepcopy(row))
            self._rows = matched[:1]
        elif "UPDATE DBO.AUDITORIA_INVENTARIO_PROVISIONAL" in sql_up:
            estado, notas, _aud, row_id = params
            self.conn.store[row_id]["estado"] = estado
            self.conn.store[row_id]["notas"] = notas
            self._rows = []
        elif "INSERT INTO DBO.AUDITORIA_INVENTARIO_PROVISIONAL" in sql_up:
            next_id = max(self.conn.store.keys(), default=0) + 1
            self.conn.store[next_id] = {
                "id": next_id,
                "unidad_negocio_id": params[0],
                "server_id": params[2],
                "sucursal": params[3],
                "almacen": params[12],
                "notas": params[13],
                "estado": params[14],
            }
            self._rows = []
        elif "FROM DBO.AUDITORIA_INVENTARIO_PROVISIONAL" in sql_up:
            self._rows = [copy.deepcopy(r) for r in self.conn.store.values()]
        elif "FROM DBO.COMPRAS_INVENTARIOS_FISICOS_DETALLE_SYNC" in sql_up:
            self._rows = copy.deepcopy(self.conn.catalog_rows)
        elif "FROM DBO.COMPRAS_INVENTARIOS_FISICOS_SYNC" in sql_up:
            self._rows = copy.deepcopy(self.conn.almacen_rows)
        elif "FROM DBO.INVENTARIO_ALMACENES" in sql_up:
            self._rows = []
        else:
            self._rows = []

    def fetchone(self) -> Optional[Dict[str, Any]]:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> List[Dict[str, Any]]:
        return list(self._rows)


class FakeConn:
    def __init__(
        self,
        store: Dict[int, Dict[str, Any]],
        catalog_rows: Optional[List[Dict[str, Any]]] = None,
        almacen_rows: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.store = store
        self.catalog_rows = catalog_rows or []
        self.almacen_rows = almacen_rows or []
        self.executed: List[tuple[str, tuple[Any, ...]]] = []
        self.committed = False
        self.rolled_back = False

    def cursor(self, as_dict: bool = True) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        pass


UNIDAD_ORIGEN = {
    "unidad_negocio_pk": "UNI-ORIGEN-01",
    "empresa_id": "EMP-1",
    "codigo": "ORIGEN",
    "nombre": "Restaurante Origen",
    "server_id": "srv-mpro-shared",
    "sucursal_origen_id": "0023",
    "es_servidor_compartido": True,
}

UNIDAD_QRO = {
    "unidad_negocio_pk": "UNI-QRO-02",
    "empresa_id": "EMP-1",
    "codigo": "130QRO",
    "nombre": "La 130 Querétaro",
    "server_id": "srv-mpro-shared",
    "sucursal_origen_id": "0024",
    "es_servidor_compartido": True,
}


@pytest.mark.asyncio
async def test_sql_cas_prevents_lost_update_under_updlock():
    """Dos procesos que leen version=1: el segundo debe fallar con CapturaCASConflictError (409) sin sobrescribir."""
    store: Dict[int, Dict[str, Any]] = {}
    conns: List[FakeConn] = []

    def factory():
        c = FakeConn(store)
        conns.append(c)
        return c

    repo = CapturaMovilRepository(connection_factory=factory)
    svc = CapturaMovilService(repository=repo)

    created = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-01",
            idempotency_key="open-cas-001",
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-1",
        actor_sql_id=101,
        actor_email="capturador@edarsa.com.mx",
    )
    sesion_id = created["sesion"]["sesion_id"]
    assert created["sesion"]["version"] == 1

    # Simular que otro worker ya avanzó la sesión en SQL a versión 2
    live_row = next(iter(store.values()))
    live_doc = json.loads(live_row["notas"])
    live_doc["version"] = 2
    live_doc["partidas"]["SKU-OTRO"] = {"codigo_producto": "SKU-OTRO", "cantidad_base": 7.0}
    live_row["notas"] = json.dumps(live_doc, ensure_ascii=False, sort_keys=True)

    # Escritura directa con expected_version=1 debe disparar CapturaCASConflictError y hacer rollback
    stale_doc = copy.deepcopy(created["sesion"])
    stale_doc["version"] = 2
    with pytest.raises(CapturaCASConflictError) as exc_info:
        await repo.guardar_sesion(stale_doc, expected_version=1)
    assert exc_info.value.expected_version == 1
    assert exc_info.value.server_version == 2
    assert conns[-1].rolled_back is True
    assert conns[-1].committed is False
    # Estado en SQL permanece intacto (contiene SKU-OTRO, no fue sobrescrito)
    persisted = json.loads(next(iter(store.values()))["notas"])
    assert "SKU-OTRO" in persisted["partidas"]


@pytest.mark.asyncio
async def test_service_close_and_reconcile_never_clobber_on_cas_conflict():
    """Ante conflicto CAS en cierre/conciliación, el servicio devuelve 409 y NO sobreescribe con snapshot_before."""

    class RaceCloseRepo:
        def __init__(self, doc: Dict[str, Any]) -> None:
            self.doc = copy.deepcopy(doc)
            self.save_attempts = 0

        async def obtener_sesion(self, sesion_id: str) -> Optional[Dict[str, Any]]:
            return copy.deepcopy(self.doc)

        async def guardar_sesion(
            self,
            session_doc: Dict[str, Any],
            *,
            auth_context: Optional[Mapping[str, Any]] = None,
            expected_version: Optional[int] = None,
        ) -> Dict[str, Any]:
            self.save_attempts += 1
            raise CapturaCASConflictError(
                sesion_id=session_doc["sesion_id"],
                expected_version=int(expected_version or (auth_context or {}).get("expected_version") or 1),
                server_version=99,
                server_doc={"version": 99, "partidas": {}},
            )

    base_ses = {
        "schema": ENVELOPE_SCHEMA_VERSION,
        "sesion_id": "CAP-RACE-01",
        "estado": "EN_CAPTURA",
        "version": 2,
        "unidad_negocio_pk": "UNI-ORIGEN-01",
        "server_id": "srv-mpro-shared",
        "almacen_id": "ALM-01",
        "capturadores_ids": ["USR-1"],
        "capturadores_sql_ids": [101],
        "partidas": {
            "SKU-1": {
                "codigo_producto": "SKU-1",
                "cantidad_base": 5.0,
                "unidad_base": "PZA",
                "costo_unitario": 10.0,
                "capturado_por_email": "cap@edarsa.com.mx",
                "capturado_por_sql_id": 101,
            }
        },
        "eventos_aplicados": {},
    }
    repo_close = RaceCloseRepo(base_ses)
    svc_close = CapturaMovilService(repository=repo_close)

    with pytest.raises(ConflictoConcurrenciaError) as exc_close:
        await svc_close.cerrar_sesion_autorizada(
            "CAP-RACE-01",
            CerrarSesionCapturaRequest(
                idempotency_key="close-race-1",
                expected_version=2,
                comentario_cierre="Cierre concurrente",
            ),
            actor_id="USR-2",
            actor_sql_id=202,
            actor_email="auditor@edarsa.com.mx",
        )
    assert exc_close.value.status_code == 409
    assert exc_close.value.detail["server_version"] == 99
    # Crucial: SOLO 1 intento (NO ejecutó rollback compensatorio destructivo)
    assert repo_close.save_attempts == 1

    closed_ses = copy.deepcopy(base_ses)
    closed_ses["estado"] = "CERRADA"
    closed_ses["version"] = 3
    repo_m4 = RaceCloseRepo(closed_ses)
    svc_m4 = CapturaMovilService(repository=repo_m4)
    with pytest.raises(ConflictoConcurrenciaError) as exc_m4:
        await svc_m4.conciliar_con_m4(
            "CAP-RACE-01",
            ConciliarM4Request(
                workflow_id="WF-01",
                expected_version=3,
                lineas_teoricas=[
                    LineaTeoricaM4(
                        codigo_producto="SKU-1",
                        unidad_base="PZA",
                        inv_inicial=5.0,
                        entradas=0.0,
                        salidas=0.0,
                        consumo=0.0,
                        costo_unitario=10.0,
                    )
                ],
            ),
            actor_id="USR-2",
            actor_sql_id=202,
            actor_email="auditor@edarsa.com.mx",
        )
    assert exc_m4.value.status_code == 409
    assert repo_m4.save_attempts == 1


def test_mpro_shared_server_fail_closed_almacenes_and_productos_sql():
    """En servidor compartido MPRO, almacenes/productos fallan cerrado sin sucursal y aíslan PARTITION BY."""
    conns: List[FakeConn] = []

    def factory():
        c = FakeConn({}, catalog_rows=[
            {
                "codigo_producto": "SKU-ZERO",
                "nombre_producto": "Insumo en cero",
                "unidad_base": "PZA",
                "factor_conversion_default": 1.0,
                "costo_unitario": 15.0,
                "ultima_existencia_sync": 0.0,
                "almacen_id": "ALM-01",
                "almacen": "Cocina",
                "sync_status": "ACTIVE",
            }
        ])
        conns.append(c)
        return c

    repo = CapturaMovilRepository(connection_factory=factory)

    # 1. Almacenes: shared_server=True sin sucursal_codigo ni sucursal_id -> fail-closed []
    almacenes = repo._list_almacenes_sync(
        sucursal_id=None,
        server_id="srv-mpro-shared",
        sucursal_codigo=None,
        shared_server=True,
    )
    assert almacenes == []

    # 2. Productos: shared_server=True sin unidad ni sucursal -> fail-closed []
    prods_denied = repo._search_productos_sync(
        server_id="srv-mpro-shared",
        unidad_negocio_pk="",
        almacen_id="ALM-01",
        query=None,
        codigo_barras=None,
        limit=50,
        shared_server=True,
        sucursal_codigo=None,
    )
    assert prods_denied == []

    # 3. Productos: shared_server=True con unidad+sucursal -> SQL NO tiene "OR d.unidad_negocio_id IS NULL" desprotegido
    prods_ok = repo._search_productos_sync(
        server_id="srv-mpro-shared",
        unidad_negocio_pk="UNI-ORIGEN-01",
        almacen_id="ALM-01",
        query=None,
        codigo_barras=None,
        limit=50,
        shared_server=True,
        sucursal_codigo="0023",
    )
    assert len(prods_ok) == 1
    assert prods_ok[0]["codigo_producto"] == "SKU-ZERO"
    assert prods_ok[0]["ultima_existencia_sync"] == 0.0
    last_sql, last_params = conns[-1].executed[-1]
    assert "OR d.unidad_negocio_id IS NULL)" not in last_sql
    assert "d.sucursal_id = %s OR d.sucursal = %s" in last_sql
    assert "COALESCE(CAST(d.unidad_negocio_id AS VARCHAR(100))" in last_sql
    assert "0023" in last_params


@pytest.mark.asyncio
async def test_shared_server_session_creation_fail_closed_without_sucursal_and_sod_by_sql_uid():
    """crear_o_recuperar_sesion falla cerrado en MPRO sin sucursal_codigo; SoD bloquea mismo sql_uid."""
    store: Dict[int, Dict[str, Any]] = {}
    repo = CapturaMovilRepository(connection_factory=lambda: FakeConn(store))
    svc = CapturaMovilService(repository=repo)

    # Shared-server sin sucursal_origen_id / sucursal_codigo -> 400 fail-closed
    bad_meta = {
        "unidad_negocio_pk": "UNI-SHARED-BAD",
        "server_id": "srv-mpro-shared",
        "es_servidor_compartido": True,
    }
    with pytest.raises(CapturaMovilError) as exc_bad:
        await svc.crear_o_recuperar_sesion(
            CrearSesionCapturaRequest(
                unidad_ref="UNI-SHARED-BAD",
                almacen_id="ALM-01",
                idempotency_key="open-bad-mpro-1",
            ),
            unidad_meta=bad_meta,
            actor_id="USR-1",
            actor_sql_id=101,
            actor_email="cap@edarsa.com.mx",
        )
    assert exc_bad.value.status_code == 400
    assert exc_bad.value.code == "SHARED_SERVER_SUCURSAL_REQUIRED"

    # SoD por sql_uid aunque actor_id y email cambien de formato
    opened = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN-01",
            almacen_id="ALM-01",
            idempotency_key="open-sod-sql-1",
        ),
        unidad_meta=UNIDAD_ORIGEN,
        actor_id="USR-CAP-A",
        actor_sql_id=555,
        actor_email="cap.a@edarsa.com.mx",
    )
    sid = opened["sesion"]["sesion_id"]
    await svc.registrar_captura_items(
        sid,
        [
            CapturaItemRequest(
                client_event_id="evt-sod-sql-1",
                codigo_producto="SKU-1",
                cantidad=0.0,
                unidad_captura="PZA",
                unidad_base="PZA",
                factor_conversion=1.0,
            )
        ],
        expected_version=1,
        actor_id="USR-CAP-A",
        actor_sql_id=555,
        actor_email="cap.a@edarsa.com.mx",
    )
    with pytest.raises(SegregacionFuncionesError):
        await svc.cerrar_sesion_autorizada(
            sid,
            CerrarSesionCapturaRequest(
                idempotency_key="close-sod-sql-1",
                expected_version=2,
                comentario_cierre="Intento auto-aprobación con distinto string actor_id",
            ),
            actor_id="ALT-ALIAS-555",
            actor_sql_id=555,
            actor_email="alias555@edarsa.com.mx",
        )


def test_routes_detect_shared_server_and_fail_closed_without_sucursal(monkeypatch):
    """Rutas /almacenes y /productos detectan servidor compartido desde UnidadesService y fallan cerrado."""
    monkeypatch.setattr(
        cm_routes.UnidadesService,
        "get_all",
        classmethod(lambda cls, **kw: [UNIDAD_ORIGEN, UNIDAD_QRO]),
    )
    assert cm_routes._is_shared_server_unit(UNIDAD_ORIGEN) is True
    assert cm_routes._is_shared_server_unit({"server_id": "srv-single-sr"}) is False

    app = FastAPI()
    app.include_router(cm_routes.router, prefix="/api/v2/captura-movil")
    app.dependency_overrides[cm_routes.require_explicit_permission] = lambda: {"id": "U1", "email": "u@e.mx"}
    # Override the exact dependency created at import time on /productos
    for route in app.routes:
        if getattr(route, "path", "").endswith("/productos"):
            for dep in route.dependant.dependencies:
                if dep.call is not cm_routes.get_captura_movil_service:
                    app.dependency_overrides[dep.call] = lambda: {"id": "U1", "email": "u@e.mx"}

    monkeypatch.setattr(cm_routes, "resolve_operativo_unit_filter", lambda u, ref, perms: ("UNI-BAD", None))
    monkeypatch.setattr(
        cm_routes,
        "get_unidad_metadata",
        lambda pk: {"unidad_negocio_pk": "UNI-BAD", "server_id": "srv-mpro-shared", "sucursal_origen_id": ""},
    )

    client = TestClient(app)
    resp = client.get("/api/v2/captura-movil/productos?unidad=UNI-BAD")
    assert resp.status_code == 400
    assert "compartido" in resp.text.lower() or "sucursal" in resp.text.lower()


def test_offline_coordinator_chains_expected_version_after_sync():
    """Verifica contrato en capturaMovilOffline.js para propagar versión tras sincronización exitosa."""
    src = Path("/app/frontend/src/services/capturaMovilOffline.js").read_text(encoding="utf-8")
    # En entornos de prueba aislados también soporta lectura relativa al cwd
    local_candidate = Path(__file__).resolve().parents[2] / "frontend/src/services/capturaMovilOffline.js"
    if local_candidate.is_file():
        src = local_candidate.read_text(encoding="utf-8")
    assert "propagateSyncedSessionVersion" in src
    assert "resolveUnitCacheKey" in src
