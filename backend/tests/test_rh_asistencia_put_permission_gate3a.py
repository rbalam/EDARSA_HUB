"""RH Gate 3A PUT: pruebas herméticas de RBAC SQL y aislamiento de sucursales."""
import ast
import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException

RH = Path(__file__).resolve().parents[1] / "modules" / "rh"


def _node(filename, symbol, kind):
    tree = ast.parse((RH / filename).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, kind) and n.name == symbol)


def _repository(results):
    seen = []
    def execute(_server, query, parameters):
        seen.append((query, parameters))
        return results
    ns = {
        "Optional": Optional, "Dict": Dict, "List": List, "Any": Any,
        "execute_hub_query_params": execute,
    }
    tree = ast.Module(body=[_node("repository.py", "query_validar_asistencia", ast.FunctionDef)], type_ignores=[])
    exec(compile(tree, "rh-validate-repository", "exec"), ns)
    return ns["query_validar_asistencia"], seen


def test_put_route_requires_explicit_sql_permission_and_scope():
    text = (RH / "routes.py").read_text(encoding="utf-8")
    node = _node("routes.py", "rrhh_validar_asistencia", ast.AsyncFunctionDef)
    source = ast.get_source_segment(text, node)
    assert 'require_explicit_permission_dual("recursos_humanos.VALIDAR")' in source
    assert "await resolve_rh_allowed_sucursal_ids(current_user)" in source
    assert "allowed_sucursal_ids=allowed_sucursal_ids" in source


def test_put_updates_only_authorized_sucursal_in_same_sql_statement():
    fn, calls = _repository([{"CheckID": 12}])
    assert fn({}, 12, allowed_sucursal_ids=[2, 8])["success"] is True
    sql, args = calls[-1]
    assert "INNER JOIN RH_Colaboradores_Expediente" in sql
    assert "c.SucursalID IN (%s,%s)" in sql
    assert "OUTPUT INSERTED.CheckID" in sql
    assert args == (12, 2, 8)


def test_put_denies_empty_or_invalid_scope_without_database_access():
    fn, calls = _repository([{"CheckID": 12}])
    assert fn({}, 12, allowed_sucursal_ids=[])["success"] is False
    assert fn({}, 12, allowed_sucursal_ids=["bad"])["success"] is False
    assert calls == []


def test_put_missing_record_never_returns_success():
    fn, calls = _repository([])
    assert fn({}, 999, allowed_sucursal_ids=[2])["success"] is False


def test_put_rejects_nonpositive_identifier_without_database_access():
    fn, calls = _repository([{"CheckID": 12}])
    assert fn({}, -1, allowed_sucursal_ids=[2])["success"] is False
    assert calls == []


def test_put_service_denies_missing_scope_before_sql():
    ns = {
        "Optional": Optional, "Dict": Dict, "List": List, "Any": Any,
        "AsistenciaCreate": object, "HTTPException": HTTPException,
    }
    tree = ast.Module(body=[_node("service.py", "RHAsistenciaService", ast.ClassDef)], type_ignores=[])
    exec(compile(tree, "rh-validate-service", "exec"), ns)
    service = ns["RHAsistenciaService"]()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(service.validar_asistencia(12, allowed_sucursal_ids=[]))
    assert exc.value.status_code == 403


def test_put_service_forwards_effective_scope():
    ns = {
        "Optional": Optional, "Dict": Dict, "List": List, "Any": Any,
        "AsistenciaCreate": object, "HTTPException": HTTPException,
    }
    tree = ast.Module(body=[_node("service.py", "RHAsistenciaService", ast.ClassDef)], type_ignores=[])
    exec(compile(tree, "rh-validate-service", "exec"), ns)
    service = ns["RHAsistenciaService"]()
    async def fake_server():
        return {}
    service._get_server = fake_server
    captured = []
    def fake_query(_srv, _id, **kwargs):
        captured.append(kwargs)
        return {"success": True}
    ns["query_validar_asistencia"] = fake_query
    assert asyncio.run(service.validar_asistencia(12, allowed_sucursal_ids=[8]))["success"] is True
    assert captured[-1]["allowed_sucursal_ids"] == [8]
