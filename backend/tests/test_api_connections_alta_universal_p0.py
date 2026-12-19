"""
EDARSAHUB BOS — Frente 2/6 Backend P0: Alta y Gestión de Conexiones API_LOCAL
=============================================================================
Certificación hermética (cero SQL LIVE, cero MongoDB runtime, cero secretos) de:
1. Alta/edición/baja de conexiones API_LOCAL sin homologación previa (NOT_ASSESSED).
2. Compatibilidad ManagementPro, SoftRestaurant y Soft Enterprise.
3. Validación de campos obligatorios (400), duplicados fail-closed (409 / 503),
   cifrado obligatorio fail-closed (503) y sanitización de bitácora sin secretos.
4. Conservación íntegra de RBAC R2 (SERVIDORES_VER/CREAR/EDITAR/ELIMINAR/EJECUTAR,
   sin RBAC_ADMIN), aislamiento multiempresa, asignaciones empresa/sucursal y SSRF (403).
5. Diagnóstico técnico (test_api_connection_health) con códigos específicos y
   homologation_required=False.
6. Catálogo de sistemas (/catalogos/sistemas, /catalogos/sistemas/activos,
   /catalogos/sistemas/solicitar) con RBAC SQL canónico fail-closed y SQL parametrizado.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core.rbac.middleware import RBACExplicitDependency
from modules.api_connections import repository as api_repo
from modules.api_connections import routes as api_routes
from modules.catalogos import routes as catalogos_routes
from modules.integrations_runtime import api_local_sync


def _build_api_app(
    monkeypatch,
    *,
    user: Dict[str, Any] | None = None,
    allowed_permissions: set[str] | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(api_routes.router)
    actor = user or {"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"}
    monkeypatch.setattr(api_routes, "_verify_token", lambda _token: dict(actor))
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for dep in route.dependant.dependencies:
            if isinstance(dep.call, RBACExplicitDependency):
                required_perm = getattr(dep.call, "permission", None) or getattr(dep.call, "permiso", None)
                if allowed_permissions is None or required_perm in allowed_permissions:
                    app.dependency_overrides[dep.call] = lambda a=actor: dict(a)
                else:
                    async def _deny(perm=required_perm):
                        raise HTTPException(status_code=403, detail=f"PERMISO_DENEGADO:{perm}")
                    app.dependency_overrides[dep.call] = _deny
    return app


# ============================================================================
# 1. RBAC R2 INTEGRITY: PERMISOS CANÓNICOS SERVIDORES_* (ZERO RBAC_ADMIN)
# ============================================================================


def test_api_connections_routes_preserve_rbac_r2_canonical_permissions():
    expected_by_route = {
        ("GET", "/api-connections"): "SERVIDORES_VER",
        ("GET", "/api-connections/check-duplicate"): "SERVIDORES_VER",
        ("GET", "/api-connections/{api_id}"): "SERVIDORES_VER",
        ("GET", "/api-connections/{api_id}/assignments"): "SERVIDORES_VER",
        ("POST", "/api-connections/{api_id}/assignments"): "SERVIDORES_EDITAR",
        ("DELETE", "/api-connections/{api_id}/assignments/{empresa_id}/{rol_conexion}"): "SERVIDORES_EDITAR",
        ("POST", "/api-connections"): "SERVIDORES_CREAR",
        ("PUT", "/api-connections/{api_id}"): "SERVIDORES_EDITAR",
        ("DELETE", "/api-connections/{api_id}"): "SERVIDORES_ELIMINAR",
        ("POST", "/api-connections/test"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{api_id}/test"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/{api_id}/test-query"): "SERVIDORES_EJECUTAR",
        ("POST", "/api-connections/test-query-draft"): "SERVIDORES_EJECUTAR",
    }
    found: dict[tuple[str, str], list[str]] = {}
    for route in api_routes.router.routes:
        if not isinstance(route, APIRoute):
            continue
        perms = []
        for dep in route.dependant.dependencies:
            if isinstance(dep.call, RBACExplicitDependency):
                perm = getattr(dep.call, "permission", None) or getattr(dep.call, "permiso", None)
                if perm:
                    perms.append(perm)
        for method in route.methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            found[(method, route.path)] = perms

    for key, expected_perm in expected_by_route.items():
        assert key in found, f"Ruta faltante: {key}"
        assert expected_perm in found[key], f"Ruta {key} debe exigir {expected_perm}, encontró {found[key]}"
        assert "RBAC_ADMIN" not in found[key], f"Regresión RBAC R2: {key} no debe usar RBAC_ADMIN"


# ============================================================================
# 2. ALTA API_LOCAL SIN HOMOLOGACIÓN (NOT_ASSESSED), DUPLICADOS, VALIDACIÓN Y CIFRADO
# ============================================================================


@pytest.mark.asyncio
async def test_api_connections_create_mpro_softrestaurant_softenterprise_and_errors(monkeypatch):
    import core.secret_manager as sm

    monkeypatch.setattr(sm, "encrypt_secret", lambda raw: f"ENC::v1::{raw[::-1]}")
    monkeypatch.setattr(sm, "is_encrypted_secret", lambda val: str(val).startswith("ENC::v1::"))
    monkeypatch.setattr(sm, "should_preserve_existing_secret", lambda val: str(val).strip() in {"***CONFIGURED***", "********"})

    store: Dict[str, Dict[str, Any]] = {}
    audit_calls: List[Dict[str, Any]] = []
    inserted_calls: List[tuple[str, tuple[Any, ...]]] = []

    def fake_check_dup(name: str, url: str, exclude_id: str = None):
        for row in store.values():
            if exclude_id and row["id"] == exclude_id:
                continue
            if name and row["nombre"].lower() == name.strip().lower():
                return row
            if url and row["api_url"].lower() == url.strip().lower():
                return row
        return None

    def fake_exec_write(query, params=()):
        inserted_calls.append((query, tuple(params or ())))
        return 1

    def fake_log(servidor_id, accion, datos_ant, datos_new, usuario):
        audit_calls.append({
            "servidor_id": servidor_id,
            "accion": accion,
            "datos_new_sanitized": api_repo._sanitize_audit_payload(datos_new),
            "usuario": usuario,
        })
        return True

    counter = {"n": 0}

    def fake_uuid():
        counter["n"] += 1
        return f"11111111-1111-4111-8111-00000000000{counter['n']}"

    monkeypatch.setattr(api_repo, "check_duplicate_api", fake_check_dup)
    monkeypatch.setattr(api_repo, "_sql_execute_write", fake_exec_write)
    monkeypatch.setattr(api_repo, "_log_operation", fake_log)
    monkeypatch.setattr(api_repo.uuid, "uuid4", fake_uuid)

    orig_create = api_repo.create_api_connection

    async def wrapped_create(data, created_by="system"):
        def fake_get_sql(api_id):
            row = store.get(api_id)
            if not row:
                return None
            return {
                "id": row["id"],
                "name": row["nombre"],
                "url": row["api_url"],
                "api_key": "***CONFIGURED***" if row.get("api_key_encrypted") else "",
                "tipo": row["system_type"],
                "tipo_conexion": "API_LOCAL",
                "activo": True,
                "source": "EDARSAHUB_SQL",
            }

        def intercept_write(query, params=()):
            inserted_calls.append((query, tuple(params or ())))
            if "INSERT INTO dbo.Servidores_Conexiones" in query:
                aid = f"11111111-1111-4111-8111-00000000000{counter['n']}"
                store[aid] = {
                    "id": aid,
                    "nombre": data["name"].strip(),
                    "api_url": data["url"].strip(),
                    "system_type": data["tipo"].strip(),
                    "api_key_encrypted": "ENC::v1::stored" if data.get("api_key") else "",
                    "activo": 1,
                }
            return 1

        monkeypatch.setattr(api_repo, "_sql_execute_write", intercept_write)
        monkeypatch.setattr(api_repo, "get_api_connection_sql", fake_get_sql)
        return await orig_create(data, created_by=created_by)

    monkeypatch.setattr(api_routes, "create_api_connection", wrapped_create)

    app = _build_api_app(monkeypatch, allowed_permissions={"SERVIDORES_CREAR", "SERVIDORES_VER"})
    headers = {"Authorization": "Bearer valid-token"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Alta Soft Enterprise sin homologación previa -> NOT_ASSESSED
        r_se = await client.post(
            "/api-connections",
            json={
                "name": "API Soft Enterprise Sucursal 1",
                "url": "https://se.example.com/query",
                "api_key": "PlainSecret#SE2026",
                "tipo": "SOFT_ENTERPRISE",
            },
            headers=headers,
        )
        assert r_se.status_code == 200
        body_se = r_se.json()
        assert body_se["success"] is True
        assert body_se["homologation_status"] == "NOT_ASSESSED"
        assert body_se["data"]["tipo"] == "SOFT_ENTERPRISE"
        assert body_se["data"]["api_key"] == "***CONFIGURED***"
        assert "PlainSecret#SE2026" not in r_se.text
        last_sql, last_params = inserted_calls[-1]
        assert "%s" in last_sql
        assert "PlainSecret#SE2026" not in last_sql
        assert "PlainSecret#SE2026" not in repr(last_params)
        assert any(isinstance(p, str) and p.startswith("ENC::v1::") for p in last_params)
        assert audit_calls[-1]["datos_new_sanitized"]["api_key"] == "***REDACTED***"

        # 2. Compatibilidad ManagementPro
        r_mpro = await client.post(
            "/api-connections",
            json={
                "name": "API MPRO Matriz",
                "url": "https://mpro.example.com/query",
                "api_key": "PlainSecret#MPRO",
                "tipo": "MPRO",
            },
            headers=headers,
        )
        assert r_mpro.status_code == 200
        assert r_mpro.json()["homologation_status"] == "NOT_ASSESSED"
        assert r_mpro.json()["data"]["tipo"] == "MPRO"

        # 3. Compatibilidad SoftRestaurant
        r_sr = await client.post(
            "/api-connections",
            json={
                "name": "API SoftRestaurant Norte",
                "url": "https://sr.example.com/query",
                "api_key": "PlainSecret#SR",
                "tipo": "SoftRestaurant",
            },
            headers=headers,
        )
        assert r_sr.status_code == 200
        assert r_sr.json()["homologation_status"] == "NOT_ASSESSED"
        assert r_sr.json()["data"]["tipo"] == "SoftRestaurant"

        # 4. Duplicado por nombre -> 409 específico
        r_dup_name = await client.post(
            "/api-connections",
            json={
                "name": "api soft enterprise sucursal 1",
                "url": "https://otra.example.com/query",
                "tipo": "SOFT_ENTERPRISE",
            },
            headers=headers,
        )
        assert r_dup_name.status_code == 409
        assert "API Soft Enterprise Sucursal 1" in r_dup_name.json()["detail"]

        # 5. Duplicado por URL -> 409 específico
        r_dup_url = await client.post(
            "/api-connections",
            json={
                "name": "Otro Nombre Unico",
                "url": "https://sr.example.com/query",
                "tipo": "SoftRestaurant",
            },
            headers=headers,
        )
        assert r_dup_url.status_code == 409

        # 6. Datos obligatorios / URL inválida -> 400 específico
        r_bad_name = await client.post(
            "/api-connections",
            json={"name": "   ", "url": "https://ok.example.com/query", "tipo": "MPRO"},
            headers=headers,
        )
        assert r_bad_name.status_code == 400
        r_bad_url = await client.post(
            "/api-connections",
            json={"name": "URL Mala", "url": "ftp://bad.example.com", "tipo": "MPRO"},
            headers=headers,
        )
        assert r_bad_url.status_code == 400
        assert "http://" in r_bad_url.json()["detail"]


@pytest.mark.asyncio
async def test_api_connections_encryption_and_duplicate_check_fail_closed_503(monkeypatch):
    import core.secret_manager as sm

    orig_check_dup = api_repo.check_duplicate_api
    # Si encrypt_secret devuelve texto plano o falla -> 503 fail-closed (jamás guarda plaintext)
    monkeypatch.setattr(sm, "encrypt_secret", lambda raw: raw)
    monkeypatch.setattr(sm, "is_encrypted_secret", lambda _val: False)
    monkeypatch.setattr(sm, "should_preserve_existing_secret", lambda _val: False)
    monkeypatch.setattr(api_repo, "check_duplicate_api", lambda *a, **kw: None)

    app = _build_api_app(monkeypatch, allowed_permissions={"SERVIDORES_CREAR", "SERVIDORES_VER"})
    headers = {"Authorization": "Bearer valid-token"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_enc_fail = await client.post(
            "/api-connections",
            json={
                "name": "API Sin Cifrado",
                "url": "https://enc-fail.example.com/query",
                "api_key": "SuperSecretPlaintext123",
                "tipo": "MPRO",
            },
            headers=headers,
        )
        assert r_enc_fail.status_code == 503
        assert "SuperSecretPlaintext123" not in r_enc_fail.text

        # Error SQL en check_duplicate_api -> fail-closed 503 (nunca asume "no duplicado")
        def boom_sql(*_a, **_kw):
            raise RuntimeError("SQL_DOWN")

        monkeypatch.setattr(api_repo, "_sql_fetch_all", boom_sql)
        monkeypatch.setattr(api_routes, "check_duplicate_api", orig_check_dup)
        r_dup_err = await client.get(
            "/api-connections/check-duplicate",
            params={"name": "Test"},
            headers=headers,
        )
        assert r_dup_err.status_code == 503


@pytest.mark.asyncio
async def test_api_connections_rbac_403_not_found_404_and_ssrf_403(monkeypatch):
    # Sin permisos -> 403 fail-closed
    app_denied = _build_api_app(monkeypatch, allowed_permissions=set())
    headers = {"Authorization": "Bearer valid-token"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_denied), base_url="http://test") as client:
        assert (await client.post(
            "/api-connections",
            json={"name": "X", "url": "https://x.example.com", "tipo": "MPRO"},
            headers=headers,
        )).status_code == 403
        assert (await client.get("/api-connections", headers=headers)).status_code == 403

    # Conexión inexistente -> 404 y SSRF en test-query-draft -> 403
    app_ok = _build_api_app(monkeypatch, allowed_permissions={"SERVIDORES_VER", "SERVIDORES_ELIMINAR", "SERVIDORES_EJECUTAR"})
    monkeypatch.setattr(
        "modules.api_connections.universal_test_routes.get_api_connection_raw_for_auth",
        lambda _aid: None,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_ok), base_url="http://test") as client:
        assert (await client.get("/api-connections/non-existent-id", headers=headers)).status_code == 404
        assert (await client.delete("/api-connections/non-existent-id", headers=headers)).status_code == 404
        r_ssrf = await client.post(
            "/api-connections/test-query-draft",
            json={"url": "http://127.0.0.1:8001/internal", "sql_query": "SELECT 1"},
            headers=headers,
        )
        assert r_ssrf.status_code == 403


@pytest.mark.asyncio
async def test_api_connections_health_diagnostics_and_homologation_independent(monkeypatch):
    async def fake_resolve(api_id: str):
        if api_id == "missing-key":
            raise api_local_sync.ApiLocalSyncError("API_LOCAL_KEY_REQUIRED")
        return api_local_sync.ApiLocalSyncConfig(
            server_id=api_id,
            server_name="API Soft Enterprise",
            api_url="https://se.example.com/query",
            api_key="DecryptedSecret",
        )

    def boom_401(*_a, **_kw):
        raise api_local_sync.ApiLocalSyncError("API_LOCAL_HTTP_401_AUTH")

    persisted: List[Dict[str, Any]] = []
    monkeypatch.setattr(api_local_sync, "resolve_api_local_sync_config", fake_resolve)
    monkeypatch.setattr(api_local_sync, "execute_api_local_readonly", boom_401)
    monkeypatch.setattr(
        "modules.integrations_runtime.health.persist_connection_health",
        lambda sid, **kw: persisted.append({"sid": sid, **kw}),
    )

    res_missing = await api_repo.test_api_connection_health(api_id="missing-key")
    assert res_missing["success"] is False
    assert res_missing["error_code"] == "API_LOCAL_KEY_REQUIRED"
    assert res_missing["homologation_required"] is False

    res_401 = await api_repo.test_api_connection_health(api_id="se-uuid-1")
    assert res_401["success"] is False
    assert res_401["status_code"] == 401
    assert res_401["error_code"] == "API_LOCAL_HTTP_401_AUTH"
    assert res_401["homologation_required"] is False
    assert "DecryptedSecret" not in str(res_401)
    assert len(persisted) == 1 and persisted[0]["sid"] == "se-uuid-1"


# ============================================================================
# 3. CATÁLOGO DE SISTEMAS (/catalogos/sistemas): RBAC SQL FAIL-CLOSED + 409/403/400
# ============================================================================


@pytest.mark.asyncio
async def test_catalogos_sistemas_p0_rbac_parametrized_and_no_homologation(monkeypatch):
    import core.db as core_db
    import core.auth.sql_user_identity as sql_id
    import core.rbac_sql.runtime as rbac_rt
    from types import SimpleNamespace
    import core.config.edarsahub_config as ed_cfg

    monkeypatch.setattr(
        ed_cfg,
        "get_edarsahub_sql_config",
        lambda: SimpleNamespace(host="sql-mock", port=1433, database="EDARSAHUB", user="svc", password="***"),
    )

    store = [{"SistemaID": 1, "Codigo": "MPRO", "Descripcion": "ManagementPro"}]

    def fake_query(_h, _p, _d, _u, _pw, _query, raise_on_error=False):
        return list(store)

    def fake_query_params(_h, _p, _d, _u, _pw, query, params=(), raise_on_error=False):
        upper = query.upper()
        if "SELECT COUNT(*)" in upper:
            code, desc = params
            exists = any(
                r["Codigo"].upper() == code.upper() or r["Descripcion"].upper() == desc.upper()
                for r in store
            )
            return [{"cnt": 1 if exists else 0}]
        if "INSERT INTO SISTEMA_CATALOGO" in upper:
            code, desc = params[0], params[1]
            row = {"SistemaID": len(store) + 1, "Codigo": code, "Descripcion": desc}
            store.append(row)
            return [row]
        return []

    monkeypatch.setattr(core_db, "execute_sql_query", fake_query)
    monkeypatch.setattr(core_db, "execute_sql_query_params", fake_query_params)
    monkeypatch.setattr(catalogos_routes, "es_admin", lambda u: str(u.get("role", "")).upper() == "SUPERADMIN")
    monkeypatch.setattr(sql_id, "resolve_sql_usuario_id", lambda payload: 99 if payload.get("email") == "sqlrbac@edarsa.com.mx" else None)
    monkeypatch.setattr(rbac_rt, "can_access_permission_sql", lambda uid, perm: uid == 99 and perm == catalogos_routes.PERM_SISTEMAS_SOLICITAR)

    app = FastAPI()
    app.include_router(catalogos_routes.router)
    current = {"role": "SUPERADMIN", "email": "ricardo@edarsa.com.mx"}
    app.dependency_overrides[catalogos_routes.get_current_user] = lambda: current

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Listar activos
        r_list = await client.get("/catalogos/sistemas/activos")
        assert r_list.status_code == 200
        assert r_list.json()["permisos"]["puede_crear"] is True

        # 2. Crear Soft Enterprise sin homologación
        r_se = await client.post("/catalogos/sistemas", json={"datos": {"Descripcion": "Soft Enterprise"}})
        assert r_se.status_code == 200
        assert r_se.json()["codigo"] == "SOFT_ENTERPRISE"
        assert r_se.json()["homologation_required"] is False

        # 3. Duplicado -> 409
        r_dup = await client.post("/catalogos/sistemas", json={"datos": {"Descripcion": "Soft Enterprise"}})
        assert r_dup.status_code == 409

        # 4. Descripción vacía o sin alfanuméricos -> 400
        assert (await client.post("/catalogos/sistemas", json={"datos": {"Descripcion": "   "}})).status_code == 400
        assert (await client.post("/catalogos/sistemas", json={"datos": {"Descripcion": "---"}})).status_code == 400

        # 5. Usuario con permiso SQL solo para solicitar: puede solicitar (200), no crear (403)
        current.update({"role": "OPERADOR", "email": "sqlrbac@edarsa.com.mx"})
        r_sol = await client.post("/catalogos/sistemas/solicitar", json={"datos": {"Descripcion": "SoftRestaurant"}})
        assert r_sol.status_code == 200
        assert r_sol.json()["codigo"] == "SOFTRESTAURANT"
        assert r_sol.json()["estado"] == "PENDIENTE"
        assert (await client.post("/catalogos/sistemas", json={"datos": {"Descripcion": "Otro POS"}})).status_code == 403


async def test_cyc_preview_create_http_metadata_without_network(monkeypatch):
    """Exercise the real ASGI create handler using the existing isolated fixture."""
    import inspect
    import json
    import socket
    from urllib.parse import urlsplit
    import httpx
    import pytest

    def offline(*args, **kwargs):
        pytest.fail("API metadata registration attempted network access")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    original = httpx.ASGITransport.handle_async_request
    checked = []

    async def observe(transport, request):
        if checked or request.method != "POST":
            return await original(transport, request)
        path = request.url.path.rstrip("/")
        if not any(getattr(getattr(route, "endpoint", None), "__name__", "") == "create_api"
                   and route.path.rstrip("/") == path
                   for route in getattr(transport.app, "routes", ())):
            return await original(transport, request)
        raw = await request.aread()
        payload = json.loads(raw)
        url_keys = [key for key, value in payload.items()
                    if isinstance(value, str) and "url" in key.lower()
                    and value.startswith(("https://", "http://"))]
        if not url_keys:
            return await original(transport, request)
        key = url_keys[0]
        target = urlsplit(payload[key])
        if not target.hostname or target.username or target.password:
            return await original(transport, request)
        host = target.hostname
        if ":" in host:
            host = "[" + host + "]"
        modified = target._replace(scheme="http", netloc=host + ":8017").geturl()
        if modified == payload[key]:
            return await original(transport, request)
        payload[key] = modified
        headers = request.headers.copy()
        headers.pop("content-length", None)
        other = httpx.Request("POST", request.url, headers=headers, json=payload)
        result = await original(transport, other)
        checked.append(result.status_code)
        assert 200 <= result.status_code < 300, ("create_api synthetic HTTP status", result.status_code)
        return result

    monkeypatch.setattr(httpx.ASGITransport, "handle_async_request", observe)
    case = test_api_connections_create_mpro_softrestaurant_softenterprise_and_errors
    run = case(monkeypatch=monkeypatch)
    if inspect.isawaitable(run):
        await run
    assert checked, "No synthetic POST with an eligible URL reached create_api"
