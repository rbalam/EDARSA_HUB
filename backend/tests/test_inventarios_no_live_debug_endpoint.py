"""Regression tests for P0-LIVE-01: debug_tipos_movimiento_live disabled fail-closed with RBAC_ADMIN."""
import ast
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException


_SERVER_PY = Path(__file__).resolve().parents[1] / "server.py"


def _get_debug_fn_node() -> ast.AsyncFunctionDef:
    tree = ast.parse(_SERVER_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "debug_tipos_movimiento_live":
            return node
    raise AssertionError("debug_tipos_movimiento_live not found in server.py")


def test_debug_tipos_movimiento_live_requires_rbac_admin_and_no_live_query():
    fn = _get_debug_fn_node()
    src = ast.unparse(fn)
    assert 'require_explicit_permission' in src
    assert 'RBAC_ADMIN' in src
    assert 'execute_sql_query' not in src
    assert 'get_server_connection_info' not in src
    assert 'BD_VIVA' not in src


def test_debug_tipos_movimiento_live_returns_410_fail_closed():
    fn = _get_debug_fn_node()
    ns = {"Dict": dict, "Depends": lambda x: x, "require_explicit_permission": lambda p: p, "HTTPException": HTTPException}
    # Strip decorator so we can invoke the function directly
    fn_plain = ast.AsyncFunctionDef(
        name=fn.name, args=fn.args, body=fn.body, decorator_list=[], returns=fn.returns, type_comment=fn.type_comment
    )
    ast.fix_missing_locations(fn_plain)
    exec(compile(ast.Module(body=[fn_plain], type_ignores=[]), str(_SERVER_PY), "exec"), ns)
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(ns["debug_tipos_movimiento_live"]("srv-1", {"email": "admin@edarsa.local"}))
    assert exc_info.value.status_code == 410
    assert "NO-LIVE" in str(exc_info.value.detail)
