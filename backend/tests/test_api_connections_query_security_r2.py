"""R2A: HTTP authorization and EmpresaID denial precede every external query."""
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute

from core.rbac.middleware import RBACExplicitDependency
from modules.api_connections import routes, repository, universal_test_routes


def _app_and_guard(path):
    app = FastAPI()
    app.include_router(routes.router)
    route = next(
        r for r in app.routes
        if isinstance(r, APIRoute) and r.path == path and "POST" in r.methods
    )
    guards = [
        dep.call for dep in route.dependant.dependencies
        if isinstance(dep.call, RBACExplicitDependency)
    ]
    assert len(guards) == 1
    assert guards[0].permiso == "SERVIDORES_EJECUTAR"
    return app, guards[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,body",
    [
        ("/api-connections/{api_id}/test-query", {"sql_query": "SELECT 1"}),
        ("/api-connections/test-query-draft", {
            "url": "https://example.invalid/query", "sql_query": "SELECT 1"
        }),
    ],
)
async def test_denied_admin_prevents_all_io(monkeypatch, path, body):
    app, guard = _app_and_guard(path)
    execute = AsyncMock()
    monkeypatch.setattr(repository, "execute_test_query", execute)
    def no_metadata(*args, **kwargs):
        raise AssertionError("No metadata/network on denied RBAC")
    monkeypatch.setattr(universal_test_routes, "get_api_connection_raw_for_auth", no_metadata)
    async def deny():
        raise HTTPException(status_code=403, detail="PERMISO_DENEGADO")
    app.dependency_overrides[guard] = deny
    url = path.replace("{api_id}", "11111111-1111-1111-1111-111111111111")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            url, json=body, headers={"Authorization": "Bearer test-token"}
        )
    assert response.status_code == 403
    execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata,allowed,status", [
    (None, True, 404),
    ({"id": "id", "EmpresaID": None, "activo": True}, False, 409),
    ({"id": "id", "EmpresaID": 7, "activo": True}, False, 403),
])
async def test_existing_query_denied_before_executor(
    monkeypatch, metadata, allowed, status
):
    app, guard = _app_and_guard("/api-connections/{api_id}/test-query")
    app.dependency_overrides[guard] = lambda: {"email": "admin@example.invalid"}
    monkeypatch.setattr(routes, "_verify_token", lambda token: {"email": "admin@example.invalid"})
    monkeypatch.setattr(
        universal_test_routes, "get_api_connection_raw_for_auth",
        lambda api_id: metadata,
    )
    async def access(user, raw):
        return {
            "allowed": allowed,
            "status_code": status,
            "detail": "Acceso denegado",
        }
    monkeypatch.setattr(
        universal_test_routes, "get_api_connection_access_result", access
    )
    execute = AsyncMock()
    monkeypatch.setattr(repository, "execute_test_query", execute)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api-connections/11111111-1111-1111-1111-111111111111/test-query",
            json={"sql_query": "SELECT 1"},
            headers={"Authorization": "Bearer test-token"},
        )
    assert response.status_code == status
    execute.assert_not_awaited()
