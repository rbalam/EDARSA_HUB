"""Regression: legacy fallback routes must never return fabricated sales."""
import ast
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


def test_legacy_commercial_fallbacks_fail_closed():
    source = Path(__file__).resolve().parents[1] / "server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    names = {
        "_commercial_fallback_unavailable",
        "tablero_ejecutivo_fallback",
        "dashboard_comercial_v2_fallback",
    }
    definitions = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    ]
    assert len(definitions) == len(names)
    app = FastAPI()
    namespace = {"app": app, "HTTPException": HTTPException}
    # Run only the real route definitions, not the server bootstrap or live integrations.
    exec(compile(ast.Module(body=definitions, type_ignores=[]), str(source), "exec"), namespace)
    with TestClient(app) as client:
        for route in (
            "/api/comercial/tablero-ejecutivo-fallback",
            "/api/v2/comercial/dashboard-fallback",
        ):
            response = client.get(route)
            assert response.status_code == 503
            detail = response.json()["detail"]
            assert detail["success"] is False
            assert detail["code"] == "COMMERCIAL_DATA_UNAVAILABLE"
            assert set(detail) == {"success", "code", "message"}
