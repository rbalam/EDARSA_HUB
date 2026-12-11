"""Regression of the existing IA Assistant internal tool dispatch boundary."""

import asyncio

import pytest
from fastapi import FastAPI

from modules.ia_assistant import query_bridge


@pytest.fixture
def app_and_calls():
    app = FastAPI()
    calls = []

    @app.get("/api/demo/run", operation_id="run_demo")
    async def excluded_operation():
        calls.append("excluded")
        return {"ok": True}

    @app.get("/api/demo/status", operation_id="status_demo")
    async def other_operation():
        calls.append("other")
        return {"ok": True}

    @app.get("/api/demo/{item_id}", operation_id="read_demo")
    async def read_item(item_id: str, q: str | None = None):
        calls.append(("read", item_id, q))
        return {"item_id": item_id, "q": q}

    return app, calls


def _execute(app, value, query=None):
    return asyncio.run(query_bridge.execute_catalog_operation(
        app,
        query_bridge.build_readonly_catalog(app),
        {
            "operation_id": "read_demo",
            "path_params": {"item_id": value},
            "query_params": query or {},
        },
    ))


@pytest.mark.parametrize("value", ["run", "status"])
def test_rejects_other_asgi_operations_before_dispatch(app_and_calls, value):
    app, calls = app_and_calls
    result = _execute(app, value)
    assert result["ok"] is False
    assert result["error"] == "RUTA_NO_COINCIDE_CON_CATALOGO"
    assert calls == []


@pytest.mark.parametrize("value", [
    None, "", ".", "..", "folder/item", "folder\\item",
    "%2f", "%2e%2e", "bad\nvalue", "bad\x00value",
])
def test_rejects_ambiguous_path_segments_before_dispatch(app_and_calls, value):
    app, calls = app_and_calls
    result = _execute(app, value)
    assert result["ok"] is False
    assert result["error"] == "PARAMETROS_INVALIDOS"
    assert calls == []


@pytest.mark.parametrize("value", ["SKU-01", "A.1", "50%", "café molido", 123])
def test_preserves_intended_read_operation_and_query_parameters(app_and_calls, value):
    app, calls = app_and_calls
    result = _execute(app, value, {"q": "visible"})
    assert result["ok"] is True
    assert result["data"] == {"item_id": str(value), "q": "visible"}
    assert calls == [("read", str(value), "visible")]


def test_openapi_generated_operation_id_remains_compatible():
    app = FastAPI()

    @app.get("/api/products/{item_id}")
    async def get_product(item_id: str):
        return {"id": item_id}

    catalog = query_bridge.build_readonly_catalog(app)
    assert len(catalog) == 1
    result = asyncio.run(query_bridge.execute_catalog_operation(
        app, catalog, {
            "operation_id": catalog[0]["operation_id"],
            "path_params": {"item_id": "P1"},
        },
    ))
    assert result["ok"] is True
    assert result["data"] == {"id": "P1"}
