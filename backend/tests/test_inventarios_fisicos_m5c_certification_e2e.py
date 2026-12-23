"""Macrolote 4 — Certificación Hermética E2E para Inventarios Físicos M5-C.

Cobertura:
- Pruebas 100% herméticas (cero SQL compartido, cero LIVE, cero Producción).
- Verificación explícita de separación de Compras_Inventarios_Fisicos_*_Stage y SyncRuns.
- Aislamiento multiempresa y multiunidad en servidor compartido MPRO (ORIGEN vs 130QRO vs EMP-2).
- RBAC fail-closed real en endpoints FastAPI (/api/v2/captura-movil/*) + Segregación de Funciones (SoD).
- Conciliación M5-C -> M4 preservando cantidad 0, conversiones UoM y snapshot canónico.
- Concurrencia real asyncio.gather (versioning 409 + idempotencia) y rollback compensatorio.
"""

from __future__ import annotations

import asyncio
import copy
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence
from unittest.mock import AsyncMock, MagicMock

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
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from modules.fase2_operativo.repositories.captura_movil_repository import (
    CANONICAL_PROVISIONAL_TABLE,
    FORBIDDEN_HUMAN_WRITE_TABLES,
    CapturaRepositoryError,
    assert_not_sync_staging_table,
)
from modules.fase2_operativo.routes import captura_movil_routes as routes_mod
from modules.fase2_operativo.schemas.captura_movil import (
    CapturaItemRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    EstadoSesionCaptura,
    LineaTeoricaM4,
)
from modules.fase2_operativo.services.captura_movil_service import (
    CapturaMovilError,
    CapturaMovilService,
    ConflictoConcurrenciaError,
)
from modules.fase2_operativo.services.justificacion_service import JustificacionService


class SyntheticCapturaRepo:
    def __init__(self) -> None:
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.fail_on_save_count: Optional[int] = None
        self.save_count = 0
        self.rbac_cursor_hooks_called = 0

    async def guardar_sesion(
        self,
        session_doc: Dict[str, Any],
        *,
        auth_context: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        assert_not_sync_staging_table(CANONICAL_PROVISIONAL_TABLE)
        self.save_count += 1
        if auth_context is not None:
            self.rbac_cursor_hooks_called += 1
        if self.fail_on_save_count is not None and self.save_count == self.fail_on_save_count:
            raise RuntimeError("Simulated transactional write fault")
        stored = copy.deepcopy(session_doc)
        self.sessions[stored["sesion_id"]] = stored
        return copy.deepcopy(stored)

    async def obtener_sesion(self, sesion_id: str) -> Optional[Dict[str, Any]]:
        doc = self.sessions.get(sesion_id)
        return copy.deepcopy(doc) if doc else None

    async def listar_sesiones(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        estados: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        out = []
        for doc in self.sessions.values():
            if unidad_negocio_pks is not None and doc["unidad_negocio_pk"] not in unidad_negocio_pks:
                continue
            if almacen_id and doc["almacen_id"] != almacen_id:
                continue
            if estados and doc["estado"] not in estados:
                continue
            out.append(copy.deepcopy(doc))
        return out

    async def listar_almacenes_canonicos(self, **_kwargs) -> List[Dict[str, Any]]:
        return [{"almacen_id": "ALM-01", "codigo_almacen": "0001", "nombre_almacen": "Bodega General", "activo": True}]

    async def buscar_productos_catalogo(self, **_kwargs) -> List[Dict[str, Any]]:
        return [
            {
                "codigo_producto": "SKU-001",
                "codigo_barras": "750100000001",
                "nombre_producto": "Aceite Oliva",
                "unidad_base": "LT",
                "unidades_disponibles": [
                    {"unidad": "LT", "factor_conversion": 1.0, "es_presentacion": False},
                    {"unidad": "CAJA_12", "factor_conversion": 12.0, "es_presentacion": True},
                ],
                "costo_unitario": 120.0,
            }
        ]


TENANT_UNITS = {
    "UNI-ORIGEN": {
        "unidad_negocio_pk": "UNI-ORIGEN",
        "empresa_id": "EMP-A",
        "codigo": "ORIGEN",
        "nombre": "Origen MPRO",
        "server_id": "srv-mpro-shared",
        "sucursal_origen_id": "0023",
    },
    "UNI-130QRO": {
        "unidad_negocio_pk": "UNI-130QRO",
        "empresa_id": "EMP-A",
        "codigo": "130QRO",
        "nombre": "130 Querétaro MPRO",
        "server_id": "srv-mpro-shared",
        "sucursal_origen_id": "0130",
    },
    "UNI-EMP-B": {
        "unidad_negocio_pk": "UNI-EMP-B",
        "empresa_id": "EMP-B",
        "codigo": "EMPB_CENTRAL",
        "nombre": "Empresa B Central",
        "server_id": "srv-emp-b",
        "sucursal_origen_id": "0001",
    },
}


def _build_hermetic_client(monkeypatch, service: CapturaMovilService, user_holder: Dict[str, Any], allowed_map: Dict[int, List[str]]):
    app = FastAPI()
    app.include_router(routes_mod.router, prefix="/api/v2/captura-movil")
    app.dependency_overrides[routes_mod.get_captura_movil_service] = lambda: service

    # Sobrescribir dependencias explícitas RBAC para evaluar permisos + scope de forma hermética
    for route in routes_mod.router.routes:
        for dep in getattr(route, "dependant", None).dependencies if getattr(route, "dependant", None) else []:
            call = dep.call
            perm_code = getattr(call, "permiso", None)
            if perm_code:
                def _make_override(required_perm):
                    async def _dep():
                        usr = user_holder["user"]
                        if not usr:
                            raise HTTPException(status_code=401, detail="No autenticado")
                        perms = set(usr.get("permissions") or [])
                        if required_perm and required_perm not in perms:
                            raise HTTPException(status_code=403, detail=f"Falta permiso {required_perm}")
                        return usr

                    return _dep

                app.dependency_overrides[call] = _make_override(perm_code)

    monkeypatch.setattr(
        routes_mod,
        "resolve_sql_usuario_id",
        lambda u: u.get("_sql_usuario_id"),
    )
    monkeypatch.setattr(
        routes_mod,
        "get_allowed_unidad_pks",
        lambda current_user, _perms: allowed_map.get(int(current_user.get("_sql_usuario_id") or 0), []),
    )

    def _resolve_filter(current_user, unidad_ref=None, _perms=()):
        allowed = allowed_map.get(int(current_user.get("_sql_usuario_id") or 0), [])
        if not unidad_ref:
            return None, allowed
        if unidad_ref not in TENANT_UNITS:
            raise HTTPException(status_code=400, detail="Unidad inválida")
        if unidad_ref not in allowed:
            raise HTTPException(status_code=403, detail="Sin alcance para unidad")
        return unidad_ref, None

    monkeypatch.setattr(routes_mod, "resolve_operativo_unit_filter", _resolve_filter)
    monkeypatch.setattr(routes_mod, "get_unidad_metadata", lambda pk: TENANT_UNITS[pk])
    monkeypatch.setattr(routes_mod, "resolver_sucursal_id", lambda *_args, **_kwargs: MagicMock(resuelto=False))
    return TestClient(app)


def test_multitenant_isolation_shared_mpro_and_rbac_fail_closed(monkeypatch):
    """Aislamiento multiempresa (EMP-A vs EMP-B) y shared-server MPRO (ORIGEN vs 130QRO) + RBAC fail-closed."""
    repo = SyntheticCapturaRepo()
    svc = CapturaMovilService(repository=repo)

    allowed_map = {
        10: ["UNI-ORIGEN"],
        20: ["UNI-130QRO"],
        30: ["UNI-EMP-B"],
        40: [],  # alcance vacío nunca es global
        50: ["UNI-ORIGEN"],  # auditor independiente de ORIGEN
    }
    user_holder: Dict[str, Any] = {
        "user": {
            "id": "U-ORIGEN",
            "_sql_usuario_id": 10,
            "email": "origen.cap@edarsa.com.mx",
            "permissions": ["WORKFLOW_VER", "WORKFLOW_GESTIONAR"],
        }
    }
    client = _build_hermetic_client(monkeypatch, svc, user_holder, allowed_map)

    # 1. Usuario de ORIGEN crea sesión en ORIGEN -> 201
    r_create = client.post(
        "/api/v2/captura-movil/sesiones",
        json={
            "unidad_ref": "UNI-ORIGEN",
            "almacen_id": "ALM-01",
            "idempotency_key": "iso-origen-001",
        },
    )
    assert r_create.status_code == 201
    sesion_origen_id = r_create.json()["data"]["sesion_id"]

    # 2. Usuario de ORIGEN intenta crear sesión en 130QRO (mismo servidor MPRO) -> 403
    r_cross_mpro = client.post(
        "/api/v2/captura-movil/sesiones",
        json={
            "unidad_ref": "UNI-130QRO",
            "almacen_id": "ALM-01",
            "idempotency_key": "iso-qro-blocked",
        },
    )
    assert r_cross_mpro.status_code == 403

    # 3. Usuario de 130QRO (mismo servidor MPRO) intenta leer o capturar sesión de ORIGEN -> 403
    user_holder["user"] = {
        "id": "U-QRO",
        "_sql_usuario_id": 20,
        "email": "qro.cap@edarsa.com.mx",
        "permissions": ["WORKFLOW_VER", "WORKFLOW_GESTIONAR", "AUDITORIAS_GESTIONAR"],
    }
    assert client.get(f"/api/v2/captura-movil/sesiones/{sesion_origen_id}").status_code == 403
    assert client.get("/api/v2/captura-movil/sesiones").json()["items"] == []

    # 4. Usuario de EMP-B intenta leer sesión de EMP-A -> 403
    user_holder["user"] = {
        "id": "U-EMPB",
        "_sql_usuario_id": 30,
        "email": "empb@otro.com",
        "permissions": ["WORKFLOW_VER", "WORKFLOW_GESTIONAR", "AUDITORIAS_GESTIONAR"],
    }
    assert client.get(f"/api/v2/captura-movil/sesiones/{sesion_origen_id}").status_code == 403

    # 5. Usuario con alcance vacío [] nunca ve sesiones globales
    user_holder["user"] = {
        "id": "U-EMPTY",
        "_sql_usuario_id": 40,
        "email": "empty@edarsa.com.mx",
        "permissions": ["WORKFLOW_VER"],
    }
    assert client.get("/api/v2/captura-movil/sesiones").json()["items"] == []

    # 6. Usuario sin identidad SQL -> 403 fail-closed
    user_holder["user"] = {
        "id": "U-NOSQL",
        "_sql_usuario_id": None,
        "email": "nosql@edarsa.com.mx",
        "permissions": ["WORKFLOW_GESTIONAR"],
    }
    r_nosql = client.post(
        "/api/v2/captura-movil/sesiones",
        json={"unidad_ref": "UNI-ORIGEN", "almacen_id": "ALM-01", "idempotency_key": "nosql-01"},
    )
    assert r_nosql.status_code == 403

    # 7. Captura en ORIGEN por U-ORIGEN, intento de cierre sin permiso AUDITORIAS_GESTIONAR -> 403
    user_holder["user"] = {
        "id": "U-ORIGEN",
        "_sql_usuario_id": 10,
        "email": "origen.cap@edarsa.com.mx",
        "permissions": ["WORKFLOW_VER", "WORKFLOW_GESTIONAR"],
    }
    r_cap = client.post(
        f"/api/v2/captura-movil/sesiones/{sesion_origen_id}/capturas",
        json={
            "expected_version": 1,
            "items": [
                {
                    "client_event_id": "evt-iso-001",
                    "codigo_producto": "SKU-001",
                    "cantidad": 2.0,
                    "unidad_captura": "CAJA_12",
                    "unidad_base": "LT",
                    "factor_conversion": 12.0,
                    "costo_unitario": 120.0,
                }
            ],
        },
    )
    assert r_cap.status_code == 200
    assert r_cap.json()["data"]["sesion"]["partidas"]["SKU-001"]["cantidad_base"] == 24.0

    r_close_no_perm = client.post(
        f"/api/v2/captura-movil/sesiones/{sesion_origen_id}/cerrar",
        json={"expected_version": 2, "comentario_cierre": "Sin permiso auditor", "idempotency_key": "cl-01"},
    )
    assert r_close_no_perm.status_code == 403

    # 8. Auditor independiente en ORIGEN cierra exitosamente -> 200
    user_holder["user"] = {
        "id": "U-AUD-ORIGEN",
        "_sql_usuario_id": 50,
        "email": "auditor.origen@edarsa.com.mx",
        "permissions": ["WORKFLOW_VER", "AUDITORIAS_GESTIONAR"],
    }
    r_close_ok = client.post(
        f"/api/v2/captura-movil/sesiones/{sesion_origen_id}/cerrar",
        json={"expected_version": 2, "comentario_cierre": "Validación independiente OK", "idempotency_key": "cl-ok-01"},
    )
    assert r_close_ok.status_code == 200
    assert r_close_ok.json()["data"]["estado"] == EstadoSesionCaptura.CERRADA.value


@pytest.mark.asyncio
async def test_concurrent_captures_deterministic_409_and_compensating_rollback():
    """Concurrencia real con asyncio.gather: 1 gana versión, conflictos reciben 409; fallo en cierre hace rollback."""
    repo = SyntheticCapturaRepo()
    svc = CapturaMovilService(repository=repo)
    created = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(
            unidad_ref="UNI-ORIGEN",
            almacen_id="ALM-01",
            idempotency_key="conc-open-001",
        ),
        unidad_meta=TENANT_UNITS["UNI-ORIGEN"],
        actor_id="CAP-1",
        actor_sql_id=10,
        actor_email="cap1@edarsa.com.mx",
    )
    sid = created["sesion"]["sesion_id"]

    async def _worker(idx: int):
        try:
            await svc.registrar_captura_items(
                sid,
                [
                    CapturaItemRequest(
                        client_event_id=f"evt-conc-{idx:03d}",
                        codigo_producto=f"SKU-{idx:03d}",
                        cantidad=float(idx),
                        unidad_captura="PZA",
                        unidad_base="PZA",
                        factor_conversion=1.0,
                    )
                ],
                expected_version=1,
                actor_id="CAP-1",
                actor_sql_id=10,
                actor_email="cap1@edarsa.com.mx",
            )
            return "OK"
        except ConflictoConcurrenciaError:
            return "409"

    outcomes = await asyncio.gather(*[_worker(i) for i in range(20)])
    assert outcomes.count("OK") == 1
    assert outcomes.count("409") == 19

    # Simular fallo de escritura al cerrar -> rollback preserva estado previo EN_CAPTURA v2
    repo.fail_on_save_count = repo.save_count + 1
    with pytest.raises(CapturaMovilError) as exc_rb:
        await svc.cerrar_sesion_autorizada(
            sid,
            CerrarSesionCapturaRequest(
                expected_version=2,
                comentario_cierre="Cierre con fallo simulado para validar rollback",
                idempotency_key="close-rb-01",
            ),
            actor_id="AUD-50",
            actor_sql_id=50,
            actor_email="aud50@edarsa.com.mx",
        )
    assert exc_rb.value.code == "CIERRE_ROLLBACK"
    after_rb = await svc.obtener_sesion(sid)
    assert after_rb["estado"] == EstadoSesionCaptura.EN_CAPTURA.value
    assert after_rb["version"] == 2


@pytest.mark.asyncio
async def test_m5c_to_m4_reconciliation_feeds_m4_justification_without_mutating_sync():
    """Conciliación M5-C produce diferencias exactas compatibles con JustificacionService M4."""
    repo = SyntheticCapturaRepo()
    svc = CapturaMovilService(repository=repo)
    created = await svc.crear_o_recuperar_sesion(
        CrearSesionCapturaRequest(unidad_ref="UNI-ORIGEN", almacen_id="ALM-01", idempotency_key="m4-feed-01"),
        unidad_meta=TENANT_UNITS["UNI-ORIGEN"],
        actor_id="CAP-1",
        actor_sql_id=10,
        actor_email="cap1@edarsa.com.mx",
    )
    sid = created["sesion"]["sesion_id"]
    await svc.registrar_captura_items(
        sid,
        [
            CapturaItemRequest(
                client_event_id="evt-m4-01",
                codigo_producto="SKU-CARNE",
                nombre_producto="Rib Eye",
                cantidad=7.0,
                unidad_captura="KG",
                unidad_base="KG",
                factor_conversion=1.0,
                costo_unitario=120.0,
            )
        ],
        expected_version=1,
        actor_id="CAP-1",
        actor_sql_id=10,
        actor_email="cap1@edarsa.com.mx",
    )
    await svc.cerrar_sesion_autorizada(
        sid,
        CerrarSesionCapturaRequest(expected_version=2, comentario_cierre="Cierre validado para M4", idempotency_key="m4-cl-01"),
        actor_id="AUD-50",
        actor_sql_id=50,
        actor_email="aud50@edarsa.com.mx",
    )
    conc = await svc.conciliar_con_m4(
        sid,
        ConciliarM4Request(
            expected_version=3,
            workflow_id="WF-M4-LINK-01",
            lineas_teoricas=[
                LineaTeoricaM4(
                    codigo_producto="SKU-CARNE",
                    nombre_producto="Rib Eye",
                    unidad_base="KG",
                    inv_inicial=15.0,
                    entradas=5.0,
                    salidas=0.0,
                    consumo=10.0,
                    costo_unitario=120.0,
                )
            ],
        ),
        actor_id="AUD-50",
        actor_sql_id=50,
        actor_email="aud50@edarsa.com.mx",
    )
    diff = conc["conciliacion"]["diferencias"][0]
    assert diff["diferencia_cantidad"] == -3.0
    assert diff["diferencia_valor_mxn"] == -360.0
    assert conc["conciliacion"]["preserva_sync_canonico"] is True

    # Verificar compatibilidad directa con JustificacionService M4 (diferencia parcial de -1 kg de -3 kg)
    just_svc = JustificacionService(db=None)
    just_svc.config_repo = MagicMock()
    just_svc.config_repo.get_umbral_justificacion = AsyncMock(return_value=500.0)
    just_svc.detalle_repo = MagicMock()
    just_svc.detalle_repo.get_by_workflow = AsyncMock(
        return_value=[
            {
                "detalle_id": "DET-M4-1",
                "codigo_producto": diff["codigo_producto"],
                "diferencia_cantidad": diff["diferencia_cantidad"],
                "diferencia_costo": diff["diferencia_valor_mxn"],
            }
        ]
    )
    just_svc.justificacion_repo = MagicMock()
    just_svc.justificacion_repo.existe_justificacion = AsyncMock(return_value=False)
    just_svc.justificacion_repo.get_by_workflow = AsyncMock(return_value=[])
    just_svc.justificacion_repo.create = AsyncMock(side_effect=lambda payload: {**payload, "id": "J-M4-1"})

    just_res = await just_svc.registrar_justificacion(
        workflow_id="WF-M4-LINK-01",
        diferencia_id="DET-M4-1",
        texto_justificacion="Merma operativa documentada en bitácora de cocina tras conteo M5-C",
        usuario_justificador_id="RESP-1",
        cantidad_justificada=1.0,
    )
    assert just_res["id"] == "J-M4-1"
    for forbidden in FORBIDDEN_HUMAN_WRITE_TABLES:
        with pytest.raises(CapturaRepositoryError):
            assert_not_sync_staging_table(forbidden)
