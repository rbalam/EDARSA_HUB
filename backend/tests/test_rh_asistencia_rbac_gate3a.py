"""Gate 3A: pruebas negativas de aislamiento de lectura RH Asistencia, sin conexion SQL."""
import ast
import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException

RH = Path(__file__).resolve().parents[1] / "modules" / "rh"


def _node(path, name, kind):
    tree = ast.parse((RH / path).read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, kind) and n.name == name)


def _repository_query(captured):
    ns = {
        "Optional": Optional, "Dict": Dict, "List": List, "Any": Any,
        "escape_sql_string": lambda v: str(v).replace("'", "''"),
        "execute_hub_query": lambda server, query: captured.append(query) or [],
    }
    body = ast.Module(body=[_node("repository.py", "query_listar_asistencias", ast.FunctionDef)], type_ignores=[])
    exec(compile(body, "rh-repository-test", "exec"), ns)
    return ns["query_listar_asistencias"]


def _service():
    ns = {
        "Optional": Optional, "Dict": Dict, "List": List, "Any": Any,
        "AsistenciaCreate": object, "HTTPException": HTTPException,
        "get_edarsa_hub_server": None,
    }
    body = ast.Module(body=[_node("service.py", "RHAsistenciaService", ast.ClassDef)], type_ignores=[])
    exec(compile(body, "rh-service-test", "exec"), ns)
    service = ns["RHAsistenciaService"]()
    async def fake_server():
        return {}
    service._get_server = fake_server
    return service, ns


def test_query_limits_rows_to_allowed_sucursales():
    queries = []
    query = _repository_query(queries)
    query({}, allowed_sucursal_ids=[2, 8], colaborador_id=77)
    assert "c.SucursalID IN (2,8)" in queries[-1]
    assert "r.ColaboradorID = 77" in queries[-1]


def test_query_fail_closed_when_scope_empty():
    queries = []
    query = _repository_query(queries)
    query({}, allowed_sucursal_ids=[])
    assert "1=0" in queries[-1]


def test_service_rejects_out_of_scope_and_empty_scope():
    service, ns = _service()
    ns["query_listar_asistencias"] = lambda *args, **kwargs: {"datos": [], "total": 0}
    with pytest.raises(HTTPException) as out:
        asyncio.run(service.listar_asistencias(sucursal_id=99, allowed_sucursal_ids=[2]))
    assert out.value.status_code == 403
    with pytest.raises(HTTPException) as empty:
        asyncio.run(service.listar_asistencias(allowed_sucursal_ids=[]))
    assert empty.value.status_code == 403


def test_service_forwards_effective_scope_to_repository():
    service, ns = _service()
    received = []
    def query(*args, **kwargs):
        received.append(kwargs)
        return {"datos": [], "total": 0}
    ns["query_listar_asistencias"] = query
    asyncio.run(service.listar_asistencias(allowed_sucursal_ids=[2]))
    assert received[-1]["allowed_sucursal_ids"] == [2]


def test_get_route_uses_canonical_scope_resolver():
    fn = _node("routes.py", "rrhh_listar_asistencias", ast.AsyncFunctionDef)
    source = ast.get_source_segment((RH / "routes.py").read_text(encoding="utf-8"), fn)
    assert "await resolve_rh_allowed_sucursal_ids(current_user)" in source
    assert "allowed_sucursal_ids=allowed_sucursal_ids" in source
