"""
Pruebas herméticas P0 — Seguridad y Contratos SQL-first de api_connections
==========================================================================
Valida sin SQL LIVE ni red saliente:
1. Cero concatenación SQL en repository.py y validación estricta de api_id.
2. Errores SQL reales propagan RuntimeError -> HTTP 503 (nunca falsos vacíos ni falsos 404).
3. Política anti-SSRF en POST /api-connections/test y test_api_connection_health(url=...)
   reutilizando modules.integrations_runtime.rest_transport.get_rest_bytes.
4. Restricción obligatoria tipo_conexion = 'API_LOCAL' en UPDATE/DELETE y desactivación
   de asignaciones operativas.
5. Protección de secretos (sanitización recursiva en bitácora, logs sin secretos) y
   aislamiento entre empresas en /check-duplicate.
6. Compatibilidad pública SQL-only: sync_all_to_mongo_cache y POST /api-connections/sync-cache,
   homologación de identificadores (UUID + mongodb_id) y RBAC explícito SERVIDORES_*.
"""

from __future__ import annotations

import inspect
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute

from core.rbac.middleware import RBACExplicitDependency
from modules.api_connections import assignment_repository
from modules.api_connections import repository as api_repo
from modules.api_connections import routes as api_routes
from modules.api_connections import universal_test_routes as uqt
from modules.integrations_runtime import rest_transport


def _build_app(monkeypatch, *, user: Dict[str, Any], allowed_permissions: set[str]) -> FastAPI:
    app = FastAPI()
    app.include_router(api_routes.router)
    app.include_router(uqt.router)
    monkeypatch.setattr(api_routes, "_verify_token", lambda _tok: dict(user))
    monkeypatch.setattr(uqt, "_verify_token", lambda _tok: dict(user))
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for dep in route.dependant.dependencies:
            if isinstance(dep.call, RBACExplicitDependency):
                perm = getattr(dep.call, "permission", None) or getattr(dep.call, "permiso", None)
                if perm in allowed_permissions:
                    app.dependency_overrides[dep.call] = lambda u=user: dict(u)
                else:
                    async def _deny(p=perm):
                        raise HTTPException(status_code=403, detail=f"PERMISO_DENEGADO:{p}")
                    app.dependency_overrides[dep.call] = _deny
    return app


def test_repository_uses_parameterized_sql_and_canonical_factories():
    src = inspect.getsource(api_repo)
    assert "_escape_sql" not in src
    assert "execute_sql_query(" not in src
    assert "get_edarsahub_pymssql_connection" in src
    assert "open_validated_writer_connection" in src
    assert "AND tipo_conexion = 'API_LOCAL'" in src


def test_validate_api_id_rejects_malformed_or_control_chars():
    for bad in ("", "   ", None, 123, "a" * 101, "abc\nDROP TABLE x", "id\x00null"):
        with pytest.raises(ValueError, match="VALIDATION_ERROR"):
            api_repo._validate_api_id(bad)
    assert api_repo._validate_api_id("  11111111-1111-4111-8111-000000000001  ") == (
        "11111111-1111-4111-8111-000000000001"
    )
    assert api_repo._validate_api_id("legacy-mongo-id-01") == "legacy-mongo-id-01"


def test_sql_errors_propagate_instead_of_false_empty_or_false_404(monkeypatch):
    def sql_boom(*_a, **_kw):
        raise RuntimeError("simulated_sql_outage")

    monkeypatch.setattr(api_repo, "_sql_fetch_all", sql_boom)
    with pytest.raises(RuntimeError, match="EDARSAHUB SQL"):
        api_repo.list_api_connections_sql()
    with pytest.raises(RuntimeError, match="EDARSAHUB SQL"):
        api_repo.get_api_connection_sql("11111111-1111-4111-8111-000000000001")
    with pytest.raises(RuntimeError, match="EDARSAHUB SQL"):
        api_repo.get_api_connection_with_decrypted_key("11111111-1111-4111-8111-000000000001")

    monkeypatch.setattr(uqt, "get_sql_connection", sql_boom)
    with pytest.raises(RuntimeError, match="SQL_ACCESS_ERROR"):
        uqt.get_api_connection_raw_for_auth("11111111-1111-4111-8111-000000000001")
    with pytest.raises(RuntimeError, match="SQL_ACCESS_ERROR"):
        uqt.get_api_connection_with_secret("11111111-1111-4111-8111-000000000001")


@pytest.mark.asyncio
async def test_routes_return_503_not_404_when_sql_fails(monkeypatch):
    monkeypatch.setattr(
        uqt,
        "get_api_connection_raw_for_auth",
        lambda _aid: (_ for _ in ()).throw(RuntimeError("SQL_ACCESS_ERROR")),
    )
    app = _build_app(
        monkeypatch,
        user={"email": "admin@synthetic.invalid"},
        allowed_permissions={"SERVIDORES_VER", "SERVIDORES_EDITAR", "SERVIDORES_ELIMINAR", "SERVIDORES_EJECUTAR"},
    )
    headers = {"Authorization": "Bearer tok"}
    target = "11111111-1111-4111-8111-000000000001"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(f"/api-connections/{target}", headers=headers)).status_code == 503
        assert (await client.post(f"/api-connections/{target}/test", headers=headers)).status_code == 503
        assert (
            await client.post(f"/api-connections/{target}/test-query", json={"sql_query": "SELECT 1"}, headers=headers)
        ).status_code == 503
        assert (await client.post(f"/api-connections/{target}/test-connectivity", headers=headers)).status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1:8001/api/internal/worker/capabilities",
    "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.5:8080/query",
    "https://example.com:8443/query",
    "https://user:pass@example.com/query",
    "https://example.com/query?sql=SELECT+1",
    "https://example.com/query#frag",
])
async def test_adhoc_test_endpoint_blocks_ssrf_before_network(monkeypatch, bad_url):
    monkeypatch.setattr(
        rest_transport,
        "get_rest_bytes",
        lambda *_a, **_kw: pytest.fail("No outbound network call allowed for unsafe URL"),
    )
    app = _build_app(
        monkeypatch,
        user={"email": "exec@synthetic.invalid"},
        allowed_permissions={"SERVIDORES_EJECUTAR"},
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api-connections/test",
            json={"url": bad_url, "api_key": "k"},
            headers={"Authorization": "Bearer tok"},
        )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_adhoc_test_endpoint_reuses_pinned_rest_transport_for_public_https(monkeypatch):
    calls: List[tuple] = []

    def fake_rest_bytes(*args, **kwargs):
        calls.append((args, kwargs))
        return b'[{"test":1}]'

    monkeypatch.setattr(rest_transport, "get_rest_bytes", fake_rest_bytes)
    app = _build_app(
        monkeypatch,
        user={"email": "exec@synthetic.invalid"},
        allowed_permissions={"SERVIDORES_EJECUTAR"},
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api-connections/test",
            json={"url": "https://api.example.com/v1/query", "api_key": "secret-k"},
            headers={"Authorization": "Bearer tok"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert "health_persisted" not in body
    assert "secret-k" not in resp.text
    assert calls[0][0] == ("https://api.example.com", "/v1/query")
    assert calls[0][1]["allowed_hosts"] == {"api.example.com"}
    assert calls[0][1]["query"] == {"sql": "SELECT 1 as test"}


@pytest.mark.asyncio
async def test_mutations_require_api_local_and_parameterized_where_clause(monkeypatch):
    writes: List[tuple[str, tuple[Any, ...]]] = []

    def fake_get(api_id):
        return {
            "id": "11111111-1111-4111-8111-000000000009",
            "name": "API Uno",
            "url": "https://api1.example.com/query",
            "tipo": "MPRO",
            "tipo_conexion": "API_LOCAL",
            "activo": True,
        }

    def fake_write(query, params=()):
        writes.append((query, tuple(params or ())))
        return 1

    monkeypatch.setattr(api_repo, "get_api_connection_sql", fake_get)
    monkeypatch.setattr(api_repo, "check_duplicate_api", lambda *_a, **_kw: None)
    monkeypatch.setattr(api_repo, "_sql_execute_write", fake_write)
    monkeypatch.setattr(api_repo, "_log_operation", lambda *_a, **_kw: True)

    await api_repo.update_api_connection("legacy-id-9", {"name": "API Dos"}, updated_by="tester@edarsa.com.mx")
    upd_sql, upd_params = writes[-1]
    assert "WHERE id = %s" in upd_sql
    assert "AND tipo_conexion = 'API_LOCAL'" in upd_sql
    assert "11111111-1111-4111-8111-000000000009" in upd_params
    assert "API Dos" not in upd_sql

    await api_repo.delete_api_connection("legacy-id-9", deleted_by="tester@edarsa.com.mx")
    del_sql, del_params = writes[-1]
    assert "WHERE id = %s" in del_sql
    assert "AND tipo_conexion = 'API_LOCAL'" in del_sql
    assert del_params == ("tester@edarsa.com.mx", "11111111-1111-4111-8111-000000000009")

    monkeypatch.setattr(api_repo, "_log_operation", lambda *_a, **_kw: False)
    with pytest.raises(RuntimeError, match="registrar la baja"):
        await api_repo.delete_api_connection("legacy-id-9")

    # Zero affected rows (e.g. non-API_LOCAL row) fails closed with NOT_FOUND
    monkeypatch.setattr(api_repo, "_sql_execute_write", lambda _q, _p=(): 0)
    with pytest.raises(ValueError, match="no encontrada"):
        await api_repo.delete_api_connection("11111111-1111-4111-8111-000000000009")


def test_deactivate_assignment_enforces_api_local_guard(monkeypatch):
    class FakeCursor:
        def __init__(self):
            self.calls = []
            self.rowcount = 0

        def execute(self, sql, params=None):
            self.calls.append((sql, params))

        def fetchone(self):
            return None  # Not an API_LOCAL row

    class FakeConn:
        def __init__(self):
            self.cur = FakeCursor()
            self.rolled_back = False
            self.closed = False

        def cursor(self, as_dict=False):
            return self.cur

        def commit(self):
            pass

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    conn = FakeConn()
    monkeypatch.setattr(assignment_repository, "open_validated_writer_connection", lambda: (conn, object()))
    with pytest.raises(ValueError, match="API_LOCAL_NOT_FOUND"):
        assignment_repository.deactivate_api_operational_assignment(
            "11111111-1111-4111-8111-000000000001",
            empresa_id=10,
            rol_conexion="VENTAS_DIA_API_LOCAL",
        )
    assert conn.rolled_back is True
    assert conn.closed is True
    assert any("tipo_conexion = 'API_LOCAL'" in sql for sql, _ in conn.cur.calls)


def test_recursive_audit_sanitization_redacts_nested_secrets():
    payload = {
        "name": "API Segura",
        "api_key": "TopSecret#1",
        "config": {
            "nested_token": "BearerSecret#2",
            "headers": [{"authorization": "Secret#3", "accept": "application/json"}],
        },
    }
    clean = api_repo._sanitize_audit_payload(payload)
    serialized = repr(clean)
    assert "TopSecret#1" not in serialized
    assert "BearerSecret#2" not in serialized
    assert "Secret#3" not in serialized
    assert clean["api_key"] == "***REDACTED***"
    assert clean["config"]["nested_token"] == "***REDACTED***"
    assert clean["config"]["headers"][0]["authorization"] == "***REDACTED***"
    assert clean["config"]["headers"][0]["accept"] == "application/json"


@pytest.mark.asyncio
async def test_check_duplicate_isolates_foreign_company_metadata(monkeypatch):
    foreign_dup = {
        "id": "22222222-2222-4222-8222-000000000020",
        "mongodb_id": None,
        "nombre": "API Empresa 20 Privada",
        "api_url": "https://secret-emp20.example.com/query",
        "activo": 1,
        "EmpresaID": 20,
    }
    monkeypatch.setattr(api_routes, "check_duplicate_api", lambda _n, _u: dict(foreign_dup))
    async def empty_scope(_apis, _user):
        return []
    monkeypatch.setattr(api_routes, "_filter_api_connections_for_user", empty_scope)

    app = _build_app(
        monkeypatch,
        user={"email": "user-emp10@synthetic.invalid"},
        allowed_permissions={"SERVIDORES_VER"},
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/api-connections/check-duplicate",
            params={"name": "API Empresa 20 Privada"},
            headers={"Authorization": "Bearer tok"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["duplicate"] is None
    assert body["restricted"] is True
    assert "secret-emp20.example.com" not in resp.text


@pytest.mark.asyncio
async def test_sync_cache_compatibility_sql_only_preserved(monkeypatch):
    monkeypatch.setattr(
        api_repo,
        "list_api_connections_sql",
        lambda include_inactive=False: [{"id": "11111111-1111-4111-8111-000000000001"}],
    )
    app = _build_app(
        monkeypatch,
        user={"email": "viewer@synthetic.invalid"},
        allowed_permissions={"SERVIDORES_VER"},
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api-connections/sync-cache", headers={"Authorization": "Bearer tok"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["synced"] == 1
    assert body["errors"] == 0
    assert body["total"] == 1


def test_cyc_api_connection_diagnostics_mask_sensitive_headers():
    from modules.api_connections.universal_test_routes import _mask_headers

    for key in ("Authorization", "aUtHoRiZaTiOn", "X-API-Key", "x-api-key"):
        marker = "synthetic_cyc_header_9137"
        result = _mask_headers({key: "Bearer " + marker, "Accept": "application/json"})
        assert isinstance(result, dict), key
        assert marker not in repr(result), key


def test_cyc_api_connection_diagnostics_mask_sensitive_query_values():
    from modules.api_connections.universal_test_routes import _mask_params

    for key in ("api_key", "access_token", "token", "password"):
        marker = "synthetic_cyc_query_4823"
        result = _mask_params({key: marker, "page": "2"})
        assert isinstance(result, dict), key
        assert marker not in repr(result), key
