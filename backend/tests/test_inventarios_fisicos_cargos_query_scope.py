"""Hermetic cargo query scope contracts; never connect to SQL."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from collections import Counter
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1] / "modules/fase2_operativo"


def method(path, name):
    return next(n for n in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8")))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def predicate(scope):
    fn = method("repositories/cargos_repository.py", "_cargo_scope_predicate")
    fn.body = [n for n in fn.body if not isinstance(n, ast.ImportFrom)]
    ns = {"COLLECTION_TO_TABLE_MAP": {"workflow_inventarios": "Workflow_Inventarios"}}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "scope", "exec"), ns)
    return ns[fn.name](None, scope)


def test_empty_scope_is_never_global():
    assert predicate([]) == ("1=0", [])
    with pytest.raises(ValueError):
        predicate(None)


def test_scope_pairs_are_not_cross_product_and_parameters_are_bound():
    sql, params = predicate([("server-a", ("a", "branch a")), ("server-b", ("b",))])
    assert "w.WorkflowID = c.WorkflowID" in sql
    assert sql.count("w.ServerID") == 2
    assert sql.count("w.SucursalID") == 2
    assert sql.count("c.SucursalID") == 2
    assert sql.count("%s") == len(params)
    assert params == ["server-a", "a", "branch a", "a", "branch a", "server-b", "b", "b"]
    assert "server-a" not in sql and "branch a" not in sql


@pytest.mark.parametrize("name", ["listar_con_filtros", "contar_por_estatus",
                                  "obtener_metricas", "obtener_monto_autorizado_total"])
def test_repository_queries_require_scope(name):
    fn = method("repositories/cargos_repository.py", name)
    assert any(k.arg == "scope" for k in fn.args.kwonlyargs)
    assert "_cargo_scope_predicate" in ast.unparse(fn)


@pytest.mark.parametrize("name", ["listar_cargos", "obtener_pendientes", "obtener_aplicados", "obtener_metricas"])
def test_routes_resolve_scope_before_service(name):
    fn = method("routes/cargos_routes.py", name)
    code = ast.unparse(fn)
    assert "require_explicit_permission('CARGOS_VER')" in code
    assert code.index("get_cargos_query_scope") < code.index("service.")
    assert "scope=scope" in code


def test_aggregate_totals_not_page_totals():
    fn = method("repositories/cargos_repository.py", "listar_con_filtros")
    code = ast.unparse(fn)
    assert "SUM(c.MontoPropuesto)" in code and "SUM(c.MontoFinal)" in code
    assert code.index("count_sql") < code.index("OFFSET")
    for name in ("obtener_pendientes_autorizacion", "obtener_aplicados"):
        svc = ast.unparse(method("services/cargos_service.py", name))
        assert "sum(" not in svc and "scope=scope" in svc


def test_query_scope_excludes_ambiguous_labels_and_denied_units():
    units = [
        {"server_id": "S", "unidad_negocio_pk": "A", "codigo": "A", "nombre": "Shared"},
        {"server_id": "S", "unidad_negocio_pk": "B", "codigo": "B", "nombre": "Shared"},
    ]

    async def resolve(user, permission, pk):
        assert user == {"_sql_usuario_id": 7} and permission == "CARGOS_VER"
        return SimpleNamespace(access_denied=pk == "B", unidad_pk=pk, server_id="S",
                               unidad_codigo=pk, unidad_nombre="Shared", active_units_on_server=2)

    fn = method("access.py", "get_cargos_query_scope")
    fn.body = [n for n in fn.body if not isinstance(n, ast.ImportFrom)]
    ns = {"Counter": Counter, "Any": Any, "UnidadesService": SimpleNamespace(get_all=lambda force_refresh: units),
          "resolve_sql_usuario_id": lambda user: 7, "resolve_authorized_unidad_scope": resolve}
    for name in ("_normalize", "_normalize_key"):
        helper = method("access.py", name)
        exec(compile(ast.Module(body=[helper], type_ignores=[]), "scope", "exec"), ns)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "scope", "exec"), ns)
    assert asyncio.run(ns[fn.name]({"email": "test@example.invalid"}, "CARGOS_VER")) == [("s", ("a",))]
