"""
EDARSAHUB BOS — SEC_RBAC M4 (Menú Universal de Servidores)
==========================================================
Suite hermética de pruebas positivas y negativas de seguridad RBAC,
alcance empresa/sucursal, homologación de identificadores históricos,
protección de ejecución y conciliación backend/frontend.

GARANTÍA DE AISLAMIENTO:
- 100% hermética: CERO conexiones SQL reales, CERO siembra en SQL compartido,
  CERO red saliente, CERO cambios en Producción.
- Usuarios y conexiones 100% sintéticos.
- Handoff canónico reutilizado: HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any, Dict, List, Set
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute

from core.rbac.middleware import RBACExplicitDependency
from core.rbac_sql.service import RBACSQLService
from core.security import get_current_user as security_get_current_user
from modules.api_connections import routes as api_routes
from modules.api_connections import universal_test_routes
from modules.integrations_center import routes as ic_routes
from modules.integrations_center import service as ic_service

ROOT = Path(__file__).resolve().parents[2]
API_ROUTES_PY = ROOT / "backend" / "modules" / "api_connections" / "routes.py"
UQT_ROUTES_PY = ROOT / "backend" / "modules" / "api_connections" / "universal_test_routes.py"
IC_ROUTES_PY = ROOT / "backend" / "modules" / "integrations_center" / "routes.py"

SRV_EMP10_UUID = "11111111-1111-4111-8111-111111111110"
SRV_EMP10_LEGACY = "legacy-mongo-emp10-001"
SRV_EMP20_UUID = "22222222-2222-4222-8222-222222222220"
SRV_EMP20_LEGACY = "legacy-mongo-emp20-002"
SRV_UNASSIGNED_UUID = "33333333-3333-4333-8333-333333333330"
CORE_UUID = "99999999-9999-4999-8999-999999999999"


# ============================================================================
# PERFILES SINTÉTICOS DE PRUEBA (MACROLOTE D)
# ============================================================================

SYNTHETIC_USERS: Dict[str, Dict[str, Any]] = {
    "superadmin@synthetic.invalid": {
        "usuario_id": 1001,
        "role": "SUPERADMIN",
        "is_superadmin": True,
        "permissions": {
            "SERVIDORES_VER",
            "SERVIDORES_CREAR",
            "SERVIDORES_EDITAR",
            "SERVIDORES_ELIMINAR",
            "SERVIDORES_EJECUTAR",
        },
        "empresas": {10, 20},
        "servers": {SRV_EMP10_UUID, SRV_EMP20_UUID, SRV_UNASSIGNED_UUID},
        "sucursales": {},
    },
    "admin-emp10@synthetic.invalid": {
        "usuario_id": 1002,
        "role": "ADMIN",
        "is_superadmin": False,
        "permissions": {
            "SERVIDORES_VER",
            "SERVIDORES_CREAR",
            "SERVIDORES_EDITAR",
            "SERVIDORES_ELIMINAR",
            "SERVIDORES_EJECUTAR",
        },
        "empresas": {10},
        "servers": {SRV_EMP10_UUID},
        "sucursales": {SRV_EMP10_UUID: ["0021"]},
    },
    "operador-suc0021@synthetic.invalid": {
        "usuario_id": 1003,
        "role": "OPERADOR",
        "is_superadmin": False,
        "permissions": {"SERVIDORES_VER", "SERVIDORES_EJECUTAR"},
        "empresas": {10},
        "servers": {SRV_EMP10_UUID},
        "sucursales": {SRV_EMP10_UUID: ["0021"]},
    },
    "lector-emp10@synthetic.invalid": {
        "usuario_id": 1004,
        "role": "VISOR",
        "is_superadmin": False,
        "permissions": {"SERVIDORES_VER"},
        "empresas": {10},
        "servers": {SRV_EMP10_UUID},
        "sucursales": {},
    },
    "sin-permisos@synthetic.invalid": {
        "usuario_id": 1005,
        "role": "SIN_ROL",
        "is_superadmin": False,
        "permissions": set(),
        "empresas": set(),
        "servers": set(),
        "sucursales": {},
    },
}

SYNTHETIC_API_CONNECTIONS: Dict[str, Dict[str, Any]] = {
    SRV_EMP10_UUID: {
        "id": SRV_EMP10_UUID,
        "mongodb_id": SRV_EMP10_LEGACY,
        "nombre": "API_EMP10_SUC0021",
        "name": "API_EMP10_SUC0021",
        "system_type": "MPRO",
        "tipo_conexion": "API_LOCAL",
        "api_url": "https://emp10.synthetic.invalid/query",
        "activo": True,
        "EmpresaID": 10,
        "visible_en_operaciones": True,
    },
    SRV_EMP20_UUID: {
        "id": SRV_EMP20_UUID,
        "mongodb_id": SRV_EMP20_LEGACY,
        "nombre": "API_EMP20_SUC0023",
        "name": "API_EMP20_SUC0023",
        "system_type": "MPRO",
        "tipo_conexion": "API_LOCAL",
        "api_url": "https://emp20.synthetic.invalid/query",
        "activo": True,
        "EmpresaID": 20,
        "visible_en_operaciones": True,
    },
    SRV_UNASSIGNED_UUID: {
        "id": SRV_UNASSIGNED_UUID,
        "mongodb_id": SRV_UNASSIGNED_UUID,
        "nombre": "API_SIN_EMPRESA",
        "name": "API_SIN_EMPRESA",
        "system_type": "MPRO",
        "tipo_conexion": "API_LOCAL",
        "api_url": "https://unassigned.synthetic.invalid/query",
        "activo": True,
        "EmpresaID": None,
        "visible_en_operaciones": False,
    },
}


def _find_synthetic_connection(raw_id: str) -> Dict[str, Any] | None:
    needle = str(raw_id or "").strip().lower()
    for conn in SYNTHETIC_API_CONNECTIONS.values():
        if conn["id"].lower() == needle or str(conn.get("mongodb_id") or "").lower() == needle:
            return dict(conn)
    return None


def _user_by_id(uid: int) -> Dict[str, Any] | None:
    for email, data in SYNTHETIC_USERS.items():
        if data["usuario_id"] == uid:
            return {"email": email, **data}
    return None


def _build_synthetic_rbac_app(monkeypatch, active_email: str) -> FastAPI:
    """Construye una app FastAPI hermética con los routers reales y RBAC sintético."""
    profile = SYNTHETIC_USERS[active_email]
    user_payload = {
        "email": active_email,
        "role": profile["role"],
        "usuario_id": profile["usuario_id"],
        "allowed_servers": list(profile["servers"]),
        "empresas_ids": list(profile["empresas"]),
        "sucursales_por_server": profile["sucursales"],
    }

    monkeypatch.setattr(api_routes, "_verify_token", lambda _tok: dict(user_payload))
    monkeypatch.setattr(universal_test_routes, "_verify_token", lambda _tok: dict(user_payload))
    monkeypatch.setattr(
        api_routes,
        "_resolve_verified_usuario_id",
        lambda u: SYNTHETIC_USERS.get(str((u or {}).get("email") or ""), {}).get("usuario_id"),
    )
    monkeypatch.setattr(
        universal_test_routes,
        "resolve_sql_usuario_id",
        lambda u: SYNTHETIC_USERS.get(str((u or {}).get("email") or ""), {}).get("usuario_id"),
    )
    monkeypatch.setattr(
        universal_test_routes,
        "get_api_connection_raw_for_auth",
        _find_synthetic_connection,
    )
    monkeypatch.setattr(
        universal_test_routes,
        "can_access_permission_sql",
        lambda uid, perm: (
            (_user_by_id(uid) or {}).get("is_superadmin", False)
            or perm in (_user_by_id(uid) or {}).get("permissions", set())
        ),
    )
    monkeypatch.setattr(
        universal_test_routes,
        "can_access_empresa_sql",
        lambda uid, eid: (
            (_user_by_id(uid) or {}).get("is_superadmin", False)
            or int(eid) in (_user_by_id(uid) or {}).get("empresas", set())
        ),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "_has_superadmin_role",
        staticmethod(lambda uid: bool((_user_by_id(uid) or {}).get("is_superadmin", False))),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "can_access_empresa",
        staticmethod(
            lambda uid, eid: (
                (_user_by_id(uid) or {}).get("is_superadmin", False)
                or int(eid) in (_user_by_id(uid) or {}).get("empresas", set())
            )
        ),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "can_access_servidor",
        staticmethod(
            lambda uid, sid: str(sid).lower()
            in {s.lower() for s in (_user_by_id(uid) or {}).get("servers", set())}
        ),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "get_empresas",
        staticmethod(
            lambda uid: [{"EmpresaID": e} for e in (_user_by_id(uid) or {}).get("empresas", set())]
        ),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "get_servidores",
        staticmethod(
            lambda uid: [{"ServidorID": s} for s in (_user_by_id(uid) or {}).get("servers", set())]
        ),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "get_sucursales",
        staticmethod(
            lambda uid: [
                {"ServidorID": sid, "SucursalCodigo": suc}
                for sid, sucs in (_user_by_id(uid) or {}).get("sucursales", {}).items()
                for suc in sucs
            ]
        ),
    )

    app = FastAPI()
    app.include_router(api_routes.router)
    app.include_router(universal_test_routes.router)
    app.include_router(ic_routes.router)

    app.dependency_overrides[security_get_current_user] = lambda: dict(user_payload)

    # Sobrescribir cada RBACExplicitDependency contra la matriz sintética (sin SQL real)
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for dep in route.dependant.dependencies:
            if isinstance(dep.call, RBACExplicitDependency):
                required_perm = dep.call.permiso

                def _make_guard(perm: str):
                    async def _guard():
                        if profile["is_superadmin"] or perm in profile["permissions"]:
                            return dict(user_payload)
                        raise HTTPException(
                            status_code=403,
                            detail={
                                "error": "PERMISO_DENEGADO",
                                "permiso_requerido": perm,
                            },
                        )

                    return _guard

                app.dependency_overrides[dep.call] = _make_guard(required_perm)

    return app


# ============================================================================
# 1. CONTRATOS ESTÁTICOS DE PERMISOS (ZERO RBAC_ADMIN + ZERO RUTAS SIN GUARD)
# ============================================================================

def test_no_rbac_admin_remains_in_api_connections_routes():
    text = API_ROUTES_PY.read_text(encoding="utf-8")
    assert 'require_explicit_permission("RBAC_ADMIN")' not in text


def test_all_api_connections_and_integrations_center_routes_have_explicit_rbac():
    app = FastAPI()
    app.include_router(api_routes.router)
    app.include_router(universal_test_routes.router)
    app.include_router(ic_routes.router)

    expected_matrix = {
        # Lecturas integrations_center
        ("GET", "/integrations-center/overview"): "SERVIDORES_VER",
        ("GET", "/integrations-center/connections"): "SERVIDORES_VER",
        ("GET", "/integrations-center/connections/{connection_id}"): "SERVIDORES_VER",
        ("GET", "/integrations-center/catalogs"): "SERVIDORES_VER",
        # Lecturas api_connections
        ("GET", "/api-connections"): "SERVIDORES_VER",
        ("GET", "/api-connections/check-duplicate"): "SERVIDORES_VER",
        ("GET", "/api-connections/{api_id}"): "SERVIDORES_VER",
        ("GET", "/api-connections/{api_id}/assignments"): "SERVIDORES_VER",
        ("GET", "/api-connections/{api_id}/replication-policy"): "SERVIDORES_VER",
        ("POST", "/api-connections/sync-cache"): "SERVIDORES_VER",
        # Mutaciones api_connections
        ("POST", "/api-connections"): "SERVIDORES_CREAR",
        ("PUT", "/api-connections/{api_id}"): "SERVIDORES_EDITAR",
        ("POST", "/api-connections/{api_id}/assignments"): "SERVIDORES_EDITAR",
        ("DELETE", "/api-connections/{api_id}/assignments/{empresa_id}/{rol_conexion}"): "SERVIDORES_EDITAR",
        ("PUT", "/api-connections/{api_id}/replication-policy"): "SERVIDORES_EDITAR",
        ("DELETE", "/api-connections/{api_id}"): "SERVIDORES_ELIMINAR",
        # Ejecución / pruebas api_connections y universal_test_routes
        ("POST", "/api-connections/test"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{api_id}/test"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{api_id}/test-query"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/test-query-draft"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{connection_id}/universal-query-test"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{connection_id}/test-connection"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{connection_id}/test-connectivity"): "SERVIDORES_EJECUTAR",
    }

    for (method, path), expected_perm in expected_matrix.items():
        route = next(
            r
            for r in app.routes
            if isinstance(r, APIRoute) and r.path == path and method in r.methods
        )
        guards = [
            dep.call
            for dep in route.dependant.dependencies
            if isinstance(dep.call, RBACExplicitDependency)
        ]
        assert len(guards) == 1, f"Se esperaba exactamente 1 RBACExplicitDependency en {method} {path}"
        assert guards[0].permiso == expected_perm, f"{method} {path} tiene {guards[0].permiso}, esperado {expected_perm}"


def test_universal_test_routes_sql_supports_canonical_and_legacy_ids():
    src = UQT_ROUTES_PY.read_text(encoding="utf-8")
    assert "WHERE (CAST(id AS VARCHAR(50)) = %s OR mongodb_id = %s)" in src
    assert 'require_explicit_permission("SERVIDORES_EJECUTAR")' in src


# ============================================================================
# 2. MATRIZ DE ROLES: SUPERADMIN, ADMIN, OPERADOR, SOLO LECTURA, SIN PERMISOS
# ============================================================================

@pytest.mark.asyncio
async def test_superadmin_retains_maximum_authority_across_empresas(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "superadmin@synthetic.invalid")
    monkeypatch.setattr(
        api_routes,
        "list_api_connections",
        AsyncMock(return_value=list(SYNTHETIC_API_CONNECTIONS.values())),
    )
    monkeypatch.setattr(
        api_routes,
        "get_api_connection",
        AsyncMock(side_effect=lambda cid: _find_synthetic_connection(cid)),
    )
    monkeypatch.setattr(
        api_routes,
        "test_api_connection_health",
        AsyncMock(return_value={"success": True, "status": "CONNECTED"}),
    )

    headers = {"Authorization": "Bearer synth-sa"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_list = await client.get("/api-connections", headers=headers)
        assert r_list.status_code == 200
        assert {item["id"] for item in r_list.json()["data"]} == {
            SRV_EMP10_UUID,
            SRV_EMP20_UUID,
            SRV_UNASSIGNED_UUID,
        }

        r_emp20 = await client.get(f"/api-connections/{SRV_EMP20_UUID}", headers=headers)
        assert r_emp20.status_code == 200

        r_unassigned = await client.get(f"/api-connections/{SRV_UNASSIGNED_UUID}", headers=headers)
        assert r_unassigned.status_code == 200

        r_test = await client.post(f"/api-connections/{SRV_EMP20_UUID}/test", headers=headers)
        assert r_test.status_code == 200


@pytest.mark.asyncio
async def test_administrador_works_without_rbac_admin_and_is_isolated_by_empresa(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "admin-emp10@synthetic.invalid")
    monkeypatch.setattr(
        api_routes,
        "list_api_connections",
        AsyncMock(return_value=list(SYNTHETIC_API_CONNECTIONS.values())),
    )
    monkeypatch.setattr(
        api_routes,
        "get_api_connection",
        AsyncMock(side_effect=lambda cid: _find_synthetic_connection(cid)),
    )
    update_writer = AsyncMock(return_value={"id": SRV_EMP10_UUID, "name": "UPDATED"})
    delete_writer = AsyncMock(return_value=True)
    health_tester = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(api_routes, "update_api_connection", update_writer)
    monkeypatch.setattr(api_routes, "delete_api_connection", delete_writer)
    monkeypatch.setattr(api_routes, "test_api_connection_health", health_tester)

    headers = {"Authorization": "Bearer synth-admin"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Solo ve Empresa 10 (ni Empresa 20 ni sin asignar)
        r_list = await client.get("/api-connections", headers=headers)
        assert r_list.status_code == 200
        assert [item["id"] for item in r_list.json()["data"]] == [SRV_EMP10_UUID]

        # Puede editar, eliminar y probar en Empresa 10 (ya no bloqueado por RBAC_ADMIN)
        r_upd_ok = await client.put(f"/api-connections/{SRV_EMP10_UUID}", json={"name": "UPDATED"}, headers=headers)
        assert r_upd_ok.status_code == 200
        assert update_writer.await_count == 1

        r_test_ok = await client.post(f"/api-connections/{SRV_EMP10_UUID}/test", headers=headers)
        assert r_test_ok.status_code == 200
        assert health_tester.await_count == 1

        # ACCESO ENTRE EMPRESAS: Empresa 20 -> 403 fail-closed ANTES de writers/testers
        r_get_20 = await client.get(f"/api-connections/{SRV_EMP20_UUID}", headers=headers)
        assert r_get_20.status_code == 403

        r_upd_20 = await client.put(f"/api-connections/{SRV_EMP20_UUID}", json={"name": "HACK"}, headers=headers)
        assert r_upd_20.status_code == 403
        assert update_writer.await_count == 1

        r_del_20 = await client.delete(f"/api-connections/{SRV_EMP20_UUID}", headers=headers)
        assert r_del_20.status_code == 403
        assert delete_writer.await_count == 0

        r_test_20 = await client.post(f"/api-connections/{SRV_EMP20_UUID}/test", headers=headers)
        assert r_test_20.status_code == 403
        assert health_tester.await_count == 1

        # Asignación operativa a empresa ajena (20) -> 403
        r_assign_20 = await client.post(
            f"/api-connections/{SRV_EMP10_UUID}/assignments",
            json={"empresa_id": 20, "rol_conexion": "VENTAS_DIA_API_LOCAL"},
            headers=headers,
        )
        assert r_assign_20.status_code == 403


@pytest.mark.asyncio
async def test_operador_can_read_and_execute_in_scope_but_cannot_mutate_or_cross_tenant(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "operador-suc0021@synthetic.invalid")
    create_writer = AsyncMock()
    update_writer = AsyncMock()
    delete_writer = AsyncMock()
    health_tester = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(api_routes, "create_api_connection", create_writer)
    monkeypatch.setattr(api_routes, "update_api_connection", update_writer)
    monkeypatch.setattr(api_routes, "delete_api_connection", delete_writer)
    monkeypatch.setattr(api_routes, "test_api_connection_health", health_tester)
    monkeypatch.setattr(
        api_routes,
        "list_api_connections",
        AsyncMock(return_value=list(SYNTHETIC_API_CONNECTIONS.values())),
    )

    headers = {"Authorization": "Bearer synth-op"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Puede listar y probar dentro de Empresa 10
        assert (await client.get("/api-connections", headers=headers)).status_code == 200
        assert (await client.post(f"/api-connections/{SRV_EMP10_UUID}/test", headers=headers)).status_code == 200

        # Denegado crear, editar, eliminar
        assert (
            await client.post(
                "/api-connections",
                json={"name": "NEW", "url": "https://x.invalid/q"},
                headers=headers,
            )
        ).status_code == 403
        assert (
            await client.put(f"/api-connections/{SRV_EMP10_UUID}", json={"name": "EDIT"}, headers=headers)
        ).status_code == 403
        assert (await client.delete(f"/api-connections/{SRV_EMP10_UUID}", headers=headers)).status_code == 403

        # Denegado ejecutar sobre Empresa 20 (cross-tenant)
        assert (await client.post(f"/api-connections/{SRV_EMP20_UUID}/test", headers=headers)).status_code == 403

    create_writer.assert_not_awaited()
    update_writer.assert_not_awaited()
    delete_writer.assert_not_awaited()
    assert health_tester.await_count == 1


@pytest.mark.asyncio
async def test_readonly_user_can_view_scoped_but_denied_all_mutations_and_executions(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "lector-emp10@synthetic.invalid")
    monkeypatch.setattr(ic_service, "get_overview", AsyncMock(return_value={"connections": {"total": 1}}))
    monkeypatch.setattr(ic_service, "list_connections", AsyncMock(return_value=[]))
    monkeypatch.setattr(ic_service, "get_catalogs", lambda: {"systems": []})
    monkeypatch.setattr(
        api_routes,
        "list_api_connections",
        AsyncMock(return_value=list(SYNTHETIC_API_CONNECTIONS.values())),
    )

    secret_called = False

    def fail_secret(*_a, **_kw):
        nonlocal secret_called
        secret_called = True
        raise AssertionError("No debe leer secretos en ejecución denegada")

    monkeypatch.setattr(universal_test_routes, "get_api_connection_with_secret", fail_secret)

    headers = {"Authorization": "Bearer synth-ro"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Lecturas permitidas con SERVIDORES_VER
        assert (await client.get("/integrations-center/overview", headers=headers)).status_code == 200
        assert (await client.get("/integrations-center/connections", headers=headers)).status_code == 200
        assert (await client.get("/integrations-center/catalogs", headers=headers)).status_code == 200
        r_list = await client.get("/api-connections", headers=headers)
        assert r_list.status_code == 200
        assert [i["id"] for i in r_list.json()["data"]] == [SRV_EMP10_UUID]

        # Todas las pruebas/ejecuciones y mutaciones -> 403 sin tocar secretos
        for method, path, body in (
            ("POST", "/api-connections", {"name": "X", "url": "https://x.invalid"}),
            ("PUT", f"/api-connections/{SRV_EMP10_UUID}", {"name": "X"}),
            ("DELETE", f"/api-connections/{SRV_EMP10_UUID}", None),
            ("POST", "/api-connections/test", {"url": "https://x.invalid"}),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test", None),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test-query", {"sql_query": "SELECT 1"}),
            ("POST", "/api-connections/test-query-draft", {"url": "https://x.invalid/q", "sql_query": "SELECT 1"}),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/universal-query-test", {"test_name": "t"}),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test-connection", None),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test-connectivity", None),
        ):
            resp = await client.request(method, path, json=body, headers=headers)
            assert resp.status_code == 403, f"Esperado 403 para solo lectura en {method} {path}, obtuvo {resp.status_code}"

    assert secret_called is False


@pytest.mark.asyncio
async def test_user_without_permissions_denied_everywhere(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "sin-permisos@synthetic.invalid")
    headers = {"Authorization": "Bearer synth-none"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path, body in (
            ("GET", "/integrations-center/overview", None),
            ("GET", "/integrations-center/connections", None),
            ("GET", f"/integrations-center/connections/{SRV_EMP10_UUID}", None),
            ("GET", "/integrations-center/catalogs", None),
            ("GET", "/api-connections", None),
            ("GET", "/api-connections/check-duplicate?name=x", None),
            ("GET", f"/api-connections/{SRV_EMP10_UUID}", None),
            ("GET", f"/api-connections/{SRV_EMP10_UUID}/assignments", None),
            ("GET", f"/api-connections/{SRV_EMP10_UUID}/replication-policy", None),
            ("POST", "/api-connections/sync-cache", None),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test", None),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test-connection", None),
            ("POST", f"/api-connections/{SRV_EMP10_UUID}/test-connectivity", None),
        ):
            resp = await client.request(method, path, json=body, headers=headers)
            assert resp.status_code == 403, f"Esperado 403 para sin permisos en {method} {path}, obtuvo {resp.status_code}"


# ============================================================================
# 3. HOMOLOGACIÓN DE IDENTIFICADORES HISTÓRICOS Y ALCANCE ENTRE SUCURSALES
# ============================================================================

@pytest.mark.asyncio
async def test_historical_mongodb_id_homologation_enforces_scope_and_blocks_bypass(monkeypatch):
    # Admin de Empresa 10 puede acceder a SRV_EMP10 mediante su mongodb_id histórico,
    # pero es BLOQUEADO (403) al intentar usar el mongodb_id histórico de Empresa 20.
    app = _build_synthetic_rbac_app(monkeypatch, "admin-emp10@synthetic.invalid")
    seen_ids: List[str] = []

    async def fake_get_api(cid: str):
        seen_ids.append(cid)
        return _find_synthetic_connection(cid)

    monkeypatch.setattr(api_routes, "get_api_connection", fake_get_api)
    headers = {"Authorization": "Bearer synth-admin"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.get(f"/api-connections/{SRV_EMP10_LEGACY}", headers=headers)
        assert ok.status_code == 200
        assert seen_ids == [SRV_EMP10_UUID]  # homologado al UUID canónico

        denied = await client.get(f"/api-connections/{SRV_EMP20_LEGACY}", headers=headers)
        assert denied.status_code == 403
        assert seen_ids == [SRV_EMP10_UUID]  # jamás consultó Empresa 20


# ============================================================================
# 4. CONCILIACIÓN DE CONTRATO FRONTEND <-> BACKEND (MACROLOTE C)
# ============================================================================

def test_frontend_servidores_reconciles_canonical_permissions_without_rbac_admin():
    utils_path = ROOT / "frontend" / "src" / "pages" / "servidoresUtils.js"
    page_path = ROOT / "frontend" / "src" / "pages" / "Servidores.js"
    if not utils_path.exists():
        pytest.skip("servidoresUtils.js administrado por FRONTEND_UX no presente en este árbol")

    utils_src = utils_path.read_text(encoding="utf-8")
    page_src = page_path.read_text(encoding="utf-8")

    # Consume fuente canónica backend /auth/me/effective-permissions y no RBAC_ADMIN
    assert "/auth/me/effective-permissions" in page_src
    assert "RBAC_ADMIN" not in utils_src
    for perm in (
        "SERVIDORES_VER",
        "SERVIDORES_CREAR",
        "SERVIDORES_EDITAR",
        "SERVIDORES_ELIMINAR",
        "SERVIDORES_EJECUTAR",
    ):
        assert perm in utils_src, f"Permiso canónico {perm} ausente en servidoresUtils.js"


# ============================================================================
# 5. CONCILIACIÓN P0 ALTA + DIAGNÓSTICO TÉCNICO SUPERADMIN VS FAIL-CLOSED
# ============================================================================

@pytest.mark.asyncio
async def test_superadmin_can_test_unassigned_api_while_non_superadmin_fails_closed_409(monkeypatch):
    health_calls: List[str] = []

    async def fake_health(*, api_id=None, url=None, api_key=None):
        health_calls.append(str(api_id or url))
        return {"success": True, "status": "CONNECTED", "homologation_required": False}

    # 1. SUPERADMIN puede ejecutar diagnóstico técnico previo a asignación operativa
    sa_app = _build_synthetic_rbac_app(monkeypatch, "superadmin@synthetic.invalid")
    monkeypatch.setattr(api_routes, "test_api_connection_health", fake_health)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=sa_app), base_url="http://test") as client:
        r_sa = await client.post(
            f"/api-connections/{SRV_UNASSIGNED_UUID}/test",
            headers={"Authorization": "Bearer synth-sa"},
        )
        assert r_sa.status_code == 200
        assert health_calls == [SRV_UNASSIGNED_UUID]

    # 2. ADMIN y OPERADOR (no SUPERADMIN) reciben 409 fail-closed en API sin EmpresaID sin llamar tester
    for email in ("admin-emp10@synthetic.invalid", "operador-suc0021@synthetic.invalid"):
        non_sa_app = _build_synthetic_rbac_app(monkeypatch, email)
        monkeypatch.setattr(api_routes, "test_api_connection_health", fake_health)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=non_sa_app), base_url="http://test") as client:
            r_unassigned = await client.post(
                f"/api-connections/{SRV_UNASSIGNED_UUID}/test",
                headers={"Authorization": "Bearer synth-non-sa"},
            )
            assert r_unassigned.status_code == 409
            r_cross = await client.post(
                f"/api-connections/{SRV_EMP20_UUID}/test",
                headers={"Authorization": "Bearer synth-non-sa"},
            )
            assert r_cross.status_code == 403

    assert health_calls == [SRV_UNASSIGNED_UUID]


@pytest.mark.asyncio
async def test_reconciled_p0_alta_error_mapping_and_homologation_status_preserved(monkeypatch):
    app = _build_synthetic_rbac_app(monkeypatch, "admin-emp10@synthetic.invalid")
    headers = {"Authorization": "Bearer synth-admin"}

    # 1. Alta exitosa preserva homologation_status=NOT_ASSESSED bajo SERVIDORES_CREAR
    monkeypatch.setattr(
        api_routes,
        "create_api_connection",
        AsyncMock(return_value={"id": SRV_EMP10_UUID, "name": "API_SOFT_ENT", "tipo": "SOFT_ENTERPRISE"}),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_ok = await client.post(
            "/api-connections",
            json={"name": "API_SOFT_ENT", "url": "https://soft.synthetic.invalid/query", "tipo": "SOFT_ENTERPRISE"},
            headers=headers,
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["homologation_status"] == "NOT_ASSESSED"

        # 2. DUPLICATE_API_NAME -> 409 específico
        monkeypatch.setattr(
            api_routes,
            "create_api_connection",
            AsyncMock(side_effect=ValueError("DUPLICATE_API_NAME: Ya existe una conexión API con el nombre 'API_SOFT_ENT'.")),
        )
        r_dup = await client.post(
            "/api-connections",
            json={"name": "API_SOFT_ENT", "url": "https://soft.synthetic.invalid/query"},
            headers=headers,
        )
        assert r_dup.status_code == 409
        assert "API_SOFT_ENT" in r_dup.json()["detail"]

        # 3. SECRET_ENCRYPTION_FAILED -> 503 fail-closed sin exponer secretos
        monkeypatch.setattr(
            api_routes,
            "create_api_connection",
            AsyncMock(side_effect=RuntimeError("SECRET_ENCRYPTION_FAILED: secret=DO_NOT_LEAK")),
        )
        r_enc = await client.post(
            "/api-connections",
            json={"name": "API_ENC", "url": "https://enc.synthetic.invalid/query", "api_key": "DO_NOT_LEAK"},
            headers=headers,
        )
        assert r_enc.status_code == 503
        assert "DO_NOT_LEAK" not in r_enc.text

        # 4. check-duplicate falla cerrado con 503 ante RuntimeError SQL
        monkeypatch.setattr(
            api_routes,
            "check_duplicate_api",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("DUPLICATE_CHECK_FAILED: sql down")),
        )
        r_chk = await client.get("/api-connections/check-duplicate?name=API_SOFT_ENT", headers=headers)
        assert r_chk.status_code == 503
