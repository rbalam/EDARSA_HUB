"""R2B: block unsafe URL forms before any outbound call, preserve draft onboarding."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from core.rbac.middleware import RBACExplicitDependency
from modules.api_connections import routes
from modules.consultas_sql import validator
from modules.integrations_runtime import rest_transport


@pytest.fixture
def app(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    route = next(r for r in app.routes if isinstance(r, APIRoute)
                 and r.path == "/api-connections/test-query-draft")
    guard, = [dep.call for dep in route.dependant.dependencies
              if isinstance(dep.call, RBACExplicitDependency)]
    assert guard.permiso == "SERVIDORES_EJECUTAR"
    app.dependency_overrides[guard] = lambda: {"email": "admin@example.invalid"}
    monkeypatch.setattr(routes, "_verify_token", lambda token: {"email": "admin@example.invalid"})
    monkeypatch.setattr(validator, "get_validator", lambda: SimpleNamespace(
        validate_sql_text=lambda *a, **kw: SimpleNamespace(is_valid=True, errors=[])))
    return app


async def invoke(app, url, api_key="test-key"):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.post(
            "/api-connections/test-query-draft",
            json={"url": url, "api_key": api_key, "sql_query": "SELECT 1"},
            headers={"Authorization": "Bearer test-token"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8080/query",
    "http://169.254.169.254/latest/meta-data",
    "https://example.com:8443/query",
    "https://user:password@example.com/query",
    "https://example.com/query?unsafe=1",
    "https://example.com/query#fragment",
])
async def test_invalid_url_rejected_before_transport(app, monkeypatch, url):
    monkeypatch.setattr(rest_transport, "get_rest_bytes",
                        lambda *args, **kw: pytest.fail("Unexpected transport call"))
    response = await invoke(app, url)
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_public_draft_uses_pinned_transport(app, monkeypatch):
    calls = []
    def safe_get(*args, **kwargs):
        calls.append((args, kwargs))
        return b'[{"product":1}]'
    monkeypatch.setattr(rest_transport, "get_rest_bytes", safe_get)
    response = await invoke(app, "https://api.example.com/v1/query")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["rows_count"] == 1
    assert calls[0][0] == ("https://api.example.com", "/v1/query")
    assert calls[0][1]["api_key"] == "test-key"
    assert calls[0][1]["query"] == {"sql": "SELECT 1"}


@pytest.mark.parametrize("key", ["", "bad\r\nX-Injected: true", "\x01bad"])
def test_invalid_api_key_rejected_before_dns(monkeypatch, key):
    monkeypatch.setattr(rest_transport, "_public_address",
                        lambda *args: pytest.fail("Unexpected DNS"))
    with pytest.raises(ValueError, match="Invalid API key"):
        rest_transport.get_rest_bytes(
            "https://api.example.com", "/query", allowed_hosts={"api.example.com"},
            timeout=5, max_response_bytes=64, api_key=key,
        )


def test_api_key_pinned_tls_no_redirect(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setattr(rest_transport, "_public_address",
                        lambda host: "93.184.216.34")
    response = Mock(status=200)
    response.getheader.return_value = "identity"
    response.getheaders.return_value = []
    response.read.return_value = b"{}"
    conn = Mock()
    conn.getresponse.return_value = response
    pin = Mock(return_value=conn)
    monkeypatch.setattr(rest_transport, "_PinnedHTTPSConnection", pin)
    assert rest_transport.get_rest_bytes(
        "https://api.example.com", "/query", allowed_hosts={"api.example.com"},
        timeout=5, max_response_bytes=64, api_key="secret",
    ) == b"{}"
    pin.assert_called_once_with("api.example.com", "93.184.216.34", 5)
    assert conn.request.call_args.kwargs["headers"]["X-API-Key"] == "secret"
