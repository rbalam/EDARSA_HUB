"""Isolated regression tests for SQL filter scope and write guards."""
import ast
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest


_SOURCE = Path(__file__).resolve().parents[1] / "modules/fase2_operativo/repositories/sql_base_repository.py"
_METHODS = {
    "_build_where_clause", "_require_mutation_where",
    "update_one", "update_many", "delete_one", "find_one_and_update",
}


@pytest.fixture
def repo():
    tree = ast.parse(_SOURCE.read_text(encoding="utf-8"))
    source_class = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SQLBaseRepository")
    methods = [n for n in source_class.body if isinstance(n, ast.FunctionDef) and n.name in _METHODS]
    assert {n.name for n in methods} == _METHODS
    isolated = ast.ClassDef(name="IsolatedRepository", bases=[], keywords=[], body=methods, decorator_list=[])
    ns = dict(Dict=Dict, List=List, Optional=Optional, Tuple=Tuple, json=json)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[isolated], type_ignores=[])), str(_SOURCE), "exec"), ns)
    obj = ns["IsolatedRepository"]()
    obj.table_name = "Workflow_Inventarios"
    obj._map_field = lambda field: {"id": "WorkflowID", "estado": "EstadoWorkflow"}.get(field, field)
    obj._get_table_columns = lambda: ["WorkflowID", "EstadoWorkflow"]
    def forbidden_connection():
        pytest.fail("Mutation must not open a connection with rejected filters")
    obj._get_connection = forbidden_connection
    return obj


def test_empty_in_does_not_widen_scope(repo):
    assert repo._build_where_clause({"id": {"$in": []}}) == ("1 = 0", [])
    assert repo._build_where_clause({"estado": "PENDIENTE", "id": {"$in": []}}) == (
        "EstadoWorkflow = %s AND 1 = 0", ["PENDIENTE"]
    )


def test_valid_filters_remain_parameterized(repo):
    assert repo._build_where_clause({"id": {"$in": ["a", "b"]}, "estado": "PENDIENTE"}) == (
        "WorkflowID IN (%s, %s) AND EstadoWorkflow = %s", ["a", "b", "PENDIENTE"]
    )
    assert repo._build_where_clause({}) == ("", [])


@pytest.mark.parametrize("filters", [
    {"unknown": "x"}, {"id": {"$bad": "x"}},
    {"id": {}}, {"id": {"$in": "x"}}, {"id": {"$nin": []}},
    {"id": "a", "unknown": "x"},
])
def test_invalid_filter_rejected(repo, filters):
    with pytest.raises(ValueError):
        repo._build_where_clause(filters)


@pytest.mark.parametrize("method", ["update_one", "update_many", "delete_one", "find_one_and_update"])
@pytest.mark.parametrize("filters", [None, {}, {"unknown": "x"}, {"id": {"$bad": "x"}}])
def test_mutation_rejects_unscoped_or_invalid_filter_before_connection(repo, method, filters):
    args = (filters,) if method == "delete_one" else (filters, {"$set": {"estado": "CERRADO"}})
    with pytest.raises(ValueError):
        getattr(repo, method)(*args)
